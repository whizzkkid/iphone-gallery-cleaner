import time
from datetime import date

import pytest

from gallery_cleaner import actions, paths, periods
from gallery_cleaner.library import Library
from gallery_cleaner.scanner import Scanner
from gallery_cleaner.sources.folder import FolderSource

from conftest import make_photo, save_jpeg


def local(year, month, day, hour=12):
    """이 컴퓨터 시간대의 날짜·시각 → 유닉스 초."""
    return time.mktime((year, month, day, hour, 0, 0, 0, 0, -1))


def scan(root):
    source = FolderSource(str(root))
    library = Library(paths.source_dir(source.id))
    scanner = Scanner()
    scanner.start(library, source, use_ai=False)
    scanner.join(120)
    assert scanner.snapshot()["state"] == "done", scanner.snapshot()
    return source, library


def files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


# ---------- 기간 계산 ----------
def test_period_units_and_names():
    ts = local(2024, 3, 5)
    assert periods.Scheme({"unit": "year"}).period_key(ts) == "y:2024"
    assert periods.Scheme({"unit": "month"}).period_key(ts) == "m:2024-03"
    assert periods.Scheme({"unit": "day"}).period_key(ts) == "d:2024-03-05"
    assert periods.Scheme({"unit": "custom"}).period_key(ts) == periods.REST
    assert periods.Scheme().period_key(None) == periods.NO_DATE

    scheme = periods.Scheme({"unit": "month"})
    assert scheme.label("y:2024") == "2024년"
    assert scheme.label("m:2024-03") == "2024년 03월"          # 이름 순서 = 시간 순서
    assert scheme.label("d:2024-03-05") == "2024년 03월 05일"
    assert scheme.label(periods.NO_DATE) == "날짜 없음" and scheme.label(periods.REST) == "그 외 기간"
    assert sorted([scheme.label("m:2024-10"), scheme.label("m:2024-03")]) == ["2024년 03월", "2024년 10월"]


def test_custom_periods_win_and_shorter_one_wins():
    scheme = periods.Scheme({"unit": "month", "custom": [
        {"id": "p1", "name": "유럽 한 달 살기", "start": "2024-05-01", "end": "2024-05-31"},
        {"id": "p2", "name": "파리", "start": "2024-05-10", "end": "2024-05-12"},
    ]})
    assert scheme.period_key(local(2024, 5, 2)) == "c:p1"
    assert scheme.period_key(local(2024, 5, 11)) == "c:p2"       # 겹치면 더 짧은 기간
    assert scheme.period_key(local(2024, 5, 12, 23)) == "c:p2"   # 마지막 날의 밤까지 포함
    assert scheme.period_key(local(2024, 6, 1, 0)) == "m:2024-06"
    assert scheme.label("c:p2") == "파리" and scheme.detail("c:p2") == "2024년 5월 10일~12일"
    # 최근 기간이 앞에, 날짜 없는 사진은 맨 뒤에
    keys = ["m:2024-04", periods.NO_DATE, "c:p1", "m:2024-06", "c:p2"]
    assert sorted(keys, key=scheme.sort_key) == ["m:2024-06", "c:p2", "c:p1", "m:2024-04", periods.NO_DATE]


def test_manual_move_between_periods():
    scheme = periods.Scheme({"unit": "month", "custom": [{"id": "p1", "name": "제주", "start": "2024-05-01", "end": "2024-05-03"}]})
    ts = local(2024, 5, 2)
    assert scheme.period_key(ts, scheme.manual_for("m:2023-12")) == "m:2023-12"
    assert scheme.period_key(local(2020, 1, 1), scheme.manual_for("c:p1")) == "c:p1"
    assert scheme.manual_for("c:gone") is None and scheme.manual_for(periods.NO_DATE) is None
    # 지워진 기간으로 옮겨 둔 사진은 찍은 날짜대로 돌아간다
    assert periods.Scheme({"unit": "month"}).period_key(ts, "c:p1") == "m:2024-05"
    # '직접 정한 기간만'에서 기간 밖으로 빼낸 사진
    only = periods.Scheme({"unit": "custom", "custom": scheme.custom})
    assert only.period_key(ts) == "c:p1" and only.period_key(ts, only.manual_for(periods.REST)) == periods.REST


