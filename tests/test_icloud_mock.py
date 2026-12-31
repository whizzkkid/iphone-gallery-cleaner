"""iCloud 계정 로그인: 가짜 pyicloud 로 로그인 → 확인 코드 → 목록 → 스캔 → 삭제 → 앨범을 시험한다.

실제 Apple 서버로는 시험하지 않는다 (계정이 필요하다).
"""
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest
from PIL import Image, ImageFilter

import fake_icloud
from conftest import make_photo
from gallery_cleaner import actions, paths
from gallery_cleaner.library import Library
from gallery_cleaner.scanner import Scanner
from gallery_cleaner.server import App, make_server
from gallery_cleaner.sources import icloud
from gallery_cleaner.sources.base import SourceError

REAL_SLEEP = time.sleep
APPLE_ID = "honggildong@icloud.com"
PASSWORD = "correct horse battery staple 9!"


def local(year, month, day, hour=12):
    return time.mktime((year, month, day, hour, 0, 0, 0, 0, -1))


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """2023년 2장 + 2024년 3장(연속 촬영 2장 포함, 한 장 흐림) + 동영상 1 + WebP 그림 1."""
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(icloud, "MIN_PYTHON", (3, 0))
    saved = {name: sys.modules.get(name) for name in list(sys.modules) if name == "pyicloud" or name.startswith("pyicloud.")}
    w = fake_icloud.install()
    w.accounts[APPLE_ID] = PASSWORD
    w.add("A1", "IMG_0001.HEIC", make_photo(1), local(2023, 3, 1), favorite=True)
    w.add("A2", "IMG_0002.HEIC", make_photo(2), local(2023, 9, 9))
    burst = make_photo(20, (1300, 1000))
    w.add("B1", "IMG_0010.HEIC", burst.crop((0, 0, 1200, 900)), local(2024, 5, 5), burst="BURST-1")
    w.add("B2", "IMG_0011.HEIC", burst.crop((12, 8, 1212, 908)).filter(ImageFilter.GaussianBlur(7)), local(2024, 5, 5) + 2, burst="BURST-1")
    w.add("B3", "IMG_0012.JPG", make_photo(3), local(2024, 8, 1))
    w.add("V1", "IMG_0020.MOV", None, local(2024, 8, 2), item_type="movie")
    w.add("G1", "sticker.webp", None, local(2024, 8, 3), item_type="movie")   # pyicloud 는 모르는 형식(WebP 등)을 동영상으로 알려 준다
    monkeypatch.setattr(time, "sleep", lambda seconds: w.requests.append(("sleep", seconds)))
    yield w
    for name in [n for n in sys.modules if n == "pyicloud" or n.startswith("pyicloud.")]:
        del sys.modules[name]
    sys.modules.update({k: v for k, v in saved.items() if v is not None})


def signed_in(world):
    login = icloud.sign_in(APPLE_ID, PASSWORD)
    assert login.needs_code
    login.verify(world.code)
    return icloud.ICloudSource(login)


def scan(source, years=None):
    library = Library(paths.source_dir(source.id))
    scanner = Scanner()
    scanner.prepare(library, source, use_ai=False, then=years, auto=True)
    scanner.join(120)
    return library, scanner


# ---------- 로그인 ----------
def test_wrong_password_and_other_login_errors(world):
    assert icloud.available() == (True, "")
    with pytest.raises(SourceError) as wrong:
        icloud.sign_in(APPLE_ID, "nope")
    assert "Apple ID 또는 비밀번호가 맞지 않습니다" in str(wrong.value) and "nope" not in str(wrong.value)
    with pytest.raises(SourceError, match="잠겨"):
        icloud.sign_in("locked@example.com", "x")
    with pytest.raises(SourceError, match="인터넷 연결"):
        icloud.sign_in("offline@example.com", "x")
    with pytest.raises(SourceError, match="Apple ID"):
        icloud.sign_in("not-an-email", "x")
    with pytest.raises(SourceError, match="비밀번호를 입력"):
        icloud.sign_in(APPLE_ID, "")
    assert icloud.remembered() == ""


