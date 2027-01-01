"""사진 앱(PhotoKit) 연동 코드의 흐름 검사.

실제 PhotoKit은 macOS에서만 동작하므로, 여기서는 같은 이름의 가짜 모듈을 끼워 넣어
우리 쪽 코드의 흐름(목록 → 분석 → 삭제 → 앨범)이 맞는지만 확인한다.
실제 맥에서의 동작은  ./run.sh doctor  로 확인한다.
"""
import importlib.abc
import importlib.machinery
import io
import sys
import threading
import time
import types
from contextlib import contextmanager

import pytest

from conftest import make_photo


class FakeDate:
    def __init__(self, ts):
        self.ts = ts

    def timeIntervalSince1970(self):
        return self.ts


class FakeAsset:
    def __init__(self, ident, ts, image, subtypes=0, favorite=False, burst=None):
        self.ident, self.ts, self.image, self.subtypes, self.favorite, self.burst = ident, ts, image, subtypes, favorite, burst

    def localIdentifier(self):
        return self.ident

    def creationDate(self):
        return FakeDate(self.ts)

    def modificationDate(self):
        return FakeDate(self.ts + 5)

    def pixelWidth(self):
        return self.image.size[0]

    def pixelHeight(self):
        return self.image.size[1]

    def mediaSubtypes(self):
        return self.subtypes

    def isFavorite(self):
        return self.favorite

    def burstIdentifier(self):
        return self.burst


class FakeList:
    def __init__(self, items):
        self.items = list(items)

    def count(self):
        return len(self.items)

    def objectAtIndex_(self, index):
        return self.items[index]


class FakeAlbum:
    def __init__(self, title):
        self.title, self.assets = title, []

    def localizedTitle(self):
        return self.title


class World:
    def __init__(self):
        self.assets = {}
        self.albums = []
        self.selfies = []
        self.status = 0          # 0 = 아직 묻지 않음
        self.allow_delete = True
        self.deleted = []
        # 사진 앱이 이미지 요청에 어떻게 답할지 (ok / small / nil / cloud / error / silent)
        self.image = "ok"        # 크기를 맞춘 이미지, 동기 요청
        self.data = "ok"         # 원본 파일 데이터 (ok / nil / cloud: 원본이 iCloud에만 있다)
        self.download = "ok"     # iCloud에서 원본 받아 오기 (ok / error)
        self.error_code = -1     # "error" 응답에 담을 오류 번호
        self.needs_appkit = False  # 참이면 AppKit을 올리기 전에는 이미지 요청이 빈 응답으로 끝난다
        self.appkit_loaded = False
        self.async_ = "ok"       # 크기를 맞춘 이미지, 비동기 요청 (주 스레드 실행 루프로 답이 온다)
        self.thumb = "small"     # 이 맥에 있는 작은 미리보기
        self.small_side = 600
        self.requests = []       # 어떤 요청이 왔는지 순서대로
        self.main_queue = []     # 주 스레드 실행 루프가 처리할 일
        self.pumps = 0
        self.ports = 0
        self.cancelled = 0


