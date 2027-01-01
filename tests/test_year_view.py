"""살펴본 결과를 연도별로 보기: 목록·숫자·삭제·분류가 고른 연도의 사진만 다룬다."""
import os
import socket
import threading

import pytest
from PIL import Image

from gallery_cleaner import paths
from gallery_cleaner.library import Library
from gallery_cleaner.scanner import Scanner
from gallery_cleaner.server import App, make_server
from gallery_cleaner.sources.folder import FolderSource

from conftest import make_photo, save_jpeg
from test_years import Client, local


@pytest.fixture()
def root(tmp_path, monkeypatch):
    """2022년: 2장 + 연속 촬영 2장 / 2023년: 1장 + 연속 촬영 2장 + 읽지 못하는 파일 / 2024년: 1장 + 단색 그림(자동 삭제 후보)."""
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    root = tmp_path / "사진"

    def burst(prefix, seed, when):
        base = make_photo(seed, (1300, 1000))
        for j in range(2):
            save_jpeg(base.crop((j * 12, j * 8, 1200 + j * 12, 900 + j * 8)), root / ("%s%d.JPG" % (prefix, j + 1)), when + j * 2)

    save_jpeg(make_photo(1), root / "A1.JPG", local(2022, 3, 1))
    save_jpeg(make_photo(2), root / "A2.JPG", local(2022, 7, 9))
    burst("AB", 20, local(2022, 8, 1))
    save_jpeg(make_photo(3), root / "B1.JPG", local(2023, 1, 1))
    burst("BB", 21, local(2023, 8, 15))
    save_jpeg(make_photo(4), root / "C1.JPG", local(2024, 5, 5))
    Image.new("RGB", (400, 300), (30, 120, 200)).save(str(root / "N1.PNG"))
    os.utime(str(root / "N1.PNG"), (local(2024, 2, 10), local(2024, 2, 10)))
    (root / "broken.jpg").write_bytes(b"not an image")
    os.utime(str(root / "broken.jpg"), (local(2023, 6, 1), local(2023, 6, 1)))
    return root


def names(items):
    return sorted(it["name"] if isinstance(it, dict) else it.name for it in items)


def scanned(root):
    source = FolderSource(str(root))
    library = Library(paths.source_dir(source.id))
    scanner = Scanner()
    assert scanner.start(library, source, use_ai=False)
    scanner.join(120)
    assert scanner.snapshot()["state"] == "done", scanner.snapshot()
    return library


