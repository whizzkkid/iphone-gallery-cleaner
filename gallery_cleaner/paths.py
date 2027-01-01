"""앱이 쓰는 폴더 위치 (분석 캐시, 썸네일, AI 모델)."""
from __future__ import annotations

import hashlib
import os
import shlex
from pathlib import Path


def app_dir() -> Path:
    base = os.environ.get("GALLERY_CLEANER_HOME")
    path = Path(base) if base else Path.home() / ".gallery-cleaner"
    path.mkdir(parents=True, exist_ok=True)
    return path


def bundle_dir() -> str:
    """내려받아 쓰는 독립 실행형 맥 앱으로 실행 중이면 앱의 Contents/Resources 폴더, 아니면 빈 글.

    앱 안의 실행기(tools/macapp/launcher.sh)가 환경 변수로 알려 준다.
    """
    return os.environ.get("GALLERY_CLEANER_BUNDLE", "")


def doctor_command() -> str:
    """환경 점검을 실행하는 터미널 명령. 화면의 안내 글에 쓴다."""
    bundle = bundle_dir()
    if bundle:
        return "%s doctor" % shlex.quote(os.path.join(bundle, "launch"))
    return "./run.sh doctor"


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