def test_code_is_asked_checked_and_can_be_sent_again(world):
    login = icloud.sign_in(APPLE_ID, PASSWORD)
    assert login.needs_code and login.method == "trusted_device" and "허용" in login.hint()
    assert world.code_requests == 1
    with pytest.raises(SourceError, match="6자리"):
        login.verify("12")
    with pytest.raises(SourceError, match="새 코드를 보냈으니"):
        login.verify("000000")
    assert world.code_requests == 2          # 틀리면 새 코드를 자동으로 요청한다
    login.resend()
    assert world.code_requests == 3
    login.verify(" 123 456 ")                # 띄어 써도 된다
    assert not login.needs_code and APPLE_ID in world.trusted

    world.method = "sms"                     # 문자 메시지 방식: 틀리면 False 를 돌려준다
    world.trusted.clear()
    sms = icloud.sign_in(APPLE_ID, PASSWORD)
    assert "문자 메시지" in sms.hint()
    with pytest.raises(SourceError, match="확인 코드가 맞지 않습니다"):
        sms.verify("999999")
    world.method = "security_key"
    with pytest.raises(SourceError, match="보안 키"):
        icloud.sign_in(APPLE_ID, PASSWORD)


def test_saved_login_is_reused_and_can_be_forgotten(world, tmp_path):
    assert icloud.resume(APPLE_ID) is None
    source = signed_in(world)
    assert icloud.remembered() == APPLE_ID and icloud.mask(APPLE_ID) == "ho•••@icloud.com"
    folder = icloud.session_dir()
    if sys.platform != "win32":
        assert (folder.stat().st_mode & 0o777) == 0o700
    again = icloud.resume(icloud.remembered())           # 다음에 켰을 때: 비밀번호 없이
    assert again is not None and not again.needs_code
    assert len(icloud.ICloudSource(again).list()) == 6
    assert source.id == icloud.ICloudSource(again).id and APPLE_ID not in source.id
    assert APPLE_ID not in json.dumps(source.describe(), ensure_ascii=False)
    # 비밀번호는 어디에도 저장되지 않는다
    for path in (tmp_path / "home").rglob("*"):
        if path.is_file():
            assert PASSWORD.encode() not in path.read_bytes(), path
    source.sign_out()
    assert world.logged_out == [APPLE_ID] and icloud.remembered() == ""
    assert [p.name for p in folder.iterdir()] == []
    assert icloud.resume(APPLE_ID) is None


# ---------- 목록 / 스캔 ----------
def test_list_keeps_images_only_and_reads_dates(world):
    source = signed_in(world)
    entries = {e.key: e for e in source.list()}
    assert sorted(entries) == ["A1", "A2", "B1", "B2", "B3", "G1"]      # 동영상은 빼고, WebP는 확장자로 알아본다
    assert source.videos == 1 and not source.partial
    a1 = entries["A1"]
    assert a1.name == "IMG_0001.HEIC" and a1.favorite and (a1.width, a1.height) == (4032, 3024)
    assert abs(a1.taken - local(2023, 3, 1)) < 1 and a1.mtime > a1.taken
    assert entries["B1"].burst == "BURST-1" and entries["B3"].burst == ""


def test_scan_one_year_downloads_only_that_year(world):
    source = signed_in(world)
    library, scanner = scan(source, ["2023"])
    assert scanner.snapshot()["state"] == "done", scanner.snapshot()
    assert sorted(it.name for it in library.alive()) == ["IMG_0001.HEIC", "IMG_0002.HEIC"]
    downloads = [r for r in world.requests if r[0] == "download"]
    assert sorted(set(r[1] for r in downloads)) == ["A1", "A2"] and {r[2] for r in downloads} == {"medium"}
    plan = {row["key"]: (row["total"], row["pending"]) for row in library.year_plan(False)}
    assert plan == {"2024": (4, 4), "2023": (2, 0)}
    item = library.by_key["A1"]
    assert (item.width, item.height) == (4032, 3024) and item.favorite and not item.q.get("lowres")
    assert abs(item.taken - local(2023, 3, 1)) < 1


