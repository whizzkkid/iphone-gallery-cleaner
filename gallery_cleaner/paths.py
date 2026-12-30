"""앱이 쓰는 폴더 위치 (분석 캐시, 썸네일, AI 모델)."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path


def app_dir() -> Path:
    base = os.environ.get("GALLERY_CLEANER_HOME")
    path = Path(base) if base else Path.home() / ".gallery-cleaner"
    path.mkdir(parents=True, exist_ok=True)
    return path


def models_dir() -> Path:
    path = app_dir() / "models"
    path.mkdir(parents=True, exist_ok=True)
    return path


def source_dir(source_id: str) -> Path:
    """소스(폴더 또는 사진 보관함)마다 따로 두는 작업 폴더."""
    digest = hashlib.sha1(source_id.encode("utf-8")).hexdigest()[:16]
    path = app_dir() / "sources" / digest
    (path / "thumbs").mkdir(parents=True, exist_ok=True)
    return path