def install_fakes(monkeypatch, world):
    class Options:
        def __init__(self):
            self.values = {}

        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

        def __getattr__(self, name):
            if name.startswith("set"):
                return lambda value: self.values.__setitem__(name, value)
            raise AttributeError(name)

    class PHPhotoLibrary:
        @staticmethod
        def authorizationStatusForAccessLevel_(level):
            return world.status

        @staticmethod
        def requestAuthorizationForAccessLevel_handler_(level, handler):
            world.status = 3
            handler(3)

        @staticmethod
        def sharedPhotoLibrary():
            return PHPhotoLibrary()

        def performChangesAndWait_error_(self, changes, error):
            world.pending = []
            changes()
            if any(kind == "delete" for kind, _ in world.pending) and not world.allow_delete:
                return False, None        # 사용자가 macOS 확인 창에서 취소
            for kind, payload in world.pending:
                if kind == "delete":
                    for asset in payload:
                        world.assets.pop(asset.ident, None)
                        world.deleted.append(asset.ident)
                elif kind == "create":
                    world.albums.append(payload)
            return True, None

    class PHAsset:
        @staticmethod
        def fetchAssetsWithMediaType_options_(media_type, options):
            return FakeList(sorted(world.assets.values(), key=lambda a: a.ts))

        @staticmethod
        def fetchAssetsWithLocalIdentifiers_options_(identifiers, options):
            return FakeList([world.assets[i] for i in identifiers if i in world.assets])

        @staticmethod
        def fetchAssetsInAssetCollection_options_(collection, options):
            return FakeList(collection.assets)

    class PHAssetCollection:
        @staticmethod
        def fetchAssetCollectionsWithType_subtype_options_(kind, subtype, options):
            if kind == 2:  # 스마트 앨범(셀카)
                album = FakeAlbum("Selfies")
                album.assets = [world.assets[i] for i in world.selfies if i in world.assets]
                return FakeList([album])
            return FakeList(world.albums)

    class ChangeRequest:
        def __init__(self, album):
            self.album = album

        def addAssets_(self, assets):
            self.album.assets.extend(assets.items)

    class PHAssetCollectionChangeRequest:
        @staticmethod
        def creationRequestForAssetCollectionWithTitle_(title):
            album = FakeAlbum(title)
            world.pending.append(("create", album))
            return ChangeRequest(album)

        @staticmethod
        def changeRequestForAssetCollection_(album):
            return ChangeRequest(album)

    class PHAssetChangeRequest:
        @staticmethod
        def deleteAssets_(assets):
            world.pending.append(("delete", list(assets.items)))

    class NSImage:
        def __init__(self, image, size):
            self.image, self.size = image.copy(), size

        def TIFFRepresentation(self):
            self.image.thumbnail((int(self.size[0]), int(self.size[1])))
            buf = io.BytesIO()
            self.image.save(buf, "TIFF")
            return buf.getvalue()

    class FakeError:
        def __init__(self, number):
            self.number = number

        def domain(self):
            return "PHPhotosErrorDomain"

        def code(self):
            return self.number

        def localizedDescription(self):
            return "The operation couldn’t be completed. (PHPhotosErrorDomain error %d.)" % self.number

    def reply(kind, asset, size):
        if world.needs_appkit and not world.appkit_loaded and kind != "silent":
            return None, {"PHImageResultRequestIDKey": 7}       # NSImage 를 만들 수 없으면 오류도 없이 빈 응답
        if kind == "ok":
            return NSImage(asset.image, size), {}
        if kind == "small":
            return NSImage(asset.image, (world.small_side, world.small_side)), {"PHImageResultIsDegradedKey": 1}
        if kind == "cloud":
            return None, {"PHImageResultIsInCloudKey": 1}
        if kind == "error":
            return None, {"PHImageErrorKey": FakeError(world.error_code)}
        if kind == "nil":
            return None, {}
        return None  # silent: 아무 답도 하지 않는다

    class Manager:
        def requestImageForAsset_targetSize_contentMode_options_resultHandler_(self, asset, size, mode, options, handler):
            sync = bool(options.values.get("setSynchronous_"))
            fast = options.values.get("setDeliveryMode_") == 2
            way = "thumb" if fast else ("image" if sync else "async")
            world.requests.append(way)
            answer = reply({"thumb": world.thumb, "image": world.image, "async": world.async_}[way], asset, size)
            if answer is None:
                return 7
            if sync:
                handler(*answer)
            else:  # 비동기 요청의 답은 주 스레드 실행 루프로 온다
                world.main_queue.append(lambda: handler(*answer))
            return 7

        def requestImageDataAndOrientationForAsset_options_resultHandler_(self, asset, options, handler):
            network = bool(options.values.get("setNetworkAccessAllowed_"))
            world.requests.append("download" if network else "data")
            if world.data == "ok" or (world.data == "cloud" and network and world.download == "ok"):
                buf = io.BytesIO()
                asset.image.save(buf, "JPEG", quality=95)
                handler(buf.getvalue(), "public.jpeg", 1, {})
            elif world.data == "cloud":   # 실제 맥에서 본 응답: 네트워크를 쓰지 않으면 3164, 받다가 실패하면 3169
                handler(None, None, 0, {"PHImageErrorKey": FakeError(3169 if network else 3164)})
            else:
                handler(None, None, 0, {})

        def cancelImageRequest_(self, request):
            world.cancelled += 1

    class PHImageManager:
        @staticmethod
        def defaultManager():
            return Manager()

    class Resource:
        def __init__(self, asset):
            self.asset = asset

        def originalFilename(self):
            return "IMG_%s.HEIC" % self.asset.ident[:4]

        def valueForKey_(self, key):
            return 1234567 if key == "fileSize" else None

    class PHAssetResource:
        @staticmethod
        def assetResourcesForAsset_(asset):
            return FakeList([Resource(asset)])

    photos = types.ModuleType("Photos")
    for cls in (PHPhotoLibrary, PHAsset, PHAssetCollection, PHAssetCollectionChangeRequest, PHAssetChangeRequest, PHImageManager, PHAssetResource):
        setattr(photos, cls.__name__, cls)
    photos.PHFetchOptions = Options
    photos.PHImageRequestOptions = Options

    foundation = types.ModuleType("Foundation")
    foundation.NSSortDescriptor = types.SimpleNamespace(sortDescriptorWithKey_ascending_=lambda key, asc: (key, asc))
    foundation.NSMakeSize = lambda w, h: (w, h)

    class RunLoop:
        def runMode_beforeDate_(self, mode, date):
            world.pumps += 1
            while world.main_queue:
                world.main_queue.pop(0)()
            time.sleep(0.002)
            return True

        def addPort_forMode_(self, port, mode):
            world.ports += 1

    foundation.NSRunLoop = types.SimpleNamespace(currentRunLoop=lambda: RunLoop())
    foundation.NSDate = types.SimpleNamespace(dateWithTimeIntervalSinceNow_=lambda seconds: seconds)
    foundation.NSDefaultRunLoopMode = "kCFRunLoopDefaultMode"
    foundation.NSMachPort = types.SimpleNamespace(port=lambda: object())

    objc = types.ModuleType("objc")

    @contextmanager
    def autorelease_pool():
        yield

    objc.autorelease_pool = autorelease_pool

    def lookUpClass(name):
        if name == "NSImage" and world.needs_appkit and not world.appkit_loaded:
            raise LookupError(name)
        return object

    objc.lookUpClass = lookUpClass

    class AppKitFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        """`import AppKit` 을 흉내 낸다: 올리는 순간부터 NSImage 를 쓸 수 있게 된다."""

        def find_spec(self, name, path=None, target=None):
            if name == "AppKit" and world.needs_appkit:
                return importlib.machinery.ModuleSpec(name, self)
            return None

        def create_module(self, spec):
            return None

        def exec_module(self, module):
            world.appkit_loaded = True

    monkeypatch.setattr(sys, "meta_path", [AppKitFinder()] + list(sys.meta_path))
    monkeypatch.setitem(sys.modules, "Photos", photos)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    monkeypatch.setitem(sys.modules, "objc", objc)
    monkeypatch.setattr(sys, "platform", "darwin")


