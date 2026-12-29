"""사진 내용 이해용 AI 모델(CLIP ViT-B/32, ONNX).

- 사진을 512차원 벡터로 바꾼다. 이 벡터로 (1) 분류, (2) 비슷한 사진 묶기를 한다.
- 모델 파일(약 335MB)은 처음 한 번만 내려받아 ~/.gallery-cleaner/models 에 둔다.
- 모든 계산은 내 컴퓨터 안에서만 이뤄진다. 사진은 어디에도 전송되지 않는다.
"""
from __future__ import annotations

import hashlib
import os
import ssl
import urllib.request
from pathlib import Path
from typing import Callable, List, Optional, Sequence

import numpy as np
from PIL import Image

from .imaging import _BICUBIC
from .paths import models_dir

MODEL_REPO = "Xenova/clip-vit-base-patch32"
MODEL_REVISION = "6b7c523703ae26e39be4b03774966f8571c7f523"
MODEL_FILE = "vision_model.onnx"
MODEL_URL = "https://huggingface.co/%s/resolve/%s/onnx/%s" % (MODEL_REPO, MODEL_REVISION, MODEL_FILE)
MODEL_SHA256 = "fd6e1402a588279d1723c7534d4bcba5bc0b14b47dfab0e46f8c47b8270d7d40"
MODEL_SIZE = 351685709

EMBED_DIM = 512
INPUT_SIDE = 224
_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)

ProgressFn = Callable[[int, int], None]


class ModelUnavailable(Exception):
    """모델을 쓸 수 없을 때 (내려받기 실패, onnxruntime 미설치 등)."""


def model_path() -> Path:
    return models_dir() / ("clip-vit-b32-" + MODEL_FILE)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ssl_context() -> ssl.SSLContext:
    # 환경에서 인증서 묶음을 지정했으면 그대로 따르고, 아니면 certifi를 쓴다
    # (python.org 배포판 파이썬은 기본 인증서가 없어 내려받기가 실패하기 쉽다)
    if not (os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR")):
        try:
            import certifi

            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            pass
    return ssl.create_default_context()


def is_downloaded() -> bool:
    path = model_path()
    return path.exists() and path.stat().st_size == MODEL_SIZE


def ensure_model(progress: Optional[ProgressFn] = None) -> Path:
    """모델 파일이 없으면 내려받는다. 내려받은 파일은 SHA-256으로 검증한다."""
    path = model_path()
    if is_downloaded():
        return path
    tmp = path.with_suffix(".part")
    try:
        request = urllib.request.Request(MODEL_URL, headers={"User-Agent": "gallery-cleaner"})
        with urllib.request.urlopen(request, timeout=60, context=_ssl_context()) as resp, open(tmp, "wb") as out:
            total = int(resp.headers.get("Content-Length") or MODEL_SIZE)
            done = 0
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except Exception as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ModelUnavailable("AI 모델을 내려받지 못했습니다: %s" % exc)
    if _sha256(tmp) != MODEL_SHA256:
        tmp.unlink()
        raise ModelUnavailable("내려받은 AI 모델 파일이 손상되었습니다 (검증 실패). 다시 시도해 주세요.")
    os.replace(tmp, path)
    return path


def preprocess(im: Image.Image) -> np.ndarray:
    """RGB 이미지를 모델 입력(3x224x224)으로 바꾼다. (짧은 변 224로 줄이고 가운데 자르기)"""
    w, h = im.size
    scale = INPUT_SIDE / float(min(w, h))
    nw, nh = max(INPUT_SIDE, int(round(w * scale))), max(INPUT_SIDE, int(round(h * scale)))
    resized = im.resize((nw, nh), _BICUBIC, reducing_gap=3.0)
    left, top = (nw - INPUT_SIDE) // 2, (nh - INPUT_SIDE) // 2
    crop = resized.crop((left, top, left + INPUT_SIDE, top + INPUT_SIDE))
    a = np.asarray(crop, dtype=np.float32) / 255.0
    a = (a - _MEAN) / _STD
    return np.ascontiguousarray(a.transpose(2, 0, 1))


class ClipEncoder:
    def __init__(self, path: Optional[Path] = None, threads: int = 0):
        try:
            import onnxruntime as ort
        except Exception as exc:  # pragma: no cover
            raise ModelUnavailable("onnxruntime을 불러올 수 없습니다: %s" % exc)
        path = Path(path) if path else model_path()
        if not path.exists():
            raise ModelUnavailable("AI 모델 파일이 없습니다: %s" % path)
        options = ort.SessionOptions()
        if threads:
            options.intra_op_num_threads = threads
        options.log_severity_level = 3
        try:
            self._session = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
        except Exception as exc:
            raise ModelUnavailable("AI 모델을 여는 데 실패했습니다: %s" % exc)
        self._input = self._session.get_inputs()[0].name

    def embed(self, batch: Sequence[np.ndarray]) -> np.ndarray:
        """preprocess() 결과 여러 장 → 길이 1로 정규화된 (N, 512) 벡터."""
        x = np.stack(list(batch)).astype(np.float32)
        out = self._session.run(None, {self._input: x})[0].astype(np.float32)
        norm = np.linalg.norm(out, axis=1, keepdims=True)
        norm[norm == 0] = 1.0
        return out / norm

    def embed_images(self, images: List[Image.Image]) -> np.ndarray:
        return self.embed([preprocess(im) for im in images])