def test_full_scan_groups_bursts_and_reports_unreadable(world):
    source = signed_in(world)
    library, scanner = scan(source)
    assert sorted(it.name for it in library.alive()) == ["IMG_0001.HEIC", "IMG_0002.HEIC", "IMG_0010.HEIC", "IMG_0011.HEIC", "IMG_0012.JPG"]
    assert [sorted(library.items[i].name for i in g["members"]) for g in library.groups] == [["IMG_0010.HEIC", "IMG_0011.HEIC"]]
    assert library.reasons(library.by_key["B2"]) == ("blur",)
    assert "이미지를 받지 못했습니다" in library.by_key["G1"].err      # 열 수 있는 이미지가 없는 파일


def test_small_preview_only_is_marked_lowres(world):
    asset = next(a for a in world.assets if a.id == "A2")
    del asset.versions["medium"]
    source = signed_in(world)
    library, _ = scan(source, ["2023"])
    assert library.by_key["A2"].q.get("lowres") == 1 and not library.by_key["A1"].q.get("lowres")
    assert ("download", "A2", "thumb") in world.requests


def test_rate_limit_waits_and_expired_login_stops_the_scan(world):
    source = signed_in(world)
    source.list()
    world.fail_next = [fake_icloud.PhotosRateLimited("slow down", retry_after=7)]
    image, info = source.open_image("A1", 1024)
    assert info["way"] == "medium" and ("sleep", 7.0) in world.requests

    library = Library(paths.source_dir(source.id))
    scanner = Scanner()
    scanner.prepare(library, source, use_ai=False)
    scanner.join(60)
    assert scanner.snapshot()["state"] == "choose"
    world.fail_always = fake_icloud.PhotosApiError("Misdirected", status=421)   # 스캔 도중 로그인이 만료됨
    scanner.start(library, source, use_ai=False, relist=False)
    scanner.join(60)
    snap = scanner.snapshot()
    assert snap["state"] == "done" and "로그인이 만료" in snap["warning"] and snap["failed"] == 0
    assert not any(it.err for it in library.items.values())         # 남은 사진은 '읽지 못함'으로 적지 않는다
    assert library.counts()["pending"] == 6 and library.alive() == []

    # 목록을 읽다가 만료되면 스캔이 오류로 끝나고 이유를 알려 준다
    scanner.prepare(library, source, use_ai=False)
    scanner.join(60)
    snap = scanner.snapshot()
    assert snap["state"] == "error" and "로그인이 만료" in snap["message"]


def test_incomplete_list_does_not_drop_known_photos(world):
    source = signed_in(world)
    library, _ = scan(source)
    assert len(library.alive()) == 5
    world.truncate_list = 3                                           # 이번에는 목록이 중간에 끊겼다
    scanner = Scanner()
    scanner.prepare(library, source, use_ai=False)
    scanner.join(60)
    assert source.partial and len(library.alive()) == 5
    assert "끝까지 받지 못했습니다" in scanner.snapshot()["warning"]


def test_list_continues_after_a_short_page(world):
    """Apple이 중간에 적게 돌려줘도(라이브러리는 거기서 멈춘다) 이어서 끝까지 받는다."""
    world.page_size = 4
    for n in range(30):
        world.add("X%02d" % n, "IMG_1%03d.JPG" % n, None, local(2022, 1, 1) + n)
    world.short_page = (8, 1)                      # 아홉 번째 사진부터의 요청이 한 장만 돌려준다
    source = signed_in(world)
    entries = source.list()
    assert len(entries) == 36 and len({e.key for e in entries}) == 36 and source.videos == 1
    assert not source.partial and (source.expected, source.seen) == (37, 37)
    # 방해가 없을 때는 요청을 더 보내지 않는다
    world.requests.clear()
    assert len(source.list()) == 36
    assert len([r for r in world.requests if r[0] == "page"]) == 10     # 37장 ÷ 4장 = 10번


