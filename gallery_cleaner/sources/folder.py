"""폴더에 들어 있는 사진 파일을 다루는 소스."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from PIL import Image

from .. import imaging
from .base import Entry, Source, SourceError

TRASH_FALLBACK_DIR = "_gallery_cleaner_trash"
_SKIP_DIR_SUFFIXES = (".photoslibrary", ".app", ".lrdata", ".lrcat-data", ".aplibrary", ".bundle")
_LIVE_IMAGE_EXTS = {".heic", ".heif", ".jpg", ".jpeg"}
_LIVE_MAX_BYTES = 40 * 1024 * 1024


class FolderSource(Source):
    kind = "folder"
    can_reveal = True

    def __init__(self, root: str, recursive: bool = True) -> None:
        path = Path(root).expanduser()
        try:
            path = path.resolve()
        except OSError:
            pass
        if not path.is_dir():
            raise SourceError("폴더를 찾을 수 없습니다: %s" % root)
        self.root = path
        self.recursive = recursive
        self.workers = max(2, min(8, os.cpu_count() or 4))
        self.videos = 0

    @property
    def id(self) -> str:
        return "folder:%s" % self.root

    def describe(self) -> Dict[str, Any]:
        return {"kind": "folder", "path": str(self.root), "label": self.root.name or str(self.root), "recursive": self.recursive, "videos": self.videos}

    def path(self, key: str) -> Path:
        path = (self.root / key)
        try:
            path.resolve().relative_to(self.root)
        except (ValueError, OSError):
            raise SourceError("폴더 밖의 파일입니다: %s" % key)
        return path

    def list(self, progress: Optional[Callable[[int], None]] = None) -> List[Entry]:
        entries: List[Entry] = []
        self.videos = 0
        for dirpath, dirnames, filenames in os.walk(str(self.root), followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d != TRASH_FALLBACK_DIR and not d.lower().endswith(_SKIP_DIR_SUFFIXES)
            ) if self.recursive else []
            images: List[Tuple[str, str, str]] = []
            others: Dict[str, List[str]] = {}
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                stem, ext = os.path.splitext(name)
                ext = ext.lower()
                if ext in imaging.IMAGE_EXTS:
                    images.append((name, stem, ext))
                elif ext in imaging.VIDEO_EXTS or ext == ".aae":
                    others.setdefault(stem.lower(), []).append(name)
                    if ext != ".aae":
                        self.videos += 1
            stem_count: Dict[str, int] = {}
            for _, stem, _ in images:
                stem_count[stem.lower()] = stem_count.get(stem.lower(), 0) + 1
            rel_dir = os.path.relpath(dirpath, str(self.root))
            rel_dir = "" if rel_dir == "." else rel_dir
            for name, stem, ext in images:
                full = os.path.join(dirpath, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                entry = Entry(os.path.join(rel_dir, name) if rel_dir else name, name)
                entry.size = int(st.st_size)
                entry.mtime = float(st.st_mtime)
                # 라이브 포토: 같은 이름의 .MOV 가 사진과 짝을 이룬다 (편집 정보 .AAE 포함)
                if stem_count.get(stem.lower()) == 1:
                    for other in others.get(stem.lower(), []):
                        other_ext = os.path.splitext(other)[1].lower()
                        other_full = os.path.join(dirpath, other)
                        if other_ext == ".aae":
                            entry.sidecars.append(os.path.join(rel_dir, other) if rel_dir else other)
                        elif other_ext == ".mov" and ext in _LIVE_IMAGE_EXTS:
                            try:
                                if os.path.getsize(other_full) <= _LIVE_MAX_BYTES:
                                    entry.sidecars.append(os.path.join(rel_dir, other) if rel_dir else other)
                                    entry.live = True
                                    self.videos -= 1
                            except OSError:
                                pass
                entries.append(entry)
                if progress and len(entries) % 200 == 0:
                    progress(len(entries))
        if progress:
            progress(len(entries))
        return entries

    def open_image(self, key: str, max_side: int) -> Tuple[Image.Image, Dict[str, Any]]:
        return imaging.open_image(str(self.path(key)), max_side)

    def quick_taken(self, key: str) -> Optional[float]:
        return imaging.read_taken(str(self.path(key)))

    # ---------- 삭제 (휴지통으로) ----------
    def _trash(self, path: Path) -> str:
        """파일 하나를 휴지통으로. 휴지통을 못 쓰면 보관 폴더로 옮긴다. 방식 이름을 돌려준다."""
        try:
            from send2trash import send2trash

            send2trash(str(path))
            return "trash"
        except Exception:
            pass
        holding = self.root / TRASH_FALLBACK_DIR / path.relative_to(self.root).parent
        holding.mkdir(parents=True, exist_ok=True)
        target = holding / path.name
        counter = 1
        while target.exists():
            target = holding / ("%s (%d)%s" % (path.stem, counter, path.suffix))
            counter += 1
        shutil.move(str(path), str(target))
        return "holding"

    def delete(self, entries: Iterable[Tuple[str, List[str]]]) -> Dict[str, Any]:
        deleted: List[str] = []
        failed: Dict[str, str] = {}
        sidecar_count = 0
        used_holding = False
        for key, sidecars in entries:
            try:
                path = self.path(key)
                if not path.exists():
                    deleted.append(key)  # 이미 없는 파일
                    continue
                if self._trash(path) == "holding":
                    used_holding = True
                deleted.append(key)
            except Exception as exc:
                failed[key] = str(exc)
                continue
            for side in sidecars or []:
                try:
                    side_path = self.path(side)
                    if side_path.exists():
                        if self._trash(side_path) == "holding":
                            used_holding = True
                        sidecar_count += 1
                except Exception:
                    pass
        note = ""
        if used_holding:
            note = "휴지통을 쓸 수 없어 일부 파일을 '%s' 폴더로 옮겼습니다." % (self.root / TRASH_FALLBACK_DIR)
        return {"deleted": deleted, "failed": failed, "sidecars": sidecar_count, "note": note}