@pytest.fixture()
def world(tmp_path, monkeypatch):
    from PIL import Image, ImageFilter

    import gallery_cleaner.sources.photos as photos_module

    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(photos_module.DOWNLOAD_ENV, raising=False)
    monkeypatch.setattr(photos_module, "_appkit", None)        # AppKit을 올렸는지 기억해 둔 것을 지운다
    w = World()
    t0 = 1_700_000_000.0
    shot = make_photo(7, (1300, 1000))
    w.assets["AAAA-1/L0/001"] = FakeAsset("AAAA-1/L0/001", t0, make_photo(1), favorite=True)
    w.assets["BBBB-2/L0/001"] = FakeAsset("BBBB-2/L0/001", t0 + 4000, make_photo(2).filter(ImageFilter.GaussianBlur(9)))
    w.assets["CCCC-3/L0/001"] = FakeAsset("CCCC-3/L0/001", t0 + 8000, shot.crop((0, 0, 1200, 900)))
    w.assets["DDDD-4/L0/001"] = FakeAsset("DDDD-4/L0/001", t0 + 8002, shot.crop((10, 8, 1210, 908)))
    w.assets["EEEE-5/L0/001"] = FakeAsset("EEEE-5/L0/001", t0 + 9000, Image.new("RGB", (1170, 2532), (250, 250, 250)), subtypes=1 << 2)
    w.assets["FFFF-6/L0/001"] = FakeAsset("FFFF-6/L0/001", t0 + 9500, make_photo(3), subtypes=1 << 3)
    w.selfies = ["FFFF-6/L0/001"]
    install_fakes(monkeypatch, w)
    yield w
    sys.modules.pop("AppKit", None)


