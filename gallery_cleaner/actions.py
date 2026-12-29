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
from .sources.base import Source, SourceError

UNDO_FILE = "last_classify.json"
DEFAULT_DEST_NAME = "분류"


def apply_delete(library: Library, source: Source) -> Dict[str, Any]:
    """삭제 예정인 사진을 모두 휴지통(사진 앱은 '최근 삭제된 항목')으로 보낸다."""
    with library.lock:
        targets = library.to_delete()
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


def classify_plan(library: Library, cats: Optional[Iterable[str]] = None) -> Dict[str, List[Any]]:
    """남길 사진을 분류별로 모은다. {분류 id: [Item...]}"""
    wanted = set(cats) if cats else None
    plan: Dict[str, List[Any]] = {}
    with library.lock:
        for item in library.alive():
            if library.effective(item) == "delete":
                continue
            cat = library.category(item)
            if wanted is not None and cat not in wanted:
                continue
            plan.setdefault(cat, []).append(item)
    return plan


def apply_classify_folder(library: Library, source: Source, dest: str, cats: Optional[Iterable[str]] = None, mode: str = "move") -> Dict[str, Any]:
    """폴더 모드: 분류 이름의 하위 폴더를 만들고 사진을 옮기거나 복사한다."""
    root: Path = source.root  # type: ignore[attr-defined]
    dest_root = Path(dest).expanduser() if dest else root / DEFAULT_DEST_NAME
    if not dest_root.is_absolute():
        dest_root = root / dest_root
    dest_root.mkdir(parents=True, exist_ok=True)
    dest_root = dest_root.resolve()
    inside = True
    try:
        dest_root.relative_to(root)
    except ValueError:
        inside = False

    plan = classify_plan(library, cats)
    moves: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    failed: List[Dict[str, str]] = []
    taken: set = set()
    changed = []
    for cat, items in plan.items():
        folder = dest_root / categories.label_of(cat)
        for item in items:
            try:
                src = source.path(item.key)  # type: ignore[attr-defined]
                if not src.exists():
                    continue
                if src.parent.resolve() == folder:
                    continue  # 이미 그 폴더에 있다
                folder.mkdir(parents=True, exist_ok=True)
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
                counts[cat] = counts.get(cat, 0) + 1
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
        (library.workdir / UNDO_FILE).write_text(json.dumps({"time": time.time(), "dest": str(dest_root), "moves": moves}, ensure_ascii=False), encoding="utf-8")
    return {
        "mode": mode, "dest": str(dest_root), "total": sum(counts.values()),
        "by_category": [{"id": c, "label": categories.label_of(c), "count": n} for c, n in counts.items()],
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
    with library.lock:
        for record in log.get("moves", []):
            ok = True
            for new, old in record.get("files", []):
                try:
                    if os.path.exists(new) and not os.path.exists(old):
                        os.makedirs(os.path.dirname(old), exist_ok=True)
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
    # 비어 버린 분류 폴더는 정리한다
    dest = Path(log.get("dest", ""))
    if dest.is_dir():
        for sub in dest.iterdir():
            if sub.is_dir():
                try:
                    sub.rmdir()
                except OSError:
                    pass
        try:
            dest.rmdir()
        except OSError:
            pass
    log_path.unlink()
    return {"restored": restored, "failed_count": failed}


def apply_classify_photos(library: Library, source: Source, cats: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """사진 앱 모드: '정리 · 분류이름' 앨범에 사진을 넣는다. (사진 자체는 그대로)"""
    from .sources.photos import ALBUM_PREFIX

    plan = classify_plan(library, cats)
    mapping = {ALBUM_PREFIX + categories.label_of(cat): [it.key for it in items] for cat, items in plan.items()}
    result = source.add_to_albums(mapping)  # type: ignore[attr-defined]
    title_to_cat = {ALBUM_PREFIX + categories.label_of(cat): cat for cat in plan}
    counts = [{"id": title_to_cat.get(t, ""), "label": t, "count": n} for t, n in result.get("albums", {}).items()]
    failed = [{"name": t, "reason": r} for t, r in result.get("failed", {}).items()]
    return {"mode": "album", "dest": "사진 앱 앨범", "total": sum(c["count"] for c in counts), "by_category": counts, "failed": failed, "failed_count": len(failed), "can_undo": False}


def collect_delete_album(library: Library, source: Source) -> Dict[str, Any]:
    """사진 앱 모드: 삭제 예정 사진을 지우지 않고 '정리 · 삭제 후보' 앨범에 모아 둔다.

    사진 앱에서 그 앨범을 열어 직접 확인하고 지우고 싶을 때 쓴다.
    """
    from .sources.photos import DELETE_ALBUM

    with library.lock:
        targets = library.to_delete()
    if not targets:
        return {"album": DELETE_ALBUM, "added": 0, "failed": ""}
    result = source.add_to_albums({DELETE_ALBUM: [it.key for it in targets]})  # type: ignore[attr-defined]
    return {"album": DELETE_ALBUM, "added": result.get("albums", {}).get(DELETE_ALBUM, 0), "failed": result.get("failed", {}).get(DELETE_ALBUM, "")}
