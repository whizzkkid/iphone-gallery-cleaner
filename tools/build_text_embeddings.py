#!/usr/bin/env python3
"""분류 항목(categories.json)의 영어 설명문을 CLIP 텍스트 벡터로 바꿔 저장한다.

분류 항목을 바꿨을 때만 다시 실행하면 된다. (일반 사용에는 필요 없음)

    pip install tokenizers onnxruntime numpy
    python tools/build_text_embeddings.py

텍스트 모델(약 250MB)과 토크나이저를 Hugging Face에서 내려받는다.
"""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gallery_cleaner import clipmodel  # noqa: E402
from gallery_cleaner.paths import models_dir  # noqa: E402

DATA = ROOT / "gallery_cleaner" / "data"
BASE = "https://huggingface.co/%s/resolve/%s/" % (clipmodel.MODEL_REPO, clipmodel.MODEL_REVISION)
CONTEXT = 77
EOS = 49407


def fetch(name: str, rel: str) -> Path:
    path = models_dir() / name
    if not path.exists():
        print("내려받는 중:", rel)
        req = urllib.request.Request(BASE + rel, headers={"User-Agent": "gallery-cleaner"})
        with urllib.request.urlopen(req, context=clipmodel._ssl_context()) as resp, open(path, "wb") as out:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
    return path


def prompts_digest(categories) -> str:
    flat = [[c["id"], c["prompts"]] for c in categories]
    return hashlib.sha256(json.dumps(flat, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def main() -> None:
    import onnxruntime as ort
    from tokenizers import Tokenizer

    spec = json.loads((DATA / "categories.json").read_text(encoding="utf-8"))
    categories = spec["categories"]
    tokenizer = Tokenizer.from_file(str(fetch("clip-tokenizer.json", "tokenizer.json")))
    if not hasattr(tokenizer, "encode"):  # tokenizers 1.x 는 compile() 뒤에 encode 한다
        tokenizer = tokenizer.compile()
    session = ort.InferenceSession(str(fetch("clip-vit-b32-text_model.onnx", "onnx/text_model.onnx")), providers=["CPUExecutionProvider"])

    texts, owners = [], []
    for index, cat in enumerate(categories):
        for prompt in cat["prompts"]:
            texts.append(prompt)
            owners.append(index)
    ids = np.full((len(texts), CONTEXT), EOS, dtype=np.int64)
    for row, text in enumerate(texts):
        tokens = tokenizer.encode(text).ids[:CONTEXT]
        ids[row, : len(tokens)] = tokens
    emb = session.run(None, {session.get_inputs()[0].name: ids})[0].astype(np.float32)
    emb /= np.linalg.norm(emb, axis=1, keepdims=True)

    np.savez_compressed(
        DATA / "text_embeddings.npz",
        emb=emb.astype(np.float16),
        owner=np.array(owners, dtype=np.int16),
        ids=np.array([c["id"] for c in categories]),
        digest=np.array(prompts_digest(categories)),
    )
    print("저장 완료: %d개 문장, %d개 분류 → %s" % (len(texts), len(categories), DATA / "text_embeddings.npz"))


if __name__ == "__main__":
    main()