def open_and_scan():
    from gallery_cleaner import paths
    from gallery_cleaner.library import Library
    from gallery_cleaner.scanner import Scanner
    from gallery_cleaner.sources.photos import PhotosSource

    source = PhotosSource()
    library = Library(paths.source_dir(source.id))
    scanner = Scanner()
    scanner.start(library, source, use_ai=False)
    scanner.join(120)
    assert scanner.snapshot()["state"] == "done", scanner.snapshot()
    return source, library


def test_photos_flow_list_analyze_delete(world):
    from gallery_cleaner import actions
    from gallery_cleaner.sources import photos

    assert photos.available() == (True, "")
    source, library = open_and_scan()
    assert world.status == 3                                   # 권한을 요청해서 받았다
    by_key = {it.key: it for it in library.alive()}
    assert len(by_key) == 6
    assert by_key["AAAA-1/L0/001"].favorite and by_key["AAAA-1/L0/001"].name == "IMG_AAAA.HEIC"
    assert by_key["AAAA-1/L0/001"].size == 1234567 and by_key["AAAA-1/L0/001"].taken == 1_700_000_000.0
    assert library.category(by_key["EEEE-5/L0/001"]) == "screenshot"
    assert library.category(by_key["FFFF-6/L0/001"]) == "selfie" and by_key["FFFF-6/L0/001"].live
    assert library.reasons(by_key["BBBB-2/L0/001"]) == ("blur",)
    assert library.reasons(by_key["EEEE-5/L0/001"]) == ()      # 흰 스크린샷은 잘못 찍힌 사진이 아니다
    assert [sorted(g["members"]) for g in library.groups] == [sorted([by_key["CCCC-3/L0/001"].id, by_key["DDDD-4/L0/001"].id])]

    library.resolve_group(library.groups[0]["id"], "keep", [by_key["CCCC-3/L0/001"].id])
    world.allow_delete = False                                 # macOS 확인 창에서 '취소'
    result = actions.apply_delete(library, source)
    assert result["deleted"] == 0 and result["failed_count"] == 2 and len(world.assets) == 6
    assert len(library.to_delete()) == 2                       # 취소하면 아무것도 바뀌지 않는다

    world.allow_delete = True
    result = actions.apply_delete(library, source)
    assert result["deleted"] == 2 and result["failed_count"] == 0
    assert sorted(world.deleted) == ["BBBB-2/L0/001", "DDDD-4/L0/001"]
    assert len(library.alive()) == 4 and library.groups == []


def test_photos_albums(world):
    from gallery_cleaner import actions

    source, library = open_and_scan()
    collected = actions.collect_delete_album(library, source)
    assert collected["added"] == 1 and collected["failed"] == ""
    assert [a.title for a in world.albums] == ["정리 · 삭제 후보"] and len(world.assets) == 6

    result = actions.apply_classify_photos(library, source, ["screenshot", "selfie"])
    assert result["total"] == 2 and result["failed_count"] == 0
    titles = {a.title: len(a.assets) for a in world.albums}
    assert titles["정리 · 스크린샷"] == 1 and titles["정리 · 셀카"] == 1
    actions.apply_classify_photos(library, source, ["screenshot"])   # 같은 앨범이 있으면 새로 만들지 않는다
    assert [a.title for a in world.albums].count("정리 · 스크린샷") == 1


