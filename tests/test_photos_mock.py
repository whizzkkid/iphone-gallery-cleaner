"""사진 앱(PhotoKit) 연동 코드의 흐름 검사.

실제 PhotoKit은 macOS에서만 동작하므로, 여기서는 같은 이름의 가짜 모듈을 끼워 넣어
우리 쪽 코드의 흐름(목록 → 분석 → 삭제 → 앨범)이 맞는지만 확인한다.
실제 맥에서의 동작은  ./run.sh doctor  로 확인한다.
"""
import io
import sys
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


def install_fakes(monkeypatch, world):
    class Options:
        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

        def __getattr__(self, name):
            if name.startswith("set"):
                return lambda value: None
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

    class Manager:
        def requestImageForAsset_targetSize_contentMode_options_resultHandler_(self, asset, size, mode, options, handler):
            handler(NSImage(asset.image, size), {})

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

    objc = types.ModuleType("objc")

    @contextmanager
    def autorelease_pool():
        yield

    objc.autorelease_pool = autorelease_pool
    monkeypatch.setitem(sys.modules, "Photos", photos)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    monkeypatch.setitem(sys.modules, "objc", objc)
    monkeypatch.setattr(sys, "platform", "darwin")


@pytest.fixture()
def world(tmp_path, monkeypatch):
    from PIL import Image, ImageFilter

    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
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
    return w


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
