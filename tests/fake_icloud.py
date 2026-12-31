"""가짜 pyicloud: 실제 Apple 서버 없이 iCloud 계정 로그인 흐름을 시험한다.

pyicloud 2026.12.6 의 이름과 동작(로그인 → 확인 코드 → 사진 목록 → 받기 → 삭제 → 앨범)을 흉내 낸다.
"""
import io
import os
import sys
import time
import types
from datetime import datetime, timezone
from pathlib import Path


class PyiCloudException(Exception):
    pass


class PyiCloudFailedLoginException(PyiCloudException):
    pass


class PyiCloudAccountLockedException(PyiCloudFailedLoginException):
    pass


class PyiCloudAPIResponseException(PyiCloudException):
    pass


class PyiCloudConnectionException(PyiCloudAPIResponseException):
    pass


class PyiCloudServiceNotActivatedException(PyiCloudAPIResponseException):
    pass


class PyiCloudAuthRequiredException(PyiCloudException):
    pass


class PyiCloudTrustedDeviceChallengeRequiredException(PyiCloudAPIResponseException):
    pass


class PhotosServiceException(PyiCloudException):
    pass


class PhotosApiError(PhotosServiceException):
    def __init__(self, message="", status=None):
        super().__init__(message)
        self.status = status


class PhotosAuthError(PhotosServiceException):
    pass