def test_photos_period_albums(world):
    from gallery_cleaner import actions, periods

    source, library = open_and_scan()
    library.set_classify(scheme="period", unit="year")
    plan = actions.classify_plan(library)
    result = actions.apply_classify_photos(library, source, list(plan))
    assert result["total"] == 5 and result["failed_count"] == 0      # 흐린 사진 1장은 삭제 예정이라 제외
    assert {a.title: len(a.assets) for a in world.albums} == {"정리 · 2023년": 5}

    first, last = periods.to_date(1_700_000_000.0), periods.to_date(1_700_009_500.0)
    library.set_classify(scheme="period_content", unit="year", custom=[
        {"name": "가을 소풍", "start": first.isoformat(), "end": last.isoformat()}])
    plan = actions.classify_plan(library)
    result = actions.apply_classify_photos(library, source, [b for b in plan if b.endswith("|screenshot") or b.endswith("|selfie")])
    assert result["total"] == 2
    titles = {a.title: len(a.assets) for a in world.albums}
    assert titles["정리 · 가을 소풍 · 스크린샷"] == 1 and titles["정리 · 가을 소풍 · 셀카"] == 1 and len(titles) == 3


def test_photos_permission_denied(world, monkeypatch):
    from gallery_cleaner.sources.base import SourceError
    from gallery_cleaner.sources.photos import PhotosSource

    world.status = 2                                           # 거부됨
    with pytest.raises(SourceError):
        PhotosSource()


# ---------- 사진 불러오기: 한 방법이 안 되면 다음 방법으로 ----------

@contextmanager
def fake_main_loop(world, monkeypatch):
    """주 스레드가 실행 루프를 돌고 있는 것처럼 꾸민다 (다른 스레드가 대신 일을 처리)."""
    from gallery_cleaner import mainloop

    stop = threading.Event()

    def spin():
        while not stop.is_set():
            while world.main_queue:
                world.main_queue.pop(0)()
            time.sleep(0.002)

    thread = threading.Thread(target=spin, daemon=True)
    thread.start()
    mainloop._running.set()
    try:
        yield
    finally:
        mainloop._running.clear()
        stop.set()
        thread.join(2)


def test_photos_uses_original_data_when_sized_image_fails(world):
    """맥에서 실제로 겪은 상황: 크기를 맞춘 이미지 요청이 오류도 없이 빈 응답으로 돌아온다."""
    world.image = "nil"
    source, library = open_and_scan()
    items = library.alive()
    assert len(items) == 6 and not [it for it in items if it.err]
    assert source._prefer == "data"
    # 실패한 뒤로는 통하는 방법부터 쓴다 (동시에 읽는 스레드 수만큼은 처음에 한 번씩 시도한다)
    assert 1 <= world.requests.count("image") <= source.workers and world.requests.count("data") == 6
    by_key = {it.key: it for it in items}
    assert library.reasons(by_key["BBBB-2/L0/001"]) == ("blur",)   # 원본으로 분석했으니 흐림 판정도 그대로
    assert not by_key["AAAA-1/L0/001"].q.get("lowres")


def test_photos_downloads_from_icloud_through_main_loop(world, monkeypatch):
    world.image = world.data = "cloud"                         # 이 맥에는 작은 미리보기뿐
    with fake_main_loop(world, monkeypatch):
        source, library = open_and_scan()
    items = library.alive()
    assert len(items) == 6 and not [it for it in items if it.err]
    assert source._prefer == "async" and "thumb" not in world.requests
    assert not any(it.q.get("lowres") for it in items)


def test_photos_small_preview_only(world):
    """큰 이미지를 얻을 길이 없으면 작은 미리보기로 분석하되, 흐림 판정은 하지 않는다."""
    world.image = world.data = "cloud"
    from gallery_cleaner.scanner import Scanner
    from gallery_cleaner.sources.photos import PhotosSource
    from gallery_cleaner import paths
    from gallery_cleaner.library import Library

    source = PhotosSource()
    library = Library(paths.source_dir(source.id))
    scanner = Scanner()
    scanner.start(library, source, use_ai=False)
    scanner.join(120)
    snap = scanner.snapshot()
    assert snap["state"] == "done" and snap["failed"] == 0
    assert "작은 미리보기" in snap["warning"] and "6장" in snap["warning"]
    by_key = {it.key: it for it in library.alive()}
    blurred = by_key["BBBB-2/L0/001"]
    assert blurred.q["lowres"] == 1 and blurred.q["scale"] == 600
    assert library.reasons(blurred) == ()                      # 600픽셀 미리보기로는 흐린지 알 수 없다
    assert "async" not in world.requests                       # 실행 루프가 없으면 비동기 요청은 하지 않는다
    assert all(it.q.get("lowres") == 1 for it in by_key.values())


