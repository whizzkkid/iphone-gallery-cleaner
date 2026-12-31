"""연도를 골라서 스캔하기, 예상 시간, 분류 탭에서 삭제 예정으로 표시하기."""
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest
from PIL import Image

from gallery_cleaner import paths
from gallery_cleaner import scanner as scanner_module
from gallery_cleaner.library import Library
from gallery_cleaner.scanner import Scanner
from gallery_cleaner.server import App, make_server
from gallery_cleaner.sources.folder import FolderSource

from conftest import make_photo, save_jpeg


def local(year, month, day, hour=12):
    return time.mktime((year, month, day, hour, 0, 0, 0, 0, -1))


@pytest.fixture()
def years(tmp_path, monkeypatch):
    """2022년 3장, 2023년 2장, 2024년 1장 + 촬영 정보 없는 그림 1장(파일 날짜 2024년).

    파일 날짜는 모두 2025년 이후로 바꿔 둔다: 연도는 파일 날짜가 아니라 찍은 날짜로 나눠야 한다.
    """
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    root = tmp_path / "사진"
    shots = [("A1", 2022, 3, 1), ("A2", 2022, 7, 9), ("A3", 2022, 12, 31), ("B1", 2023, 1, 1), ("B2", 2023, 8, 15), ("C1", 2024, 5, 5)]
    for seed, (name, y, m, d) in enumerate(shots):
        path = save_jpeg(make_photo(300 + seed, (640, 480)), root / ("%s.JPG" % name), local(y, m, d))
        os.utime(str(path), (local(2025, 6, 1), local(2025, 6, 1)))
    Image.new("RGB", (400, 300), (30, 120, 200)).save(str(root / "N1.PNG"))
    os.utime(str(root / "N1.PNG"), (local(2024, 2, 10), local(2024, 2, 10)))
    return root


def open_library(root):
    source = FolderSource(str(root))
    return source, Library(paths.source_dir(source.id))


def wait(scanner, state):
    scanner.join(120)
    assert scanner.snapshot()["state"] == state, scanner.snapshot()


def plan(library, with_ai=False):
    return {row["key"]: (row["total"], row["pending"]) for row in library.year_plan(with_ai)}


def test_prepare_waits_for_a_choice_and_scans_only_chosen_years(years):
    source, library = open_library(years)
    scanner = Scanner()
    assert scanner.prepare(library, source, use_ai=False)
    wait(scanner, "choose")
    snap = scanner.snapshot()
    assert snap["job"] == "prepare" and not snap["info"]
    # 연도는 최근부터, 찍은 날짜(EXIF) 기준. 촬영 정보가 없는 그림은 파일 날짜의 연도.
    assert [row["key"] for row in library.year_plan(False)] == ["2024", "2023", "2022"]
    assert plan(library) == {"2024": (2, 2), "2023": (2, 2), "2022": (3, 3)}
    assert library.alive() == [] and library.counts()["pending"] == 7
    assert scanner.speed["basis"] == "default" and scanner.speed["sec"] > 0  # 사진이 적으면 재지 않는다

    assert scanner.start(library, source, use_ai=False, years=["2023"], relist=False)
    wait(scanner, "done")
    assert sorted(it.name for it in library.alive()) == ["B1.JPG", "B2.JPG"]
    assert plan(library) == {"2024": (2, 2), "2023": (2, 0), "2022": (3, 3)}
    assert library.counts()["pending"] == 5

    # 나중에 다른 연도를 이어서
    scanner.prepare(library, source, use_ai=False)
    wait(scanner, "choose")
    scanner.start(library, source, use_ai=False, years=["2022", "2024"], relist=False)
    wait(scanner, "done")
    assert len(library.alive()) == 7 and library.counts()["pending"] == 0
    assert all(pending == 0 for _, pending in plan(library).values())

    # 더 볼 사진이 없으면 고르는 화면 없이 끝난다
    scanner.prepare(library, source, use_ai=False)
    wait(scanner, "done")
    assert "새로 살펴볼 사진이 없습니다" in scanner.snapshot()["info"]


def test_undated_photos_form_their_own_row(years, monkeypatch):
    source, library = open_library(years)
    scanner = Scanner()
    scanner.prepare(library, source, use_ai=False)
    wait(scanner, "choose")
    item = library.by_key["N1.PNG"]
    item.mtime = 0.0  # 날짜를 전혀 알 수 없는 사진
    assert library.year_key(item) == "none"
    rows = library.year_plan(False)
    assert rows[-1]["key"] == "none" and rows[-1]["pending"] == 1  # 맨 뒤에 따로
    scanner.start(library, source, use_ai=False, years=["none"], relist=False)
    wait(scanner, "done")
    assert [it.name for it in library.alive()] == ["N1.PNG"]


def test_skip_shows_what_was_already_scanned(years):
    source, library = open_library(years)
    scanner = Scanner()
    scanner.prepare(library, source, use_ai=False, then=["2022"], auto=True)   # --years 2022
    wait(scanner, "done")
    assert sorted(it.name for it in library.alive()) == ["A1.JPG", "A2.JPG", "A3.JPG"]
    scanner.prepare(library, source, use_ai=False)
    wait(scanner, "choose")
    scanner.skip()
    assert scanner.snapshot()["state"] == "done"
    assert len(library.alive()) == 3


def test_auto_without_years_scans_everything(years):
    source, library = open_library(years)
    scanner = Scanner()
    scanner.prepare(library, source, use_ai=False, then=None, auto=True)      # --years all
    wait(scanner, "done")
    assert len(library.alive()) == 7