def test_list_reports_total_and_years_and_can_stop_early(world):
    """목록을 읽는 동안 전체 개수와 연도별 수를 알리고, 중간에 멈추면 읽은 데까지만 돌려준다."""
    world.page_size = 4
    for n in range(60):
        world.add("Y%02d" % n, "IMG_2%03d.JPG" % n, None, local(2022 if n < 25 else 2021, 6, 1) + n)
    source = signed_in(world)
    assert source.can_stop_list
    calls = []

    def progress(count):
        calls.append((count, source.expected, dict(source.tally)))
        if count >= 20:
            source.stop_list()

    entries = source.list(progress)
    assert calls[0] == (0, 67, {})                        # 읽기 전에 전체 개수부터
    assert [c[0] for c in calls] == [0, 20, 20]           # 20개에서 멈춤
    assert len(entries) == 19 and source.videos == 1 and (source.expected, source.seen) == (67, 20)
    assert source.partial and source.stopped_early
    assert source.tally == {"2023": 2, "2024": 4, "2022": 13} and source.reading_year == "2022"
    assert len([r for r in world.requests if r[0] == "page"]) == 5      # 멈춘 뒤에는 더 받지 않는다

    # 멈추지 않으면 끝까지 읽고, 연도별 수가 다 찬다
    entries = source.list()
    assert len(entries) == 66 and not source.partial and not source.stopped_early
    assert source.tally == {"2023": 2, "2024": 4, "2022": 25, "2021": 35}


def test_photos_service_errors_are_explained(world):
    source = signed_in(world)
    world.photos_error = fake_icloud.PyiCloudServiceNotActivatedException("iCloud Photo Library not finished indexing. Please try again in a few minutes.")
    with pytest.raises(SourceError, match="아직 준비하고"):
        source.list()
    world.photos_error = fake_icloud.PyiCloudAPIResponseException("Unable to request PCS access!")
    with pytest.raises(SourceError, match="고급 데이터 보호"):
        source.list()
    world.photos_error = fake_icloud.PyiCloudServiceNotActivatedException("Webservice not available: ckdatabasews")
    with pytest.raises(SourceError, match="웹에서 iCloud 데이터 접근"):
        source.list()


# ---------- 삭제 / 앨범 ----------
def test_delete_moves_to_recently_deleted_one_by_one(world):
    source = signed_in(world)
    library, _ = scan(source)
    library.decide([library.by_key["A2"].id, library.by_key["B3"].id], "delete")
    library.decide([library.by_key["B2"].id], "keep")
    world.refuse_delete.add("B3")
    ticks = []
    source.progress = lambda done, total: ticks.append((done, total))
    result = actions.apply_delete(library, source)
    assert ticks == [(0, 2), (1, 2)]
    assert world.deleted == ["A2"] and result["deleted"] == 1
    assert result["failed_count"] == 1 and "받아들이지 않았습니다" in result["failed"][0]["reason"]
    assert "최근 삭제된 항목" in result["note"]
    assert library.by_key["A2"].gone and not library.by_key["B3"].gone

    # 공유 보관함의 사진은 지우지 않는다
    shared = next(a for a in world.assets if a.id == "A1")
    shared.asset_record.zoneID.zoneName = "SharedSync-1234"
    assert "공유 보관함" in source.delete([("A1", [])])["failed"]["A1"]
    # 로그인이 만료되면 나머지는 시도하지 않는다
    world.fail_always = fake_icloud.PyiCloudAuthRequiredException("450")
    before = len(world.requests)
    out = source.delete([("B1", []), ("B2", [])])
    assert out["deleted"] == [] and all("로그인이 만료" in reason for reason in out["failed"].values())
    assert len([r for r in world.requests[before:] if r[0] == "delete"]) == 1


def test_classify_and_delete_candidates_go_into_albums(world):
    source = signed_in(world)
    library, _ = scan(source)
    library.set_classify(scheme="period", unit="year")
    result = actions.apply_classify_photos(library, source)
    assert {c["label"]: c["count"] for c in result["by_category"]} == {"정리 · 2024년": 2, "정리 · 2023년": 2}
    assert sorted(world.albums["정리 · 2023년"].members) == ["A1", "A2"]
    assert [r[1] for r in world.requests if r[0] == "create_album"] == ["정리 · 2023년", "정리 · 2024년"]   # 오래된 해부터
    # 다시 적용하면 앨범을 새로 만들지 않고, 이미 든 사진은 알려 준다
    again = actions.apply_classify_photos(library, source)
    assert len([r for r in world.requests if r[0] == "create_album"]) == 2
    assert again["failed_count"] == 2 and "이미 들어 있는" in again["failed"][0]["reason"]
    collected = actions.collect_delete_album(library, source)      # 흐린 사진 1장
    assert collected["added"] == 1 and world.albums["정리 · 삭제 후보"].members == ["B2"]