def test_photos_reports_why_nothing_worked(world):
    from gallery_cleaner.scanner import Scanner
    from gallery_cleaner.sources.base import SourceError
    from gallery_cleaner.sources.photos import PhotosSource

    world.image, world.data, world.async_, world.thumb = "cloud", "cloud", "silent", "nil"
    source = PhotosSource()
    source.list()
    import gallery_cleaner.sources.photos as photos
    old = photos.ASYNC_TIMEOUT
    photos.ASYNC_TIMEOUT = 0.05
    try:
        with pytest.raises(SourceError) as failure:
            source.open_image("AAAA-1/L0/001", 1024)           # 주 스레드에서 부르면 실행 루프를 직접 돌리며 기다린다
    finally:
        photos.ASYNC_TIMEOUT = old
    message = str(failure.value)
    assert "iCloud에만 있는 사진" in message and "시간 초과" in message and "빈 응답" in message
    assert world.requests == ["image", "data", "async", "thumb"] and world.cancelled == 1 and world.pumps > 0
    assert len(message) < 300

    world.image, world.data, world.thumb = "error", "nil", "nil"
    world.async_ = "nil"
    with pytest.raises(SourceError) as failure:
        source.open_image("AAAA-1/L0/001", 1024)
    assert "PHPhotosErrorDomain -1" in str(failure.value) and "오류를 돌려주었습니다" in str(failure.value)

    world.error_code = 3169                                      # 뜻을 아는 오류 번호는 풀어서 보여 준다
    with pytest.raises(SourceError) as failure:
        source.open_image("AAAA-1/L0/001", 1024)
    assert "네트워크 오류 (오류 3169)" in str(failure.value)

    world.image = world.async_ = world.thumb = "silent"
    world.data = "nil"
    photos.ASYNC_TIMEOUT = 0.05
    try:
        with pytest.raises(SourceError) as failure:
            source.open_image("AAAA-1/L0/001", 1024)
    finally:
        photos.ASYNC_TIMEOUT = old
    assert "응답 없음" in str(failure.value)

    scanner = Scanner()
    scanner._note_problems(source, 40, 30, 0)
    assert "40장 중 30장" in scanner.snapshot()["warning"] and "./run.sh doctor" in scanner.snapshot()["warning"]
    quiet = Scanner()
    quiet._note_problems(source, 40, 3, 0)
    assert quiet.snapshot()["warning"] == ""


def test_photos_stops_waiting_for_icloud_after_repeated_timeouts(world, monkeypatch):
    import gallery_cleaner.sources.photos as photos
    from gallery_cleaner.sources.base import SourceError

    world.image = world.data = "cloud"
    world.async_, world.thumb = "silent", "nil"
    monkeypatch.setattr(photos, "ASYNC_TIMEOUT", 0.03)
    source = photos.PhotosSource()
    source.list()
    for _ in range(photos._ASYNC_GIVE_UP + 2):
        with pytest.raises(SourceError):
            source.open_image("AAAA-1/L0/001", 1024)
    assert world.requests.count("async") == photos._ASYNC_GIVE_UP and source._async_off
    assert world.cancelled == photos._ASYNC_GIVE_UP


