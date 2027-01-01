"""사진 목록과 판단 로직: 무엇이 잘못 찍힌 사진인지, 어떤 묶음인지, 무엇을 지울지."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np

from . import categories, grouping, periods, phash, quality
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
        self.scheme = periods.Scheme(self.store.get_meta("classify", {}))
        self.groups: List[Dict[str, Any]] = []
        self.group_of: Dict[int, int] = {}
        self._reason_cache: Dict[int, Tuple[str, ...]] = {}
        self.regroup()

    # ---------- 기본 조회 ----------
    def alive(self, year: Any = "") -> List[Item]:
        """분석이 끝났고 아직 지워지지 않은 사진들. year 를 주면 그 해(들)에 찍은 사진만.

        year 는 이 파일 어디서나 같은 뜻이다: 빈 값이면 전체, '2024' 는 한 해, '2024,2023' 이나 목록은 여러 해.
        """
        out = [it for it in self.items.values() if not it.gone and it.ver and not it.err]
        scope = year_scope(year)
        return [it for it in out if self.year_key(it) in scope] if scope else out

    def in_years(self, item: Item, year: Any = "") -> bool:
        """이 사진이 보고 있는 연도(들)에 드는지. 연도를 고르지 않았으면 언제나 참."""
        scope = year_scope(year)
        return not scope or self.year_key(item) in scope

    def needs_scan(self, item: Item, with_ai: bool = True) -> bool:
        """아직 분석하지 않았거나, 읽지 못했거나, (AI를 쓰는데) AI 벡터가 없는 사진."""
        if item.gone:
            return False
        return bool(item.ver != ANALYSIS_VERSION or item.err or (with_ai and item.emb is None))

    def year_key(self, item: Item) -> str:
        """스캔 범위를 고를 때 쓰는 연도. 예: '2024'. 날짜를 모르면 'none'."""
        day = periods.to_date(self.when(item))
        return str(day.year) if day else periods.NO_DATE

    def year_plan(self, with_ai: bool = True) -> List[Dict[str, Any]]:
        """연도별 사진 수와 아직 살펴보지 않은 사진 수 (최근 연도부터, 날짜 없는 사진은 맨 뒤)."""
        with self.lock:
            rows: Dict[str, Dict[str, Any]] = {}
            for it in self.items.values():
                if it.gone:
                    continue
                key = self.year_key(it)
                row = rows.setdefault(key, {"key": key, "total": 0, "pending": 0, "failed": 0, "scanned": 0})
                row["total"] += 1
                if it.ver and not it.err:
                    row["scanned"] += 1  # 결과 화면에서 볼 수 있는 사진
                if self.needs_scan(it, with_ai):
                    row["pending"] += 1
                if it.err:
                    row["failed"] += 1
        return sorted(rows.values(), key=_year_order)

    def year_summary(self) -> List[Dict[str, Any]]:
        """결과 화면의 연도 고르기용: 살펴본 사진이 있는 연도와 그 수 (최근 연도부터, 날짜 없는 사진은 맨 뒤)."""
        with self.lock:
            rows: Dict[str, Dict[str, Any]] = {}
            for it in self.alive():
                key = self.year_key(it)
                row = rows.setdefault(key, {"key": key, "count": 0, "delete": 0})
                row["count"] += 1
                if self.effective(it) == "delete":
                    row["delete"] += 1
        return sorted(rows.values(), key=_year_order)

    def groups_in(self, year: Any = "") -> List[Dict[str, Any]]:
        """비슷한 사진 묶음. year 를 주면 그 해(들)의 사진이 한 장이라도 든 묶음만 (묶음은 통째로 보여 준다)."""
        scope = year_scope(year)
        if not scope:
            return list(self.groups)
        return [g for g in self.groups if any(i in self.items and self.year_key(self.items[i]) in scope for i in g["members"])]

    def speed(self, with_ai: bool = True) -> Optional[float]:
        """지난 스캔에서 잰 속도(사진 1장에 걸린 초). 없으면 None."""
        value = (self.store.get_meta("speed", {}) or {}).get("ai" if with_ai else "plain")
        return float(value) if value else None

    def set_speed(self, with_ai: bool, seconds: float) -> None:
        saved = self.store.get_meta("speed", {}) or {}
        saved["ai" if with_ai else "plain"] = round(float(seconds), 4)
        self.store.set_meta("speed", saved)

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

    def to_delete(self, year: Any = "") -> List[Item]:
        return [it for it in self.alive(year) if self.effective(it) == "delete"]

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

    def set_classify(self, scheme: Optional[str] = None, unit: Optional[str] = None, custom: Optional[Any] = None) -> None:
        """분류 방법(내용별/기간별), 기간 단위, 직접 정한 기간을 바꾼다. 잘못된 값이면 PeriodError."""
        with self.lock:
            settings = self.scheme.settings()
            if scheme is not None:
                if scheme not in periods.SCHEMES:
                    raise periods.PeriodError("알 수 없는 분류 방법입니다.")
                settings["scheme"] = scheme
            if unit is not None:
                if unit not in periods.UNIT_LABELS:
                    raise periods.PeriodError("알 수 없는 기간 단위입니다.")
                settings["unit"] = unit
            if custom is not None:
                settings["custom"] = periods.clean_custom(custom)
            self.scheme = periods.Scheme(settings)
            self.store.set_meta("classify", self.scheme.settings())

    # ---------- 기간별 분류 ----------
    def when(self, item: Item) -> Optional[float]:
        """찍은 시각. 촬영 정보가 없으면 파일을 마지막으로 고친 시각을 대신 쓴다."""
        return item.taken or item.mtime or None

    def period(self, item: Item) -> str:
        return self.scheme.period_key(self.when(item), item.per_manual)

    def dim_key(self, item: Item, dim: str) -> str:
        return self.period(item) if dim == "period" else self.category(item)

    def bucket(self, item: Item) -> Tuple[str, ...]:
        """현재 분류 방법에서 이 사진이 들어갈 곳. 예: ('m:2024-03',) 또는 ('m:2024-03', 'food')"""
        return tuple(self.dim_key(item, dim) for dim in self.scheme.dims)

    def _dim_meta(self, dim: str, key: str) -> Dict[str, Any]:
        if dim == "period":
            return {"key": key, "label": self.scheme.label(key), "icon": self.scheme.icon(key), "detail": self.scheme.detail(key)}
        cat = next((c for c in categories.all_categories() if c["id"] == key), None)
        return {"key": key, "label": cat["label"] if cat else key, "icon": cat["icon"] if cat else "", "detail": ""}

    def _dim_sort(self, dim: str):
        """화면에 보이는 순서: 기간은 최근부터, 내용은 정해 둔 분류 순서."""
        if dim == "period":
            return self.scheme.sort_key
        order = {cat_id: n for n, cat_id in enumerate(categories.valid_ids())}
        return lambda key: (order.get(key, len(order)), 0, 0)

    def _dim_order(self, dim: str, keys: Iterable[str]) -> List[str]:
        return sorted(keys, key=self._dim_sort(dim))

    def bucket_order(self, buckets: Iterable[Tuple[str, ...]]) -> List[Tuple[str, ...]]:
        sorters = [self._dim_sort(dim) for dim in self.scheme.dims]
        return sorted(buckets, key=lambda keys: [sort(key) for sort, key in zip(sorters, keys)])

    def bucket_tree(self, year: Any = "") -> Dict[str, Any]:
        """화면용: 첫째 기준으로 나눈 목록과, (기준이 둘이면) 그 안에서 둘째 기준으로 나눈 목록."""
        with self.lock:
            dims = self.scheme.dims
            tree: Dict[str, Dict[str, Any]] = {}
            for it in self.alive(year):
                keys = self.bucket(it)
                keep = 0 if self.effective(it) == "delete" else 1
                node = tree.setdefault(keys[0], {"count": 0, "keep": 0, "sub": {}})
                node["count"] += 1
                node["keep"] += keep
                if len(keys) > 1:
                    sub = node["sub"].setdefault(keys[1], {"count": 0, "keep": 0})
                    sub["count"] += 1
                    sub["keep"] += keep
            # 사진이 없어도 보여 줄 항목: 모든 내용 분류 / 내가 정한 모든 기간
            if dims[0] == "content":
                always = categories.valid_ids()
            else:
                always = ["c:" + c["id"] for c in self.scheme.custom]
            for key in always:
                tree.setdefault(key, {"count": 0, "keep": 0, "sub": {}})
            nav = []
            for key in self._dim_order(dims[0], tree):
                node = tree[key]
                entry = dict(self._dim_meta(dims[0], key), count=node["count"], keep=node["keep"], sub=[])
                if len(dims) > 1:
                    for sub_key in self._dim_order(dims[1], node["sub"]):
                        entry["sub"].append(dict(self._dim_meta(dims[1], sub_key), **node["sub"][sub_key]))
                nav.append(entry)
            # 선택한 사진을 직접 옮길 수 있는 곳 (첫째 기준)
            if dims[0] == "content":
                targets = [self._dim_meta("content", key) for key in categories.valid_ids()]
            else:
                keys = set(tree) | ({periods.REST} if self.scheme.unit == "custom" else set())
                keys.discard(periods.NO_DATE)
                targets = [self._dim_meta("period", key) for key in self._dim_order("period", keys)]
            return {"scheme": self.scheme.mode, "unit": self.scheme.unit, "dims": list(dims), "nav": nav, "targets": targets}

    def items_in(self, k0: str = "", k1: str = "", year: Any = "") -> List[Item]:
        """분류 목록에서 고른 곳(k0, 그 안의 k1)에 든 사진."""
        out = []
        for it in self.alive(year):
            keys = self.bucket(it)
            if k0 and keys[0] != k0:
                continue
            if k1 and (len(keys) < 2 or keys[1] != k1):
                continue
            out.append(it)
        return out

    def set_period(self, ids: Iterable[int], key: Optional[str]) -> int:
        """사진을 다른 기간으로 직접 옮긴다. key 가 비어 있으면 찍은 날짜대로 되돌린다."""
        manual = self.scheme.manual_for(key) if key else None
        if key and manual is None:
            raise periods.PeriodError("그 기간으로는 옮길 수 없습니다.")
        changed = []
        with self.lock:
            for item_id in ids:
                item = self.items.get(int(item_id))
                if item is None:
                    continue
                item.per_manual = manual
                changed.append(item)
            self.store.save(changed)
        return len(changed)

    def period_overview(self) -> Dict[str, Any]:
        """기간 편집 창용: 내가 정한 기간마다 든 사진 수, 많이 찍은 날 추천, 사진이 있는 날짜 범위."""
        with self.lock:
            alive = self.alive()
            stamps = [(self.when(it), it) for it in alive]
            counts: Dict[str, int] = {}
            for it in alive:
                key = self.period(it)
                counts[key] = counts.get(key, 0) + 1
            custom = [dict(c, count=counts.get("c:" + c["id"], 0)) for c in self.scheme.custom]
            ranges = [(periods.parse_date(c["start"]), periods.parse_date(c["end"])) for c in self.scheme.custom]
            suggestions = periods.suggest((ts for ts, _ in stamps), ranges)
            dated = sorted(((periods.to_date(ts), ts, it.id) for ts, it in stamps if periods.to_date(ts) is not None), key=lambda r: r[1])
            for entry in suggestions:
                start, end = periods.parse_date(entry["start"]), periods.parse_date(entry["end"])
                inside = [item_id for day, _, item_id in dated if start <= day <= end]
                step = max(1, len(inside) // 4)
                entry["samples"] = inside[::step][:4]
            return {
                "custom": custom,
                "suggestions": suggestions,
                "first": dated[0][0].isoformat() if dated else "",
                "last": dated[-1][0].isoformat() if dated else "",
                "undated": counts.get(periods.NO_DATE, 0),
            }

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
            elif action == "delete_all":
                keep_ids = set()  # 묶음의 사진을 모두 지운다
            elif action == "reset":
                for it in members:
                    it.decision = None
                self.store.save(members)
                return True
            else:
                keep_ids = {int(i) for i in (keep or [])}
                if keep_ids and not keep_ids & {it.id for it in members}:
                    return False  # 이 묶음에 없는 사진만 고른 선택은 받지 않는다 (빈 선택은 '모두 삭제')
            for it in members:
                it.decision = "keep" if it.id in keep_ids else "delete"
            self.store.save(members)
            return True

    def resolve_all_groups(self, only_unresolved: bool = True, year: Any = "") -> int:
        count = 0
        with self.lock:
            for group in self.groups_in(year):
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

    def counts(self, year: Any = "") -> Dict[str, Any]:
        """화면에 보여 줄 숫자. year 를 주면 그 해(들)의 사진만 센다. 'all' 은 언제나 전체 연도의 숫자."""
        with self.lock:
            scope = year_scope(year)
            everything = self.alive()
            alive = [it for it in everything if self.year_key(it) in scope] if scope else everything
            present = [it for it in self.items.values() if not it.gone]
            mine = [it for it in present if self.year_key(it) in scope] if scope else present
            groups = self.groups_in(scope)
            bad = [it for it in alive if self.reasons(it)]
            deletions = [it for it in alive if self.effective(it) == "delete"]
            unresolved = sum(1 for g in groups if not self.group_resolved(g))
            none_kept = 0  # 한 장도 남기지 않고 모두 지우는 묶음 수 (삭제 전에 한 번 더 알려 주려고 센다)
            for g in groups:
                members = [self.items[i] for i in g["members"] if i in self.items and not self.items[i].gone]
                if members and all(self.effective(it) == "delete" for it in members):
                    none_kept += 1
            return {
                "total": len(alive),
                "pending": sum(1 for it in mine if not it.ver),
                "errors": sum(1 for it in mine if it.err),
                "bad": len(bad),
                "bad_delete": sum(1 for it in bad if self.effective(it) == "delete"),
                "groups": len(groups),
                "groups_unresolved": unresolved,
                "groups_none_kept": none_kept,
                "group_photos": sum(len(g["members"]) for g in groups),
                "to_delete": len(deletions),
                "to_delete_bytes": sum(it.size for it in deletions),
                "has_ai": any(it.emb is not None for it in alive),
                "all": {
                    "total": len(everything),
                    "pending": sum(1 for it in present if not it.ver),
                    "to_delete": len(deletions) if not scope else sum(1 for it in everything if self.effective(it) == "delete"),
                },
            }

    def close(self) -> None:
        self.store.close()


def year_sort(key: str) -> Tuple[bool, int]:
    """연도의 순서: 최근 연도부터, 날짜 없는 사진은 맨 뒤."""
    return (key == periods.NO_DATE, -int(key) if key.isdigit() else 0)


def _year_order(row: Dict[str, Any]) -> Tuple[bool, int]:
    return year_sort(row["key"])


def year_scope(year: Any) -> frozenset:
    """보고 있는 연도들. 빈 값이면 전체(빈 집합). '2024' 는 한 해, '2024,2023' 이나 목록은 여러 해."""
    if not year:
        return frozenset()
    if isinstance(year, str):
        return frozenset(part for part in year.split(",") if part)
    return frozenset(str(part) for part in year)


def sort_key_time(item: Item) -> float:
    return -(item.taken or item.mtime or 0.0)
