"""스캔: 사진 목록을 읽고, 한 장씩 분석하고, 분류하고, 비슷한 사진을 묶는다."""
from __future__ import annotations

import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Any, Dict, List, Optional, Tuple

from . import categories, clipmodel, imaging, phash, quality
from .library import ANALYSIS_VERSION, Library
from .sources.base import Source
from .store import Item

THUMB_SIDE = 400
_BATCH = 16

_encoder: Optional[clipmodel.ClipEncoder] = None
_encoder_lock = threading.Lock()


def get_encoder(progress=None) -> clipmodel.ClipEncoder:
    global _encoder
    with _encoder_lock:
        if _encoder is None:
            clipmodel.ensure_model(progress)
            _encoder = clipmodel.ClipEncoder()
        return _encoder


def _friendly_error(exc: Exception) -> str:
    name = exc.__class__.__name__
    if name == "UnidentifiedImageError":
        return "이미지로 읽을 수 없는 파일입니다 (손상되었거나 지원하지 않는 형식)"
    if name == "DecompressionBombError":
        return "이미지가 너무 큽니다"
    if isinstance(exc, FileNotFoundError):
        return "파일을 찾을 수 없습니다"
    if isinstance(exc, PermissionError):
        return "파일을 읽을 권한이 없습니다"
    return (str(exc) or name)[:300]