def test_custom_period_validation():
    cleaned = periods.clean_custom([
        {"name": "  제주도   여행 ", "start": "2024-05-01", "end": "2024-05-03"},
        {"id": "p7", "name": "돌잔치", "start": "2023-01-01", "end": "2023-01-01"},
        {"id": "p7", "name": "같은 id", "start": "2023-02-01", "end": "2023-02-01"},
    ])
    assert [c["name"] for c in cleaned] == ["제주도 여행", "돌잔치", "같은 id"]
    assert len({c["id"] for c in cleaned}) == 3 and cleaned[1]["id"] == "p7"
    for bad in (
        [{"name": "", "start": "2024-05-01", "end": "2024-05-03"}],
        [{"name": "거꾸로", "start": "2024-05-03", "end": "2024-05-01"}],
        [{"name": "없는 날", "start": "2024-02-30", "end": "2024-03-01"}],
        [{"name": "날짜 없음", "start": "", "end": ""}],
        [{"name": "쌍둥이", "start": "2024-05-01", "end": "2024-05-01"}, {"name": "쌍둥이", "start": "2024-06-01", "end": "2024-06-01"}],
        "기간",
    ):
        with pytest.raises(periods.PeriodError):
            periods.clean_custom(bad)
    assert periods.safe_name('a/b:c*?"<>|') == "a-b-c------" and periods.safe_name(" .. ") == "이름 없음"


def test_suggest_finds_busy_days():
    stamps = [local(2024, 1, 1 + i) for i in range(60)]                      # 평소: 하루 한 장
    stamps += [local(2024, 3, 9, 10)] * 40 + [local(2024, 3, 11, 10)] * 30   # 여행: 하루 건너 이틀
    stamps += [local(2024, 6, 20, 9)] * 25
    found = periods.suggest(stamps)
    assert [(s["start"], s["end"], s["count"]) for s in found] == [("2024-06-20", "2024-06-20", 25), ("2024-03-09", "2024-03-11", 70)]
    assert found[1]["label"] == "2024년 3월 9일~11일"
    # 이미 만든 기간과 겹치면 추천하지 않는다
    taken = [(date(2024, 3, 10), date(2024, 3, 10))]
    assert [s["start"] for s in periods.suggest(stamps, taken)] == ["2024-06-20"]
    assert periods.suggest([local(2024, 1, 1)] * 50) == []


# ---------- 폴더 전체 흐름 ----------
@pytest.fixture()
def dated(tmp_path, monkeypatch):
    """2023년 5월 3장, 2023년 8월 2장, 2024년 1월 1장, 촬영 정보 없는 스크린샷 1장(2024년 2월에 저장)."""
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    root = tmp_path / "사진"
    shots = [("A1", 2023, 5, 3), ("A2", 2023, 5, 4), ("A3", 2023, 5, 20), ("B1", 2023, 8, 15), ("B2", 2023, 8, 16), ("C1", 2024, 1, 1)]
    for seed, (name, y, m, d) in enumerate(shots):
        save_jpeg(make_photo(100 + seed), root / ("%s.JPG" % name), local(y, m, d))
    from PIL import Image, ImageDraw
    import os

    shot = Image.new("RGB", (1170, 2532), (250, 250, 252))
    ImageDraw.Draw(shot).rectangle((0, 0, 1170, 200), fill=(20, 110, 240))
    shot.save(str(root / "S1.PNG"))
    os.utime(str(root / "S1.PNG"), (local(2024, 2, 10), local(2024, 2, 10)))
    (root / "A1.MOV").write_bytes(b"\0" * 512)       # A1 의 라이브 포토 영상
    return root


def test_classify_by_month_moves_into_period_folders(dated):
    source, library = scan(dated)
    library.set_classify(scheme="period", unit="month")
    tree = library.bucket_tree()
    assert tree["dims"] == ["period"]
    assert [(n["label"], n["count"]) for n in tree["nav"]] == [
        ("2024년 02월", 1), ("2024년 01월", 1), ("2023년 08월", 2), ("2023년 05월", 3)]
    assert [it.name for it in library.items_in("m:2023-08")] == ["B1.JPG", "B2.JPG"]
    before = files(dated)

    result = actions.apply_classify_folder(library, source, "", ["m:2023-05", "m:2024-02"], "move")
    assert result["total"] == 4 and result["failed_count"] == 0
    assert {r["label"]: r["count"] for r in result["by_category"]} == {"2023년 05월": 3, "2024년 02월": 1}
    assert files(dated) == sorted([
        "B1.JPG", "B2.JPG", "C1.JPG",
        "분류/2023년 05월/A1.JPG", "분류/2023년 05월/A1.MOV", "분류/2023년 05월/A2.JPG", "분류/2023년 05월/A3.JPG",
        "분류/2024년 02월/S1.PNG",                    # 촬영 정보가 없으면 파일 날짜로
    ])
    undone = actions.undo_classify(library, source)
    assert undone["restored"] == 4 and files(dated) == before and not (dated / "분류").exists()