# ---------- 화면이 쓰는 API ----------
class Client:
    def __init__(self, app, port):
        self.app, self.base = app, "http://127.0.0.1:%d" % port

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + "/api/" + path, data=data, headers={"X-Token": self.app.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return {"http": exc.code, **json.loads(exc.read().decode("utf-8"))}

    def settle(self):
        for _ in range(600):
            status = self.call("status")
            if status["scan"]["state"] != "running":
                return status
            time.sleep(0.05)
        raise AssertionError("스캔이 끝나지 않았습니다")


@pytest.fixture()
def api(world, monkeypatch):
    monkeypatch.setattr(time, "sleep", REAL_SLEEP)  # 서버를 기다릴 때는 진짜로 쉬어야 한다
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = App()
    app.use_ai = False
    server = make_server(app, port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Client(app, port)
    server.shutdown()
    server.server_close()
    if app.source is not None:
        app.close_source()


def test_api_login_code_scan_and_logout(api, world, tmp_path):
    status = api.call("status")
    assert status["icloud"] == {"available": True, "note": "", "saved": ""}

    wrong = api.call("icloud/login", {"apple_id": APPLE_ID, "password": "wrong"})
    assert wrong["http"] == 400 and "비밀번호가 맞지 않습니다" in wrong["error"]
    assert api.call("icloud/verify", {"code": "123456"})["http"] == 409      # 로그인부터 해야 한다

    first = api.call("icloud/login", {"apple_id": APPLE_ID, "password": PASSWORD})
    assert first == {"need_code": True, "hint": first["hint"], "account": "ho•••@icloud.com"} and "6자리" in first["hint"]
    assert api.call("status")["source"] is None
    bad = api.call("icloud/verify", {"code": "111111"})
    assert bad["http"] == 400 and "새 코드를 보냈으니" in bad["error"]
    assert "hint" in api.call("icloud/resend", {})
    opened = api.call("icloud/verify", {"code": world.code})
    assert opened["need_code"] is False and opened["source"]["kind"] == "icloud" and opened["source"]["albums"] is True
    assert opened["source"]["label"] == "iCloud 사진 · ho•••@icloud.com"

    status = api.settle()
    assert status["scan"]["state"] == "choose"
    assert {row["key"]: row["pending"] for row in status["plan"]["years"]} == {"2024": 4, "2023": 2}
    api.call("scan", {"years": ["2023"]})
    status = api.settle()
    assert status["counts"]["total"] == 2 and status["counts"]["pending"] == 4

    # 화면에 보이는 큰 이미지도 iCloud에서 받아 온다
    item = api.call("items?k0=&k1=")["items"][0]
    request = urllib.request.Request("%s/full/%d.jpg?t=%s" % (api.base, item["id"], api.app.token))
    with urllib.request.urlopen(request, timeout=30) as response:
        assert Image.open(response).size[0] >= 1000

    # 분류는 앨범으로, 삭제는 '최근 삭제된 항목'으로
    api.call("decide", {"ids": [item["id"]], "decision": "delete"})
    deleted = api.call("apply/delete", {"expected": 1})
    assert deleted["deleted"] == 1 and len(world.deleted) == 1 and "최근 삭제된 항목" in deleted["note"]
    assert api.app.progress is None and api.call("status")["progress"] is None

    # 껐다 켠 것처럼: 닫고, 저장된 로그인으로 비밀번호 없이 이어서
    api.call("close", {})
    assert api.call("status")["icloud"]["saved"] == "ho•••@icloud.com"
    resumed = api.call("icloud/resume", {})
    assert resumed["source"]["kind"] == "icloud"
    status = api.settle()
    assert status["scan"]["state"] == "choose" and status["counts"]["total"] == 1

    # 로그아웃하면 저장된 로그인이 지워지고, 비밀번호는 어디에도 남지 않는다
    api.call("scan/skip", {})
    out = api.call("icloud/logout", {})
    assert out["source"] is None and out["icloud"]["saved"] == ""
    assert world.logged_out == [APPLE_ID]
    assert api.call("icloud/resume", {})["http"] == 401
    assert world.seen_passwords == ["wrong", PASSWORD]
    for path in (tmp_path / "home").rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert PASSWORD.encode() not in data and APPLE_ID.encode() not in data, path


def test_api_shows_list_progress_and_stops_the_list_early(api, world):
    world.page_size = 5
    world.page_delay = 0.2
    for n in range(60):
        world.add("Y%02d" % n, "IMG_2%03d.JPG" % n, make_photo(40 + n % 3, (320, 240)), local(2022 if n < 25 else 2021, 6, 1) + n)
    api.call("icloud/login", {"apple_id": APPLE_ID, "password": PASSWORD})
    api.call("icloud/verify", {"code": world.code})
    for _ in range(200):                                   # 목록을 읽는 동안의 화면 정보
        scan = api.call("status")["scan"]
        if scan["phase"] == "list" and scan["done"] >= 20:
            break
        time.sleep(0.05)
    assert scan["state"] == "running" and scan["job"] == "prepare" and scan["total"] == 67
    listing = scan["listing"]
    assert listing["can_stop"] and listing["reading"] and listing["sec"] is None
    assert [row["key"] for row in listing["years"]][:2] == ["2024", "2023"] and sum(row["count"] for row in listing["years"]) <= 20

    api.call("scan/list-stop", {})
    status = api.settle()
    assert status["scan"]["state"] == "choose" and "읽고 멈췄습니다" in status["scan"]["warning"]
    read = sum(row["total"] for row in status["plan"]["years"])
    assert 19 <= read < 66 and status["plan"]["partial_year"] in ("2022", "2021")
    assert status["scan"]["listing"] is None

    # 읽은 해만 먼저 살펴본 뒤, 목록을 다시 끝까지 읽으면 나머지가 나온다 (살펴본 것은 그대로)
    api.call("scan", {"years": ["2024", "2023"]})
    status = api.settle()
    assert status["counts"]["total"] == 5
    world.page_delay = 0.0
    api.call("scan/prepare", {})
    status = api.settle()
    plan = {row["key"]: (row["total"], row["pending"]) for row in status["plan"]["years"]}
    # 2024년의 1장은 받을 수 없던 파일이라 다음에 다시 시도할 사진으로 남는다
    assert plan == {"2024": (4, 1), "2023": (2, 0), "2022": (25, 25), "2021": (35, 35)}
    assert status["plan"]["partial_year"] == "" and status["scan"]["warning"] == ""
    assert status["counts"]["total"] == 5


def test_api_cancelled_login_leaves_nothing_behind(api, world):
    other = "second.person@example.com"
    world.accounts[other] = "another password"
    folder = icloud.session_dir()
    api.call("icloud/login", {"apple_id": APPLE_ID, "password": PASSWORD})
    assert sorted(p.suffix for p in folder.iterdir()) == [".cookiejar", ".session"]     # 코드 확인 전에도 파일이 생긴다
    assert api.call("icloud/cancel", {}) == {"ok": True}
    assert list(folder.iterdir()) == [] and api.call("icloud/verify", {"code": world.code})["http"] == 409

    # 저장된 로그인이 있을 때 다른 계정으로 하다 만 로그인은 그 계정 것만 지운다
    api.call("icloud/login", {"apple_id": APPLE_ID, "password": PASSWORD})
    api.call("icloud/verify", {"code": world.code})
    api.settle()
    api.call("scan/skip", {})
    api.call("close", {})
    api.call("icloud/login", {"apple_id": other, "password": "another password"})
    assert len(list(folder.iterdir())) == 5
    api.call("icloud/cancel", {})
    assert sorted(p.name for p in folder.iterdir()) == ["account.json", "honggildongicloudcom.cookiejar", "honggildongicloudcom.session"]
    assert api.call("icloud/resume", {})["source"]["kind"] == "icloud"
    api.settle()


def test_api_reports_when_icloud_login_is_unavailable(api, monkeypatch):
    monkeypatch.setattr(icloud, "MIN_PYTHON", (99, 0))
    status = api.call("status")
    assert status["icloud"]["available"] is False and "파이썬 3.10 이상" in status["icloud"]["note"]
    refused = api.call("icloud/login", {"apple_id": APPLE_ID, "password": PASSWORD})
    assert refused["http"] == 400 and "파이썬 3.10 이상" in refused["error"]
