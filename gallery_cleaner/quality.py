"""사진 품질 측정: 흐림(초점·손떨림), 노출(너무 어두움/밝음), 단색(가려짐) 판정."""
from __future__ import annotations

from typing import Any, Dict, List

import numpy as np
from PIL import Image

from .imaging import fit

ANALYSIS_SIDE = 1024  # 품질 측정에 쓰는 긴 변 길이
_TILES = 6
_TOP_TILES = 6

# 민감도 단계별 기준값.
#   sharp/edge : 이 값보다 둘 다 작으면 '흐림' (작을수록 흐린 사진)
#   dark_*     : 평균 밝기와 가장 밝은 부분이 모두 이 값보다 어두우면 '너무 어두움'
#   bright_*   : 평균 밝기와 가장 어두운 부분이 모두 이 값보다 밝으면 '너무 밝음'
#   flat_std   : 밝기 변화가 이 값보다 작으면 '단색·가려짐'
LEVELS: Dict[str, Dict[str, float]] = {
    "loose": {"sharp": 2.0, "edge": 0.12, "dark_mean": 0.035, "dark_p99": 0.16, "bright_mean": 0.955, "bright_p01": 0.80, "flat_std": 0.012},
    "normal": {"sharp": 4.0, "edge": 0.16, "dark_mean": 0.050, "dark_p99": 0.24, "bright_mean": 0.935, "bright_p01": 0.72, "flat_std": 0.020},
    "strict": {"sharp": 8.0, "edge": 0.20, "dark_mean": 0.075, "dark_p99": 0.34, "bright_mean": 0.910, "bright_p01": 0.62, "flat_std": 0.032},
}
LEVEL_LABELS = {"loose": "느슨하게", "normal": "보통", "strict": "엄격하게"}

REASONS = {
    "blur": "흐림",
    "dark": "너무 어두움",
    "bright": "너무 밝음",
    "flat": "단색·가려짐",
}

# 이런 종류는 원래 밝고 단조로운 경우가 많아 판정에서 제외한다
_SKIP_CATEGORIES = {"screenshot", "document", "illustration"}
_MIN_SIDE_FOR_BLUR = 400


def _top_tile_var(d: np.ndarray) -> float:
    """화면을 격자로 나눠 가장 선명한 칸들의 분산 평균. (배경 흐림 사진을 보호)"""
    lh, lw = d.shape
    th, tw = max(1, lh // _TILES), max(1, lw // _TILES)
    values: List[float] = []
    for ty in range(_TILES):
        for tx in range(_TILES):
            block = d[ty * th:(ty + 1) * th, tx * tw:(tx + 1) * tw]
            if block.size:
                values.append(float(block.var()))
    values.sort(reverse=True)
    return float(np.mean(values[:_TOP_TILES])) * 1e4


def measure(im: Image.Image) -> Dict[str, float]:
    """RGB 이미지 한 장의 품질 수치를 계산한다."""
    small = fit(im, ANALYSIS_SIDE)
    g = np.asarray(small.convert("L"), dtype=np.float32) / 255.0
    h, w = g.shape
    out: Dict[str, float] = {}
    flat = g.ravel()
    p01, p05, p50, p95, p99 = np.percentile(flat, [1, 5, 50, 95, 99])
    out["mean"] = round(float(flat.mean()), 4)
    out["std"] = round(float(flat.std()), 4)
    out["p01"] = round(float(p01), 4)
    out["p05"] = round(float(p05), 4)
    out["p50"] = round(float(p50), 4)
    out["p95"] = round(float(p95), 4)
    out["p99"] = round(float(p99), 4)
    out["scale"] = float(max(h, w))
    out["sharp"] = 0.0
    out["sharp_max"] = 0.0
    out["edge"] = 0.0
    if h < 24 or w < 24:
        return out

    # 대비가 낮은(어둑한) 사진도 공정하게 비교하도록 대비로 나눠 준다
    contrast = min(1.0, max(0.12, float(p99 - p01) / 0.8))
    c0 = g[1:-1, 1:-1]
    # 네 방향(가로·세로·대각선 둘)의 2차 미분. 손떨림은 한 방향만 뭉개지므로
    # '가장 흐린 방향'의 선명도를 본다.
    second = (
        (2.0 * c0 - g[1:-1, :-2] - g[1:-1, 2:], 1.0),
        (2.0 * c0 - g[:-2, 1:-1] - g[2:, 1:-1], 1.0),
        (2.0 * c0 - g[:-2, :-2] - g[2:, 2:], 2.0),
        (2.0 * c0 - g[:-2, 2:] - g[2:, :-2], 2.0),
    )
    sharp = [_top_tile_var(d) / div / (contrast * contrast) for d, div in second]
    first = (
        (g[1:-1, 2:] - g[1:-1, :-2], 1.0),
        (g[2:, 1:-1] - g[:-2, 1:-1], 1.0),
        (g[2:, 2:] - g[:-2, :-2], 1.2),
        (g[2:, :-2] - g[:-2, 2:], 1.2),
    )
    edge = [float(np.percentile(np.abs(d), 99.7)) / div / contrast for d, div in first]
    out["sharp"] = round(min(sharp), 3)
    out["sharp_max"] = round(max(sharp), 3)
    out["edge"] = round(min(edge), 4)
    return out


def bad_reasons(q: Dict[str, Any], level: str = "normal", category: str = "", is_screenshot: bool = False) -> List[str]:
    """측정값으로 '잘못 찍힌 사진' 사유 목록을 만든다. 정상이면 빈 목록."""
    if not q or is_screenshot or category in _SKIP_CATEGORIES:
        return []
    t = LEVELS.get(level, LEVELS["normal"])
    mean = q.get("mean", 0.5)
    if mean < t["dark_mean"] and q.get("p99", 1.0) < t["dark_p99"]:
        return ["dark"]
    if mean > t["bright_mean"] and q.get("p01", 0.0) > t["bright_p01"]:
        return ["bright"]
    if q.get("std", 0.2) < t["flat_std"]:
        return ["flat"]
    # 작은 미리보기만 얻은 사진(lowres)은 선명한지 알 수 없으므로 흐림 판정을 하지 않는다
    if q.get("scale", ANALYSIS_SIDE) >= _MIN_SIDE_FOR_BLUR and not q.get("lowres"):
        if q.get("sharp", 1e9) < t["sharp"] and q.get("edge", 1.0) < t["edge"]:
            return ["blur"]
    return []


def quality_score(q: Dict[str, Any]) -> float:
    """비슷한 사진 중 '가장 잘 나온 사진'을 고를 때 쓰는 점수 (클수록 좋음)."""
    if not q:
        return 0.0
    score = float(np.log1p(max(float(q.get("sharp", 0.0)), 0.0)))
    mean = float(q.get("mean", 0.5))
    score -= 2.5 * max(0.0, abs(mean - 0.47) - 0.27)  # 너무 어둡거나 밝으면 감점
    return score
