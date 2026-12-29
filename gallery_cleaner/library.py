"""사진 목록과 판단 로직: 무엇이 잘못 찍힌 사진인지, 어떤 묶음인지, 무엇을 지울지."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np

from . import categories, grouping, phash, quality
from .store import Item, Store

ANALYSIS_VERSION = 1


class Library:
    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir
        self.thumbs = workdir / "thumbs"
        self.thumbs.mkdir(parents=True, exist_ok=True)
        self.store = Store(workdir / "library.sqlite")
        self.lock = threading.RLock()
        self.items: Dict[int, Item] = {}
        self.by_key: Dict[str, Item] = {}
        for item in self.store.load_items():
            self.items[item.id] = item
            self.by_key[item.key] = item
        self.bad_level: str = self.store.get_meta("bad_level", "normal")
        self.sim_level: str = self.store.get_meta("sim_level", "normal")
        self.groups: List[Dict[str, Any]] = []
        self.group_of: Dict[int, int] = {}
        self._reason_cache: Dict[int, Tuple[str, ...]] = {}
        self.regroup()

    # ---------- 기본 조회 ----------
    def alive(self) -> List[Item]:
        """분석이 끝났고 아직 지워지지 않은 사진들."""
        return [it for it in self.items.values() if not it.gone and it.ver and not it.err]

    def add(self, key: str) -> Item:
        item = Item(key)
        self.store.insert(item)
        self.items[item.id] = item
        self.by_key[key] = item
        return item

    def rekey(self, item: Item, new_key: str) -> None:
        self.by_key.pop(item.key, None)
        item.key = new_key
        self.by_key[new_key] = item

    def thumb_path(self, item_id: int) -> Path:
        return self.thumbs / ("%d.jpg" % item_id)

    def invalidate(self) -> None:
        self._reason_cache.clear()

    # ---------- 판단 ----------
    def category(self, item: Item) -> str:
        if item.cat_manual:
            return item.cat_manual
        return categories.decide(item.content, item.conf, item.screenshot, item.selfie)

    def reasons(self, item: Item) -> Tuple[str, ...]:
        """'잘못 찍힌 사진'으로 보는 사유. 정상이면 빈 튜플."""
        cached = self._reason_cache.get(item.id)
        if cached is None:
            cached = tuple(quality.bad_reasons(item.q, self.bad_level, self.category(item), item.screenshot))
            self._reason_cache[item.id] = cached
        return cached

    def effective(self, item: Item) -> str:
        """최종적으로 'keep'(남김)인지 'delete'(삭제 예정)인지."""
        if item.decision in ("keep", "delete"):
            return item.decision
        return "delete" if self.reasons(item) else "keep"

    def to_delete(self) -> List[Item]:
        return [it for it in self.alive() if self.effective(it) == "delete"]

    # ---------- 설정 ----------
    def set_levels(self, bad_level: Optional[str] = None, sim_level: Optional[str] = None) -> None:
        with self.lock:
            if bad_level in quality.LEVELS and bad_level != self.bad_level:
                self.bad_level = bad_level
                self.store.set_meta("bad_level", bad_level)
                self.invalidate()
            if sim_level in grouping.LEVELS and sim_level != self.sim_level:
                self.sim_level = sim_level
                self.store.set_meta("sim_level", sim_level)
                self.regroup()

    # ---------- 분류 / 묶기 ----------
    def reclassify(self, items: Optional[Iterable[Item]] = None) -> None:
        """AI 벡터가 있는 사진의 내용 분류를 계산한다."""
        targets = [it for it in (items if items is not None else self.items.values()) if it.emb is not None]
        if not targets:
            return
        bank = categories.text_bank()
        step = 2048
        for start in range(0, len(targets), step):
            chunk = targets[start:start + step]
            first, conf, second = bank.classify(np.stack([it.emb for it in chunk]))
            for it, c, p, c2 in zip(chunk, first, conf, second):
                it.content, it.conf, it.content2 = c, round(float(p), 3), c2
        self.store.save(targets)
        self.invalidate()

    def update_duplicates(self, new_items: Optional[Iterable[Item]] = None) -> None:
        """새로 분석한 사진과 나머지 사진 사이에서 '복사본'을 찾는다. (스캔이 끝날 때 한 번)"""
        with self.lock:
            alive = [it for it in self.alive() if it.emb is not None]
            if len(alive) < 2:
                return
            row_of = {it.id: row for row, it in enumerate(alive)}
            targets = alive if new_items is None else [it for it in new_items if it.id in row_of]
            if not targets:
                return
            emb = np.stack([it.emb for it in alive]).astype(np.float32)
            hashes = [phash.from_hex(it.dhash) if it.dhash else None for it in alive]
            labels = grouping.find_duplicates(emb, hashes, [row_of[it.id] for it in targets], [it.dup for it in alive])
            changed = []
            for it, label in zip(alive, labels):
                value = None if label is None else alive[label].id
                if it.dup != value:
                    it.dup = value
                    changed.append(it)
            self.store.save(changed)

    def regroup(self) -> None:
        """비슷한 사진 묶음을 다시 계산한다."""
        with self.lock:
            alive = self.alive()
            alive.sort(key=lambda it: it.id)
            self.groups, self.group_of = [], {}
            if len(alive) < 2:
                return
            times = [it.taken if it.taken else (it.mtime or None) for it in alive]
            hashes = [phash.from_hex(it.dhash) if it.dhash else None for it in alive]
            has = [it.emb is not None for it in alive]
            emb = None
            if any(has):
                emb = np.zeros((len(alive), 512), dtype=np.float32)
                for row, it in enumerate(alive):
                    if it.emb is not None:
                        emb[row] = it.emb
            bursts = [it.burst or None for it in alive]
            dups = [it.dup for it in alive]
            found = grouping.build_groups(times, hashes, emb, has, bursts, self.sim_level, dups)
            scores = [quality.quality_score(it.q) for it in alive]
            pixels = [max(1, it.width * it.height) for it in alive]
            favorites = [bool(it.favorite) for it in alive]
            sizes = [it.size for it in alive]
            groups = []
            for members in found:
                best = grouping.pick_best(members, scores, pixels, favorites, sizes)
                ids = [alive[i].id for i in members]
                first_time = min((times[i] or 0.0) for i in members)
                groups.append({"members": ids, "best": alive[best].id, "time": first_time})
            groups.sort(key=lambda g: -g["time"])
            for number, g in enumerate(groups, 1):
                g["id"] = number
                for item_id in g["members"]:
                    self.group_of[item_id] = number
            self.groups = groups

    def group_resolved(self, group: Dict[str, Any]) -> bool:
        return all(self.items[i].decision in ("keep", "delete") for i in group["members"] if i in self.items)

    # ---------- 선택 바꾸기 ----------
    def decide(self, ids: Iterable[int], decision: Optional[str]) -> int:
        changed = []
        with self.lock:
            for item_id in ids:
                item = self.items.get(int(item_id))
                if item is None or item.gone:
                    continue
                item.decision = decision if decision in ("keep", "delete") else None
                changed.append(item)
            self.store.save(changed)
        return len(changed)

    def resolve_group(self, group_id: int, action: str, keep: Optional[Iterable[int]] = None) -> bool:
        with self.lock:
            group = next((g for g in self.groups if g["id"] == group_id), None)
            if group is None:
                return False
            members = [self.items[i] for i in group["members"] if i in self.items and not self.items[i].gone]
            if action == "keep_all":
                keep_ids = {it.id for it in members}
            elif action == "recommended":
                keep_ids = {group["best"]}
            elif action == "reset":
                for it in members:
                    it.decision = None
                self.store.save(members)
                return True
            else:
                keep_ids = {int(i) for i in (keep or [])}
                if not keep_ids & {it.id for it in members}:
                    return False  # 한 장도 남기지 않는 선택은 받지 않는다
            for it in members:
                it.decision = "keep" if it.id in keep_ids else "delete"
            self.store.save(members)
            return True

    def resolve_all_groups(self, only_unresolved: bool = True) -> int:
        count = 0
        with self.lock:
            for group in list(self.groups):
                if only_unresolved and self.group_resolved(group):
                    continue
                if self.resolve_group(group["id"], "recommended"):
                    count += 1
        return count

    def set_category(self, ids: Iterable[int], cat: Optional[str]) -> int:
        valid = set(categories.valid_ids())
        changed = []
        with self.lock:
            for item_id in ids:
                item = self.items.get(int(item_id))
                if item is None:
                    continue
                item.cat_manual = cat if cat in valid else None
                changed.append(item)
            self.store.save(changed)
            self.invalidate()
        return len(changed)

    def mark_gone(self, items: Iterable[Item]) -> None:
        items = list(items)
        with self.lock:
            for it in items:
                it.gone = True
                try:
                    self.thumb_path(it.id).unlink()
                except OSError:
                    pass
            self.store.save(items)
            self.invalidate()
            self.regroup()

    # ---------- 화면용 데이터 ----------
    def item_json(self, item: Item) -> Dict[str, Any]:
        return {
            "id": item.id,
            "name": item.name,
            "taken": item.taken or item.mtime or None,
            "w": item.width,
            "h": item.height,
            "size": item.size,
            "cat": self.category(item),
            "reasons": list(self.reasons(item)),
            "state": self.effective(item),
            "explicit": item.decision in ("keep", "delete"),
            "fav": bool(item.favorite),
            "live": bool(item.live),
            "sharp": round(float(item.q.get("sharp", 0.0)), 1) if item.q else None,
            "group": self.group_of.get(item.id),
        }

    def group_json(self, group: Dict[str, Any]) -> Dict[str, Any]:
        members = [self.items[i] for i in group["members"] if i in self.items and not self.items[i].gone]
        return {
            "id": group["id"],
            "best": group["best"],
            "resolved": self.group_resolved(group),
            "items": [self.item_json(it) for it in members],
        }

    def counts(self) -> Dict[str, Any]:
        with self.lock:
            alive = self.alive()
            bad = [it for it in alive if self.reasons(it)]
            deletions = [it for it in alive if self.effective(it) == "delete"]
            unresolved = sum(1 for g in self.groups if not self.group_resolved(g))
            return {
                "total": len(alive),
                "pending": sum(1 for it in self.items.values() if not it.gone and not it.ver),
                "errors": sum(1 for it in self.items.values() if not it.gone and it.err),
                "bad": len(bad),
                "bad_delete": sum(1 for it in bad if self.effective(it) == "delete"),
                "groups": len(self.groups),
                "groups_unresolved": unresolved,
                "group_photos": sum(len(g["members"]) for g in self.groups),
                "to_delete": len(deletions),
                "to_delete_bytes": sum(it.size for it in deletions),
                "has_ai": any(it.emb is not None for it in alive),
            }

    def category_counts(self, keep_only: bool = False) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        with self.lock:
            for it in self.alive():
                if keep_only and self.effective(it) == "delete":
                    continue
                cat = self.category(it)
                counts[cat] = counts.get(cat, 0) + 1
        return counts

    def close(self) -> None:
        self.store.close()


def sort_key_time(item: Item) -> float:
    return -(item.taken or item.mtime or 0.0)
