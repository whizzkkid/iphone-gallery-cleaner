"""찍은 기간으로 나누는 분류: 연·월·일 단위와, 내가 직접 정한 기간(이름 + 날짜 범위)."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# 분류 방법 → 나누는 순서 (두 개면 폴더 안에 폴더가 생긴다)
SCHEMES: Dict[str, Tuple[str, ...]] = {
    "content": ("content",),
    "period": ("period",),
    "period_content": ("period", "content"),
    "content_period": ("content", "period"),
}
SCHEME_LABELS = {
    "content": "내용별",
    "period": "찍은 기간별",
    "period_content": "기간별 → 그 안에서 내용별",
    "content_period": "내용별 → 그 안에서 기간별",
}
UNIT_LABELS = {
    "year": "연도별",
    "month": "월별",
    "day": "날짜별",
    "custom": "직접 정한 기간만",
}
DEFAULT_SCHEME = "content"
DEFAULT_UNIT = "month"

NO_DATE = "none"     # 찍은 날짜를 알 수 없는 사진
REST = "rest"        # '직접 정한 기간만'일 때 어느 기간에도 들지 않는 사진
MAX_CUSTOM = 300
MAX_NAME = 60

_ID = re.compile(r"^p[0-9]{1,9}$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_UNSAFE = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')


class PeriodError(ValueError):
    """사용자에게 그대로 보여 줄 수 있는 입력 오류."""


def to_date(ts: Optional[float]) -> Optional[date]:
    """유닉스 초 → 이 컴퓨터 시간대의 날짜."""
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(float(ts)).date()
    except (OverflowError, OSError, ValueError):
        return None


def parse_date(text: Any) -> date:
    text = str(text or "").strip()
    if not _DATE.match(text):
        raise PeriodError("날짜를 선택해 주세요.")
    try:
        return date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
    except ValueError:
        raise PeriodError("없는 날짜입니다: %s" % text)


def safe_name(name: str) -> str:
    """폴더 이름으로 쓸 수 없는 글자를 바꾼다."""
    out = _UNSAFE.sub("-", name).strip().strip(".").strip()
    return out[:80] or "이름 없음"


def range_label(start: date, end: date) -> str:
    if start == end:
        return "%d년 %d월 %d일" % (start.year, start.month, start.day)
    if (start.year, start.month) == (end.year, end.month):
        return "%d년 %d월 %d일~%d일" % (start.year, start.month, start.day, end.day)
    if start.year == end.year:
        return "%d년 %d월 %d일~%d월 %d일" % (start.year, start.month, start.day, end.month, end.day)
    return "%d년 %d월 %d일~%d년 %d월 %d일" % (start.year, start.month, start.day, end.year, end.month, end.day)


def clean_custom(raw: Any) -> List[Dict[str, str]]:
    """화면에서 받은 '직접 정한 기간' 목록을 검사하고 정리한다."""
    if not isinstance(raw, list):
        raise PeriodError("기간 목록의 형식이 올바르지 않습니다.")
    if len(raw) > MAX_CUSTOM:
        raise PeriodError("기간은 %d개까지 만들 수 있습니다." % MAX_CUSTOM)
    out: List[Dict[str, str]] = []
    names = set()
    used_ids = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise PeriodError("기간 목록의 형식이 올바르지 않습니다.")
        name = " ".join(str(entry.get("name") or "").split())[:MAX_NAME]
        if not name:
            raise PeriodError("기간 이름을 입력해 주세요.")
        start, end = parse_date(entry.get("start")), parse_date(entry.get("end"))
        if end < start:
            raise PeriodError("‘%s’: 끝나는 날이 시작하는 날보다 빠릅니다." % name)
        if name in names:
            raise PeriodError("같은 이름의 기간이 이미 있습니다: %s" % name)
        names.add(name)
        pid = str(entry.get("id") or "")
        if not _ID.match(pid) or pid in used_ids:
            pid = ""
        used_ids.add(pid)
        out.append({"id": pid, "name": name, "start": start.isoformat(), "end": end.isoformat()})
    number = max([int(i[1:]) for i in used_ids if i] or [0])
    for entry in out:
        if not entry["id"]:
            number += 1
            entry["id"] = "p%d" % number
    return out


class Scheme:
    """현재 분류 방법. 사진 한 장이 어느 기간에 드는지, 그 기간의 이름이 무엇인지 알려 준다."""

    def __init__(self, settings: Optional[Dict[str, Any]] = None) -> None:
        settings = settings or {}
        self.mode: str = settings.get("scheme") if settings.get("scheme") in SCHEMES else DEFAULT_SCHEME
        self.unit: str = settings.get("unit") if settings.get("unit") in UNIT_LABELS else DEFAULT_UNIT
        try:
            self.custom: List[Dict[str, str]] = clean_custom(settings.get("custom") or [])
        except PeriodError:
            self.custom = []
        self.dims: Tuple[str, ...] = SCHEMES[self.mode]
        self._ranges: Dict[str, Tuple[date, date]] = {c["id"]: (parse_date(c["start"]), parse_date(c["end"])) for c in self.custom}
        self._names: Dict[str, str] = {c["id"]: c["name"] for c in self.custom}
        # 기간이 겹치면 더 짧은(더 구체적인) 기간이 이긴다
        self._ordered: List[Tuple[date, date, str]] = sorted(
            ((s, e, pid) for pid, (s, e) in self._ranges.items()), key=lambda r: (r[1] - r[0]).days
        )

    def settings(self) -> Dict[str, Any]:
        return {"scheme": self.mode, "unit": self.unit, "custom": [dict(c) for c in self.custom]}

    @property
    def uses_period(self) -> bool:
        return "period" in self.dims

    # ---------- 사진 → 기간 ----------
    def _auto_key(self, day: date) -> str:
        if self.unit == "year":
            return "y:%04d" % day.year
        if self.unit == "month":
            return "m:%04d-%02d" % (day.year, day.month)
        if self.unit == "day":
            return "d:%s" % day.isoformat()
        return REST

    def period_key(self, ts: Optional[float], manual: Optional[str] = None) -> str:
        """찍은 시각(과 내가 직접 옮긴 기록)으로 기간을 정한다."""
        day = to_date(ts)
        if manual:
            if manual.startswith("c:"):
                if manual[2:] in self._ranges:
                    return manual
            elif manual.startswith("on:"):
                try:
                    return self._auto_key(parse_date(manual[3:]))
                except PeriodError:
                    pass
            elif manual == "auto":      # 직접 정한 기간에서 빼낸 사진
                return self._auto_key(day) if day else NO_DATE
        if day is None:
            return NO_DATE
        for start, end, pid in self._ordered:
            if start <= day <= end:
                return "c:" + pid
        return self._auto_key(day)

    def manual_for(self, key: str) -> Optional[str]:
        """사진을 key 기간으로 직접 옮길 때 사진에 남길 기록. 옮길 수 없는 곳이면 None."""
        if key.startswith("c:"):
            return key if key[2:] in self._ranges else None
        if key == REST:
            return "auto"
        start = self.start_of(key)
        return "on:" + start.isoformat() if start else None

    # ---------- 기간의 이름 / 순서 ----------
    def start_of(self, key: str) -> Optional[date]:
        kind, _, value = key.partition(":")
        try:
            if kind == "c":
                return self._ranges[value][0] if value in self._ranges else None
            if kind == "y":
                return date(int(value), 1, 1)
            if kind == "m":
                return date(int(value[0:4]), int(value[5:7]), 1)
            if kind == "d":
                return parse_date(value)
        except (ValueError, PeriodError):
            return None
        return None

    def label(self, key: str) -> str:
        """화면·폴더·앨범에 쓰는 이름. 이름 순서가 곧 시간 순서가 되도록 0을 채운다."""
        if key == NO_DATE:
            return "날짜 없음"
        if key == REST:
            return "그 외 기간"
        kind, _, value = key.partition(":")
        if kind == "c":
            return self._names.get(value, "지워진 기간")
        start = self.start_of(key)
        if start is None:
            return key
        if kind == "y":
            return "%04d년" % start.year
        if kind == "m":
            return "%04d년 %02d월" % (start.year, start.month)
        return "%04d년 %02d월 %02d일" % (start.year, start.month, start.day)

    def folder(self, key: str) -> str:
        return safe_name(self.label(key))

    def detail(self, key: str) -> str:
        """직접 정한 기간의 날짜 범위 설명."""
        if key.startswith("c:") and key[2:] in self._ranges:
            start, end = self._ranges[key[2:]]
            return range_label(start, end)
        return ""

    def icon(self, key: str) -> str:
        if key.startswith("c:"):
            return "📌"
        return "❔" if key in (NO_DATE, REST) else "🗓"

    def sort_key(self, key: str) -> Tuple[int, int, int]:
        """최근 기간이 앞에 오는 순서. '그 외'와 '날짜 없음'은 맨 뒤."""
        if key == REST:
            return (1, 0, 0)
        start = self.start_of(key)
        if start is None:
            return (2, 0, 0)
        return (0, -start.toordinal(), 0 if key.startswith("c:") else 1)


def suggest(timestamps: Iterable[Optional[float]], taken: Sequence[Tuple[date, date]] = (), limit: int = 12) -> List[Dict[str, Any]]:
    """사진을 유난히 많이 찍은 날들(여행·행사일 가능성이 높다)을 기간 후보로 추천한다."""
    days: Dict[int, int] = {}
    for ts in timestamps:
        day = to_date(ts)
        if day is not None:
            days[day.toordinal()] = days.get(day.toordinal(), 0) + 1
    if len(days) < 2:
        return []
    span = max(days) - min(days) + 1
    threshold = max(12.0, 4.0 * sum(days.values()) / span)
    busy = sorted(o for o, n in days.items() if n >= threshold)
    ranges: List[List[int]] = []
    for ordinal in busy:
        if ranges and ordinal - ranges[-1][1] <= 2:     # 하루쯤 덜 찍은 날이 끼어도 이어 준다
            ranges[-1][1] = ordinal
        else:
            ranges.append([ordinal, ordinal])
    out: List[Dict[str, Any]] = []
    for first, last in ranges:
        start, end = date.fromordinal(first), date.fromordinal(last)
        if any(s <= end and start <= e for s, e in taken):
            continue    # 이미 만든 기간과 겹친다
        count = sum(days.get(o, 0) for o in range(first, last + 1))
        out.append({"start": start.isoformat(), "end": end.isoformat(), "count": count, "label": range_label(start, end)})
    out.sort(key=lambda r: -r["count"])
    out = out[:limit]
    out.sort(key=lambda r: r["start"], reverse=True)
    return out
