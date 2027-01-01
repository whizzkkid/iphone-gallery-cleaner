"""macOS '사진' 앱 보관함을 다루는 소스 (Apple PhotoKit 사용).

- iCloud 사진을 쓰고 있다면 여기서 지운 사진은 아이폰에서도 함께 지워진다.
- 지운 사진은 사진 앱의 '최근 삭제된 항목'에 30일 동안 남아 되살릴 수 있다.
- 삭제할 때 macOS가 "사진 N장을 삭제하도록 허용하겠습니까?" 하고 한 번 더 묻는다.
"""
from __future__ import annotations

import io
import os
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from PIL import Image

from .. import imaging, mainloop
from .base import ALBUM_PREFIX, DELETE_ALBUM, Entry, Source, SourceError  # noqa: F401


_AUTH_NAMES = {0: "not_determined", 1: "restricted", 2: "denied", 3: "authorized", 4: "limited"}
_SUBTYPE_SCREENSHOT = 1 << 2
_SUBTYPE_LIVE = 1 << 3

# 사진 한 장을 불러오는 방법들. 앞의 것이 안 되면 뒤의 것을 차례로 시도한다.
WAY_LABELS = {
    "image": "크기를 맞춘 이미지",
    "data": "이 맥에 있는 원본 파일",
    "async": "크기를 맞춘 이미지(기다려 받기)",
    "thumb": "이 맥에 있는 작은 미리보기",
    "download": "iCloud에서 원본 받아 오기",
}
# 원본이 이 맥에 없는 사진은 iCloud에서 원본을 받아 와도 되는지 (--download-originals)
DOWNLOAD_ENV = "GALLERY_CLEANER_DOWNLOAD"
# 사진 앱이 돌려주는 오류 번호(PHPhotosErrorDomain) 가운데 뜻을 풀어 줄 것들
_ERROR_NAMES = {
    3164: "원본이 iCloud에만 있음",
    3169: "네트워크 오류",
    3305: "저장 공간 부족",
    3303: "파일을 찾을 수 없음",
    3072: "취소됨",
}
_CLOUD_ONLY = 3164
ASYNC_TIMEOUT = 40.0  # iCloud에서 받아 오기를 사진 한 장당 기다리는 시간(초)
DIAGNOSE_TIMEOUT = 20.0  # 점검(doctor)할 때 기다리는 시간(초)
_ASYNC_GIVE_UP = 4    # 연달아 이만큼 실패하면 그 방법은 더 시도하지 않는다


def _frameworks():
    if sys.platform != "darwin":
        raise SourceError("사진 앱 보관함은 macOS에서만 사용할 수 있습니다.")
    try:
        import Foundation
        import objc
        import Photos
    except Exception as exc:
        raise SourceError("사진 앱 연동 모듈(pyobjc-framework-Photos)을 불러올 수 없습니다: %s" % exc)
    return objc, Foundation, Photos


_appkit: Optional[Dict[str, Any]] = None
_appkit_lock = threading.Lock()


def _has_class(name: str) -> bool:
    try:
        import objc

        objc.lookUpClass(name)
        return True
    except Exception:
        return False


def load_appkit() -> Dict[str, Any]:
    """AppKit을 이 프로그램에 올린다.

    사진 앱은 크기를 맞춘 이미지를 NSImage 로 돌려주는데, NSImage 는 AppKit 안에 있다.
    터미널에서 도는 파이썬은 AppKit을 스스로 올리지 않으므로 여기서 올려 둔다.
    돌려주는 값: before/after = 올리기 전/후에 NSImage 가 있었는지, loaded = 올리기에 성공했는지.
    """
    global _appkit
    with _appkit_lock:
        if _appkit is None:
            state: Dict[str, Any] = {"before": _has_class("NSImage"), "loaded": False, "error": ""}
            try:
                import AppKit  # noqa: F401

                state["loaded"] = True
            except Exception as exc:
                state["error"] = "%s: %s" % (exc.__class__.__name__, exc)
            state["after"] = _has_class("NSImage")
            _appkit = state
        return dict(_appkit)


