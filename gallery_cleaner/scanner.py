"""스캔: 사진 목록을 읽고, 한 장씩 분석하고, 분류하고, 비슷한 사진을 묶는다.

두 단계로 나뉜다.
  1. 준비(prepare): 목록을 읽고, 찍은 날짜와 분석 속도를 알아낸다. 끝나면 'choose' 상태로 멈춘다.
  2. 스캔(start): 고른 연도의 사진만 분석한다. 나머지 연도는 나중에 이어서 할 수 있다.
"""
from __future__ import annotations

import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Any, Dict, List, Optional, Tuple

from . import categories, clipmodel, imaging, paths, phash, quality
from .library import ANALYSIS_VERSION, Library
from .sources.base import Source, SourceStopped
from .store import Item

THUMB_SIDE = 400
_BATCH = 16
SAMPLE = 12            # 속도를 재려고 미리 분석해 보는 사진 수
_MIN_FOR_SAMPLE = 40   # 살펴볼 사진이 이보다 적으면 재지 않는다 (어차피 금방 끝난다)
_MIN_FOR_SPEED = 20    # 이만큼은 분석해야 그 스캔의 속도를 다음 예상에 쓴다
# 한 번도 재 보지 못했을 때 쓰는 어림값 (사진 1장에 걸리는 초)
DEFAULT_SECONDS = {"folder": 0.25, "photos": 0.2, "icloud": 1.2}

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
        self.state = "idle"       # idle | running | choose(연도 고르기를 기다림) | done | error
        self.job = ""             # prepare | scan
        self.phase = ""           # list | dates | model | speed | analyze | group
        self.done = 0
        self.total = 0
        self.message = ""
        self.warning = ""
        self.info = ""            # 끝났을 때 화면에 한 번 알려 줄 말
        self.failed = 0
        self.with_ai = True       # AI 모델을 쓸 수 있는지 (준비 단계에서 정해진다)
        self.speed: Dict[str, Any] = {}   # {"sec": 사진 1장에 걸리는 초, "basis": "scan"|"sample"|"default", "n": 표본 수}
        self.listing: Optional[Dict[str, Any]] = None   # 목록을 읽는 동안: 연도별로 지금까지 읽은 사진 수 등
        self._list_started = 0.0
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
            listing = None
            if self.state == "running" and self.phase == "list":
                listing = self.listing
                if self.total > self.done >= 100:   # 목록을 나눠 받는 소스: 남은 시간
                    rate = self.done / max(0.001, time.time() - self._list_started)
                    eta = int((self.total - self.done) / max(rate, 1e-6))
            return {
                "state": self.state, "job": self.job, "phase": self.phase, "done": self.done, "total": self.total,
                "message": self.message, "warning": self.warning, "info": self.info, "failed": self.failed, "eta": eta,
                "listing": listing,
            }

    def running(self) -> bool:
        return self.state == "running"

    def cancel(self) -> None:
        self._cancel = True

    def skip(self) -> None:
        """연도를 고르지 않고 지금까지의 결과를 본다."""
        with self.lock:
            if self.state == "choose":
                self.state = "done"

    def _begin(self, job: str, phase: str) -> bool:
        with self.lock:
            if self.state == "running":
                return False
            self.state, self.job, self.phase, self.done, self.total = "running", job, phase, 0, 0
            self.message, self.warning, self.info, self.failed = "", "", "", 0
            self.listing = None
            self.started = time.time()
            self._cancel = False
        return True

    def prepare(self, library: Library, source: Source, use_ai: bool = True, then: Optional[List[str]] = None, auto: bool = False) -> bool:
        """목록을 읽고 연도별 사진 수와 예상 시간을 준비한다. 끝나면 연도 고르기를 기다린다.

        auto 가 참이면 기다리지 않고 then 에 적힌 연도(없으면 전체)를 바로 스캔한다.
        """
        if not self._begin("prepare", "list"):
            return False
        self._thread = threading.Thread(target=self._run_prepare, args=(library, source, use_ai, then, auto), name="scanner", daemon=True)
        self._thread.start()
        return True

    def start(self, library: Library, source: Source, use_ai: bool = True, years: Optional[List[str]] = None, relist: bool = True) -> bool:
        """사진을 분석한다. years 를 주면 그 연도('2024', 날짜 없음은 'none')의 사진만 분석한다."""
        if not self._begin("scan", "list" if relist else "model"):
            return False
        self._thread = threading.Thread(target=self._run, args=(library, source, use_ai, years, relist), name="scanner", daemon=True)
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

    def _run(self, library: Library, source: Source, use_ai: bool, years: Optional[List[str]] = None, relist: bool = True) -> None:
        try:
            self._scan(library, source, use_ai, years, relist)
            self._set(state="done", phase="", finished=time.time())
        except Exception as exc:
            traceback.print_exc()
            self._set(state="error", message=str(exc), finished=time.time())

    def _run_prepare(self, library: Library, source: Source, use_ai: bool, then: Optional[List[str]], auto: bool) -> None:
        try:
            pending = self._prepare(library, source, use_ai)
            if not pending:
                with library.lock:
                    library.invalidate()
                    library.regroup()
                self._set(state="done", phase="", finished=time.time(), info="새로 살펴볼 사진이 없습니다.")
            elif auto:
                self._set(job="scan")
                self._scan(library, source, use_ai, then, False)
                self._set(state="done", phase="", finished=time.time())
            else:
                self._set(state="choose", phase="", finished=time.time())
        except Exception as exc:
            traceback.print_exc()
            self._set(state="error", message=str(exc), finished=time.time())

    def _encoder(self, use_ai: bool) -> Optional[clipmodel.ClipEncoder]:
        """AI 모델을 준비한다. 쓸 수 없으면 알림을 남기고 None."""
        if not use_ai:
            self._set(with_ai=False)
            return None
        self._set(phase="model", done=0, total=clipmodel.MODEL_SIZE)
        try:
            encoder = get_encoder(lambda done, total: self._set(done=done, total=total))
            self._set(with_ai=True)
            return encoder
        except clipmodel.ModelUnavailable as exc:
            note = "%s — AI 분류 없이 진행합니다. (흐림 판정과 비슷한 사진 묶기는 동작합니다)" % exc
            if note not in self.warning:
                self._set(warning=(self.warning + " " if self.warning else "") + note)
            self._set(with_ai=False)
            return None

    def _prepare(self, library: Library, source: Source, use_ai: bool) -> int:
        """목록 → 찍은 날짜 → AI 모델 → 속도 재기. 살펴볼 사진 수를 돌려준다."""
        self._set(phase="list", done=0, total=0)
        self._reconcile(library, source)
        self._read_dates(library, source)
        with library.lock:
            if not any(library.needs_scan(it, use_ai) for it in library.items.values()):
                self._set(with_ai=use_ai)
                return 0
        encoder = self._encoder(use_ai)
        with library.lock:
            pending = [it for it in library.items.values() if library.needs_scan(it, encoder is not None)]
        if pending:
            self._measure(library, source, encoder, pending)
        return len(pending)

    def _read_dates(self, library: Library, source: Source) -> None:
        """폴더처럼 목록만으로는 찍은 날짜를 모르는 소스: 분석 전에 날짜만 먼저 읽는다 (연도별로 나누려고)."""
        with library.lock:
            todo = [it for it in library.items.values() if not it.gone and not it.ver and not it.taken and not it.dated]
        if not todo or type(source).quick_taken is Source.quick_taken:
            return
        self._set(phase="dates", done=0, total=len(todo))
        done = 0
        with ThreadPoolExecutor(max_workers=max(2, source.workers), thread_name_prefix="dates") as pool:
            for start in range(0, len(todo), 256):
                chunk = todo[start:start + 256]
                for item, taken in zip(chunk, pool.map(lambda it: source.quick_taken(it.key), chunk)):
                    if taken:
                        item.taken = float(taken)
                    item.dated = True
                library.store.save(chunk)
                done += len(chunk)
                self._set(done=done)
                if self._cancel:
                    break

    def _measure(self, library: Library, source: Source, encoder: Optional[clipmodel.ClipEncoder], pending: List[Item]) -> None:
        """사진 1장에 걸리는 시간을 알아낸다: 지난 스캔의 실제 속도 → 없으면 몇 장을 미리 분석해 본다."""
        with_ai = encoder is not None
        known = library.speed(with_ai)
        if known:
            self._set(speed={"sec": known, "basis": "scan"})
            return
        fallback = {"sec": DEFAULT_SECONDS.get(source.kind, 0.3), "basis": "default"}
        if len(pending) < _MIN_FOR_SAMPLE:
            self._set(speed=fallback)
            return
        ordered = sorted(pending, key=lambda it: (library.when(it) or 0.0, it.id))
        step = max(1, len(ordered) // (SAMPLE + 1))
        sample = ordered[::step][:SAMPLE + 1]
        self._set(phase="speed", done=0, total=len(sample))

        def one(item: Item) -> Optional[Dict[str, Any]]:
            try:
                return self._analyze_one(library, source, item, with_ai)
            except Exception:
                return None

        first = one(sample[0])  # 처음 한 장은 준비 동작이 섞여 느리므로 재지 않는다
        if first is not None and "pre" in first:
            encoder.embed([first["pre"]])
        self._set(done=1)
        rest = sample[1:]
        began = time.time()
        with ThreadPoolExecutor(max_workers=max(1, source.workers), thread_name_prefix="speed") as pool:
            results = list(pool.map(one, rest))
        vectors = [r["pre"] for r in results if r is not None and "pre" in r]
        if vectors and encoder is not None:
            encoder.embed(vectors)
        elapsed = time.time() - began
        self._set(done=len(sample))
        good = sum(1 for r in results if r is not None)
        if good * 2 < len(rest):  # 거의 읽지 못했으면 잰 값이 의미가 없다
            self._set(speed=fallback)
        else:
            self._set(speed={"sec": round(max(elapsed / len(rest), 0.001), 4), "basis": "sample", "n": len(rest)})

    def _reconcile(self, library: Library, source: Source) -> None:
        known = library.speed(True) or library.speed(False)   # 전에 스캔해 본 적이 있으면 그 속도로 미리 어림한다

        def on_list(count: int) -> None:
            tally = getattr(source, "tally", None)
            listing = None
            if tally is not None:
                years = sorted(tally.items(), key=lambda kv: (kv[0] == "none", -int(kv[0]) if kv[0].isdigit() else 0))
                listing = {
                    "years": [{"key": key, "count": n} for key, n in years],
                    "reading": getattr(source, "reading_year", ""),
                    "can_stop": bool(source.can_stop_list),
                    "sec": known,
                }
            self._set(done=count, total=int(getattr(source, "expected", 0) or 0), listing=listing)

        self._list_started = time.time()
        entries = source.list(on_list)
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
            if getattr(source, "partial", False):
                counts = (getattr(source, "expected", "?"), getattr(source, "seen", "?"))
                if getattr(source, "stopped_early", False):
                    note = ("사진 목록을 %s개 중 %s개까지만 읽고 멈췄습니다. 마지막으로 읽던 해의 사진은 일부만 들어 있을 수 있습니다. "
                            "나머지는 ‘연도 선택 · 다시 스캔’을 누르면 읽습니다.") % counts
                else:
                    note = "사진 목록을 끝까지 받지 못했습니다(%s개 중 %s개). 잠시 뒤 ‘연도 선택 · 다시 스캔’을 누르면 나머지를 다시 읽습니다." % counts
                self._set(warning=(self.warning + " " if self.warning else "") + note)
            else:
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
                "터미널에서 %s 를 실행하면 원인을 확인할 수 있습니다." % (done, failed, paths.doctor_command())
            )
        if lowres:
            notes.append(
                "%d장은 큰 이미지를 받지 못해 작은 미리보기로 분석했습니다. 이 사진들은 흐림 판정에서 빠집니다." % lowres
            )
            if lowres >= 20 and lowres * 2 >= done and len(notes) == 1:
                notes.append("대부분이 그렇다면 터미널에서 %s 를 실행해 원인을 확인해 주세요." % paths.doctor_command())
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
        if source.kind != "photos":  # 사진 앱은 스크린샷·셀카를 직접 알려 준다. 나머지는 파일 정보로 추정한다.
            item.screenshot = categories.looks_like_screenshot(item.name, info.get("format", ""), item.camera, info.get("comment", ""), item.width, item.height)
            item.selfie = categories.looks_like_selfie(item.lens)
        item.q = result["q"]
        item.dhash = result["dhash"]
        item.err = ""
        item.ver = ANALYSIS_VERSION

    def _scan(self, library: Library, source: Source, use_ai: bool, years: Optional[List[str]] = None, relist: bool = True) -> None:
        if relist:
            self._set(phase="list", done=0, total=0)
            self._reconcile(library, source)
            self._read_dates(library, source)

        encoder = self._encoder(use_ai)
        wanted = None if years is None else {str(y) for y in years}

        with library.lock:
            todo = [
                it for it in library.items.values()
                if library.needs_scan(it, encoder is not None) and (wanted is None or library.year_key(it) in wanted)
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
        stopped = ""  # 더 진행할 수 없게 된 이유 (예: 로그인이 만료됨)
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
                    except SourceStopped as exc:
                        stopped = stopped or str(exc)
                        self._cancel = True  # 남은 사진은 그대로 두고 멈춘다 (다음에 이어서 한다)
                        continue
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
        if done >= _MIN_FOR_SPEED and failed * 2 < done and not stopped:
            # 이번에 실제로 걸린 시간(묶기까지)을 적어 두면 다음 예상 시간이 정확해진다
            library.set_speed(encoder is not None, (time.time() - self._analyze_started) / done)
        if stopped:
            self._set(warning=(self.warning + " " if self.warning else "") + "스캔을 멈췄습니다: " + stopped)
        elif self._cancel:
            self._set(warning=(self.warning + " " if self.warning else "") + "스캔을 중간에 멈췄습니다. 다시 스캔하면 이어서 진행합니다.")
        elif wanted is not None and not todo:
            self._set(info="고른 연도에는 새로 살펴볼 사진이 없습니다.")