def test_library_counts_and_lists_by_year(root):
    library = scanned(root)
    assert [(r["key"], r["count"], r["delete"]) for r in library.year_summary()] == [("2024", 2, 1), ("2023", 3, 0), ("2022", 4, 0)]
    assert names(library.alive("2023")) == ["B1.JPG", "BB1.JPG", "BB2.JPG"]
    assert len(library.alive()) == 9 and library.alive("1999") == []
    assert names(library.to_delete("2024")) == ["N1.PNG"] and library.to_delete("2022") == []

    # 비슷한 사진 묶음: 그 해의 사진이 든 묶음만
    assert len(library.groups) == 2 and library.groups_in("2024") == []
    (group,) = library.groups_in("2022")
    assert names(library.items[i] for i in group["members"]) == ["AB1.JPG", "AB2.JPG"]

    everything = {"total": 9, "pending": 0, "to_delete": 1}  # 읽지 못한 파일은 '읽지 못한 파일'로 따로 센다
    whole = library.counts()
    assert (whole["total"], whole["groups"], whole["to_delete"], whole["errors"], whole["all"]) == (9, 2, 1, 1, everything)
    y2022 = library.counts("2022")
    assert (y2022["total"], y2022["bad"], y2022["groups"], y2022["groups_unresolved"], y2022["group_photos"], y2022["to_delete"]) == (4, 0, 1, 1, 2, 0)
    assert y2022["errors"] == 0 and y2022["pending"] == 0 and y2022["all"] == everything
    y2023 = library.counts("2023")
    assert (y2023["total"], y2023["errors"], y2023["pending"]) == (3, 1, 0)
    y2024 = library.counts("2024")
    assert (y2024["total"], y2024["bad"], y2024["bad_delete"], y2024["groups"], y2024["to_delete"]) == (2, 1, 1, 0, 1)
    assert y2024["to_delete_bytes"] == os.path.getsize(str(root / "N1.PNG"))

    # 여러 해를 함께: 쉼표로 이은 글이나 목록
    assert names(library.alive("2024,2022")) == ["A1.JPG", "A2.JPG", "AB1.JPG", "AB2.JPG", "C1.JPG", "N1.PNG"]
    assert library.alive(["2023", "2022"]) == library.alive("2022,2023") and len(library.alive("2022,2023")) == 7
    assert len(library.groups_in("2022,2023")) == 2 and len(library.groups_in("2024,2023")) == 1
    both = library.counts("2024,2023")
    assert (both["total"], both["bad"], both["groups"], both["to_delete"], both["errors"], both["all"]) == (5, 1, 1, 1, 1, everything)
    assert library.counts("2024,2023,2022")["total"] == 9 and names(library.to_delete("2022,2024")) == ["N1.PNG"]
    assert library.in_years(library.alive("2023")[0], "2024,2023") and not library.in_years(library.alive("2023")[0], "2024")
    assert sum(node["count"] for node in library.bucket_tree("2024,2022")["nav"]) == 6

    # 분류 목록과 연도 고르기 화면의 숫자
    assert sum(node["count"] for node in library.bucket_tree("2023")["nav"]) == 3
    assert sum(node["count"] for node in library.bucket_tree()["nav"]) == 9
    assert {r["key"]: (r["total"], r["scanned"], r["pending"]) for r in library.year_plan(False)} == {"2024": (2, 2, 0), "2023": (4, 3, 1), "2022": (4, 4, 0)}

    # '남은 묶음 모두 추천대로'도 고른 연도의 묶음만
    assert library.resolve_all_groups(year="2023") == 1
    assert library.counts("2023")["groups_unresolved"] == 0 and library.counts("2023")["to_delete"] == 1
    assert library.counts("2022")["groups_unresolved"] == 1 and library.counts("2022")["to_delete"] == 0
    assert library.counts()["all"]["to_delete"] == 2
    library.close()