def _dump(info) -> str:
    """사진 앱 응답에 딸려 온 정보를 짧게 적는다 (점검 출력용)."""
    parts = []
    try:
        for key in sorted(str(k) for k in list(info)):
            value = info[key]
            name = key.replace("PHImage", "").replace("Key", "")
            if isinstance(value, (bool, int, float)):
                parts.append("%s=%s" % (name, int(value) if float(value).is_integer() else value))
            else:
                parts.append("%s=<%s>" % (name, value.__class__.__name__))
    except Exception:
        pass
    return ", ".join(parts)[:200]


def available() -> Tuple[bool, str]:
    try:
        _frameworks()
        return True, ""
    except SourceError as exc:
        return False, str(exc)


def authorization(request: bool = False, timeout: float = 180.0) -> str:
    """사진 보관함 접근 권한 상태. request=True 이면 필요할 때 macOS 권한 창을 띄운다."""
    _, _, Photos = _frameworks()
    level = getattr(Photos, "PHAccessLevelReadWrite", 2)
    library = Photos.PHPhotoLibrary
    modern = hasattr(library, "authorizationStatusForAccessLevel_")  # macOS 11 이상

    def current() -> int:
        return int(library.authorizationStatusForAccessLevel_(level) if modern else library.authorizationStatus())

    status = current()
    if status == 0 and request:
        done = threading.Event()
        box: Dict[str, int] = {}

        def handler(new_status):
            box["status"] = int(new_status)
            done.set()

        if modern:
            library.requestAuthorizationForAccessLevel_handler_(level, handler)
        else:
            library.requestAuthorization_(handler)
        done.wait(timeout)
        status = box.get("status", current())
    return _AUTH_NAMES.get(status, "unknown")


PERMISSION_HELP = (
    "사진 보관함 접근 권한이 없습니다. "
    "시스템 설정 → 개인정보 보호 및 보안 → 사진 에서 이 프로그램을 실행한 앱(터미널, 맥 앱으로 열었다면 ‘갤러리 정리’)을 '전체 접근'으로 허용한 뒤 다시 시도해 주세요."
)


