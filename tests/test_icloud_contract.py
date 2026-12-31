"""설치된 진짜 pyicloud 가 우리가 쓰는 이름들을 그대로 갖고 있는지 본다 (네트워크는 쓰지 않는다).

pyicloud 가 없으면(파이썬 3.9) 건너뛴다. Apple 서버와의 실제 동작은 여기서 확인할 수 없다.
"""
import base64
import inspect
import io
import time

import pytest
from PIL import Image

pyicloud = pytest.importorskip("pyicloud")

from gallery_cleaner.sources import icloud  # noqa: E402


def test_names_used_by_the_icloud_source_exist():
    from pyicloud import PyiCloudService
    from pyicloud.services.photos import PhotoAsset
    from pyicloud.services.photos import service as photos_service
    from pyicloud.services.photos.mappers import record_field_value  # noqa: F401

    params = inspect.signature(PyiCloudService.__init__).parameters
    assert list(params)[1:3] == ["apple_id", "password"] and "cookie_directory" in params and "authenticate" in params
    for name in ("requires_2fa", "requires_2sa", "two_factor_delivery_method", "is_trusted_session", "validate_2fa_code",
                 "request_2fa_code", "trust_session", "get_auth_status", "logout", "photos"):
        assert hasattr(PyiCloudService, name), name
    for name in ("id", "filename", "size", "asset_date", "added_date", "dimensions", "item_type", "is_live_photo", "versions",
                 "download", "delete", "asset_record"):
        assert hasattr(PhotoAsset, name), name
    album = photos_service.PhotoAlbum
    for name in ("get", "add_photo", "page_size", "_get_photos_at", "__len__", "__iter__"):
        assert hasattr(album, name), name
    assert list(inspect.signature(album._get_photos_at).parameters)[1:] == ["index", "direction", "page_size"]
    assert hasattr(photos_service.PhotosService, "all") and hasattr(photos_service.PhotosService, "create_album")


def test_error_classes_are_explained_in_korean():
    import pyicloud.exceptions as errors
    import pyicloud.services.photos.exceptions as photo_errors

    def build(cls, **given):
        args = {}
        for name, param in list(inspect.signature(cls.__init__).parameters.items())[1:]:
            if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            if name in given:
                args[name] = given[name]
            elif param.default is param.empty:
                args[name] = "x"
        return cls(**args)

    expect = {
        "PyiCloudFailedLoginException": "비밀번호가 맞지 않습니다",
        "PyiCloudAccountLockedException": "잠겨",
        "PyiCloudConnectionException": "인터넷 연결",
        "PyiCloudAcceptTermsException": "이용 약관",
        "PyiCloudPCSTimeoutException": "고급 데이터 보호",
        "PyiCloudServiceNotActivatedException": "iCloud 사진을 읽을 수 없습니다",
        "PyiCloudAuthRequiredException": "로그인이 만료",
    }
    for name, text in expect.items():
        assert text in icloud.explain(build(getattr(errors, name))), name
    assert "로그인이 만료" in icloud.explain(build(photo_errors.PhotosAuthError))
    assert "보관함이 없습니다" in icloud.explain(build(photo_errors.PhotosZoneNotFoundError))
    assert icloud._is_expired(build(photo_errors.PhotosApiError, status=421))
    limited = build(photo_errors.PhotosRateLimited, retry_after=12)
    assert icloud._is_rate_limit(limited) and limited.retry_after == 12
    assert hasattr(errors, "PyiCloudTrustedDeviceChallengeRequiredException")