def test_custom_period_and_nested_content_folders(dated):
    source, library = scan(dated)
    library.set_classify(scheme="period_content", unit="year", custom=[
        {"name": "제주도 여행", "start": "2023-05-03", "end": "2023-05-04"}])
    by_name = {it.name: it for it in library.alive()}
    library.set_category([by_name["A1.JPG"].id], "food")
    tree = library.bucket_tree()
    assert tree["dims"] == ["period", "content"]
    assert [(n["label"], n["count"], n["icon"]) for n in tree["nav"]] == [
        ("2024년", 2, "🗓"), ("제주도 여행", 2, "📌"), ("2023년", 3, "🗓")]
    jeju = tree["nav"][1]
    assert jeju["detail"] == "2023년 5월 3일~4일" and {s["label"]: s["count"] for s in jeju["sub"]} == {"음식": 1, "기타": 1}
    assert [it.name for it in library.items_in(jeju["key"], "food")] == ["A1.JPG"]

    plan = actions.classify_plan(library)
    assert sorted(g["label"] for g in plan.values()) == ["2023년 · 기타", "2024년 · 기타", "2024년 · 스크린샷", "제주도 여행 · 기타", "제주도 여행 · 음식"]
    before = files(dated)
    result = actions.apply_classify_folder(library, source, "", list(plan), "move")
    assert result["total"] == 7 and result["failed_count"] == 0
    assert (dated / "분류" / "제주도 여행" / "음식" / "A1.JPG").exists()
    assert (dated / "분류" / "제주도 여행" / "음식" / "A1.MOV").exists()
    assert (dated / "분류" / "제주도 여행" / "기타" / "A2.JPG").exists()
    assert (dated / "분류" / "2023년" / "기타" / "A3.JPG").exists()
    assert (dated / "분류" / "2024년" / "스크린샷" / "S1.PNG").exists()

    # 분류 방법을 바꿔 다시 적용하면 새 폴더로 옮겨 가고, 비게 된 예전 폴더는 사라진다
    library.set_classify(scheme="period", unit="custom")
    again = actions.apply_classify_folder(library, source, "", ["c:" + library.scheme.custom[0]["id"]], "move")
    assert again["total"] == 2
    assert (dated / "분류" / "제주도 여행" / "A1.JPG").exists() and (dated / "분류" / "제주도 여행" / "A2.JPG").exists()
    assert not (dated / "분류" / "제주도 여행" / "음식").exists() and (dated / "분류" / "2023년" / "기타" / "A3.JPG").exists()
    actions.undo_classify(library, source)       # 마지막 옮기기만 되돌린다
    assert (dated / "분류" / "제주도 여행" / "음식" / "A1.JPG").exists()
    assert files(dated) != before


def test_manual_period_and_settings_survive_restart(dated):
    source, library = scan(dated)
    library.set_classify(scheme="period", unit="month", custom=[{"name": "돌잔치", "start": "2023-08-15", "end": "2023-08-15"}])
    pid = library.scheme.custom[0]["id"]
    by_name = {it.name: it for it in library.alive()}
    assert library.period(by_name["B1.JPG"]) == "c:" + pid and library.period(by_name["B2.JPG"]) == "m:2023-08"
    library.set_period([by_name["C1.JPG"].id], "c:" + pid)       # 날짜가 틀린 사진을 직접 옮긴다
    library.set_period([by_name["B1.JPG"].id], "m:2023-05")
    with pytest.raises(periods.PeriodError):
        library.set_period([by_name["A1.JPG"].id], periods.NO_DATE)
    with pytest.raises(periods.PeriodError):
        library.set_classify(custom=[{"name": "x", "start": "2023-08-15", "end": "2023-08-01"}])
    overview = library.period_overview()
    assert overview["custom"][0]["count"] == 1 and overview["first"] == "2023-05-03" and overview["last"] == "2024-02-10"
    library.close()

    source, library = scan(dated)                                # 프로그램을 다시 켠 상황
    by_name = {it.name: it for it in library.alive()}
    assert library.scheme.mode == "period" and library.scheme.unit == "month" and library.scheme.custom[0]["name"] == "돌잔치"
    assert library.period(by_name["C1.JPG"]) == "c:" + pid and library.period(by_name["B1.JPG"]) == "m:2023-05"
    library.set_period([by_name["C1.JPG"].id], None)             # 자동으로 되돌리기
    assert library.period(by_name["C1.JPG"]) == "m:2024-01"
    library.set_classify(custom=[])                              # 기간을 지우면 찍은 날짜대로
    assert library.period(by_name["B1.JPG"]) == "m:2023-05" and library.period(by_name["B2.JPG"]) == "m:2023-08"


def test_copy_into_content_then_period_folders(dated):
    source, library = scan(dated)
    library.set_classify(scheme="content_period", unit="year")
    result = actions.apply_classify_folder(library, source, "", ["screenshot|y:2024", "etc|y:2023"], "copy")
    assert result["total"] == 6 and not result["can_undo"]
    assert (dated / "분류" / "스크린샷" / "2024년" / "S1.PNG").exists() and (dated / "S1.PNG").exists()
    assert (dated / "분류" / "기타" / "2023년" / "B2.JPG").exists() and not (dated / "분류" / "기타" / "2024년").exists()
