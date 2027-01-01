"""브라우저 화면과 통신하는 로컬 서버. 이 컴퓨터(127.0.0.1)에서만 접속할 수 있다."""
from __future__ import annotations

import io
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from . import __version__, actions, categories, clipmodel, grouping, imaging, paths, periods, quality
from .library import Library, sort_key_time, year_sort
from .scanner import Scanner
from .sources.base import Source, SourceError
from .sources.folder import FolderSource

WEB_DIR = Path(__file__).resolve().parent / "web"
PREVIEW_SIDE = 2048


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class App:
    """서버 한 개가 들고 있는 상태: 현재 소스, 사진 목록, 스캔 진행 상황."""

    def __init__(self) -> None:
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.source: Optional[Source] = None
        self.library: Optional[Library] = None
        self.scanner = Scanner()
        self.busy = ""          # 삭제/분류 실행 중이면 그 이름
        self.progress: Optional[Dict[str, int]] = None   # 그 작업의 진행 (iCloud처럼 한 장씩 처리할 때)
        self.icloud_login: Any = None   # 확인 코드를 기다리는 iCloud 로그인 (비밀번호 입력 ~ 코드 입력 사이)
        self.use_ai = True
        self.port = 0

    # ---------- 소스 ----------
    def open_source(self, kind: str, path: str = "", recursive: bool = True) -> None:
        if self.scanner.running():
            raise ApiError("스캔이 진행 중입니다. 끝난 뒤에 바꿀 수 있습니다.")
        if kind == "folder":
            if not path.strip():
                raise ApiError("폴더 경로를 입력해 주세요.")
            source: Source = FolderSource(path.strip(), recursive)
        elif kind == "photos":
            from .sources.photos import PhotosSource

            source = PhotosSource()
        else:
            raise ApiError("알 수 없는 소스입니다.")
        self._install(source)
        self._remember(kind, path, recursive)

    def _install(self, source: Source) -> None:
        with self.lock:
            if self.library is not None:
                self.library.close()
            self.source = source
            source.progress = self._progress
            self.library = Library(paths.source_dir(source.id))
            self.scanner = Scanner()

    def _progress(self, done: int, total: int) -> None:
        self.progress = {"done": int(done), "total": int(total)}

    def open_icloud(self, login: Any) -> None:
        """로그인이 끝난 iCloud 계정의 사진을 연다."""
        from .sources.icloud import ICloudSource

        if self.scanner.running():
            raise ApiError("스캔이 진행 중입니다. 끝난 뒤에 바꿀 수 있습니다.")
        self.icloud_login = None
        self._install(ICloudSource(login))

    def close_source(self) -> None:
        if self.scanner.running():
            raise ApiError("스캔이 진행 중입니다.")
        with self.lock:
            if self.library is not None:
                self.library.close()
            self.source, self.library = None, None
            self.scanner = Scanner()

    def _remember(self, kind: str, path: str, recursive: bool) -> None:
        try:
            recent_path = paths.app_dir() / "recent.json"
            recent = json.loads(recent_path.read_text(encoding="utf-8")) if recent_path.exists() else []
            entry = {"kind": kind, "path": str(getattr(self.source, "root", "")) if kind == "folder" else "", "recursive": recursive}
            recent = [entry] + [r for r in recent if (r.get("kind"), r.get("path")) != (entry["kind"], entry["path"])]
            recent_path.write_text(json.dumps(recent[:6], ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def recent(self) -> List[Dict[str, Any]]:
        try:
            return json.loads((paths.app_dir() / "recent.json").read_text(encoding="utf-8"))
        except Exception:
            return []

    def need(self) -> Tuple[Source, Library]:
        if self.source is None or self.library is None:
            raise ApiError("먼저 사진이 있는 곳을 선택해 주세요.", 409)
        return self.source, self.library

    def need_idle(self) -> Tuple[Source, Library]:
        source, library = self.need()
        if self.scanner.running():
            raise ApiError("스캔이 끝난 뒤에 실행할 수 있습니다.", 409)
        if self.busy:
            raise ApiError("다른 작업(%s)이 진행 중입니다." % self.busy, 409)
        return source, library

    # ---------- 상태 ----------
    def status(self, year: str = "") -> Dict[str, Any]:
        """화면에 보여 줄 상태. year 를 주면 숫자(counts)는 그 해의 사진만 센다."""
        photos_ok, photos_note = False, "macOS에서만 사용할 수 있습니다."
        if sys.platform == "darwin":
            from .sources import photos

            photos_ok, photos_note = photos.available()
        from .sources import icloud

        icloud_ok, icloud_note = icloud.available()
        saved = icloud.remembered() if icloud_ok else ""
        out: Dict[str, Any] = {
            "version": __version__,
            "platform": sys.platform,
            "photos_available": photos_ok,
            "photos_note": photos_note,
            # 저장해 둔 로그인이 있으면 가린 Apple ID 만 보여 준다
            "icloud": {"available": icloud_ok, "note": icloud_note, "saved": icloud.mask(saved) if saved else ""},
            "heif": imaging.HEIF_OK,
            "doctor": paths.doctor_command(),   # 환경 점검 명령 (안내 글에 쓴다)
            "model_ready": clipmodel.is_downloaded(),
            "use_ai": self.use_ai,
            "source": None,
            "scan": self.scanner.snapshot(),
            "plan": None,
            "busy": self.busy,
            "progress": self.progress if self.busy else None,
            "recent": self.recent(),
            "home": str(Path.home()),
        }
        if self.source is not None and self.library is not None:
            library = self.library
            out["source"] = self.source.describe()
            out["source"]["can_reveal"] = bool(self.source.can_reveal) and sys.platform == "darwin"
            out["source"]["albums"] = bool(self.source.albums)
            out["counts"] = library.counts(year)
            out["year"] = year
            out["years"] = library.year_summary()  # 살펴본 사진이 있는 연도 (결과를 연도별로 볼 때 쓴다)
            out["settings"] = {"bad_level": library.bad_level, "sim_level": library.sim_level}
            out["classify"] = library.scheme.settings()
            out["default_dest"] = actions.default_destination(self.source)
            out["can_undo"] = actions.can_undo(library)
            if out["scan"]["state"] == "choose":
                # 연도 고르기 화면: 연도별 사진 수와 사진 1장에 걸리는 시간
                out["plan"] = {
                    "years": library.year_plan(self.scanner.with_ai),
                    "speed": dict(self.scanner.speed),
                    "with_ai": self.scanner.with_ai,
                    # 목록을 끝까지 읽지 않았으면: 마지막으로 읽던 해는 일부만 들어 있다
                    "partial_year": getattr(self.source, "reading_year", "") if self.source.partial else "",
                }
        return out

    def prepare(self, then: Optional[List[str]] = None, auto: bool = False) -> None:
        source, library = self.need()
        if self.busy:
            raise ApiError("다른 작업이 진행 중입니다.", 409)
        self.scanner.prepare(library, source, self.use_ai, then, auto)


def _page(items: List[Any], query: Dict[str, List[str]], default_limit: int = 120) -> Tuple[List[Any], int, int]:
    offset = max(0, int(query.get("offset", ["0"])[0]))
    limit = max(1, min(500, int(query.get("limit", [str(default_limit)])[0])))
    return items[offset:offset + limit], offset, len(items)


def _year(value: Any) -> str:
    """요청에 든 '보고 있는 연도'. 비어 있으면 전체. 한 해는 '2024', 여러 해는 '2024,2023', 날짜 없는 사진은 'none'.

    최근 연도부터 쉼표로 이은 글로 돌려준다 (같은 연도를 두 번 적어도 한 번만).
    """
    parts = [str(v) for v in value] if isinstance(value, (list, tuple)) else str(value or "").split(",")
    parts = sorted({part for part in parts if part}, key=year_sort)
    if len(parts) > 400:
        raise ApiError("알 수 없는 연도입니다.")
    for part in parts:
        if part != periods.NO_DATE and not (part.isascii() and part.isdigit() and len(part) <= 4):
            raise ApiError("알 수 없는 연도입니다.")
    return ",".join(parts)


class Handler(BaseHTTPRequestHandler):
    server_version = "GalleryCleaner/" + __version__
    protocol_version = "HTTP/1.1"
    app: App = None  # type: ignore[assignment]
    year = ""  # 이 요청이 보고 있는 연도 (전체면 빈 글, 여러 해면 쉼표로 이은 글). 화면이 요청마다 알려 준다.

    def log_message(self, fmt: str, *args: Any) -> None:  # 조용히
        pass

    # ---------- 응답 도우미 ----------
    def _send(self, status: int, body: bytes, content_type: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data: Any, status: int = 200) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        # 다른 사이트가 이 서버를 몰래 부르는 것(DNS 리바인딩 등)을 막는다
        host = (self.headers.get("Host") or "").split(":")[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost", "::1")

    def _body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 20 * 1024 * 1024:
            raise ApiError("요청이 너무 큽니다.", 413)
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ApiError("요청 형식이 올바르지 않습니다.")
        if not isinstance(data, dict):
            raise ApiError("요청 형식이 올바르지 않습니다.")
        return data

    # ---------- 라우팅 ----------
    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        try:
            if not self._host_ok():
                raise ApiError("허용되지 않은 접근입니다.", 403)
            url = urlparse(self.path)
            path = url.path
            query = parse_qs(url.query)
            if method == "GET" and not path.startswith("/api/"):
                if path.startswith("/thumb/") or path.startswith("/full/"):
                    self._check_token(query)
                    return self._image(path)
                return self._static(path)
            if self.headers.get("X-Token") != self.app.token:
                raise ApiError("세션이 만료되었습니다. 페이지를 새로 고쳐 주세요.", 403)
            name = path[len("/api/"):].strip("/").replace("/", "_").replace("-", "_")
            handler: Optional[Callable[..., Any]] = getattr(self, "api_%s_%s" % (method.lower(), name), None)
            if handler is None:
                raise ApiError("없는 기능입니다: %s" % path, 404)
            if method == "GET":
                self.year = _year(query.get("year", [""])[0])
                result = handler(query)
            else:
                body = self._body()
                self.year = _year(body.get("year"))
                result = handler(body)
            self._json(result if result is not None else {"ok": True})
        except ApiError as exc:
            self._json({"error": str(exc)}, exc.status)
        except (SourceError, periods.PeriodError) as exc:
            self._json({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # 예상 못 한 오류
            traceback.print_exc()
            try:
                self._json({"error": "내부 오류: %s" % exc}, 500)
            except Exception:
                pass

    def _check_token(self, query: Dict[str, List[str]]) -> None:
        if query.get("t", [""])[0] != self.app.token:
            raise ApiError("세션이 만료되었습니다.", 403)

    def _static(self, path: str) -> None:
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (WEB_DIR / name).resolve()
        if WEB_DIR not in target.parents or not target.is_file():
            raise ApiError("찾을 수 없습니다.", 404)
        body = target.read_bytes()
        if name == "index.html":
            body = body.replace(b"__TOKEN__", self.app.token.encode("ascii")).replace(b"__VERSION__", __version__.encode("ascii"))
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, body, ctype)

    def _image(self, path: str) -> None:
        source, library = self.app.need()
        kind, _, tail = path.strip("/").partition("/")
        try:
            item_id = int(tail.split(".")[0])
        except ValueError:
            raise ApiError("잘못된 주소입니다.", 404)
        item = library.items.get(item_id)
        if item is None:
            raise ApiError("없는 사진입니다.", 404)
        if kind == "thumb":
            thumb = library.thumb_path(item_id)
            if thumb.exists():
                return self._send(200, thumb.read_bytes(), "image/jpeg", "private, max-age=3600")
            raise ApiError("썸네일이 없습니다.", 404)
        image, _ = source.open_image(item.key, PREVIEW_SIDE)
        self._send(200, imaging.jpeg_bytes(image, 88), "image/jpeg", "private, max-age=300")

    # ---------- API: 상태 / 소스 / 스캔 ----------
    def api_get_status(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        return self.app.status(self.year)

    def api_post_open(self, body: Dict[str, Any]) -> Dict[str, Any]:
        self.app.open_source(str(body.get("kind", "")), str(body.get("path", "")), bool(body.get("recursive", True)))
        if body.get("scan", True):
            self.app.prepare()
        return self.app.status()

    def api_post_close(self, body: Dict[str, Any]) -> Dict[str, Any]:
        self.app.close_source()
        return self.app.status()

    # ---------- API: iCloud 계정 로그인 ----------
    def _icloud_opened(self, login: Any) -> Dict[str, Any]:
        self.app.open_icloud(login)
        self.app.prepare()
        return dict(self.app.status(), need_code=False)

    def api_post_icloud_login(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Apple ID와 비밀번호로 로그인한다. 확인 코드가 필요하면 need_code 로 알린다."""
        from .sources import icloud

        if self.app.scanner.running():
            raise ApiError("스캔이 진행 중입니다. 끝난 뒤에 바꿀 수 있습니다.")
        # 비밀번호는 여기서 Apple 로그인에만 쓰고, 저장하거나 기록하지 않는다
        login = icloud.sign_in(str(body.get("apple_id") or ""), str(body.get("password") or ""))
        if login.needs_code:
            self.app.icloud_login = login
            return {"need_code": True, "hint": login.hint(), "account": icloud.mask(login.apple_id)}
        return self._icloud_opened(login)

    def _pending_login(self) -> Any:
        login = self.app.icloud_login
        if login is None:
            raise ApiError("로그인을 처음부터 다시 해 주세요.", 409)
        return login

    def api_post_icloud_verify(self, body: Dict[str, Any]) -> Dict[str, Any]:
        login = self._pending_login()
        login.verify(str(body.get("code") or ""))
        return self._icloud_opened(login)

    def api_post_icloud_resend(self, body: Dict[str, Any]) -> Dict[str, Any]:
        login = self._pending_login()
        login.resend()
        return {"hint": login.hint()}

    def api_post_icloud_cancel(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """확인 코드 입력을 그만둔다. 하다 만 로그인이 남긴 파일도 지운다."""
        from .sources import icloud

        login, self.app.icloud_login = self.app.icloud_login, None
        if login is not None and login.apple_id != icloud.remembered():
            icloud.forget(login.apple_id)
        return {"ok": True}

    def api_post_icloud_resume(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """지난번 로그인 상태가 살아 있으면 비밀번호 없이 이어서 연다."""
        from .sources import icloud

        if self.app.scanner.running():
            raise ApiError("스캔이 진행 중입니다. 끝난 뒤에 바꿀 수 있습니다.")
        login = icloud.resume(icloud.remembered())
        if login is None:
            raise ApiError("저장된 로그인이 만료되었습니다. Apple ID와 비밀번호로 다시 로그인해 주세요.", 401)
        return self._icloud_opened(login)

    def api_post_icloud_logout(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Apple에서 로그아웃하고 이 컴퓨터에 저장된 로그인 상태를 지운다. (분석 결과는 남는다)"""
        from .sources import icloud

        self.app.icloud_login = None
        source = self.app.source
        if source is not None and source.kind == "icloud":
            self.app.close_source()
            source.sign_out()  # type: ignore[attr-defined]
        else:
            icloud.forget()
        return self.app.status()

    def api_post_scan(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """고른 연도를 스캔한다. years 가 없으면 전체."""
        source, library = self.app.need()
        if self.app.busy:
            raise ApiError("다른 작업이 진행 중입니다.", 409)
        years = body.get("years")
        if years is not None:
            if not isinstance(years, list) or not years:
                raise ApiError("살펴볼 연도를 하나 이상 골라 주세요.")
            years = [str(y) for y in years]
        # 방금 목록을 읽고 연도를 고른 것이면 목록을 다시 읽지 않는다
        self.app.scanner.start(library, source, self.app.use_ai, years, relist=self.app.scanner.state != "choose")
        return self.app.status(self.year)

    def api_post_scan_prepare(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """목록을 다시 읽고 연도 고르기 화면으로 간다 (‘다시 스캔’)."""
        self.app.prepare()
        return self.app.status(self.year)

    def api_post_scan_skip(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """연도를 고르지 않고 지금까지의 결과를 본다."""
        self.app.need()
        self.app.scanner.skip()
        return self.app.status(self.year)

    def api_post_scan_list_stop(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """목록을 읽는 중이면 여기까지만 읽고 연도 고르기로 넘어간다. (목록이 느린 iCloud)"""
        source, _ = self.app.need()
        snap = self.app.scanner.snapshot()
        if snap["state"] == "running" and snap["phase"] == "list" and source.can_stop_list:
            source.stop_list()
        return self.app.status(self.year)

    def api_post_scan_cancel(self, body: Dict[str, Any]) -> Dict[str, Any]:
        self.app.scanner.cancel()
        return {"ok": True}

    def api_post_pick_folder(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """macOS 폴더 선택 창을 띄운다."""
        if sys.platform != "darwin":
            raise ApiError("폴더 선택 창은 macOS에서만 열 수 있습니다. 경로를 직접 입력해 주세요.")
        script = 'POSIX path of (choose folder with prompt "%s")' % str(body.get("prompt") or "사진이 들어 있는 폴더를 선택하세요").replace('"', "'")
        try:
            # 맥 앱의 창 뒤에 가려지지 않게, 선택 창을 맨 앞으로 가져온 뒤 띄운다
            front = ["-e", "try", "-e", "activate", "-e", "end try"]
            done = subprocess.run(["osascript", *front, "-e", script], capture_output=True, text=True, timeout=600)
        except Exception as exc:
            raise ApiError("폴더 선택 창을 열 수 없습니다: %s" % exc)
        if done.returncode != 0:
            return {"path": ""}  # 취소
        return {"path": done.stdout.strip()}

    def api_post_settings(self, body: Dict[str, Any]) -> Dict[str, Any]:
        _, library = self.app.need()
        if self.app.scanner.running() and body.get("sim_level"):
            raise ApiError("스캔이 끝난 뒤에 바꿀 수 있습니다.", 409)
        library.set_levels(body.get("bad_level"), body.get("sim_level"))
        return self.app.status(self.year)

    def api_get_options(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        return {
            "categories": categories.all_categories(),
            "reasons": quality.REASONS,
            "bad_levels": quality.LEVEL_LABELS,
            "sim_levels": grouping.LEVEL_LABELS,
            "schemes": periods.SCHEME_LABELS,
            "units": periods.UNIT_LABELS,
        }

    def api_post_classify(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """분류 방법(내용별/기간별), 기간 단위, 직접 정한 기간을 바꾼다."""
        _, library = self.app.need()
        library.set_classify(body.get("scheme"), body.get("unit"), body.get("custom"))
        return self.app.status(self.year)

    def api_get_periods(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        _, library = self.app.need()
        return library.period_overview()

    # ---------- API: 목록 ----------
    def api_get_bad(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        _, library = self.app.need()
        reason = query.get("reason", [""])[0]
        with library.lock:
            flagged = [it for it in library.alive(self.year) if library.reasons(it)]
            by_reason: Dict[str, int] = {}
            for it in flagged:
                for r in library.reasons(it):
                    by_reason[r] = by_reason.get(r, 0) + 1
            if reason:
                flagged = [it for it in flagged if reason in library.reasons(it)]
            flagged.sort(key=sort_key_time)
            page, offset, total = _page(flagged, query)
            return {
                "items": [library.item_json(it) for it in page], "offset": offset, "total": total,
                "reasons": by_reason,
                "delete": sum(1 for it in flagged if library.effective(it) == "delete"),
            }

    def api_get_groups(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        _, library = self.app.need()
        which = query.get("filter", ["all"])[0]
        with library.lock:
            groups = library.groups_in(self.year)
            if which == "todo":
                groups = [g for g in groups if not library.group_resolved(g)]
            elif which == "done":
                groups = [g for g in groups if library.group_resolved(g)]
            page, offset, total = _page(groups, query, 30)
            return {"groups": [library.group_json(g) for g in page], "offset": offset, "total": total}

    def api_get_buckets(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        _, library = self.app.need()
        return library.bucket_tree(self.year)

    def api_get_items(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        _, library = self.app.need()
        k0 = query.get("k0", [""])[0]
        k1 = query.get("k1", [""])[0]
        state = query.get("state", [""])[0]
        with library.lock:
            items = library.items_in(k0, k1, self.year) if (k0 or k1) else library.alive(self.year)
            if state:
                items = [it for it in items if library.effective(it) == state]
            items.sort(key=sort_key_time)
            page, offset, total = _page(items, query)
            return {"items": [library.item_json(it) for it in page], "offset": offset, "total": total, "bytes": sum(it.size for it in items)}

    def api_get_errors(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        _, library = self.app.need()
        with library.lock:
            failed = [it for it in library.items.values() if it.err and not it.gone and library.in_years(it, self.year)]
            return {"items": [{"name": it.name or it.key, "reason": it.err} for it in failed[:200]], "total": len(failed)}

    # ---------- API: 선택 ----------
    def api_post_decide(self, body: Dict[str, Any]) -> Dict[str, Any]:
        _, library = self.app.need()
        library.decide(body.get("ids") or [], body.get("decision"))
        return {"counts": library.counts(self.year)}

    def api_post_decide_bucket(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """분류 탭: 지금 보고 있는 분류(또는 기간)의 사진을 한 번에 남기기/삭제 예정으로."""
        _, library = self.app.need()
        k0, k1 = str(body.get("k0") or ""), str(body.get("k1") or "")
        if not k0:
            raise ApiError("분류를 먼저 골라 주세요.")
        if body.get("decision") not in ("keep", "delete"):
            raise ApiError("알 수 없는 선택입니다.")
        with library.lock:
            ids = [it.id for it in library.items_in(k0, k1, self.year)]
        changed = library.decide(ids, body.get("decision"))
        return {"changed": changed, "counts": library.counts(self.year)}

    def api_post_decide_bad(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """잘못 찍힌 사진 전체(또는 한 사유)를 한 번에 남기기/삭제로."""
        _, library = self.app.need()
        reason = body.get("reason") or ""
        with library.lock:
            ids = [it.id for it in library.alive(self.year) if library.reasons(it) and (not reason or reason in library.reasons(it))]
        library.decide(ids, body.get("decision"))
        return {"counts": library.counts(self.year)}

    def api_post_group(self, body: Dict[str, Any]) -> Dict[str, Any]:
        _, library = self.app.need()
        group_id = int(body.get("group") or 0)
        if not library.resolve_group(group_id, str(body.get("action") or "keep"), body.get("keep")):
            raise ApiError("이 묶음의 사진을 찾을 수 없습니다. ‘다시 스캔’을 눌러 주세요.")
        with library.lock:
            group = next((g for g in library.groups if g["id"] == group_id), None)
            return {"group": library.group_json(group) if group else None, "counts": library.counts(self.year)}

    def api_post_groups_resolve_all(self, body: Dict[str, Any]) -> Dict[str, Any]:
        _, library = self.app.need()
        return {"resolved": library.resolve_all_groups(year=self.year), "counts": library.counts(self.year)}

    def api_post_assign(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """선택한 사진을 다른 분류(내용) 또는 다른 기간으로 직접 옮긴다. key 가 비면 자동 분류로 되돌린다."""
        _, library = self.app.need()
        ids = body.get("ids") or []
        key = str(body.get("key") or "")
        if body.get("dim") == "period":
            library.set_period(ids, key or None)
        else:
            if key and key not in categories.valid_ids():
                raise ApiError("없는 분류입니다.")
            library.set_category(ids, key or None)
        return {"counts": library.counts(self.year)}

    # ---------- API: 실행 ----------
    def _exclusive(self, name: str, fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        with self.app.lock:
            if self.app.busy:
                raise ApiError("다른 작업(%s)이 진행 중입니다." % self.app.busy, 409)
            self.app.busy = name
            self.app.progress = None
        try:
            return fn()
        finally:
            self.app.busy = ""
            self.app.progress = None

    def api_post_apply_delete(self, body: Dict[str, Any]) -> Dict[str, Any]:
        source, library = self.app.need_idle()
        expected = body.get("expected")
        year = self.year  # 연도를 골라 보고 있으면 그 해의 사진만 지운다
        if expected is not None and int(expected) != len(library.to_delete(year)):
            raise ApiError("삭제할 사진 수가 화면과 다릅니다. 목록을 새로 고친 뒤 다시 확인해 주세요.", 409)
        result = self._exclusive("삭제", lambda: actions.apply_delete(library, source, year))
        result["counts"] = library.counts(self.year)
        return result

    def api_post_apply_delete_album(self, body: Dict[str, Any]) -> Dict[str, Any]:
        source, library = self.app.need_idle()
        if not source.albums:
            raise ApiError("사진 앱 보관함이나 iCloud 사진에서만 쓸 수 있는 기능입니다.")
        year = self.year
        return self._exclusive("앨범에 모으기", lambda: actions.collect_delete_album(library, source, year))

    def api_post_apply_classify(self, body: Dict[str, Any]) -> Dict[str, Any]:
        source, library = self.app.need_idle()
        buckets = [str(b) for b in (body.get("buckets") or [])]
        if not buckets:
            raise ApiError("적용할 분류를 하나 이상 선택해 주세요.")
        if body.get("scheme") not in (None, library.scheme.mode):
            raise ApiError("분류 방법이 화면과 다릅니다. 목록을 새로 고친 뒤 다시 확인해 주세요.", 409)
        year = self.year  # 연도를 골라 보고 있으면 그 해의 사진만 분류한다
        if source.albums:
            result = self._exclusive("분류", lambda: actions.apply_classify_photos(library, source, buckets, year))
        else:
            mode = "copy" if body.get("mode") == "copy" else "move"
            result = self._exclusive("분류", lambda: actions.apply_classify_folder(library, source, str(body.get("dest") or ""), buckets, mode, year))
        result["counts"] = library.counts(self.year)
        return result

    def api_post_apply_undo_classify(self, body: Dict[str, Any]) -> Dict[str, Any]:
        source, library = self.app.need_idle()
        if source.kind != "folder":
            raise ApiError("폴더 모드에서만 되돌릴 수 있습니다.")
        result = self._exclusive("되돌리기", lambda: actions.undo_classify(library, source))
        result["counts"] = library.counts(self.year)
        return result

    def api_post_reveal(self, body: Dict[str, Any]) -> Dict[str, Any]:
        source, library = self.app.need()
        item = library.items.get(int(body.get("id") or 0))
        if item is None or source.kind != "folder" or sys.platform != "darwin":
            raise ApiError("Finder에서 볼 수 없는 사진입니다.")
        subprocess.run(["open", "-R", str(source.path(item.key))], check=False)  # type: ignore[attr-defined]
        return {"ok": True}


def make_server(app: App, port: int = 0) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    last_error: Optional[Exception] = None
    for candidate in ([port] if port else [8765, 8766, 8767, 8768, 0]):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), handler)
            server.daemon_threads = True
            app.port = server.server_address[1]
            return server
        except OSError as exc:
            last_error = exc
    raise SystemExit("서버를 시작할 수 없습니다: %s" % last_error)