class PhotosSource(Source):
    kind = "photos"
    albums = True
    workers = 2
    can_reveal = False

    def __init__(self) -> None:
        self._objc, self._Foundation, self._Photos = _frameworks()
        status = authorization(request=True)
        if status not in ("authorized", "limited"):
            raise SourceError(PERMISSION_HELP)
        self.limited = status == "limited"
        self._assets: Dict[str, Any] = {}
        self._lock = threading.Lock()
        self.appkit = load_appkit()
        self.download = os.environ.get(DOWNLOAD_ENV, "") == "1"
        self._prefer = "image"   # 마지막으로 통한 불러오기 방법
        self._async_fails = 0
        self._async_off = False

    @property
    def id(self) -> str:
        return "photos:system"

    def describe(self) -> Dict[str, Any]:
        return {"kind": "photos", "path": "", "label": "사진 앱 보관함", "limited": self.limited}

    # ---------- 목록 ----------
    def _selfie_ids(self) -> set:
        Photos = self._Photos
        ids = set()
        try:
            subtype = getattr(Photos, "PHAssetCollectionSubtypeSmartAlbumSelfPortraits", 210)
            kind = getattr(Photos, "PHAssetCollectionTypeSmartAlbum", 2)
            collections = Photos.PHAssetCollection.fetchAssetCollectionsWithType_subtype_options_(kind, subtype, None)
            for c in range(collections.count()):
                assets = Photos.PHAsset.fetchAssetsInAssetCollection_options_(collections.objectAtIndex_(c), None)
                for a in range(assets.count()):
                    ids.add(str(assets.objectAtIndex_(a).localIdentifier()))
        except Exception:
            pass
        return ids

    def list(self, progress: Optional[Callable[[int], None]] = None) -> List[Entry]:
        Photos, Foundation = self._Photos, self._Foundation
        entries: List[Entry] = []
        with self._objc.autorelease_pool():
            options = Photos.PHFetchOptions.alloc().init()
            options.setIncludeHiddenAssets_(False)
            options.setIncludeAllBurstAssets_(True)
            try:
                options.setIncludeAssetSourceTypes_(getattr(Photos, "PHAssetSourceTypeUserLibrary", 1))
            except Exception:
                pass
            options.setSortDescriptors_([Foundation.NSSortDescriptor.sortDescriptorWithKey_ascending_("creationDate", True)])
            result = Photos.PHAsset.fetchAssetsWithMediaType_options_(getattr(Photos, "PHAssetMediaTypeImage", 1), options)
            selfies = self._selfie_ids()
            assets: Dict[str, Any] = {}
            for index in range(result.count()):
                asset = result.objectAtIndex_(index)
                key = str(asset.localIdentifier())
                entry = Entry(key, "")
                created = asset.creationDate()
                modified = asset.modificationDate()
                entry.taken = float(created.timeIntervalSince1970()) if created is not None else None
                entry.mtime = float(modified.timeIntervalSince1970()) if modified is not None else (entry.taken or 0.0)
                entry.width = int(asset.pixelWidth())
                entry.height = int(asset.pixelHeight())
                subtypes = int(asset.mediaSubtypes())
                entry.screenshot = bool(subtypes & _SUBTYPE_SCREENSHOT)
                entry.live = bool(subtypes & _SUBTYPE_LIVE)
                entry.favorite = bool(asset.isFavorite())
                entry.selfie = key in selfies
                burst = asset.burstIdentifier()
                entry.burst = str(burst) if burst else ""
                assets[key] = asset
                entries.append(entry)
                if progress and len(entries) % 500 == 0:
                    progress(len(entries))
            with self._lock:
                self._assets = assets
        if progress:
            progress(len(entries))
        return entries

    def _fetch(self, keys: List[str]):
        return self._Photos.PHAsset.fetchAssetsWithLocalIdentifiers_options_(list(keys), None)

    def _asset(self, key: str):
        with self._lock:
            asset = self._assets.get(key)
        if asset is None:
            found = self._fetch([key])
            if found.count() == 0:
                raise SourceError("사진 앱에서 이 사진을 찾을 수 없습니다.")
            asset = found.objectAtIndex_(0)
            with self._lock:
                self._assets[key] = asset
        return asset

    # ---------- 이미지 읽기 ----------
    # 사진 앱이 이미지를 주는 길이 여러 가지라서, 하나가 안 되면 다음 방법을 차례로 시도한다.
    def _nsimage_to_pil(self, image) -> Image.Image:
        data = image.TIFFRepresentation()
        if data is None:
            raise SourceError("이미지를 변환할 수 없습니다.")
        pil = Image.open(io.BytesIO(self._bytes(data)))
        pil.load()
        return imaging.to_rgb(pil)

    @staticmethod
    def _bytes(data) -> bytes:
        try:
            return bytes(data)
        except Exception:
            return data.bytes().tobytes()

    def _flags(self, box: Dict[str, Any]) -> Dict[str, Any]:
        """사진 앱의 응답에서 '왜 이미지가 없는지'를 알려 주는 값만 뽑는다."""
        out: Dict[str, Any] = {
            "called": bool(box.get("called")), "cloud": False, "cancelled": False, "timeout": False,
            "error": "", "code": None, "raw": "",
        }
        info = box.get("info")
        if info is None:
            return out
        out["raw"] = _dump(info)

        def value(name: str):
            key = getattr(self._Photos, name, name)
            try:
                return info.get(key)
            except Exception:
                return None

        out["cloud"] = bool(value("PHImageResultIsInCloudKey"))
        out["cancelled"] = bool(value("PHImageCancelledKey"))
        error = value("PHImageErrorKey")
        if error is not None:
            try:
                out["error"] = "%s %s: %s" % (error.domain(), error.code(), error.localizedDescription())
                if str(error.domain()) == "PHPhotosErrorDomain":
                    out["code"] = int(error.code())
            except Exception:
                out["error"] = str(error)
            if out["code"] == _CLOUD_ONLY:
                out["cloud"] = True
        return out

    def _options(self, network: bool, delivery: str = "high", sync: bool = True):
        Photos = self._Photos
        options = Photos.PHImageRequestOptions.alloc().init()
        options.setSynchronous_(bool(sync))
        options.setNetworkAccessAllowed_(bool(network))  # iCloud에만 있는 사진을 받아 와도 되는지
        if delivery == "fast":
            options.setDeliveryMode_(getattr(Photos, "PHImageRequestOptionsDeliveryModeFastFormat", 2))
        else:
            options.setDeliveryMode_(getattr(Photos, "PHImageRequestOptionsDeliveryModeHighQualityFormat", 1))
        options.setResizeMode_(getattr(Photos, "PHImageRequestOptionsResizeModeFast", 1))
        return options

    def _ask_image(self, asset, max_side: int, network: bool, delivery: str = "high", timeout: float = 0.0):
        """'이 크기로 줄인 이미지'를 요청한다. timeout 이 0보다 크면 비동기로 요청하고 그만큼 기다린다."""
        Photos = self._Photos
        manager = Photos.PHImageManager.defaultManager()
        sync = timeout <= 0
        box: Dict[str, Any] = {}
        done = threading.Event()

        def handler(image, info):
            box["called"] = True
            box["image"], box["info"] = image, info
            done.set()

        request = manager.requestImageForAsset_targetSize_contentMode_options_resultHandler_(
            asset,
            self._Foundation.NSMakeSize(float(max_side), float(max_side)),
            getattr(Photos, "PHImageContentModeAspectFit", 0),
            self._options(network, delivery, sync),
            handler,
        )
        if not sync and not mainloop.wait(done, timeout):
            try:
                manager.cancelImageRequest_(request)
            except Exception:
                pass
            flags = self._flags({})
            flags["timeout"] = True
            return None, flags
        flags = self._flags(box)
        image = box.get("image")
        return (self._nsimage_to_pil(image) if image is not None else None), flags

    def _ask_data(self, asset, max_side: int, network: bool):
        """원본 파일(편집했다면 편집본)의 데이터를 받아 직접 연다."""
        manager = self._Photos.PHImageManager.defaultManager()
        box: Dict[str, Any] = {}

        def handler(data, uti, orientation, info):
            box["called"] = True
            box["data"], box["info"] = data, info

        options = self._options(network)
        try:
            request = manager.requestImageDataAndOrientationForAsset_options_resultHandler_
        except AttributeError:  # macOS 10.14 이하
            request = manager.requestImageDataForAsset_options_resultHandler_
        request(asset, options, handler)
        flags = self._flags(box)
        data = box.get("data")
        if data is None:
            return None, flags
        pil, _ = imaging.open_image(self._bytes(data), max_side)
        return pil, flags

    def _try(self, way: str, asset, max_side: int, timeout: float):
        if way == "image":
            return self._ask_image(asset, max_side, network=True)
        if way == "data":
            return self._ask_data(asset, max_side, network=False)
        if way == "async":
            return self._ask_image(asset, max_side, network=True, timeout=timeout)
        if way == "download":
            return self._ask_data(asset, max_side, network=True)
        return self._ask_image(asset, max_side, network=False, delivery="fast")

    def _attempt(self, way: str, asset, max_side: int, timeout: float = 0.0):
        try:
            return self._try(way, asset, max_side, timeout or ASYNC_TIMEOUT)
        except Exception as exc:
            flags = self._flags({"called": True})
            flags["error"] = "%s: %s" % (exc.__class__.__name__, exc)
            return None, flags

    def _load(self, asset, max_side: int):
        """(이미지, 성공한 방법)을 돌려준다. 모든 방법이 실패하면 이유를 담아 SourceError."""
        prefer = self._prefer
        ways = [prefer] + [w for w in ("image", "data", "async") if w != prefer] + ["thumb"]
        if self.download and prefer != "download":
            ways.append("download")  # 다른 길이 없을 때만 원본을 받아 온다
        trace: List[Tuple[str, Dict[str, Any]]] = []
        for way in ways:
            if way == "async" and (self._async_off or not mainloop.can_wait()):
                continue
            pil, flags = self._attempt(way, asset, max_side)
            trace.append((way, flags))
            if way == "async":
                self._async_fails = 0 if pil is not None else self._async_fails + 1
                if self._async_fails >= _ASYNC_GIVE_UP:
                    self._async_off = True  # 계속 안 되면 사진마다 기다리지 않도록 그만둔다
            if pil is not None:
                if way != "thumb":
                    self._prefer = way  # 다음 사진은 통했던 방법부터 시도한다
                return pil, way
        raise SourceError(self._explain(trace))

    @staticmethod
    def _brief(flags: Dict[str, Any]) -> str:
        if flags.get("timeout"):
            return "시간 초과"
        if flags.get("code") in _ERROR_NAMES:
            return "%s (오류 %d)" % (_ERROR_NAMES[flags["code"]], flags["code"])
        if flags.get("error"):
            return str(flags["error"])[:70]
        if flags.get("cloud"):
            return "iCloud에만 있음"
        if flags.get("cancelled"):
            return "취소됨"
        return "빈 응답" if flags.get("called") else "응답 없음"

    def _explain(self, trace: List[Tuple[str, Dict[str, Any]]]) -> str:
        if any(flags.get("cloud") for _, flags in trace):
            reason = "iCloud에만 있는 사진인데 이 맥으로 받아 오지 못했습니다."
        elif any(flags.get("error") for _, flags in trace):
            reason = "사진 앱이 오류를 돌려주었습니다."
        elif not any(flags.get("called") for _, flags in trace):
            reason = "사진 앱이 응답하지 않았습니다."
        else:
            reason = "사진 앱이 이미지를 주지 않았습니다."
        detail = ", ".join("%s: %s" % (WAY_LABELS[way], self._brief(flags)) for way, flags in trace)
        return "사진을 불러오지 못했습니다. %s (%s)" % (reason, detail)

    def diagnose(self, key: str, max_side: int = 1024) -> List[Dict[str, Any]]:
        """점검용: 이 사진을 방법별로 한 번씩 불러 보고 결과를 돌려준다.

        'iCloud에서 원본 받아 오기'는 실제로 원본을 내려받으므로, 다른 방법으로 큰 이미지를 얻지 못했을 때만 해 본다.
        """
        rows: List[Dict[str, Any]] = []
        with self._objc.autorelease_pool():
            asset = self._asset(key)
            got_full = False
            for way in ("image", "data", "async", "thumb", "download"):
                row: Dict[str, Any] = {
                    "way": way, "label": WAY_LABELS[way], "ok": False, "skipped": False,
                    "size": None, "seconds": 0.0, "note": "",
                }
                rows.append(row)
                if way == "async" and not mainloop.can_wait():
                    row["skipped"], row["note"] = True, "기다릴 수 없어 건너뜀"
                    continue
                if way == "download" and got_full:
                    row["skipped"], row["note"] = True, "필요 없음"
                    continue
                started = time.monotonic()
                pil, flags = self._attempt(way, asset, max_side, timeout=DIAGNOSE_TIMEOUT)
                row["seconds"] = round(time.monotonic() - started, 2)
                if pil is not None:
                    row["ok"], row["size"] = True, pil.size
                    got_full = got_full or way != "thumb"
                else:
                    row["note"] = self._brief(flags)
                    if flags.get("raw") and flags.get("code") is None:
                        row["note"] += " [%s]" % flags["raw"]
        return rows

    def open_image(self, key: str, max_side: int) -> Tuple[Image.Image, Dict[str, Any]]:
        Photos = self._Photos
        with self._objc.autorelease_pool():
            asset = self._asset(key)
            pil, way = self._load(asset, max_side)
            if max(pil.size) > max_side:
                pil.thumbnail((max_side, max_side), imaging._LANCZOS)

            width, height = int(asset.pixelWidth()), int(asset.pixelHeight())
            wanted = min(max_side, max(width, height) or max_side)
            info: Dict[str, Any] = {
                "width": width, "height": height,
                "taken": None, "camera": "", "lens": "", "comment": "", "software": "", "format": "",
                "way": way,
                # 큰 이미지를 받지 못해 작은 미리보기만 얻은 경우 (흐림 판정에는 쓸 수 없다)
                "lowres": max(pil.size) < wanted * 0.75,
            }
            try:  # 원본 파일 이름과 크기 (화면 표시용)
                resources = Photos.PHAssetResource.assetResourcesForAsset_(asset)
                if resources is not None and resources.count() > 0:
                    resource = resources.objectAtIndex_(0)
                    info["name"] = str(resource.originalFilename() or "")
                    size = resource.valueForKey_("fileSize")
                    if size is not None:
                        info["size"] = int(size)
            except Exception:
                pass
            return pil, info

    # ---------- 삭제 ----------
    def delete(self, entries: Iterable[Tuple[str, List[str]]]) -> Dict[str, Any]:
        Photos = self._Photos
        keys = [key for key, _ in entries]
        if not keys:
            return {"deleted": [], "failed": {}, "sidecars": 0, "note": ""}
        with self._objc.autorelease_pool():
            found = self._fetch(keys)
            present = [str(found.objectAtIndex_(i).localIdentifier()) for i in range(found.count())]
            missing = [k for k in keys if k not in set(present)]
            if not present:
                return {"deleted": missing, "failed": {}, "sidecars": 0, "note": ""}

            def changes():
                Photos.PHAssetChangeRequest.deleteAssets_(found)

            ok, error = Photos.PHPhotoLibrary.sharedPhotoLibrary().performChangesAndWait_error_(changes, None)
            if not ok:
                reason = "삭제가 취소되었거나 실패했습니다."
                try:
                    if error is not None:
                        reason += " (%s)" % error.localizedDescription()
                except Exception:
                    pass
                return {"deleted": missing, "failed": {k: reason for k in present}, "sidecars": 0, "note": reason}
            with self._lock:
                for key in present:
                    self._assets.pop(key, None)
            return {
                "deleted": present + missing, "failed": {}, "sidecars": 0,
                "note": "사진 앱의 '최근 삭제된 항목'에서 30일 안에 되살릴 수 있습니다.",
            }

    # ---------- 분류: 앨범에 넣기 ----------
    def _find_album(self, title: str):
        Photos = self._Photos
        albums = Photos.PHAssetCollection.fetchAssetCollectionsWithType_subtype_options_(
            getattr(Photos, "PHAssetCollectionTypeAlbum", 1), getattr(Photos, "PHAssetCollectionSubtypeAlbumRegular", 2), None
        )
        for index in range(albums.count()):
            album = albums.objectAtIndex_(index)
            if str(album.localizedTitle() or "") == title:
                return album
        return None

    def add_to_albums(self, mapping: Dict[str, List[str]]) -> Dict[str, Any]:
        """{앨범 이름: [사진 key...]} 대로 앨범을 만들고(없으면) 사진을 넣는다."""
        Photos = self._Photos
        done: Dict[str, int] = {}
        failed: Dict[str, str] = {}
        for title, keys in mapping.items():
            if not keys:
                continue
            with self._objc.autorelease_pool():
                assets = self._fetch(keys)
                album = self._find_album(title)

                def changes(album=album, assets=assets, title=title):
                    if album is None:
                        request = Photos.PHAssetCollectionChangeRequest.creationRequestForAssetCollectionWithTitle_(title)
                    else:
                        request = Photos.PHAssetCollectionChangeRequest.changeRequestForAssetCollection_(album)
                    request.addAssets_(assets)

                ok, error = Photos.PHPhotoLibrary.sharedPhotoLibrary().performChangesAndWait_error_(changes, None)
                if ok:
                    done[title] = int(assets.count())
                else:
                    try:
                        failed[title] = str(error.localizedDescription()) if error is not None else "알 수 없는 오류"
                    except Exception:
                        failed[title] = "알 수 없는 오류"
        return {"albums": done, "failed": failed}
