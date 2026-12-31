from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from PIL import Image


class Entry:
    """소스가 알려 주는 사진 한 장의 기본 정보 (분석 전)."""

    __slots__ = ("key", "name", "size", "mtime", "taken", "width", "height", "screenshot", "selfie", "live", "favorite", "burst", "sidecars")

    def __init__(self, key: str, name: str = "") -> None:
        self.key = key
        self.name = name
        self.size = 0
        self.mtime = 0.0
        self.taken: Optional[float] = None
        self.width = 0
        self.height = 0
        self.screenshot = False
        self.selfie = False
        self.live = False
        self.favorite = False
        self.burst = ""
        self.sidecars: List[str] = []


ALBUM_PREFIX = "정리 · "            # 분류를 앨범으로 만들 때 앨범 이름 앞에 붙인다
DELETE_ALBUM = "정리 · 삭제 후보"


class SourceError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 소스 오류."""


class SourceStopped(SourceError):
    """더 진행할 수 없는 오류 (예: 로그인이 만료됨). 스캔을 멈추고 이유를 알린다."""


class Source:
    kind = ""
    workers = 4          # 동시에 읽을 수 있는 사진 수
    can_reveal = False
    albums = False       # 분류를 폴더가 아니라 앨범으로 만드는 소스인지
    partial = False      # 방금 읽은 목록이 전부가 아닐 수 있으면 참 (목록에 없는 사진을 없어진 것으로 치지 않는다)
    progress: Optional[Callable[[int, int], None]] = None   # 오래 걸리는 삭제·앨범 작업의 진행 (끝낸 수, 전체 수)
    can_stop_list = False   # 목록 읽기를 중간에 멈추고 읽은 데까지만 쓸 수 있는 소스인지 (목록이 느린 iCloud)

    def stop_list(self) -> None:
        """읽고 있는 목록을 여기까지만 읽는다. (can_stop_list 가 참인 소스만)"""

    @property
    def id(self) -> str:  # 작업 폴더를 구분하는 고유 문자열
        raise NotImplementedError

    def describe(self) -> Dict[str, Any]:
        raise NotImplementedError

    def list(self, progress: Optional[Callable[[int], None]] = None) -> List[Entry]:
        raise NotImplementedError

    def open_image(self, key: str, max_side: int) -> Tuple[Image.Image, Dict[str, Any]]:
        """(회전 보정된 RGB 이미지, 정보) — 정보는 imaging.open_image 와 같은 형식."""
        raise NotImplementedError

    def quick_taken(self, key: str) -> Optional[float]:
        """분석하기 전에 찍은 시각만 빠르게 알아낸다. 목록에서 이미 알려 주는 소스는 None."""
        return None

    def delete(self, entries: Iterable[Tuple[str, List[str]]]) -> Dict[str, Any]:
        """(key, 짝 파일 목록)들을 휴지통으로. {"deleted": [key...], "failed": {key: 이유}, "note": str}"""
        raise NotImplementedError
