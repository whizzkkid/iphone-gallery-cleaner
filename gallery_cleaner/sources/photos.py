"""macOS '사진' 앱 보관함을 다루는 소스 (Apple PhotoKit 사용).

- iCloud 사진을 쓰고 있다면 여기서 지운 사진은 아이폰에서도 함께 지워진다.
- 지운 사진은 사진 앱의 '최근 삭제된 항목'에 30일 동안 남아 되살릴 수 있다.
- 삭제할 때 macOS가 "사진 N장을 삭제하도록 허용하겠습니까?" 하고 한 번 더 묻는다.
"""
from __future__ import annotations

import io
import sys
import threading
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from PIL import Image

from .. import imaging
from .base import Entry, Source, SourceError

ALBUM_PREFIX = "정리 · "
DELETE_ALBUM = "정리 · 삭제 후보"

_AUTH_NAMES = {0: "not_determined", 1: "restricted", 2: "denied", 3: "authorized", 4: "limited"}
_SUBTYPE_SCREENSHOT = 1 << 2
_SUBTYPE_LIVE = 1 << 3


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
    "시스템 설정 → 개인정보 보호 및 보안 → 사진 에서 이 프로그램을 실행한 앱(터미널 등)을 '전체 접근'으로 허용한 뒤 다시 시도해 주세요."
)


class PhotosSource(Source):
    kind = "photos"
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
    def _nsimage_to_pil(self, image) -> Image.Image:
        data = image.TIFFRepresentation()
        if data is None:
            raise SourceError("이미지를 변환할 수 없습니다.")
        try:
            raw = bytes(data)
        except Exception:
            raw = data.bytes().tobytes()
        pil = Image.open(io.BytesIO(raw))
        pil.load()
        return imaging.to_rgb(pil)

    def open_image(self, key: str, max_side: int) -> Tuple[Image.Image, Dict[str, Any]]:
        Photos, Foundation = self._Photos, self._Foundation
        with self._objc.autorelease_pool():
            asset = self._asset(key)
            options = Photos.PHImageRequestOptions.alloc().init()
            options.setSynchronous_(True)
            options.setNetworkAccessAllowed_(True)  # iCloud에만 있는 사진은 필요한 크기만 받아 온다
            options.setDeliveryMode_(getattr(Photos, "PHImageRequestOptionsDeliveryModeHighQualityFormat", 1))
            options.setResizeMode_(getattr(Photos, "PHImageRequestOptionsResizeModeFast", 1))
            box: Dict[str, Any] = {}

            def handler(image, info):
                box["image"] = image
                box["info"] = info

            self._Photos.PHImageManager.defaultManager().requestImageForAsset_targetSize_contentMode_options_resultHandler_(
                asset,
                Foundation.NSMakeSize(float(max_side), float(max_side)),
                getattr(Photos, "PHImageContentModeAspectFit", 0),
                options,
                handler,
            )
            image = box.get("image")
            if image is None:
                detail = ""
                try:
                    error = (box.get("info") or {}).get("PHImageErrorKey")
                    detail = str(error.localizedDescription()) if error is not None else ""
                except Exception:
                    pass
                raise SourceError("사진을 불러오지 못했습니다. %s" % detail)
            pil = self._nsimage_to_pil(image)
            if max(pil.size) > max_side:
                pil.thumbnail((max_side, max_side), imaging._LANCZOS)

            info: Dict[str, Any] = {
                "width": int(asset.pixelWidth()), "height": int(asset.pixelHeight()),
                "taken": None, "camera": "", "lens": "", "comment": "", "software": "", "format": "",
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