def test_photos_diagnose_and_doctor_check(world, capsys):
    from gallery_cleaner.__main__ import _check_photo_loading
    from gallery_cleaner.sources.photos import PhotosSource

    world.image = "nil"
    source = PhotosSource()
    entries = source.list()
    rows = source.diagnose("AAAA-1/L0/001")
    assert [(r["way"], r["ok"]) for r in rows] == [
        ("image", False), ("data", True), ("async", True), ("thumb", True), ("download", False)]
    assert rows[0]["note"] == "빈 응답" and rows[1]["size"] == (1024, 768)
    assert rows[4]["skipped"] and rows[4]["note"] == "필요 없음" and "download" not in world.requests

    assert _check_photo_loading(source, entries) == "ok"
    out = capsys.readouterr().out
    assert "[실패] 크기를 맞춘 이미지" in out and "[OK]   이 맥에 있는 원본 파일" in out
    assert "[생략] iCloud에서 원본 받아 오기" in out
    assert "요약: 크기를 맞춘 이미지 0/5, 이 맥에 있는 원본 파일 5/5" in out and "iCloud에서 원본 받아 오기 0/0" in out
    assert "모두 불러왔습니다" in out and "./run.sh --photos 로 실행하면 됩니다." in out

    world.data, world.async_, world.thumb = "nil", "nil", "nil"
    assert _check_photo_loading(source, entries) == "problem"
    out = capsys.readouterr().out
    assert "어떤 방법으로도 불러오지 못했습니다" in out and "출력 전체를 알려 주시면" in out

    # doctor 는 앱과 같은 조건(다른 스레드에서 읽고, 주 스레드는 실행 루프)으로 점검한다
    from gallery_cleaner import mainloop
    from gallery_cleaner.__main__ import _like_the_app

    world.image = world.data = "cloud"
    world.async_, world.thumb = "ok", "small"
    seen = {}

    def work():
        seen["thread"] = threading.current_thread()
        seen["loop"] = mainloop.is_running()
        return [(r["way"], r["ok"]) for r in source.diagnose("AAAA-1/L0/001")]

    assert _like_the_app(work) == [("image", False), ("data", False), ("async", True), ("thumb", True), ("download", False)]
    assert seen["thread"] is not threading.main_thread() and seen["loop"] and not mainloop.is_running()
    with pytest.raises(ZeroDivisionError):
        _like_the_app(lambda: 1 / 0)


# ---------- 주 스레드 실행 루프 ----------

def test_main_loop_runs_until_interrupted(world, monkeypatch):
    from gallery_cleaner import mainloop

    assert mainloop.available() and not mainloop.is_running()
    seen = []

    def stop_after_three():
        seen.append(mainloop.is_running())
        if len(seen) == 3:
            raise KeyboardInterrupt
        world.main_queue.append(stop_after_three)

    world.main_queue.append(stop_after_three)
    with pytest.raises(KeyboardInterrupt):
        mainloop.run()
    assert seen == [True, True, True] and not mainloop.is_running() and world.ports == 1

    done = threading.Event()
    world.main_queue.append(done.set)
    assert mainloop.wait(done, 2.0) is True                   # 주 스레드에서는 실행 루프를 돌리며 기다린다
    assert mainloop.wait(threading.Event(), 0.05) is False

    result = []
    worker = threading.Thread(target=lambda: result.append((mainloop.can_wait(), mainloop.wait(threading.Event(), 5.0))))
    worker.start()
    worker.join(2)
    assert result == [(False, False)]                          # 실행 루프가 없으면 다른 스레드는 기다리지 않는다


def test_serve_moves_http_server_off_the_main_thread(world, monkeypatch, capsys):
    from gallery_cleaner import mainloop
    from gallery_cleaner.__main__ import _serve

    class FakeServer:
        def __init__(self):
            self.stop = threading.Event()
            self.thread = None
            self.calls = []

        def serve_forever(self):
            self.thread = threading.current_thread()
            self.stop.wait(5)

        def shutdown(self):
            self.calls.append("shutdown")
            self.stop.set()

        def server_close(self):
            self.calls.append("close")

    server = FakeServer()

    def interrupt():
        if server.thread is None:                              # 서버 스레드가 뜰 때까지 기다린다
            world.main_queue.append(interrupt)
            return
        raise KeyboardInterrupt

    world.main_queue.append(interrupt)
    _serve(server)
    assert server.thread is not None and server.thread is not threading.main_thread()
    assert server.calls == ["shutdown", "close"] and "종료합니다" in capsys.readouterr().out

    monkeypatch.setattr(mainloop, "available", lambda: False)   # macOS가 아니면 예전처럼 주 스레드에서 서버를 돈다
    plain = FakeServer()
    plain.stop.set()
    _serve(plain)
    assert plain.thread is threading.main_thread() and plain.calls == ["close"]


# ---------- 실제 맥에서 본 상황: 이미지 요청은 전부 빈 응답, 원본은 iCloud에만 있다 ----------