@pytest.fixture()
def api(root):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = App()
    app.use_ai = False
    server = make_server(app, port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = Client(app, port)
    client.call("open", {"kind": "folder", "path": str(root)})
    client.settle()
    yield client
    server.shutdown()
    server.server_close()
    app.close_source()


def scan_all(api):
    api.call("scan", {"years": ["2022", "2023", "2024"]})
    assert api.settle()["scan"]["state"] == "done"


def test_api_shows_one_year(api, root):
    scan_all(api)
    status = api.call("status")
    assert status["year"] == "" and status["counts"]["total"] == 9
    assert [(y["key"], y["count"]) for y in status["years"]] == [("2024", 2), ("2023", 3), ("2022", 4)]
    status = api.call("status?year=2023")
    assert status["year"] == "2023" and status["counts"]["total"] == 3 and status["counts"]["all"]["total"] == 9
    assert len(status["years"]) == 3  # 연도 목록은 언제나 전체

    assert names(api.call("items?year=2022")["items"]) == ["A1.JPG", "A2.JPG", "AB1.JPG", "AB2.JPG"]
    assert api.call("items")["total"] == 9 and api.call("items?year=1999")["total"] == 0
    assert api.call("items?state=delete&year=2024")["total"] == 1 and api.call("items?state=delete&year=2022")["total"] == 0
    assert api.call("bad?year=2022")["total"] == 0 and api.call("bad?year=2024")["total"] == 1
    groups = api.call("groups?filter=all&year=2023")
    assert groups["total"] == 1 and names(groups["groups"][0]["items"]) == ["BB1.JPG", "BB2.JPG"]
    assert api.call("groups?filter=all")["total"] == 2 and api.call("groups?filter=todo&year=2024")["total"] == 0
    assert sum(node["count"] for node in api.call("buckets?year=2024")["nav"]) == 2
    assert api.call("errors?year=2023")["total"] == 1 and api.call("errors?year=2022")["total"] == 0 and api.call("errors")["total"] == 1

    # 여러 해를 함께 볼 수 있다 (최근 연도부터, 같은 해를 두 번 적어도 한 번만)
    status = api.call("status?year=2022,2024,2022")
    assert status["year"] == "2024,2022" and status["counts"]["total"] == 6 and status["counts"]["to_delete"] == 1
    assert names(api.call("items?year=2023,2024")["items"]) == ["B1.JPG", "BB1.JPG", "BB2.JPG", "C1.JPG", "N1.PNG"]
    assert api.call("groups?filter=all&year=2022,2023")["total"] == 2 and api.call("groups?filter=all&year=2024,2023")["total"] == 1
    assert api.call("bad?year=2022,2023")["total"] == 0 and api.call("bad?year=2022,2024")["total"] == 1
    assert api.call("errors?year=2022,2023")["total"] == 1 and api.call("errors?year=2022,2024")["total"] == 0
    assert api.call("decide", {"ids": [], "decision": "keep", "year": ["2023", "2022"]})["counts"]["total"] == 7

    # 연도는 숫자 네 자리까지(또는 날짜 없음)만 받는다
    assert api.call("status?year=20x4")["http"] == 400
    assert api.call("status?year=2024,20x3")["http"] == 400
    assert api.call("decide", {"ids": [], "decision": "keep", "year": "../2024"})["http"] == 400
    assert api.call("status?year=none")["counts"]["total"] == 0


def test_api_decides_and_deletes_only_the_chosen_year(api, root):
    scan_all(api)
    # 2022년의 묶음만 추천대로 고른다 → 2022년에서 한 장이 삭제 예정. 2023년 묶음은 그대로.
    result = api.call("groups/resolve-all", {"year": "2022"})
    assert result["resolved"] == 1
    assert (result["counts"]["to_delete"], result["counts"]["groups_unresolved"], result["counts"]["all"]["to_delete"]) == (1, 0, 2)
    assert api.call("status")["counts"]["groups_unresolved"] == 1

    # 화면에 보인 수(그 해의 수)와 다르면 지우지 않는다
    assert api.call("apply/delete", {"year": "2022", "expected": 2})["http"] == 409
    assert api.call("apply/delete", {"expected": 1})["http"] == 409
    deleted = api.call("apply/delete", {"year": "2022", "expected": 1})
    assert deleted.get("deleted") == 1, deleted
    assert (deleted["counts"]["total"], deleted["counts"]["to_delete"], deleted["counts"]["all"]["to_delete"]) == (3, 0, 1)
    assert len(list(root.glob("AB*.JPG"))) == 1 and (root / "N1.PNG").exists()  # 다른 해의 삭제 예정 사진은 그대로
    assert [(y["key"], y["count"], y["delete"]) for y in api.call("status")["years"]] == [("2024", 2, 1), ("2023", 3, 0), ("2022", 3, 0)]

    # 두 해를 함께 보며 지우기: 그 두 해의 삭제 예정만 지운다
    c1 = next(i for i in api.call("items?year=2024")["items"] if i["name"] == "C1.JPG")
    b1 = next(i for i in api.call("items?year=2023")["items"] if i["name"] == "B1.JPG")
    a1 = next(i for i in api.call("items?year=2022")["items"] if i["name"] == "A1.JPG")
    marked = api.call("decide", {"ids": [c1["id"], b1["id"], a1["id"]], "decision": "delete", "year": "2023,2022"})
    assert marked["counts"]["to_delete"] == 2 and marked["counts"]["all"]["to_delete"] == 4
    assert api.call("apply/delete", {"year": "2023,2022", "expected": 4})["http"] == 409
    deleted = api.call("apply/delete", {"year": "2023,2022", "expected": 2})
    assert deleted.get("deleted") == 2, deleted
    assert not (root / "B1.JPG").exists() and not (root / "A1.JPG").exists() and (root / "C1.JPG").exists() and (root / "N1.PNG").exists()
    assert deleted["counts"]["all"]["to_delete"] == 2
    api.call("decide", {"ids": [c1["id"]], "decision": "keep"})

    # '모두 남기기'도 그 해의 사진만 바꾼다
    assert api.call("decide-bad", {"reason": "", "decision": "keep", "year": "2022"})["counts"]["all"]["to_delete"] == 1
    assert api.call("decide-bad", {"reason": "", "decision": "keep", "year": "2024"})["counts"]["all"]["to_delete"] == 0


def test_api_classifies_only_the_chosen_year(api, root, tmp_path):
    scan_all(api)
    # 내용별 분류에서 한 분류를 통째로 삭제 예정으로: 고른 연도의 사진만 바뀐다
    api.call("classify", {"scheme": "content"})
    node = max(api.call("buckets")["nav"], key=lambda n: n["count"])
    inside = api.call("items?k0=%s&k1=&year=2023" % node["key"])["total"]
    assert 0 < inside <= 3 and node["count"] > inside
    result = api.call("decide-bucket", {"k0": node["key"], "k1": "", "decision": "delete", "year": "2023"})
    assert result["changed"] == inside and result["counts"]["to_delete"] == inside
    assert api.call("decide-bucket", {"k0": node["key"], "k1": "", "decision": "keep", "year": "2023"})["changed"] == inside

    # 분류 적용: 모든 분류를 골라도 2023년 사진만 담는다
    api.call("classify", {"scheme": "period", "unit": "year"})
    tree = api.call("buckets")
    assert tree["dims"] == ["period"]
    dest = tmp_path / "분류한 사진"
    result = api.call("apply/classify", {"buckets": [n["key"] for n in tree["nav"]], "mode": "copy", "dest": str(dest), "year": "2023"})
    assert result.get("total") == 3, result
    assert sorted(p.name for p in dest.rglob("*.JPG")) == ["B1.JPG", "BB1.JPG", "BB2.JPG"]
    assert result["counts"]["total"] == 3 and result["counts"]["all"]["total"] == 9


def test_api_year_rows_say_how_many_photos_can_be_viewed(api, root):
    status = api.call("status")
    assert status["scan"]["state"] == "choose"
    assert {row["key"]: row["scanned"] for row in status["plan"]["years"]} == {"2024": 0, "2023": 0, "2022": 0}
    api.call("scan", {"years": ["2022"]})
    api.settle()
    api.call("scan/prepare", {})
    status = api.settle()
    assert status["scan"]["state"] == "choose"
    assert {row["key"]: (row["scanned"], row["pending"]) for row in status["plan"]["years"]} == {"2024": (0, 2), "2023": (0, 4), "2022": (4, 0)}
    # '결과 보기': 연도를 고른 채로 결과 화면으로
    status = api.call("scan/skip", {"year": "2022"})
    assert status["scan"]["state"] == "done" and status["year"] == "2022" and status["counts"]["total"] == 4

    # 이미 살펴본 해(2022)와 아직 안 살펴본 해(2024)를 함께 고른다: 2024년만 새로 스캔하고, 결과는 두 해를 함께 본다
    api.call("scan/prepare", {})
    api.settle()
    api.call("scan", {"years": ["2024"], "year": "2024,2022"})
    status = api.settle()
    assert status["scan"]["state"] == "done"
    status = api.call("status?year=2024,2022")
    assert status["counts"]["total"] == 6 and [(y["key"], y["count"]) for y in status["years"]] == [("2024", 2), ("2022", 4)]
    assert status["counts"]["all"]["pending"] == 4  # 2023년은 그대로 남아 있다
