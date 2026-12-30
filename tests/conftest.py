import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def make_photo(seed: int, size=(1200, 900)) -> Image.Image:
    """선명한 경계가 많은 가짜 사진 (seed 마다 전혀 다른 그림)."""
    rng = np.random.default_rng(seed)
    w, h = size
    base = Image.new("RGB", size, tuple(int(v) for v in rng.integers(40, 215, 3)))
    draw = ImageDraw.Draw(base)
    for _ in range(60):
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        rw, rh = int(rng.integers(30, 320)), int(rng.integers(30, 320))
        color = tuple(int(v) for v in rng.integers(0, 255, 3))
        if rng.random() < 0.5:
            draw.rectangle((x, y, x + rw, y + rh), fill=color)
        else:
            draw.ellipse((x, y, x + rw, y + rh), fill=color)
    noise = rng.integers(-6, 6, (h, w, 3))
    return Image.fromarray(np.clip(np.asarray(base, dtype=np.int16) + noise, 0, 255).astype(np.uint8))


def save_jpeg(im: Image.Image, path: Path, when: float = None, camera: bool = True, lens: str = "back camera") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    if camera:
        exif[0x010F] = "Apple"
        exif[0x0110] = "iPhone 13"
        exif[0x8769] = {0x9003: time.strftime("%Y:%m:%d %H:%M:%S", time.localtime(when or 1_700_000_000)), 0xA434: lens}
    im.save(str(path), "JPEG", quality=90, exif=exif.tobytes() if camera else b"")
    if when:
        os.utime(str(path), (when, when))
    return path


@pytest.fixture()
def gallery(tmp_path, monkeypatch):
    """정상 4장 + 흐림 1 + 어두움 1 + 연속 촬영 3장(그중 1장 흐림) + 스크린샷 + 라이브 포토 짝."""
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    root = tmp_path / "사진"
    t0 = 1_700_000_000.0
    for i in range(4):
        save_jpeg(make_photo(i), root / ("IMG_%04d.JPG" % (i + 1)), t0 + i * 3600)
    save_jpeg(make_photo(10).filter(ImageFilter.GaussianBlur(9)), root / "IMG_0010.JPG", t0 + 10 * 3600)
    save_jpeg(Image.new("RGB", (1200, 900), (4, 4, 5)), root / "IMG_0011.JPG", t0 + 11 * 3600)
    burst = make_photo(20, (1300, 1000))
    for j in range(3):
        shot = burst.crop((j * 12, j * 8, 1200 + j * 12, 900 + j * 8))
        if j == 1:
            shot = shot.filter(ImageFilter.GaussianBlur(6))
        save_jpeg(shot, root / "여행" / ("IMG_%04d.JPG" % (20 + j)), t0 + 20 * 3600 + j * 2)
    shot = Image.new("RGB", (1170, 2532), (250, 250, 252))
    ImageDraw.Draw(shot).rectangle((0, 0, 1170, 200), fill=(20, 110, 240))
    shot.save(str(root / "IMG_0030.PNG"))
    (root / "IMG_0001.MOV").write_bytes(b"\0" * 1024)          # IMG_0001.JPG 의 라이브 포토 영상
    (root / "여행" / "movie.mp4").write_bytes(b"\0" * 1024)     # 그냥 동영상 (건드리면 안 됨)
    (root / "broken.jpg").write_bytes(b"not an image")
    return root
