"""이미지 읽기: HEIC 지원, 회전 보정, 촬영 정보(EXIF) 추출."""
from __future__ import annotations

import io
import time
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from PIL import Image, ImageOps

try:  # HEIC/HEIF (아이폰 기본 형식)
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_OK = True
except Exception:  # pragma: no cover - 설치 안 된 환경
    HEIF_OK = False

# 아주 큰 파노라마도 열 수 있게 (내 사진이므로 압축 폭탄 걱정은 낮음)
Image.MAX_IMAGE_PIXELS = 400_000_000

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff", ".bmp"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v", ".avi", ".3gp"}

try:
    _LANCZOS = Image.Resampling.LANCZOS
    _BICUBIC = Image.Resampling.BICUBIC
    _BILINEAR = Image.Resampling.BILINEAR
except AttributeError:  # 오래된 Pillow
    _LANCZOS = Image.LANCZOS
    _BICUBIC = Image.BICUBIC
    _BILINEAR = Image.BILINEAR


def to_rgb(im: Image.Image) -> Image.Image:
    """어떤 모드든 RGB로. 투명 배경은 흰색으로 채운다."""
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if im.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
        im = im.point(lambda v: v * (1.0 / 256.0)).convert("L")
    return im.convert("RGB")


def _parse_exif_time(value: Any) -> Optional[float]:
    if not value:
        return None
    text = str(value).strip().replace("\x00", "")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(text[:19], fmt)
            if dt.year < 1990:
                return None
            return time.mktime(dt.timetuple())
        except (ValueError, OverflowError):
            continue
    return None


def _clean(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", "ignore")
        except Exception:
            return ""
    return str(value).replace("\x00", "").strip()


def read_exif(im: Image.Image) -> Dict[str, Any]:
    """촬영 시각, 카메라, 렌즈 등. 없으면 빈 값."""
    out: Dict[str, Any] = {"taken": None, "camera": "", "lens": "", "comment": "", "software": ""}
    try:
        exif = im.getexif()
    except Exception:
        return out
    if not exif:
        return out
    try:
        make = _clean(exif.get(0x010F))
        model = _clean(exif.get(0x0110))
        out["camera"] = (model if model.lower().startswith(make.lower()) else (make + " " + model)).strip()
        out["software"] = _clean(exif.get(0x0131))
        taken = None
        sub = {}
        try:
            sub = exif.get_ifd(0x8769) or {}
        except Exception:
            sub = {}
        taken = _parse_exif_time(sub.get(0x9003)) or _parse_exif_time(sub.get(0x9004))
        if taken is None:
            taken = _parse_exif_time(exif.get(0x0132))
        out["taken"] = taken
        out["lens"] = _clean(sub.get(0xA434))
        comment = sub.get(0x9286)
        if isinstance(comment, bytes):
            comment = comment[8:] if len(comment) > 8 else comment
        out["comment"] = _clean(comment)
    except Exception:
        pass
    return out


def read_taken(path: str) -> Optional[float]:
    """찍은 시각만 빠르게 읽는다 (이미지 본문은 풀지 않는다). 알 수 없으면 None."""
    try:
        with Image.open(path) as im:
            return read_exif(im)["taken"]
    except Exception:
        return None


def open_image(source: Any, max_side: int) -> Tuple[Image.Image, Dict[str, Any]]:
    """파일(경로 또는 바이트)을 열어 (RGB 이미지, 정보)를 돌려준다.

    이미지는 회전이 보정되고 긴 변이 max_side 이하로 줄어든 상태다.
    정보에는 원본 크기(width/height)와 EXIF 값이 들어 있다.
    """
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    im = Image.open(source)
    info = read_exif(im)
    info["format"] = (im.format or "").upper()
    full_w, full_h = im.size
    orientation = 1
    try:
        orientation = int(im.getexif().get(0x0112, 1) or 1)
    except Exception:
        orientation = 1
    if orientation in (5, 6, 7, 8):
        full_w, full_h = full_h, full_w
    info["width"], info["height"] = full_w, full_h

    if im.format == "JPEG":
        # JPEG는 디코딩 단계에서 미리 줄여 읽으면 훨씬 빠르다
        try:
            im.draft("RGB", (max_side, max_side))
        except Exception:
            pass
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:
        pass
    im = to_rgb(im)
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side), _LANCZOS)
    return im, info


def fit(im: Image.Image, max_side: int) -> Image.Image:
    if max(im.size) <= max_side:
        return im
    out = im.copy()
    out.thumbnail((max_side, max_side), _LANCZOS)
    return out


def jpeg_bytes(im: Image.Image, quality: int = 80) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=False)
    return buf.getvalue()
