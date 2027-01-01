"""실제 정리 실행: 삭제(휴지통으로)와 분류 적용(폴더로 옮기기 / 앨범에 넣기)."""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from . import categories
from .library import Library
from .sources.base import ALBUM_PREFIX, DELETE_ALBUM, Source, SourceError

UNDO_FILE = "last_classify.json"
DEFAULT_DEST_NAME = "분류"


def apply_delete(library: Library, source: Source, year: str = "") -> Dict[str, Any]:
    """삭제 예정인 사진을 모두 휴지통(사진 앱은 '최근 삭제된 항목')으로 보낸다. year 를 주면 그 해의 사진만."""
    with library.lock:
        targets = library.to_delete(year)
    if not targets:
        return {"deleted": 0, "bytes": 0, "failed": [], "note": ""}
    result = source.delete([(it.key, list(it.sidecars)) for it in targets])
    deleted_keys = set(result.get("deleted", []))
    gone = [it for it in targets if it.key in deleted_keys]
    library.mark_gone(gone)
    failed = result.get("failed", {})
    by_key = {it.key: it for it in targets}
    return {
        "deleted": len(gone),
        "bytes": sum(it.size for it in gone),
        "sidecars": result.get("sidecars", 0),
        "failed": [{"name": by_key[k].name if k in by_key else k, "reason": v} for k, v in list(failed.items())[:50]],
        "failed_count": len(failed),
        "note": result.get("note", ""),
    }


def _unique(path: Path, taken: set) -> Path:
    candidate = path
    counter = 1
    while candidate.exists() or str(candidate) in taken:
        candidate = path.with_name("%s (%d)%s" % (path.stem, counter, path.suffix))
        counter += 1
    taken.add(str(candidate))
    return candidate


def default_destination(source: Source) -> str:
    root = getattr(source, "root", None)
    return str(Path(root) / DEFAULT_DEST_NAME) if root else ""


def bucket_id(keys: Iterable[str]) -> str:
    return "|".join(keys)


def classify_plan(library: Library, buckets: Optional[Iterable[str]] = None, year: str = "") -> Dict[str, Dict[str, Any]]:
    """남길 사진을 현재 분류 방법대로 모은다. year 를 주면 그 해의 사진만.

    {묶음 id: {"keys": (기준별 값...), "parts": [폴더 이름...], "label": 보여 줄 이름, "items": [Item...]}}
    기준이 둘이면(예: 기간 → 내용) parts 도 둘이어서 폴더 안에 폴더가 생긴다.
    """
    wanted = set(buckets) if buckets else None
    scheme = library.scheme
    plan: Dict[str, Dict[str, Any]] = {}
    with library.lock:
        for item in library.alive(year):
            if library.effective(item) == "delete":
                continue
            keys = library.bucket(item)
            bid = bucket_id(keys)
            if wanted is not None and bid not in wanted:
                continue
            group = plan.get(bid)
            if group is None:
                parts = [scheme.folder(k) if dim == "period" else categories.label_of(k) for dim, k in zip(scheme.dims, keys)]
                group = plan[bid] = {"keys": keys, "parts": parts, "label": " · ".join(parts), "items": []}
            group["items"].append(item)
        ordered = library.bucket_order(group["keys"] for group in plan.values())
    return {bucket_id(keys): plan[bucket_id(keys)] for keys in ordered}     # 화면에 보이는 순서대로


def _make_dirs(folder: Path, created: List[str]) -> None:
    """폴더를 만들고, 이번에 새로 만든 폴더를 created 에 적어 둔다 (되돌릴 때 지우기 위해)."""
    missing = []
    current = folder
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for path in reversed(missing):
        path.mkdir(exist_ok=True)
        created.append(str(path))


def _tidy_dirs(library: Library, more: Iterable[str] = ()) -> None:
    """이 프로그램이 만든 분류 폴더 가운데 비어 있는 것을 지운다. (다른 폴더는 건드리지 않는다)"""
    made = set(library.store.get_meta("made_dirs", [])) | set(more)
    for path in sorted(made, key=len, reverse=True):
        try:
            os.rmdir(path)      # 비어 있을 때만 지워진다
        except OSError:
            pass
    library.store.set_meta("made_dirs", sorted(p for p in made if os.path.isdir(p)))


