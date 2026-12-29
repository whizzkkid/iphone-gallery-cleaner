"""지각 해시(dHash): 거의 같은 사진을 빠르게 찾기 위한 64비트 지문."""
from __future__ import annotations

from typing import Optional

import numpy as np
from PIL import Image

from .imaging import _BILINEAR


def dhash(im: Image.Image) -> Optional[int]:
    """가로 방향 밝기 변화를 64비트로 요약한다.

    거의 단색인 이미지(검은 사진, 흰 배경 스크린샷 등)는 지문이 전부 0에 가까워
    서로 다른 사진끼리도 같아 보이므로 None(비교 불가)을 돌려준다.
    """
    small = im.convert("L").resize((9, 8), _BILINEAR, reducing_gap=3.0)
    a = np.asarray(small, dtype=np.int16)
    if int(a.max()) - int(a.min()) < 24:
        return None
    bits = (a[:, 1:] > a[:, :-1]).ravel()
    ones = int(bits.sum())
    if ones < 6 or ones > 58:
        return None
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return value


def to_hex(value: Optional[int]) -> Optional[str]:
    return None if value is None else "%016x" % value


def from_hex(text: str) -> int:
    return int(text, 16)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")