def test_speed_is_sampled_first_and_then_taken_from_the_real_scan(tmp_path, monkeypatch):
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    root = tmp_path / "많은사진"
    base = make_photo(7, (320, 240))
    for i in range(45):
        save_jpeg(base.rotate(i * 3), root / ("P%03d.JPG" % i), local(2020 + i % 3, 1 + i % 12, 1 + i % 27))
    source, library = open_library(root)
    opened = []
    real = Scanner._analyze_one

    def counting(self, lib, src, item, want_vector):
        opened.append(item.name)
        return real(self, lib, src, item, want_vector)

    monkeypatch.setattr(Scanner, "_analyze_one", counting)
    scanner = Scanner()
    scanner.prepare(library, source, use_ai=False)
    wait(scanner, "choose")
    # 처음에는 몇 장을 미리 분석해서 잰다 (첫 장은 준비 동작이라 빼고 12장)
    assert scanner.speed["basis"] == "sample" and scanner.speed["n"] == scanner_module.SAMPLE
    assert len(opened) == scanner_module.SAMPLE + 1 and scanner.speed["sec"] > 0
    assert library.alive() == [] and library.counts()["pending"] == 45   # 재기만 하고 결과는 남기지 않는다
    assert library.speed(False) is None

    scanner.start(library, source, use_ai=False, years=["2020", "2021"], relist=False)
    wait(scanner, "done")
    assert len(library.alive()) == 30
    measured = library.speed(False)
    assert measured and measured > 0

    # 다음부터는 실제로 걸렸던 속도를 쓴다 (다시 재지 않는다)
    del opened[:]
    scanner.prepare(library, source, use_ai=False)
    wait(scanner, "choose")
    assert scanner.speed == {"sec": measured, "basis": "scan"} and opened == []
    assert Library(library.workdir).speed(False) == measured  # 껐다 켜도 남는다
    assert library.speed(True) is None                        # AI를 켠 스캔의 속도는 따로 잰다


def test_sample_falls_back_when_photos_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    root = tmp_path / "깨진사진"
    root.mkdir()
    for i in range(45):
        (root / ("X%03d.jpg" % i)).write_bytes(b"not an image")
    source, library = open_library(root)
    scanner = Scanner()
    scanner.prepare(library, source, use_ai=False)
    wait(scanner, "choose")
    assert scanner.speed["basis"] == "default"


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
def client(years):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = App()
    app.use_ai = False
    server = make_server(app, port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Client(app, port), years
    server.shutdown()
    server.server_close()
    app.close_source()


def test_api_open_shows_years_then_scans_the_chosen_ones(client):
    api, root = client
    assert api.call("status")["plan"] is None
    api.call("open", {"kind": "folder", "path": str(root)})
    status = api.settle()
    assert status["scan"]["state"] == "choose"
    rows = {row["key"]: row for row in status["plan"]["years"]}
    assert {k: (r["total"], r["pending"]) for k, r in rows.items()} == {"2024": (2, 2), "2023": (2, 2), "2022": (3, 3)}
    assert status["plan"]["speed"]["sec"] > 0 and status["plan"]["with_ai"] is False
    assert status["counts"]["total"] == 0

    assert api.call("scan", {"years": []})["http"] == 400          # 하나는 골라야 한다
    api.call("scan", {"years": ["2022"]})
    status = api.settle()
    assert status["scan"]["state"] == "done" and status["plan"] is None
    assert status["counts"]["total"] == 3 and status["counts"]["pending"] == 4

    # ‘연도 선택 · 다시 스캔’ → 다시 고르는 화면, ‘지금까지의 결과 보기’ → 그대로
    api.call("scan/prepare", {})
    status = api.settle()
    assert status["scan"]["state"] == "choose"
    assert {row["key"]: row["pending"] for row in status["plan"]["years"]} == {"2024": 2, "2023": 2, "2022": 0}
    assert api.call("scan/skip", {})["scan"]["state"] == "done"


def test_api_marks_a_whole_classification_for_deletion(client):
    api, root = client
    api.call("open", {"kind": "folder", "path": str(root)})
    api.settle()
    api.call("scan", {"years": ["2022", "2023", "2024"]})
    api.settle()
    api.call("classify", {"scheme": "period", "unit": "year"})
    tree = api.call("buckets")
    by_label = {n["label"]: n for n in tree["nav"]}
    key_2022 = by_label["2022년"]["key"]
    assert by_label["2022년"]["count"] == 3 and by_label["2022년"]["keep"] == 3
    before = api.call("status")["counts"]["to_delete"]   # 단색 그림 한 장은 자동으로 삭제 후보

    result = api.call("decide-bucket", {"k0": key_2022, "k1": "", "decision": "delete"})
    assert result["changed"] == 3 and result["counts"]["to_delete"] == before + 3
    node = next(n for n in api.call("buckets")["nav"] if n["key"] == key_2022)
    assert node["count"] == 3 and node["keep"] == 0
    items = api.call("items?k0=%s&k1=" % key_2022)["items"]
    assert [i["state"] for i in items] == ["delete"] * 3 and all(i["explicit"] for i in items)

    # 한 장만 되살리고, 나머지는 실제로 지운다
    api.call("decide", {"ids": [items[0]["id"]], "decision": "keep"})
    assert api.call("status")["counts"]["to_delete"] == before + 2
    deleted = api.call("apply/delete", {"confirm": True})
    assert deleted.get("deleted") == before + 2, deleted
    assert sorted(p.name for p in root.glob("A*.JPG")) == [items[0]["name"]]
    assert api.call("status")["counts"]["total"] == 7 - before - 2

    assert api.call("decide-bucket", {"k0": "", "decision": "delete"})["http"] == 400
    assert api.call("decide-bucket", {"k0": key_2022, "decision": "burn"})["http"] == 400
    assert api.call("decide-bucket", {"k0": key_2022, "decision": "keep"})["changed"] == 1