def apply_classify_folder(library: Library, source: Source, dest: str, buckets: Optional[Iterable[str]] = None, mode: str = "move", year: str = "") -> Dict[str, Any]:
    """폴더 모드: 분류 이름(기간·내용)의 하위 폴더를 만들고 사진을 옮기거나 복사한다."""
    root: Path = source.root  # type: ignore[attr-defined]
    dest_root = Path(dest).expanduser() if dest else root / DEFAULT_DEST_NAME
    if not dest_root.is_absolute():
        dest_root = root / dest_root
    dest_root = dest_root.resolve()
    created: List[str] = []
    try:
        _make_dirs(dest_root, created)
    except OSError as exc:
        raise SourceError("담을 위치를 만들 수 없습니다: %s" % exc)
    inside = True
    try:
        dest_root.relative_to(root)
    except ValueError:
        inside = False

    plan = classify_plan(library, buckets, year)
    moves: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    failed: List[Dict[str, str]] = []
    taken: set = set()
    changed = []
    for bid, group in plan.items():
        folder = dest_root.joinpath(*group["parts"])
        for item in group["items"]:
            try:
                src = source.path(item.key)  # type: ignore[attr-defined]
                if not src.exists():
                    continue
                if src.parent.resolve() == folder:
                    continue  # 이미 그 폴더에 있다
                _make_dirs(folder, created)
                target = _unique(folder / src.name, taken)
                pairs = [(src, target)]
                for side in item.sidecars:
                    side_src = source.path(side)  # type: ignore[attr-defined]
                    if side_src.exists():
                        pairs.append((side_src, target.with_suffix(side_src.suffix)))
                record = {"id": item.id, "old_key": item.key, "old_sidecars": list(item.sidecars), "files": []}
                for a, b in pairs:
                    if mode == "copy":
                        shutil.copy2(str(a), str(b))
                    else:
                        shutil.move(str(a), str(b))
                        record["files"].append([str(b), str(a)])
                counts[bid] = counts.get(bid, 0) + 1
                if mode != "copy":
                    if inside:
                        library.rekey(item, os.path.relpath(str(target), str(root)))
                        item.sidecars = [os.path.relpath(str(b), str(root)) for _, b in pairs[1:]]
                    else:
                        item.gone = True
                        record["left"] = True
                    changed.append(item)
                    moves.append(record)
            except Exception as exc:
                failed.append({"name": item.name, "reason": str(exc)})
    if changed:
        with library.lock:
            library.store.save(changed)
            if not inside:
                library.invalidate()
                library.regroup()
    if moves:
        log = {"time": time.time(), "dest": str(dest_root), "dirs": created, "moves": moves}
        (library.workdir / UNDO_FILE).write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    _tidy_dirs(library, created)    # 아무것도 담기지 않았거나 다 옮겨 가서 빈 폴더는 남기지 않는다
    return {
        "mode": mode, "dest": str(dest_root), "total": sum(counts.values()),
        "by_category": [{"id": bid, "label": plan[bid]["label"], "count": n} for bid, n in counts.items()],
        "failed": failed[:50], "failed_count": len(failed), "can_undo": bool(moves),
    }


def can_undo(library: Library) -> bool:
    return (library.workdir / UNDO_FILE).exists()


def undo_classify(library: Library, source: Source) -> Dict[str, Any]:
    """마지막 '폴더로 옮기기'를 되돌린다."""
    log_path = library.workdir / UNDO_FILE
    if not log_path.exists():
        return {"restored": 0, "failed_count": 0}
    log = json.loads(log_path.read_text(encoding="utf-8"))
    restored, failed = 0, 0
    changed = []
    remade: List[str] = []
    with library.lock:
        for record in log.get("moves", []):
            ok = True
            for new, old in record.get("files", []):
                try:
                    if os.path.exists(new) and not os.path.exists(old):
                        _make_dirs(Path(os.path.dirname(old)), remade)
                        shutil.move(new, old)
                    else:
                        ok = False
                except Exception:
                    ok = False
            item = library.items.get(int(record["id"]))
            if ok and item is not None:
                library.rekey(item, record["old_key"])
                item.sidecars = list(record.get("old_sidecars", []))
                item.gone = False
                changed.append(item)
                restored += 1
            elif not ok:
                failed += 1
        library.store.save(changed)
        library.invalidate()
        library.regroup()
    # 비어 버린 분류 폴더는 정리한다 (이 프로그램이 만든 폴더만)
    _tidy_dirs(library, list(log.get("dirs", [])) + remade)
    log_path.unlink()
    return {"restored": restored, "failed_count": failed}


def apply_classify_photos(library: Library, source: Source, buckets: Optional[Iterable[str]] = None, year: str = "") -> Dict[str, Any]:
    """사진 앱·iCloud 모드: '정리 · 분류이름' 앨범에 사진을 넣는다. (사진 자체는 그대로)"""
    plan = classify_plan(library, buckets, year)
    # 사진 앱은 앨범을 만든 순서대로 보여 주므로, 기간별일 때는 오래된 기간부터 만든다
    order = list(reversed(list(plan))) if library.scheme.uses_period else list(plan)
    mapping = {ALBUM_PREFIX + plan[bid]["label"]: [it.key for it in plan[bid]["items"]] for bid in order}
    result = source.add_to_albums(mapping)  # type: ignore[attr-defined]
    title_to_id = {ALBUM_PREFIX + plan[bid]["label"]: bid for bid in plan}
    counts = [{"id": title_to_id.get(t, ""), "label": t, "count": n} for t, n in result.get("albums", {}).items()]
    failed = [{"name": t, "reason": r} for t, r in result.get("failed", {}).items()]
    return {"mode": "album", "dest": "앨범", "total": sum(c["count"] for c in counts), "by_category": counts, "failed": failed, "failed_count": len(failed), "can_undo": False}


def collect_delete_album(library: Library, source: Source, year: str = "") -> Dict[str, Any]:
    """사진 앱 모드: 삭제 예정 사진을 지우지 않고 '정리 · 삭제 후보' 앨범에 모아 둔다.

    사진 앱에서 그 앨범을 열어 직접 확인하고 지우고 싶을 때 쓴다.
    """
    with library.lock:
        targets = library.to_delete(year)
    if not targets:
        return {"album": DELETE_ALBUM, "added": 0, "failed": ""}
    result = source.add_to_albums({DELETE_ALBUM: [it.key for it in targets]})  # type: ignore[attr-defined]
    return {"album": DELETE_ALBUM, "added": result.get("albums", {}).get(DELETE_ALBUM, 0), "failed": result.get("failed", {}).get(DELETE_ALBUM, "")}
