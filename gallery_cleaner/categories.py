"""사진 분류: 촬영 정보(스크린샷·셀카)와 AI 벡터(내용)로 분류 항목을 정한다."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

DATA_DIR = Path(__file__).resolve().parent / "data"

LOGIT_SCALE = 100.0
MIN_CONFIDENCE = 0.40       # 이보다 확신이 낮으면 '기타'
SCREENSHOT_CONFIDENCE = 0.75  # 내용만으로 스크린샷이라 판단하려면 더 높은 확신이 필요


def _load_spec() -> Dict[str, Any]:
    return json.loads((DATA_DIR / "categories.json").read_text(encoding="utf-8"))


_SPEC = _load_spec()
CONTENT_CATEGORIES: List[Dict[str, Any]] = _SPEC["categories"]
SPECIAL_CATEGORIES: List[Dict[str, Any]] = _SPEC["special"]


def all_categories() -> List[Dict[str, str]]:
    """화면에 보여 줄 순서대로의 분류 목록."""
    out = []
    special = {c["id"]: c for c in SPECIAL_CATEGORIES}
    for cat in CONTENT_CATEGORIES:
        out.append({"id": cat["id"], "label": cat["label"], "icon": cat.get("icon", "")})
        if cat["id"] == "people" and "selfie" in special:
            s = special["selfie"]
            out.append({"id": s["id"], "label": s["label"], "icon": s.get("icon", "")})
    etc = special.get("etc", {"id": "etc", "label": "기타", "icon": ""})
    out.append({"id": etc["id"], "label": etc["label"], "icon": etc.get("icon", "")})
    return out


def label_of(cat_id: str) -> str:
    for cat in all_categories():
        if cat["id"] == cat_id:
            return cat["label"]
    return cat_id


def valid_ids() -> List[str]:
    return [c["id"] for c in all_categories()]


def _prompts_digest() -> str:
    flat = [[c["id"], c["prompts"]] for c in CONTENT_CATEGORIES]
    return hashlib.sha256(json.dumps(flat, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


class TextBank:
    """분류 항목 설명문의 벡터 묶음 (tools/build_text_embeddings.py 로 만든 파일)."""

    def __init__(self) -> None:
        data = np.load(DATA_DIR / "text_embeddings.npz", allow_pickle=False)
        self.emb = data["emb"].astype(np.float32)
        self.owner = data["owner"].astype(np.int64)
        self.ids = [str(x) for x in data["ids"]]
        self.digest = str(data["digest"])
        self.stale = self.digest != _prompts_digest()

    def classify(self, emb: np.ndarray) -> Tuple[List[str], np.ndarray, List[str]]:
        """(N,512) 사진 벡터 → (1순위 분류, 확신도, 2순위 분류)."""
        logits = LOGIT_SCALE * (emb.astype(np.float32) @ self.emb.T)
        per_cat = np.stack([logits[:, self.owner == c].max(axis=1) for c in range(len(self.ids))], axis=1)
        per_cat -= per_cat.max(axis=1, keepdims=True)
        prob = np.exp(per_cat)
        prob /= prob.sum(axis=1, keepdims=True)
        order = np.argsort(-prob, axis=1)
        first = [self.ids[i] for i in order[:, 0]]
        second = [self.ids[i] for i in order[:, 1]]
        conf = prob[np.arange(len(prob)), order[:, 0]]
        conf2 = prob[np.arange(len(prob)), order[:, 1]]
        # 스크린샷은 내용만으로는 오판이 잦아 높은 확신일 때만 인정하고, 아니면 2순위를 쓴다
        for row in range(len(first)):
            if first[row] == "screenshot" and conf[row] < SCREENSHOT_CONFIDENCE:
                first[row], second[row] = second[row], "screenshot"
                conf[row] = conf2[row]
        return first, conf, second


_bank: Optional[TextBank] = None


def text_bank() -> TextBank:
    global _bank
    if _bank is None:
        _bank = TextBank()
    return _bank


def looks_like_screenshot(name: str, fmt: str, camera: str, comment: str, width: int, height: int) -> bool:
    """파일 정보만으로 스크린샷인지 추정한다. (폴더 모드용)"""
    low = (name or "").lower()
    if "screenshot" in low or "screen shot" in low or "스크린샷" in low or "화면 캡처" in low:
        return True
    if (comment or "").strip().lower() == "screenshot":
        return True
    if (fmt or "").upper() == "PNG" and not camera and width and height:
        ratio = max(width, height) / float(min(width, height))
        # 휴대폰/태블릿 화면 비율의 PNG (카메라 정보 없음)
        if 1.3 <= ratio <= 2.4 and min(width, height) >= 600:
            return True
    return False


def looks_like_selfie(lens: str) -> bool:
    low = (lens or "").lower()
    return "front" in low and "camera" in low


def decide(content: Optional[str], confidence: float, is_screenshot: bool, is_selfie: bool) -> str:
    """최종 분류. 촬영 정보로 확실한 것(스크린샷·셀카)을 먼저 본다."""
    if is_screenshot:
        return "screenshot"
    if is_selfie and content in (None, "people", "etc"):
        return "selfie"
    if is_selfie and confidence < 0.6:
        return "selfie"
    if content is None:
        return "etc"
    if confidence < MIN_CONFIDENCE:
        return "etc"
    return content
