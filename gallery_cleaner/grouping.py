"""비슷한 사진 묶기: 연달아 찍은 같은 장면, 연사, 중복 저장된 사진을 한 묶음으로."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from . import phash

# 묶는 정도별 기준.
#   cos    : AI 벡터 유사도가 이 값 이상이면 같은 장면
#   ham    : 해시 차이가 이 값 이하이고 cos가 (cos - 0.15) 이상이어도 같은 장면 (한쪽이 흐린 경우 등)
#   window : 촬영 시각이 이 시간(초) 안에 이어져야 한다
LEVELS: Dict[str, Dict[str, float]] = {
    "loose": {"cos": 0.960, "ham": 6, "window": 60.0, "ham_only": 5},
    "normal": {"cos": 0.930, "ham": 10, "window": 180.0, "ham_only": 8},
    "strict": {"cos": 0.900, "ham": 12, "window": 600.0, "ham_only": 10},
}
LEVEL_LABELS = {"loose": "거의 똑같은 사진만", "normal": "보통", "strict": "넉넉하게 묶기"}

# 시각과 무관하게 '같은 사진의 복사본'으로 보는 기준
DUP_COS = 0.985
DUP_HAM = 6
DUP_HAM_ONLY = 2

_LOOKBACK_GROUPS = 12
_LOOKBACK_MEMBERS = 8


class _Union:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def build_groups(
    times: Sequence[Optional[float]],
    hashes: Sequence[Optional[int]],
    embeddings: Optional[np.ndarray],
    has_embedding: Optional[Sequence[bool]] = None,
    bursts: Optional[Sequence[Optional[str]]] = None,
    level: str = "normal",
    dup_labels: Optional[Sequence[Optional[int]]] = None,
) -> List[List[int]]:
    """사진 목록(인덱스 기준)을 받아 비슷한 사진 묶음들의 목록을 돌려준다.

    각 묶음은 2장 이상이며, 촬영 시각 순으로 정렬되어 있다.
    """
    n = len(times)
    if n < 2:
        return []
    cfg = LEVELS.get(level, LEVELS["normal"])
    has = list(has_embedding) if has_embedding is not None else [embeddings is not None] * n
    emb = embeddings

    def cos(i: int, j: int) -> Optional[float]:
        if emb is None or not (has[i] and has[j]):
            return None
        return float(emb[i] @ emb[j])

    def ham(i: int, j: int) -> Optional[int]:
        if hashes[i] is None or hashes[j] is None:
            return None
        return phash.hamming(int(hashes[i]), int(hashes[j]))

    def match(i: int, j: int) -> bool:
        c, h = cos(i, j), ham(i, j)
        if c is None:
            return h is not None and h <= cfg["ham_only"]
        if c >= cfg["cos"]:
            return True
        return h is not None and h <= cfg["ham"] and c >= cfg["cos"] - 0.15

    order = sorted(range(n), key=lambda i: (times[i] is None, times[i] or 0.0, i))
    groups: List[List[int]] = []
    last_time: List[float] = []
    for i in order:
        t = times[i]
        best, best_score = -1, -1.0
        if t is not None:
            for g in range(len(groups) - 1, max(-1, len(groups) - 1 - _LOOKBACK_GROUPS), -1):
                if t - last_time[g] > cfg["window"]:
                    continue
                members = groups[g][-_LOOKBACK_MEMBERS:]
                if not any(match(i, j) for j in members):
                    continue
                sims = [c for c in (cos(i, j) for j in members) if c is not None]
                score = float(np.mean(sims)) if sims else 1.0
                # 묶음 전체와도 어느 정도 닮아야 한다 (장면이 서서히 바뀌며 길게 이어지는 것 방지)
                if sims and score < cfg["cos"] - 0.05:
                    continue
                if score > best_score:
                    best, best_score = g, score
        if best >= 0:
            groups[best].append(i)
            last_time[best] = t if t is not None else last_time[best]
        else:
            groups.append([i])
            last_time.append(t if t is not None else float("-inf"))

    union = _Union(n)
    for members in groups:
        for j in members[1:]:
            union.union(members[0], j)

    # 연사(버스트)로 찍힌 사진은 무조건 한 묶음
    if bursts is not None:
        first_of: Dict[str, int] = {}
        for i, b in enumerate(bursts):
            if b:
                if b in first_of:
                    union.union(first_of[b], i)
                else:
                    first_of[b] = i

    # 시각과 무관한 복사본 (같은 사진을 두 번 저장한 경우 등) — find_duplicates() 로 미리 찾아 둔 것
    if dup_labels is not None:
        first_dup: Dict[int, int] = {}
        for i, label in enumerate(dup_labels):
            if label is not None:
                if label in first_dup:
                    union.union(first_dup[label], i)
                else:
                    first_dup[label] = i

    # 벡터가 없는 사진은 해시가 거의 같은 것끼리만 묶는다
    buckets: Dict[int, List[int]] = {}
    for i in range(n):
        if hashes[i] is None or (emb is not None and has[i]):
            continue
        value = int(hashes[i])
        for band in range(4):  # 16비트씩 4조각: 차이가 3비트 이하면 한 조각은 반드시 같다
            buckets.setdefault((band << 16) | ((value >> (16 * band)) & 0xFFFF), []).append(i)
    for members in buckets.values():
        if 1 < len(members) <= 200:
            for a_pos in range(len(members)):
                for b_pos in range(a_pos + 1, len(members)):
                    a, b = members[a_pos], members[b_pos]
                    h = ham(a, b)
                    if h is not None and h <= DUP_HAM_ONLY:
                        union.union(a, b)

    comps: Dict[int, List[int]] = {}
    for i in order:
        comps.setdefault(union.find(i), []).append(i)
    return [members for members in comps.values() if len(members) > 1]


def find_duplicates(
    embeddings: np.ndarray,
    hashes: Sequence[Optional[int]],
    new_rows: Sequence[int],
    labels: Sequence[Optional[int]],
) -> List[Optional[int]]:
    """촬영 시각과 무관하게 '같은 사진의 복사본'을 찾는다.

    embeddings: 전체 사진의 (N,512) 벡터.  new_rows: 이번에 새로 비교할 행 번호들.
    labels: 기존 복사본 묶음 번호(없으면 None).  새 묶음 번호 목록을 돌려준다.
    """
    n = len(embeddings)
    union = _Union(n)
    first: Dict[int, int] = {}
    for i, label in enumerate(labels):
        if label is not None:
            if label in first:
                union.union(first[label], i)
            else:
                first[label] = i
    rows = np.asarray(list(new_rows), dtype=np.int64)
    step = 512
    for start in range(0, len(rows), step):
        chunk = rows[start:start + step]
        sims = embeddings[chunk] @ embeddings.T
        hit_r, hit_c = np.nonzero(sims >= DUP_COS)
        for r, c in zip(hit_r.tolist(), hit_c.tolist()):
            a, b = int(chunk[r]), int(c)
            if a == b:
                continue
            if hashes[a] is not None and hashes[b] is not None and phash.hamming(int(hashes[a]), int(hashes[b])) > DUP_HAM:
                continue
            union.union(a, b)
    sizes: Dict[int, int] = {}
    roots = [union.find(i) for i in range(n)]
    for root in roots:
        sizes[root] = sizes.get(root, 0) + 1
    return [root if sizes[root] > 1 else None for root in roots]


def pick_best(members: Sequence[int], scores: Sequence[float], pixels: Sequence[int], favorites: Sequence[bool], sizes: Sequence[int]) -> int:
    """묶음에서 추천 사진(가장 잘 나온 것)을 고른다. 즐겨찾기 > 선명도·노출 > 해상도 순."""
    max_pixels = max([pixels[i] for i in members] + [1])

    def key(i: int) -> Any:
        resolution = 0.35 * float(np.log2(max(pixels[i], 1) / float(max_pixels)))  # 해상도가 낮으면 감점
        return (1 if favorites[i] else 0, round(scores[i] + resolution, 3), sizes[i], -i)

    return max(members, key=key)