def test_real_photo_objects_go_through_the_source(tmp_path, monkeypatch):
    """손으로 만든 CloudKit 기록으로 진짜 PhotoAsset 을 만들어 목록·받기에 넣어 본다."""
    from pyicloud.common.cloudkit import CKRecord
    from pyicloud.services.photos import PhotoAsset

    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path))

    def text(value):
        return base64.b64encode(value.encode()).decode()

    def make(number, name, kind, when_ms, zone=None, favorite=0, burst=None, medium=True):
        fields = {
            "filenameEnc": {"type": "ENCRYPTED_BYTES", "value": text(name)},
            "itemType": {"type": "STRING", "value": kind},
            "resOriginalRes": {"type": "ASSETID", "value": {"downloadURL": "https://example.invalid/o", "size": 2222222, "fileChecksum": "x"}},
            "resOriginalWidth": {"type": "INT64", "value": 4032},
            "resOriginalHeight": {"type": "INT64", "value": 3024},
            "resOriginalFileType": {"type": "STRING", "value": kind},
            "resJPEGThumbRes": {"type": "ASSETID", "value": {"downloadURL": "https://example.invalid/t", "size": 44444}},
            "resJPEGThumbFileType": {"type": "STRING", "value": "public.jpeg"},
        }
        if medium:
            fields["resJPEGMedRes"] = {"type": "ASSETID", "value": {"downloadURL": "https://example.invalid/m", "size": 333333}}
            fields["resJPEGMedFileType"] = {"type": "STRING", "value": "public.jpeg"}
        master = CKRecord.model_validate({"recordName": "M%d" % number, "recordType": "CPLMaster", "recordChangeTag": "m", "fields": fields})
        asset_fields = {
            "masterRef": {"type": "REFERENCE", "value": {"recordName": "M%d" % number, "action": "DELETE_SELF"}},
            "addedDate": {"type": "TIMESTAMP", "value": (when_ms or 0) + 100000},
            "isFavorite": {"type": "INT64", "value": favorite},
        }
        if when_ms:
            asset_fields["assetDate"] = {"type": "TIMESTAMP", "value": when_ms}
        if burst:
            asset_fields["burstId"] = {"type": "STRING", "value": burst}
        record = {"recordName": "A%d" % number, "recordType": "CPLAsset", "recordChangeTag": "a", "fields": asset_fields}
        if zone:
            record["zoneID"] = {"zoneName": zone, "ownerRecordName": "_x"}
        return PhotoAsset(None, master, CKRecord.model_validate(record))

    assets = [
        make(1, "IMG_0001.HEIC", "public.heic", 1700000000000, zone="PrimarySync", favorite=1, burst="B-1"),
        make(2, "IMG_0002.JPG", "public.jpeg", 1600000000000, medium=False),
        make(3, "IMG_0003.MOV", "com.apple.quicktime-movie", 1650000000000),
        make(4, "nodate.PNG", "public.png", None, zone="SharedSync-ABC"),
    ]

    class Album(list):
        def get(self, key):
            return next((a for a in self if a.id == key), None)

    class Api:
        requires_2fa = False
        photos = type("Photos", (), {"all": Album(assets)})()

    source = icloud.ICloudSource(icloud.Login("someone@example.com", Api()))
    entries = {e.key: e for e in source.list()}
    assert sorted(entries) == ["A1", "A2", "A4"] and source.videos == 1
    first = entries["A1"]
    assert (first.name, first.size, first.width, first.height, first.favorite, first.burst) == ("IMG_0001.HEIC", 2222222, 4032, 3024, True, "B-1")
    assert time.gmtime(first.taken)[:3] == (2023, 11, 14) and entries["A4"].taken is None
    assert icloud._personal(assets[0]) and icloud._personal(assets[1]) and not icloud._personal(assets[3])

    def jpeg(side):
        data = io.BytesIO()
        Image.new("RGB", (side, side * 3 // 4), (90, 140, 200)).save(data, "JPEG")
        return data.getvalue()

    asked = []

    def download(self, version="original", **kwargs):      # 진짜 download 는 네트워크를 쓰므로 이것만 바꾼다
        asked.append((self.id, version))
        return {"medium": jpeg(2048), "thumb": jpeg(512)}.get(version) if version in self.versions else None

    monkeypatch.setattr(PhotoAsset, "download", download)
    image, info = source.open_image("A1", 1024)
    assert image.size == (1024, 768) and (info["way"], info["lowres"], info["width"], info["height"], info["format"]) == ("medium", False, 4032, 3024, "HEIC")
    image, info = source.open_image("A2", 1024)
    assert image.size == (512, 384) and (info["way"], info["lowres"]) == ("thumb", True)
    assert asked == [("A1", "medium"), ("A2", "thumb")]
    monkeypatch.setattr(PhotoAsset, "delete", lambda self: True)
    result = source.delete([("A1", []), ("A4", [])])
    assert result["deleted"] == ["A1"] and "공유 보관함" in result["failed"]["A4"]