class Scanner:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state = "idle"       # idle | running | done | error
        self.phase = ""           # list | model | analyze | group
        self.done = 0
        self.total = 0
        self.message = ""
        self.warning = ""
        self.failed = 0
        self.started = 0.0
        self.finished = 0.0
        self._analyze_started = 0.0
        self._cancel = False
        self._thread: Optional[threading.Thread] = None

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            eta = None
            if self.state == "running" and self.phase == "analyze" and self.done >= 8 and self.total > self.done:
                rate = self.done / max(0.001, time.time() - self._analyze_started)
                eta = int((self.total - self.done) / max(rate, 1e-6))
            return {
                "state": self.state, "phase": self.phase, "done": self.done, "total": self.total,
                "message": self.message, "warning": self.warning, "failed": self.failed, "eta": eta,
            }

    def running(self) -> bool:
        return self.state == "running"

    def cancel(self) -> None:
        self._cancel = True

    def start(self, library: Library, source: Source, use_ai: bool = True) -> bool:
        with self.lock:
            if self.state == "running":
                return False
            self.state, self.phase, self.done, self.total = "running", "list", 0, 0
            self.message, self.warning, self.failed = "", "", 0
            self.started = time.time()
            self._cancel = False
        self._thread = threading.Thread(target=self._run, args=(library, source, use_ai), name="scanner", daemon=True)
        self._thread.start()
        return True

    def join(self, timeout: Optional[float] = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    # ---------- 내부 ----------
    def _set(self, **kwargs: Any) -> None:
        with self.lock:
            for key, value in kwargs.items():
                setattr(self, key, value)

    def _run(self, library: Library, source: Source, use_ai: bool) -> None:
        try:
            self._scan(library, source, use_ai)
            self._set(state="done", phase="", finished=time.time())
        except Exception as exc:
            traceback.print_exc()
            self._set(state="error", message=str(exc), finished=time.time())

    def _reconcile(self, library: Library, source: Source) -> None:
        entries = source.list(lambda n: self._set(done=n))
        seen = set()
        touched: List[Item] = []
        with library.lock:
            for entry in entries:
                seen.add(entry.key)
                item = library.by_key.get(entry.key)
                if item is None:
                    item = library.add(entry.key)
                elif item.gone:
                    item.gone = False       # 휴지통에서 되살린 사진
                    item.decision = "keep"
                    item.ver = 0
                elif source.kind == "folder" and item.ver and (item.size != entry.size or abs(item.mtime - entry.mtime) > 1.0):
                    item.ver = 0            # 파일이 바뀌었으면 다시 분석
                    item.emb = None
                if entry.name:
                    item.name = entry.name
                item.size = entry.size or item.size
                item.mtime = entry.mtime
                if entry.taken is not None:
                    item.taken = entry.taken
                if entry.width and entry.height:
                    item.width, item.height = entry.width, entry.height
                if source.kind == "photos":
                    item.screenshot, item.selfie = entry.screenshot, entry.selfie
                item.live = entry.live
                item.favorite = entry.favorite
                item.burst = entry.burst
                item.sidecars = list(entry.sidecars)
                touched.append(item)
            for item in library.items.values():
                if item.key not in seen and not item.gone:
                    item.gone = True
                    touched.append(item)
            library.store.save(touched)

    def _note_problems(self, source: Source, done: int, failed: int, lowres: int) -> None:
        """사진 앱 보관함에서 많이 실패했거나 작은 미리보기만 얻었으면 화면에 알린다."""
        if source.kind != "photos":
            return
        notes: List[str] = []
        if failed >= 20 and failed * 2 >= done:
            notes.append(
                "사진 %d장 중 %d장을 사진 앱에서 불러오지 못했습니다. "
                "터미널에서 ./run.sh doctor 를 실행하면 원인을 확인할 수 있습니다." % (done, failed)
            )
        if lowres:
            notes.append(
                "%d장은 큰 이미지를 받지 못해 작은 미리보기로 분석했습니다. 이 사진들은 흐림 판정에서 빠집니다." % lowres
            )
            if lowres >= 20 and lowres * 2 >= done and len(notes) == 1:
                notes.append("대부분이 그렇다면 터미널에서 ./run.sh doctor 를 실행해 원인을 확인해 주세요.")
        if notes:
            self._set(warning=" ".join(([self.warning] if self.warning else []) + notes))

    def _analyze_one(self, library: Library, source: Source, item: Item, want_vector: bool) -> Dict[str, Any]:
        image, info = source.open_image(item.key, quality.ANALYSIS_SIDE)
        thumb = imaging.fit(image, THUMB_SIDE)
        thumb.save(str(library.thumb_path(item.id)), "JPEG", quality=76)
        out: Dict[str, Any] = {"info": info, "q": quality.measure(image), "dhash": phash.to_hex(phash.dhash(thumb))}
        if info.get("lowres"):
            out["q"]["lowres"] = 1
        if want_vector:
            out["pre"] = clipmodel.preprocess(image)
        return out

    def _apply(self, source: Source, item: Item, result: Dict[str, Any]) -> None:
        info = result["info"]
        if info.get("width") and info.get("height"):
            item.width, item.height = int(info["width"]), int(info["height"])
        if info.get("name"):
            item.name = info["name"]
        if info.get("size"):
            item.size = int(info["size"])
        if info.get("taken"):
            item.taken = float(info["taken"])
        item.camera = info.get("camera") or item.camera
        item.lens = info.get("lens") or item.lens
        if source.kind == "folder":
            item.screenshot = categories.looks_like_screenshot(item.name, info.get("format", ""), item.camera, info.get("comment", ""), item.width, item.height)
            item.selfie = categories.looks_like_selfie(item.lens)
        item.q = result["q"]
        item.dhash = result["dhash"]
        item.err = ""
        item.ver = ANALYSIS_VERSION

    def _scan(self, library: Library, source: Source, use_ai: bool) -> None:
        self._set(phase="list", done=0, total=0)
        self._reconcile(library, source)

        encoder = None
        if use_ai:
            self._set(phase="model", done=0, total=clipmodel.MODEL_SIZE)
            try:
                encoder = get_encoder(lambda done, total: self._set(done=done, total=total))
            except clipmodel.ModelUnavailable as exc:
                self._set(warning="%s — AI 분류 없이 진행합니다. (흐림 판정과 비슷한 사진 묶기는 동작합니다)" % exc)

        with library.lock:
            todo = [
                it for it in library.items.values()
                if not it.gone and (it.ver != ANALYSIS_VERSION or it.err or (encoder is not None and it.emb is None))
            ]
        todo.sort(key=lambda it: it.id)
        self._set(phase="analyze", done=0, total=len(todo), failed=0, _analyze_started=time.time())

        pending_vectors: List[Tuple[Item, Any]] = []
        dirty: List[Item] = []
        embedded: List[Item] = []

        def flush_vectors() -> None:
            if not pending_vectors:
                return
            vectors = encoder.embed([pre for _, pre in pending_vectors])
            for (item, _), vector in zip(pending_vectors, vectors):
                item.emb = vector
                embedded.append(item)
            library.store.save([item for item, _ in pending_vectors], with_embedding=True)
            pending_vectors.clear()

        def flush_dirty() -> None:
            if dirty:
                library.store.save(dirty)
                dirty.clear()

        done = failed = lowres = 0
        with ThreadPoolExecutor(max_workers=max(1, source.workers), thread_name_prefix="analyze") as pool:
            queue = iter(todo)
            running: Dict[Any, Item] = {}
            limit = max(2, source.workers * 3)
            exhausted = False
            while True:
                while not exhausted and len(running) < limit and not self._cancel:
                    item = next(queue, None)
                    if item is None:
                        exhausted = True
                        break
                    running[pool.submit(self._analyze_one, library, source, item, encoder is not None)] = item
                if not running:
                    break
                finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
                for future in finished:
                    item = running.pop(future)
                    try:
                        result = future.result()
                        self._apply(source, item, result)
                        if result["q"].get("lowres"):
                            lowres += 1
                        if "pre" in result:
                            pending_vectors.append((item, result["pre"]))
                    except Exception as exc:
                        item.err = _friendly_error(exc)
                        item.ver = ANALYSIS_VERSION
                        failed += 1
                    dirty.append(item)
                    done += 1
                if len(pending_vectors) >= _BATCH:
                    flush_vectors()
                if len(dirty) >= 64:
                    flush_dirty()
                self._set(done=done, failed=failed)
                if self._cancel and not running:
                    break
        flush_vectors()
        flush_dirty()
        self._note_problems(source, done, failed, lowres)

        self._set(phase="group")
        with library.lock:
            if encoder is not None:
                stale = [it for it in library.items.values() if it.emb is not None and it.content is None]
                library.reclassify(list({id(it): it for it in embedded + stale}.values()))
            if embedded:
                library.update_duplicates(embedded)
            library.invalidate()
            library.regroup()
        if self._cancel:
            self._set(warning=(self.warning + " " if self.warning else "") + "스캔을 중간에 멈췄습니다. 다시 스캔하면 이어서 진행합니다.")
