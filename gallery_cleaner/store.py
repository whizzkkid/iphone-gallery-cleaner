"""분석 결과와 내 선택(남기기/삭제)을 저장하는 작은 데이터베이스(SQLite)."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import numpy as np

_FIELDS = (
    "name", "size", "mtime", "taken", "width", "height", "camera", "lens",
    "screenshot", "selfie", "live", "favorite", "burst", "sidecars",
    "ver", "err", "q", "dhash", "content", "conf", "content2", "cat_manual", "per_manual", "decision", "gone", "dup", "dated",
)


class Item:
    """사진 한 장."""

    __slots__ = ("id", "key", "emb") + _FIELDS

    def __init__(self, key: str) -> None:
        self.id: int = 0
        self.key: str = key            # 폴더: 기준 폴더로부터의 상대 경로 / 사진 앱: 고유 ID
        self.name: str = ""
        self.size: int = 0
        self.mtime: float = 0.0
        self.taken: Optional[float] = None   # 촬영 시각 (유닉스 초)
        self.width: int = 0
        self.height: int = 0
        self.camera: str = ""
        self.lens: str = ""
        self.screenshot: bool = False
        self.selfie: bool = False
        self.live: bool = False
        self.favorite: bool = False
        self.burst: str = ""
        self.sidecars: List[str] = []         # 함께 지울 짝 파일 (라이브 포토 영상 등)
        self.ver: int = 0                     # 분석 버전 (0 = 아직 분석 전)
        self.err: str = ""
        self.q: Dict[str, float] = {}         # 품질 측정값
        self.dhash: Optional[str] = None
        self.content: Optional[str] = None    # AI가 본 내용 분류
        self.conf: float = 0.0
        self.content2: Optional[str] = None
        self.cat_manual: Optional[str] = None  # 내가 직접 바꾼 분류
        self.per_manual: Optional[str] = None  # 내가 직접 옮긴 기간 (periods.Scheme.manual_for 참고)
        self.decision: Optional[str] = None    # 'keep' | 'delete' | None(자동)
        self.gone: bool = False                # 이미 삭제(휴지통 이동)됨
        self.dup: Optional[int] = None         # 같은 사진의 복사본 묶음 번호
        self.dated: bool = False               # 분석 전에 찍은 날짜를 미리 읽어 봤는지 (폴더)
        self.emb: Optional[np.ndarray] = None

    def to_row(self) -> str:
        return json.dumps({f: getattr(self, f) for f in _FIELDS}, ensure_ascii=False, separators=(",", ":"))

    def load_row(self, text: str) -> None:
        data = json.loads(text)
        for f in _FIELDS:
            if f in data:
                setattr(self, f, data[f])


class Store:
    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE NOT NULL, data TEXT NOT NULL, emb BLOB)")
        self._db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        self._db.commit()

    def load_items(self) -> List[Item]:
        items: List[Item] = []
        with self._lock:
            for row_id, key, data, emb in self._db.execute("SELECT id, key, data, emb FROM items"):
                item = Item(key)
                item.id = row_id
                item.load_row(data)
                if emb is not None:
                    item.emb = np.frombuffer(emb, dtype=np.float16).astype(np.float32)
                items.append(item)
        return items

    def insert(self, item: Item) -> None:
        with self._lock:
            cur = self._db.execute("INSERT INTO items (key, data, emb) VALUES (?, ?, NULL)", (item.key, item.to_row()))
            item.id = int(cur.lastrowid)

    def save(self, items: Iterable[Item], with_embedding: bool = False) -> None:
        with self._lock:
            for item in items:
                if with_embedding:
                    blob = None if item.emb is None else item.emb.astype(np.float16).tobytes()
                    self._db.execute("UPDATE items SET key=?, data=?, emb=? WHERE id=?", (item.key, item.to_row(), blob, item.id))
                else:
                    self._db.execute("UPDATE items SET key=?, data=? WHERE id=?", (item.key, item.to_row(), item.id))
            self._db.commit()

    def commit(self) -> None:
        with self._lock:
            self._db.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        with self._lock:
            self._db.execute("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, json.dumps(value, ensure_ascii=False)))
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()
