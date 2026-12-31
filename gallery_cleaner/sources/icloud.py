"""iCloud 계정으로 로그인해서 iCloud 사진을 직접 정리한다 (맥의 사진 앱 없이, 윈도우·리눅스에서도).

Apple이 공식으로 제공하는 방법이 아니다. 웹 iCloud(icloud.com)가 쓰는 통로를 pyicloud 라이브러리로 쓴다.
그래서 Apple 쪽이 바뀌면 동작하지 않을 수 있다.

- 비밀번호는 로그인할 때만 쓰고 어디에도 저장하지 않는다. (로그인 객체가 메모리에 들고 있을 뿐이다)
- 로그인 상태(세션 파일)는 ~/.gallery-cleaner/icloud 에 둔다. '로그아웃'하면 지운다.
- 사진은 분석용 크기(약 2000픽셀)로 이 컴퓨터에 받아서 분석한다. 다른 곳으로 보내지 않는다.
- 삭제는 iCloud 사진의 '최근 삭제된 항목'으로 옮기는 것이다. 완전히 지우는 기능은 쓰지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from PIL import Image

from .. import imaging, paths
from .base import ALBUM_PREFIX, DELETE_ALBUM, Entry, Source, SourceError, SourceStopped  # noqa: F401

MIN_PYTHON = (3, 10)
# 분석에 쓸 이미지를 받아 보는 순서. (*_image 는 pyicloud 가 동영상으로 잘못 알려 준 그림의 정지 이미지)
VERSIONS = ("medium", "medium_image", "thumb", "thumb_image", "original")
_ORIGINAL_LIMIT = 60 * 1024 * 1024           # 이보다 큰 원본은 받지 않는다
_ACCOUNT_FILE = "account.json"
_EXPIRED = "iCloud 로그인이 만료되었습니다. ‘다른 곳 정리하기’를 눌러 다시 로그인해 주세요."


def available() -> Tuple[bool, str]:
    """(쓸 수 있는지, 쓸 수 없으면 그 이유)."""
    if sys.version_info < MIN_PYTHON:
        return False, "iCloud 계정 로그인은 파이썬 3.10 이상에서 쓸 수 있습니다. (지금 %d.%d)" % sys.version_info[:2]
    try:
        import pyicloud  # noqa: F401
    except Exception:
        return False, "필요한 구성 요소(pyicloud)가 없습니다. 프로그램을 끄고 실행 스크립트(./run.sh, 윈도우는 run.bat)를 다시 실행하면 설치됩니다."
    return True, ""


def session_dir() -> Path:
    """로그인 상태(세션 파일)를 두는 폴더. 나만 읽을 수 있게 만든다."""
    path = paths.app_dir() / "icloud"
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(path), 0o700)
    except OSError:
        pass
    return path


def mask(apple_id: str) -> str:
    """화면에 보여 줄 때 Apple ID를 조금 가린다. 예: ho•••@icloud.com"""
    name, at, domain = apple_id.partition("@")
    shown = name[:2] if len(name) > 2 else name[:1]
    return shown + "•••" + at + domain


def remembered() -> str:
    """지난번에 로그인한 Apple ID (없으면 빈 문자열)."""
    try:
        data = json.loads((session_dir() / _ACCOUNT_FILE).read_text(encoding="utf-8"))
        return str(data.get("apple_id") or "")
    except Exception:
        return ""


def _remember(apple_id: str) -> None:
    try:
        path = session_dir() / _ACCOUNT_FILE
        if apple_id:
            path.write_text(json.dumps({"apple_id": apple_id}), encoding="utf-8")
            try:
                os.chmod(str(path), 0o600)
            except OSError:
                pass
        elif path.exists():
            path.unlink()
    except OSError:
        pass


# ---------- 오류를 알기 쉬운 말로 ----------
def _names(exc: BaseException) -> set:
    return {cls.__name__ for cls in type(exc).__mro__}


def _is_expired(exc: BaseException) -> bool:
    names = _names(exc)
    if "PyiCloudAuthRequiredException" in names or "PhotosAuthError" in names:
        return True
    return "PhotosApiError" in names and getattr(exc, "status", None) in (401, 421, 450)


def _is_rate_limit(exc: BaseException) -> bool:
    return "PhotosRateLimited" in _names(exc)


def explain(exc: BaseException) -> str:
    """pyicloud 가 낸 오류를 사용자에게 보여 줄 말로 바꾼다. (비밀번호는 절대 넣지 않는다)"""
    if isinstance(exc, SourceError):
        return str(exc)
    names = _names(exc)
    text = str(exc)
    if "PyiCloudAccountLockedException" in names:
        return "Apple 계정이 잠겨 있습니다. Apple 계정 페이지에서 잠금을 푼 뒤 다시 시도해 주세요."
    if "PyiCloudFailedLoginException" in names:
        return "Apple ID 또는 비밀번호가 맞지 않습니다."
    if "PyiCloudAcceptTermsException" in names:
        return "Apple의 새 이용 약관에 동의해야 합니다. icloud.com 에 로그인해서 동의한 뒤 다시 시도해 주세요."
    if "PyiCloudPCSTimeoutException" in names or "PCS" in text:
        return ("‘고급 데이터 보호’를 켠 계정입니다. 아이폰에 뜬 ‘웹에서 iCloud 데이터 접근’ 요청을 승인한 뒤 다시 시도해 주세요. "
                "요청이 뜨지 않으면 아이폰의 설정 > [내 이름] > iCloud 에서 ‘웹에서 iCloud 데이터 접근’을 켜 주세요.")
    if "PyiCloudServiceNotActivatedException" in names or "PyiCloudServiceUnavailable" in names:
        if "indexing" in text.lower():
            return "iCloud가 사진 보관함을 아직 준비하고 있습니다. 몇 분 뒤에 다시 시도해 주세요."
        return ("이 계정에서 iCloud 사진을 읽을 수 없습니다. iCloud 사진을 쓰고 있는지, "
                "아이폰의 설정 > [내 이름] > iCloud 에서 ‘웹에서 iCloud 데이터 접근’이 켜져 있는지 확인해 주세요.")
    if _is_expired(exc):
        return _EXPIRED
    if _is_rate_limit(exc):
        return "Apple이 요청을 잠시 막았습니다. 몇 분 뒤에 다시 시도해 주세요."
    if "PhotosZoneNotFoundError" in names:
        return "이 계정에는 iCloud 사진 보관함이 없습니다. 아이폰에서 iCloud 사진을 켰는지 확인해 주세요."
    # 사진 요청 중의 네트워크 오류는 상태 코드 없이, 원인(requests 오류)을 달고 온다
    offline = "PhotosApiError" in names and getattr(exc, "status", 0) is None and exc.__cause__ is not None
    if "PyiCloudConnectionException" in names or offline:
        return "Apple 서버에 연결할 수 없습니다. 인터넷 연결을 확인해 주세요."
    return "iCloud 오류 (%s): %s" % (type(exc).__name__, text[:200] or "알 수 없는 오류")


# ---------- 로그인 ----------
class Login:
    """로그인 한 번의 진행 상태.

    확인 코드를 기다리는 동안 Apple과의 연결을 이 객체(api)가 들고 있으므로,
    비밀번호를 넣은 뒤 코드를 넣을 때까지 같은 객체를 써야 한다.
    """

    def __init__(self, apple_id: str, api: Any) -> None:
        self.apple_id = apple_id
        self.api = api

    @property
    def needs_code(self) -> bool:
        return bool(getattr(self.api, "requires_2fa", False))

    @property
    def method(self) -> str:
        """확인 코드가 어디로 갔는지: trusted_device | sms | security_key | unknown"""
        return str(getattr(self.api, "two_factor_delivery_method", "") or "unknown")

    def hint(self) -> str:
        method = self.method
        if method == "sms":
            return "등록된 전화번호로 온 문자 메시지의 6자리 코드를 입력해 주세요."
        if method == "trusted_device":
            return "아이폰·아이패드·맥에 뜬 창에서 ‘허용’을 누르면 나오는 6자리 코드를 입력해 주세요."
        return "Apple 기기에 뜨거나 문자 메시지로 온 6자리 확인 코드를 입력해 주세요."

    def check_supported(self) -> None:
        if self.method == "security_key":
            raise SourceError("보안 키를 쓰는 Apple 계정은 아직 지원하지 않습니다.")
        if getattr(self.api, "requires_2sa", False) and not self.needs_code:
            raise SourceError("예전 방식의 2단계 확인을 쓰는 Apple 계정은 지원하지 않습니다. Apple 계정에서 이중 인증을 켜 주세요.")

    def verify(self, code: str) -> None:
        """확인 코드를 넣는다. 틀리면 SourceError."""
        code = "".join(ch for ch in str(code) if ch.isdigit())
        if len(code) != 6:
            raise SourceError("확인 코드 6자리를 입력해 주세요.")
        try:
            ok = bool(self.api.validate_2fa_code(code))
        except Exception as exc:
            if "PyiCloudTrustedDeviceChallengeRequiredException" in _names(exc):
                self.resend(quiet=True)
                raise SourceError("확인 코드가 맞지 않거나 시간이 지났습니다. 새 코드를 보냈으니 다시 입력해 주세요.")
            raise SourceError(explain(exc))
        if not ok:
            raise SourceError("확인 코드가 맞지 않습니다. 다시 입력해 주세요.")
        try:  # 이 컴퓨터를 믿는 기기로 해 두면 한동안 코드를 다시 묻지 않는다
            if not getattr(self.api, "is_trusted_session", True):
                self.api.trust_session()
        except Exception:
            pass

    def resend(self, quiet: bool = False) -> None:
        try:
            sent = self.api.request_2fa_code()
        except Exception as exc:
            if quiet:
                return
            raise SourceError(explain(exc))
        if not sent and not quiet:
            raise SourceError("확인 코드를 보낼 곳이 없습니다. Apple 계정에 믿을 수 있는 기기나 전화번호가 있는지 확인해 주세요.")


def _service_class() -> Any:
    ok, why = available()
    if not ok:
        raise SourceError(why)
    from pyicloud import PyiCloudService

    return PyiCloudService


def sign_in(apple_id: str, password: str) -> Login:
    """Apple ID와 비밀번호로 로그인한다. 확인 코드가 필요하면 Login.needs_code 가 참이다."""
    apple_id = (apple_id or "").strip()
    if not apple_id or "@" not in apple_id:
        raise SourceError("Apple ID(이메일 주소)를 입력해 주세요.")
    if not password:
        raise SourceError("비밀번호를 입력해 주세요.")
    service = _service_class()
    try:
        api = service(apple_id, password, cookie_directory=str(session_dir()))
    except SourceError:
        raise
    except Exception as exc:
        raise SourceError(explain(exc))
    login = Login(apple_id, api)
    login.check_supported()
    return login


def resume(apple_id: str) -> Optional[Login]:
    """저장해 둔 로그인 상태가 아직 살아 있으면 비밀번호 없이 이어서 쓴다. 아니면 None."""
    apple_id = (apple_id or "").strip()
    if not apple_id:
        return None
    service = _service_class()
    try:
        api = service(apple_id, cookie_directory=str(session_dir()), authenticate=False)
        status = api.get_auth_status() or {}
    except Exception:
        return None
    if status.get("authenticated") and status.get("trusted_session") and not status.get("requires_2fa"):
        return Login(apple_id, api)
    return None


def forget(apple_id: str = "") -> None:
    """이 컴퓨터에 남은 로그인 상태(세션 파일)를 지운다. apple_id 를 주면 그 계정 것만 지운다."""
    folder = session_dir()
    stem = re.sub(r"\W", "", apple_id) if apple_id else ""    # pyicloud 가 파일 이름을 만드는 방식
    saved = remembered()
    for path in list(folder.iterdir()):
        if path.suffix in (".session", ".cookiejar"):
            mine = not stem or path.stem == stem
        elif path.name == _ACCOUNT_FILE:
            mine = not stem or saved == apple_id
        else:
            mine = not stem and path.name.startswith(".pyicloud-")   # 쓰다 만 임시 파일
        if mine:
            try:
                path.unlink()
            except OSError:
                pass


# ---------- 사진 ----------
def _stamp(value: Any) -> Optional[float]:
    try:
        ts = float(value.timestamp())
    except Exception:
        return None
    return ts if ts > 86400 * 366 else None   # 날짜가 없으면 1970년으로 온다


def _year(stamp: Optional[float]) -> str:
    """연도 고르기에 쓰는 것과 같은 방식의 연도 (이 컴퓨터의 시간대). 날짜를 모르면 'none'."""
    if not stamp:
        return "none"
    try:
        return str(time.localtime(float(stamp)).tm_year)
    except (OverflowError, OSError, ValueError):
        return "none"


def _field(asset: Any, name: str) -> Any:
    """pyicloud 가 속성으로 주지 않는 값(즐겨찾기, 연속 촬영 등)을 원래 기록에서 읽는다."""
    try:
        from pyicloud.services.photos.mappers import record_field_value

        return record_field_value(asset.asset_record, name)
    except Exception:
        return None


def _is_image(asset: Any) -> bool:
    ext = os.path.splitext(str(getattr(asset, "filename", "") or ""))[1].lower()
    if ext in imaging.VIDEO_EXTS:
        return False
    # pyicloud 는 모르는 형식(GIF, WebP 등)을 동영상으로 알려 주므로 확장자도 본다
    return getattr(asset, "item_type", "") == "image" or ext in imaging.IMAGE_EXTS


def _personal(asset: Any) -> bool:
    """내 개인 보관함의 사진인지. (공유 보관함·공유 앨범의 사진은 건드리지 않는다)"""
    try:
        zone = getattr(asset.asset_record, "zoneID", None)
        name = getattr(zone, "zoneName", None) if zone is not None else None
        if name is None and isinstance(zone, dict):
            name = zone.get("zoneName")
    except Exception:
        return True
    return name in (None, "", "PrimarySync")


class ICloudSource(Source):
    kind = "icloud"
    workers = 4
    albums = True
    can_reveal = False
    can_stop_list = True

    def __init__(self, login: Login) -> None:
        self.login = login
        self.apple_id = login.apple_id
        self.api = login.api
        self.partial = False       # 목록을 끝까지 받지 못했으면 참 (없어진 사진으로 치지 않는다)
        self.stopped_early = False  # 사용자가 목록 읽기를 중간에 멈췄으면 참
        self.expected = 0          # iCloud가 알려 준 전체 개수 (사진 + 동영상)
        self.seen = 0              # 지금까지 읽은 개수 (사진 + 동영상)
        self.tally: Dict[str, int] = {}   # 지금까지 읽은 사진의 연도별 수 {"2025": 640, ...}
        self.reading_year = ""     # 방금 읽은 사진의 연도
        self._stop_list = False
        self.videos = 0
        self._service: Any = None
        self._assets: Dict[str, Any] = {}
        self._lock = threading.Lock()
        _remember(self.apple_id)

    @property
    def id(self) -> str:
        return "icloud:" + hashlib.sha256(self.apple_id.lower().encode("utf-8")).hexdigest()[:24]

    def describe(self) -> Dict[str, Any]:
        return {"kind": "icloud", "path": "", "label": "iCloud 사진 · " + mask(self.apple_id), "limited": False}

    # ---------- 연결 ----------
    def photos(self) -> Any:
        """iCloud 사진 서비스. (한 번 얻으면 계속 쓴다)"""
        with self._lock:
            if self._service is None:
                try:
                    self._service = self.api.photos
                except Exception as exc:
                    raise SourceError(explain(exc))
            return self._service

    def _call(self, work: Callable[[], Any]) -> Any:
        """Apple이 잠시 막으면 기다렸다가 다시 한다. 로그인이 만료됐으면 스캔을 멈춘다."""
        for attempt in range(3):
            try:
                return work()
            except Exception as exc:
                if _is_expired(exc):
                    raise SourceStopped(_EXPIRED)
                if _is_rate_limit(exc) and attempt < 2:
                    wait = getattr(exc, "retry_after", None)
                    time.sleep(min(60.0, float(wait) if wait else 5.0 * (attempt + 1)))
                    continue
                raise

    # ---------- 목록 ----------
    def stop_list(self) -> None:
        self._stop_list = True

    def list(self, progress: Optional[Callable[[int], None]] = None) -> List[Entry]:
        """보관함의 사진 목록. 100장씩 나눠 받으므로 사진이 많으면 몇 분 걸린다.

        읽는 동안 expected(전체 개수), seen(읽은 개수), tally(연도별 사진 수)를 채우고
        progress(읽은 개수)로 알린다. stop_list() 가 불리면 읽은 데까지만 돌려준다.
        """
        entries: List[Entry] = []
        assets: Dict[str, Any] = {}
        self.videos = 0
        self.expected = self.seen = 0
        self.tally = {}
        self.reading_year = ""
        self.stopped_early = False
        self._stop_list = False
        seen = 0
        try:
            album = self.photos().all
            try:
                expected = int(len(album))
            except Exception:
                expected = 0
            self.expected = expected
            if progress:
                progress(0)              # 전체 개수를 바로 알린다
            ids: set = set()
            tally: Dict[str, int] = {}

            def take(asset: Any) -> None:
                nonlocal seen
                key = str(asset.id)
                if key in ids:
                    return
                ids.add(key)
                seen += 1
                self.seen = seen
                if progress and seen % 20 == 0:
                    self.tally = dict(tally)
                    progress(seen)
                if not _is_image(asset):
                    self.videos += 1
                    return
                entry = Entry(key, str(asset.filename or key))
                entry.size = int(asset.size or 0)
                entry.taken = _stamp(asset.asset_date)
                entry.mtime = _stamp(asset.added_date) or entry.taken or 0.0
                width, height = (tuple(asset.dimensions) + (None, None))[:2]
                entry.width, entry.height = int(width or 0), int(height or 0)
                entry.live = bool(getattr(asset, "is_live_photo", False))
                entry.favorite = _field(asset, "isFavorite") == 1
                entry.burst = str(_field(asset, "burstId") or "")
                entries.append(entry)
                assets[key] = asset
                year = _year(entry.taken or entry.mtime)
                tally[year] = tally.get(year, 0) + 1
                self.reading_year = year

            for asset in album:
                take(asset)
                if self._stop_list:
                    break
            if expected and seen < expected and not self._stop_list:
                self._rest(album, expected, lambda: seen, take)
        except SourceError:
            raise
        except Exception as exc:
            if _is_expired(exc):
                raise SourceError(_EXPIRED)
            raise SourceError(explain(exc))
        # 목록을 읽는 동안 사진이 한두 장 늘거나 줄 수 있으므로 조금의 차이는 봐준다
        self.stopped_early = bool(self._stop_list and expected and seen < expected)
        self.partial = self.stopped_early or bool(expected and expected - seen > max(2, expected // 500))
        self.expected, self.seen, self.tally = expected, seen, tally
        with self._lock:
            self._assets = assets
        if progress:
            progress(seen)
        return entries

    def _rest(self, album: Any, expected: int, count: Callable[[], int], take: Callable[[Any], None]) -> None:
        """목록이 중간에 끊겼을 때 끊긴 곳부터 이어서 받는다.

        pyicloud 는 한 번에 받은 수가 절반(50장)보다 적으면 그것이 끝이라고 보고 멈춘다.
        Apple이 중간에 적게 돌려주면 보관함의 일부만 보이게 되므로, 같은 요청을 직접 이어서 보낸다.
        (라이브러리 내부 기능을 쓰므로, 쓸 수 없는 버전이면 조용히 그만둔다. 그때는 partial 로 알린다.)
        """
        fetch = getattr(album, "_get_photos_at", None)
        direction = getattr(album, "_direction", None)
        if fetch is None or str(getattr(direction, "value", direction)) != "DESCENDING":
            return
        try:
            size = int(getattr(album, "page_size", 100) or 100)
        except Exception:
            size = 100
        offset = expected - 1 - count()      # 새 사진부터 내려오므로, 남은 것은 이 순번 아래에 있다
        empty = 0
        while offset >= 0 and count() < expected and empty < 3 and not self._stop_list:
            try:
                page = self._call(lambda: list(fetch(offset, direction, size)))
            except SourceStopped:
                raise
            except Exception:
                return
            if not page:
                return
            before = count()
            for asset in page:
                take(asset)
            empty = empty + 1 if count() == before else 0
            offset -= len(page)

    def _tick(self, done: int, total: int) -> None:
        if self.progress is not None:
            try:
                self.progress(done, total)
            except Exception:
                pass

    def _asset(self, key: str) -> Any:
        with self._lock:
            asset = self._assets.get(key)
        if asset is None:
            try:
                asset = self._call(lambda: self.photos().all.get(key))
            except SourceError:
                raise
            except Exception as exc:
                raise SourceError(explain(exc))
            if asset is None:
                raise SourceError("iCloud에서 이 사진을 찾을 수 없습니다. (다른 기기에서 지웠을 수 있습니다)")
            with self._lock:
                self._assets[key] = asset
        return asset

    # ---------- 이미지 ----------
    def open_image(self, key: str, max_side: int) -> Tuple[Image.Image, Dict[str, Any]]:
        asset = self._asset(key)
        try:
            versions = dict(asset.versions or {})
        except Exception:
            versions = {}
        name = str(getattr(asset, "filename", "") or key)
        ext = os.path.splitext(name)[1].lower()
        reason = ""
        for version in VERSIONS:
            meta = versions.get(version)
            if not meta:
                continue
            if version == "original" and (int(meta.get("size") or 0) > _ORIGINAL_LIMIT or ext not in imaging.IMAGE_EXTS):
                continue
            try:
                data = self._call(lambda: asset.download(version))
            except SourceError:
                raise
            except Exception as exc:
                reason = explain(exc)
                continue
            if not data:
                continue
            try:
                image, info = imaging.open_image(data, max_side)
            except Exception as exc:
                reason = "받은 이미지를 열 수 없습니다 (%s)" % type(exc).__name__
                continue
            width, height = (tuple(getattr(asset, "dimensions", ()) or ()) + (None, None))[:2]
            if version != "original":
                # 줄인 이미지에는 원본 정보가 없으므로 iCloud가 알려 준 값을 쓴다
                if width and height:
                    info["width"], info["height"] = int(width), int(height)
                info["format"] = {".jpg": "JPEG", ".jpeg": "JPEG", ".heic": "HEIC", ".heif": "HEIC", ".png": "PNG"}.get(ext, ext.strip(".").upper())
            info["name"] = name
            info["size"] = int(getattr(asset, "size", 0) or 0)
            info["taken"] = _stamp(getattr(asset, "asset_date", None)) or info.get("taken")
            info["way"] = version
            wanted = min(max_side, max(int(width or 0), int(height or 0)) or max_side)
            info["lowres"] = version.startswith("thumb") and max(image.size) < wanted * 0.6
            return image, info
        raise SourceError("iCloud에서 이 사진의 이미지를 받지 못했습니다." + (" " + reason if reason else ""))

    # ---------- 삭제 ('최근 삭제된 항목'으로) ----------
    def delete(self, entries: Iterable[Tuple[str, List[str]]]) -> Dict[str, Any]:
        deleted: List[str] = []
        failed: Dict[str, str] = {}
        stopped = ""
        entries = list(entries)
        for number, (key, _) in enumerate(entries, 1):
            self._tick(number - 1, len(entries))
            if stopped:
                failed[key] = stopped
                continue
            try:
                asset = self._asset(key)
                if not _personal(asset):
                    failed[key] = "공유 보관함의 사진이라 건드리지 않았습니다."
                    continue
                ok = bool(self._call(asset.delete))
            except SourceStopped as exc:
                stopped = str(exc)
                failed[key] = stopped
                continue
            except SourceError as exc:
                failed[key] = str(exc)
                continue
            except Exception as exc:
                failed[key] = explain(exc)
                continue
            if ok:
                deleted.append(key)
                with self._lock:
                    self._assets.pop(key, None)
            else:
                failed[key] = "iCloud가 받아들이지 않았습니다. ‘연도 선택 · 다시 스캔’을 한 뒤 다시 시도해 주세요."
        note = ""
        if deleted:
            note = "iCloud 사진의 ‘최근 삭제된 항목’으로 옮겼습니다. 30일 안에는 아이폰의 사진 앱이나 icloud.com 에서 되살릴 수 있습니다."
        return {"deleted": deleted, "failed": failed, "sidecars": 0, "note": note}

    # ---------- 분류: 앨범에 넣기 ----------
    def add_to_albums(self, mapping: Dict[str, List[str]]) -> Dict[str, Any]:
        """{앨범 이름: [사진 key...]} 대로 앨범을 만들고(없으면) 사진을 넣는다."""
        done: Dict[str, int] = {}
        failed: Dict[str, str] = {}
        service = self.photos()
        total = sum(len(keys) for keys in mapping.values())
        handled = 0
        for title, keys in mapping.items():
            if not keys:
                continue
            count = 0
            start = handled
            handled += len(keys)
            try:
                album = self._call(lambda: service.albums.find(title))
                if album is None:
                    album = self._call(lambda: service.create_album(title))
                if album is None:
                    raise SourceError("앨범을 만들지 못했습니다.")
                for number, key in enumerate(keys):
                    self._tick(start + number, total)
                    asset = self._asset(key)
                    if self._call(lambda: album.add_photo(asset)):
                        count += 1
                if count < len(keys):
                    failed[title] = "%d장은 넣지 못했습니다. (이미 들어 있는 사진일 수 있습니다)" % (len(keys) - count)
            except Exception as exc:
                failed[title] = explain(exc)
            if count:
                done[title] = count
        return {"albums": done, "failed": failed}

    # ---------- 로그아웃 ----------
    def sign_out(self) -> None:
        """Apple에서 로그아웃하고 이 컴퓨터에 남은 로그인 상태를 지운다."""
        try:
            self.api.logout()
        except Exception:
            pass
        forget(self.apple_id)