class PhotosRateLimited(PhotosServiceException):
    def __init__(self, message="", retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class Record:
    def __init__(self, fields, zone="PrimarySync"):
        self.fields = fields
        self.zoneID = types.SimpleNamespace(zoneName=zone) if zone else None


def record_field_value(record, name):
    return record.fields.get(name)


class Asset:
    def __init__(self, world, ident, filename, data, when, size=None, dims=None, item_type="image", versions=("original", "medium", "thumb"),
                 favorite=False, burst=None, live=False, zone="PrimarySync"):
        self.world = world
        self.id = ident
        self.filename = filename
        self._data = data            # {"medium": bytes, "thumb": bytes, "original": bytes}
        self.asset_date = datetime.fromtimestamp(when, tz=timezone.utc) if when else datetime(1970, 1, 1, tzinfo=timezone.utc)
        self.created = self.asset_date
        self.added_date = datetime.fromtimestamp((when or 0) + 60, tz=timezone.utc)
        self.size = size if size is not None else len(data.get("original", b"")) or 1000
        self.dimensions = dims or (4032, 3024)
        self.item_type = item_type
        self.is_live_photo = live
        self.asset_record = Record({"isFavorite": 1 if favorite else 0, "burstId": burst}, zone)
        self.versions = {v: {"filename": filename, "url": "https://example.invalid/" + v, "size": len(data.get(v, b"")), "type": "public.jpeg", "width": None, "height": None}
                         for v in versions if v in data}

    def download(self, version="original", **kwargs):
        self.world.requests.append(("download", self.id, version))
        self.world.check()
        if version not in self.versions:
            return None
        return self._data[version]

    def delete(self):
        self.world.requests.append(("delete", self.id))
        self.world.check()
        if self.world.delay:
            time.sleep(self.world.delay)
        if self.id in self.world.refuse_delete:
            return False
        self.world.deleted.append(self.id)
        self.world.assets = [a for a in self.world.assets if a.id != self.id]
        return True


class Album:
    """pyicloud 의 앨범처럼 새 사진부터 한 쪽(page)씩 받는다."""

    _direction = types.SimpleNamespace(value="DESCENDING")

    def __init__(self, world, name, members=None):
        self.world, self.name, self.members = world, name, members

    @property
    def page_size(self):
        return self.world.page_size

    def _list(self):
        return list(self.world.assets) if self.members is None else [a for a in self.world.assets if a.id in self.members]

    def __len__(self):
        self.world.requests.append(("len", self.name))
        return len(self._list())

    def _get_photos_at(self, index, direction, page_size):
        """순번 index 부터 아래로 page_size 장. (순번은 오래된 사진이 0)"""
        self.world.requests.append(("page", self.name, index))
        self.world.check()
        if self.world.page_delay:
            time.sleep(self.world.page_delay)
        rows = self._list()
        start = len(rows) - 1 - index
        if self.world.truncate_list is not None and start >= self.world.truncate_list:
            return
        page = rows[max(0, start):start + page_size]
        if self.world.truncate_list is not None:
            page = page[:max(0, self.world.truncate_list - start)]
        if self.world.short_page and self.world.short_page[0] == start:
            page = page[:self.world.short_page[1]]      # Apple이 이번에만 적게 돌려준다
            self.world.short_page = None
        for row in page:
            yield row

    def __iter__(self):
        # 실제 라이브러리와 같은 방식: 받은 수가 절반보다 적으면 끝이라고 보고 멈춘다
        offset = len(self) - 1
        seen = set()
        while True:
            count = 0
            for row in self._get_photos_at(offset, self._direction, self.page_size):
                count += 1
                if row.id not in seen:
                    seen.add(row.id)
                    yield row
            if count < max(1, self.page_size // 2):
                break
            offset -= count

    def get(self, key):
        self.world.requests.append(("get", key))
        return next((a for a in self._list() if a.id == key), None)

    def add_photo(self, asset):
        self.world.requests.append(("add", self.name, asset.id))
        self.world.check()
        if asset.id in self.members:
            return False
        self.members.append(asset.id)
        return True


class Albums:
    def __init__(self, world):
        self.world = world

    def find(self, name):
        return self.world.albums.get(name)


class Photos:
    def __init__(self, world):
        self.world = world
        self.all = Album(world, "Library")
        self.albums = Albums(world)

    def create_album(self, name, album_type=None):
        self.world.requests.append(("create_album", name))
        album = Album(self.world, name, [])
        self.world.albums[name] = album
        return album


class World:
    """가짜 Apple 쪽 상태."""

    def __init__(self):
        self.accounts = {}          # apple_id → password
        self.code = "123456"
        self.two_factor = True
        self.method = "trusted_device"
        self.assets = []
        self.albums = {}
        self.deleted = []
        self.refuse_delete = set()
        self.requests = []
        self.code_requests = 0
        self.truncate_list = None   # 목록을 이만큼만 돌려준다 (끝까지 오지 않는 경우)
        self.short_page = None      # (시작 위치, 장수): 그 위치의 요청 한 번만 적게 돌려준다
        self.page_size = 100
        self.delay = 0.0            # 삭제 한 번에 걸리는 시간 (진행 표시를 눈으로 볼 때)
        self.page_delay = 0.0       # 목록 한 쪽을 받는 데 걸리는 시간
        self.fail_next = []         # 다음 요청들에서 차례로 던질 오류
        self.fail_always = None     # 모든 요청에서 던질 오류 (로그인 만료 등)
        self.photos_error = None    # api.photos 에서 던질 오류
        self.trusted = set()        # 믿는 기기로 등록된 계정
        self.logged_out = []
        self.seen_passwords = []    # 테스트가 '비밀번호가 디스크에 남지 않았는지' 확인할 때 쓴다

    def check(self):
        if self.fail_always is not None:
            raise self.fail_always
        if self.fail_next:
            raise self.fail_next.pop(0)

    def add(self, ident, filename, image=None, when=1_700_000_000, **kwargs):
        from PIL import Image

        data = {}
        if image is not None:
            for version, side in (("original", 4032), ("medium", 2048), ("thumb", 512)):
                copy = image.copy()
                copy.thumbnail((side, side))
                buf = io.BytesIO()
                copy.save(buf, "JPEG", quality=88)
                data[version] = buf.getvalue()
        else:
            data = {"original": b"\0" * 2048}
        asset = Asset(self, ident, filename, data, when, **kwargs)
        self.assets.append(asset)
        return asset


WORLD = World()


class PyiCloudService:
    def __init__(self, apple_id, password=None, cookie_directory=None, *args, authenticate=True, **kwargs):
        world = WORLD
        self.apple_id = apple_id
        self.cookie_directory = cookie_directory
        self._authenticated = False
        self.requires_2fa = False
        self.requires_2sa = False
        self.two_factor_delivery_method = world.method
        self._photos = None
        if not authenticate:
            return
        if password is not None:
            world.seen_passwords.append(password)
        if apple_id == "locked@example.com":
            raise PyiCloudAccountLockedException("This Apple Account has been locked")
        if apple_id == "offline@example.com":
            raise PyiCloudConnectionException("Failed to connect")
        if world.accounts.get(apple_id) != password or password is None:
            raise PyiCloudFailedLoginException("Invalid email/password combination.")
        self._authenticated = True
        self._save()                   # 실제 라이브러리는 요청할 때마다 세션 파일을 쓴다 (코드 확인 전에도)
        if world.two_factor and apple_id not in world.trusted:
            self.requires_2fa = True
            world.code_requests += 1   # 실제 라이브러리도 로그인하면서 코드를 요청한다

    def _session_file(self):
        name = "".join(ch for ch in self.apple_id if ch.isalnum() or ch == "_")
        return Path(self.cookie_directory) / (name + ".session")

    def _save(self):
        self._session_file().write_text('{"session_token": "t", "trust_token": "u"}', encoding="utf-8")
        (Path(self.cookie_directory) / (self._session_file().stem + ".cookiejar")).write_text("#LWP-Cookies-2.0\n", encoding="utf-8")

    @property
    def is_trusted_session(self):
        return self.apple_id in WORLD.trusted

    def request_2fa_code(self):
        WORLD.code_requests += 1
        return WORLD.method != "none"

    def validate_2fa_code(self, code):
        if code != WORLD.code:
            if WORLD.method == "trusted_device":
                raise PyiCloudTrustedDeviceChallengeRequiredException("challenge spent")
            return False
        self.requires_2fa = False
        WORLD.trusted.add(self.apple_id)
        self._save()
        return True

    def trust_session(self):
        WORLD.trusted.add(self.apple_id)
        return True

    def get_auth_status(self):
        ok = self._session_file().exists() and self.apple_id in WORLD.trusted
        self._authenticated = ok
        return {"authenticated": ok, "trusted_session": ok, "requires_2fa": False, "requires_2sa": False}

    @property
    def photos(self):
        if WORLD.photos_error is not None:
            raise WORLD.photos_error
        if not self._authenticated:
            raise PyiCloudAuthRequiredException("not signed in")
        if self._photos is None:
            self._photos = Photos(WORLD)
        return self._photos

    def logout(self, **kwargs):
        WORLD.logged_out.append(self.apple_id)
        WORLD.trusted.discard(self.apple_id)
        for path in (self._session_file(), Path(self.cookie_directory) / (self._session_file().stem + ".cookiejar")):
            if path.exists():
                path.unlink()
        return {"remote_logout_confirmed": True, "local_session_cleared": True}


def install(world=None):
    """sys.modules 에 가짜 pyicloud 를 넣는다. 돌려주는 값은 가짜 Apple 쪽 상태."""
    global WORLD
    WORLD = world or World()
    package = types.ModuleType("pyicloud")
    package.PyiCloudService = PyiCloudService
    package.__path__ = []
    services = types.ModuleType("pyicloud.services")
    services.__path__ = []
    photos = types.ModuleType("pyicloud.services.photos")
    photos.__path__ = []
    mappers = types.ModuleType("pyicloud.services.photos.mappers")
    mappers.record_field_value = record_field_value
    for name, module in (("pyicloud", package), ("pyicloud.services", services), ("pyicloud.services.photos", photos), ("pyicloud.services.photos.mappers", mappers)):
        sys.modules[name] = module
    return WORLD


def world_from_folder(folder, apple_id="demo@icloud.com", password="demo-password"):
    """폴더의 사진으로 가짜 iCloud 보관함을 만든다 (브라우저에서 직접 눌러 볼 때 쓴다)."""
    from PIL import Image, ImageOps

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from gallery_cleaner import imaging

    world = World()
    world.accounts[apple_id] = password
    number = 0
    for dirpath, _, filenames in os.walk(folder):
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1].lower()
            path = os.path.join(dirpath, name)
            number += 1
            if ext in imaging.VIDEO_EXTS:
                world.add("V%05d" % number, name, None, os.path.getmtime(path), item_type="movie")
                continue
            if ext not in imaging.IMAGE_EXTS:
                continue
            try:
                with Image.open(path) as im:
                    taken = imaging.read_exif(im)["taken"] or os.path.getmtime(path)
                    picture = ImageOps.exif_transpose(im).convert("RGB")
            except Exception:
                continue
            world.add("A%05d" % number, name, picture, taken, size=os.path.getsize(path), dims=picture.size)
    return world