def test_photos_loads_appkit_so_images_can_be_made(world):
    """AppKit이 올라와 있지 않으면 사진 앱이 NSImage 를 만들지 못한다고 보고, 먼저 올린다."""
    from gallery_cleaner.sources import photos

    world.needs_appkit = True
    world.data = "cloud"                                        # 원본은 iCloud에만 있다
    source, library = open_and_scan()
    assert source.appkit == {"before": False, "loaded": True, "error": "", "after": True}
    items = library.alive()
    assert len(items) == 6 and not [it for it in items if it.err]
    assert set(world.requests) == {"image"} and source._prefer == "image"
    assert not any(it.q.get("lowres") for it in items)
    assert photos.load_appkit()["loaded"] and sys.modules.get("AppKit") is not None


def test_photos_survives_without_appkit(world, monkeypatch):
    from gallery_cleaner.sources.photos import PhotosSource

    monkeypatch.setitem(sys.modules, "AppKit", None)            # AppKit 을 올릴 수 없는 환경 (맥에서 돌려도 진짜 AppKit 을 올리지 않게)
    source = PhotosSource()
    assert source.appkit["loaded"] is False and "AppKit" in source.appkit["error"]
    source.list()
    image, info = source.open_image("AAAA-1/L0/001", 1024)
    assert image.size == (1024, 768) and info["way"] == "image"


def test_photos_downloads_originals_only_when_allowed(world, monkeypatch, capsys):
    """이미지 요청이 모두 빈 응답이고 원본이 iCloud에만 있으면, 허락받았을 때만 원본을 받아 온다."""
    from gallery_cleaner.__main__ import _check_photo_loading
    from gallery_cleaner.sources import photos
    from gallery_cleaner.sources.base import SourceError

    world.image = world.async_ = world.thumb = "nil"
    world.data = "cloud"
    source = photos.PhotosSource()
    entries = source.list()
    assert source.download is False
    with pytest.raises(SourceError) as failure:
        source.open_image("AAAA-1/L0/001", 1024)
    assert "iCloud에만 있는 사진" in str(failure.value) and "원본이 iCloud에만 있음 (오류 3164)" in str(failure.value)
    assert "download" not in world.requests                     # 허락 없이는 원본을 받지 않는다

    rows = {r["way"]: r for r in source.diagnose("AAAA-1/L0/001")}
    assert rows["download"]["ok"] and rows["download"]["size"] == (1024, 768)
    assert rows["data"]["note"] == "원본이 iCloud에만 있음 (오류 3164)"
    assert _check_photo_loading(source, entries) == "caution"
    out = capsys.readouterr().out
    assert "iCloud에서 원본을 받아 와야만 읽을 수 있습니다" in out and "./run.sh --photos --download-originals" in out

    monkeypatch.setenv(photos.DOWNLOAD_ENV, "1")                # --download-originals 로 실행한 경우
    world.requests.clear()
    allowed, library = open_and_scan()
    assert allowed.download is True and allowed._prefer == "download"
    items = library.alive()
    assert len(items) == 6 and not [it for it in items if it.err] and not any(it.q.get("lowres") for it in items)
    assert world.requests.count("download") == 6
    by_key = {it.key: it for it in items}
    assert library.reasons(by_key["BBBB-2/L0/001"]) == ("blur",)   # 원본으로 분석하므로 흐림 판정도 한다

    world.download = "error"                                    # 받다가 실패하면 그 이유를 알려 준다
    with pytest.raises(SourceError) as failure:
        allowed.open_image("AAAA-1/L0/001", 1024)
    assert "네트워크 오류 (오류 3169)" in str(failure.value)


def test_photos_diagnose_shows_what_photos_sent_back(world):
    from gallery_cleaner.sources.photos import PhotosSource

    world.needs_appkit = True
    source = PhotosSource()
    source.list()
    world.appkit_loaded = False                                 # AppKit을 올려도 소용없는 경우를 가정
    rows = {r["way"]: r for r in source.diagnose("AAAA-1/L0/001")}
    assert rows["image"]["note"] == "빈 응답 [ResultRequestID=7]"  # 사진 앱이 함께 보낸 정보를 그대로 보여 준다
    assert rows["data"]["ok"]
