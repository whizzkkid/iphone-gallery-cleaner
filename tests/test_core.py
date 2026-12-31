import time

import numpy as np
from PIL import ImageFilter

from gallery_cleaner import actions, categories, grouping, paths, phash, quality
from gallery_cleaner.library import Library
from gallery_cleaner.scanner import Scanner
from gallery_cleaner.sources.folder import FolderSource

from conftest import make_photo


def scan(root):
    source = FolderSource(str(root))
    library = Library(paths.source_dir(source.id))
    scanner = Scanner()
    scanner.start(library, source, use_ai=False)
    scanner.join(120)
    assert scanner.snapshot()["state"] == "done", scanner.snapshot()
    return source, library


def names(items):
    return sorted(it.name for it in items)


# ---------- 품질 판정 ----------
def test_sharp_photo_is_not_flagged():
    for seed in range(5):
        assert quality.bad_reasons(quality.measure(make_photo(seed)), "strict") == []


def test_blur_and_motion_blur_are_flagged():
    photo = make_photo(1)
    assert quality.bad_reasons(quality.measure(photo.filter(ImageFilter.GaussianBlur(8))), "normal") == ["blur"]
    a = np.asarray(photo, dtype=np.float32)
    k = 30  # 가로 방향 손떨림
    c = np.cumsum(np.pad(a, ((0, 0), (k, 0), (0, 0)), mode="edge"), axis=1)
    from PIL import Image

    shaken = Image.fromarray(np.clip((c[:, k:] - c[:, :-k]) / k, 0, 255).astype(np.uint8))
    assert quality.bad_reasons(quality.measure(shaken), "normal") == ["blur"]


def test_dark_bright_flat():
    from PIL import Image

    assert quality.bad_reasons(quality.measure(Image.new("RGB", (800, 600), (3, 3, 3)))) == ["dark"]
    assert quality.bad_reasons(quality.measure(Image.new("RGB", (800, 600), (252, 252, 252)))) == ["bright"]
    assert quality.bad_reasons(quality.measure(Image.new("RGB", (800, 600), (150, 110, 90)))) == ["flat"]
    # 스크린샷·문서는 밝고 단조로워도 잘못 찍힌 사진이 아니다
    q = quality.measure(Image.new("RGB", (800, 600), (252, 252, 252)))
    assert quality.bad_reasons(q, is_screenshot=True) == []
    assert quality.bad_reasons(q, category="document") == []


def test_levels_are_ordered():
    mild = quality.measure(make_photo(2).filter(ImageFilter.GaussianBlur(2.2)))
    flagged = [bool(quality.bad_reasons(mild, level)) for level in ("loose", "normal", "strict")]
    assert flagged == sorted(flagged)  # 느슨 → 엄격 순으로만 늘어난다


# ---------- 해시 / 묶기 ----------
def test_dhash_similar_vs_different():
    a = make_photo(3)
    near = a.crop((6, 4, a.width, a.height)).filter(ImageFilter.GaussianBlur(1))
    assert phash.hamming(phash.dhash(a), phash.dhash(near)) <= 8
    assert phash.hamming(phash.dhash(a), phash.dhash(make_photo(4))) > 12


def test_grouping_needs_time_proximity_and_similarity():
    h = [phash.dhash(make_photo(5)), phash.dhash(make_photo(5).crop((5, 5, 1200, 900))), phash.dhash(make_photo(6))]
    assert grouping.build_groups([100.0, 103.0, 106.0], h, None) == [[0, 1]]
    # 같은 그림이라도 하루 뒤에 찍혔고 해시가 조금 다르면 묶지 않는다
    far = grouping.build_groups([100.0, 100.0 + 86400, 106.0], h, None)
    assert far == [] or phash.hamming(h[0], h[1]) <= grouping.DUP_HAM_ONLY


def test_grouping_with_embeddings_and_bursts():
    rng = np.random.default_rng(0)
    base = rng.normal(size=(3, 512)).astype(np.float32)
    emb = np.stack([base[0], base[0] + 0.05 * rng.normal(size=512), base[1], base[2]]).astype(np.float32)
    emb /= np.linalg.norm(emb, axis=1, keepdims=True)
    groups = grouping.build_groups([10.0, 12.0, 14.0, 5000.0], [None] * 4, emb)
    assert groups == [[0, 1]]
    # 연사 번호가 같으면 닮지 않아도 한 묶음
    groups = grouping.build_groups([10.0, 12.0, 14.0, 5000.0], [None] * 4, emb, bursts=[None, None, "b1", "b1"])
    assert sorted(map(sorted, groups)) == [[0, 1], [2, 3]]


def test_find_duplicates_ignores_time():
    rng = np.random.default_rng(1)
    emb = rng.normal(size=(5, 512)).astype(np.float32)
    emb[4] = emb[1] + 0.01 * rng.normal(size=512)
    emb /= np.linalg.norm(emb, axis=1, keepdims=True)
    labels = grouping.find_duplicates(emb, [None] * 5, range(5), [None] * 5)
    assert labels[1] is not None and labels[1] == labels[4]
    assert labels[0] is None and labels[2] is None and labels[3] is None


def test_pick_best_prefers_favorite_then_sharpness():
    assert grouping.pick_best([0, 1, 2], [1.0, 5.0, 3.0], [100, 100, 100], [False, False, False], [1, 1, 1]) == 1
    assert grouping.pick_best([0, 1, 2], [1.0, 5.0, 3.0], [100, 100, 100], [True, False, False], [1, 1, 1]) == 0


# ---------- 분류 ----------
def test_category_rules():
    assert categories.decide("food", 0.9, False, False) == "food"
    assert categories.decide("food", 0.2, False, False) == "etc"
    assert categories.decide("food", 0.9, True, False) == "screenshot"
    assert categories.decide("people", 0.9, False, True) == "selfie"
    assert categories.decide(None, 0.0, False, False) == "etc"
    assert categories.looks_like_screenshot("IMG_1.PNG", "PNG", "", "", 1170, 2532)
    assert not categories.looks_like_screenshot("IMG_1.JPG", "JPEG", "Apple iPhone 13", "", 4032, 3024)
    assert categories.looks_like_selfie("iPhone 13 front camera 2.71mm f/2.2")
    assert not categories.text_bank().stale  # categories.json 과 벡터 파일이 서로 맞아야 한다


def test_text_bank_classifies_by_nearest_prompt():
    bank = categories.text_bank()
    index = int(np.nonzero(bank.owner == bank.ids.index("food"))[0][0])
    first, conf, _ = bank.classify(bank.emb[index:index + 1])
    assert first == ["food"] and conf[0] > 0.5


# ---------- 폴더 스캔 전체 흐름 ----------
def test_scan_finds_bad_photos_and_groups(gallery):
    source, library = scan(gallery)
    alive = library.alive()
    assert len(alive) == 10                       # broken.jpg 와 동영상은 제외
    assert sum(1 for it in library.items.values() if it.err) == 1
    assert source.describe()["videos"] == 1       # movie.mp4 만 (라이브 포토 영상은 사진의 짝)

    reasons = {it.name: library.reasons(it) for it in alive if library.reasons(it)}
    assert reasons["IMG_0010.JPG"] == ("blur",)
    assert reasons["IMG_0011.JPG"] == ("dark",)
    assert reasons["IMG_0021.JPG"] == ("blur",)
    assert "IMG_0030.PNG" not in reasons and "IMG_0001.JPG" not in reasons

    assert len(library.groups) == 1
    group = library.groups[0]
    assert names(library.items[i] for i in group["members"]) == ["IMG_0020.JPG", "IMG_0021.JPG", "IMG_0022.JPG"]
    assert library.items[group["best"]].name != "IMG_0021.JPG"   # 흐린 사진은 추천하지 않는다

    by_name = {it.name: it for it in alive}
    assert library.category(by_name["IMG_0030.PNG"]) == "screenshot"
    assert by_name["IMG_0001.JPG"].sidecars == ["IMG_0001.MOV"] and by_name["IMG_0001.JPG"].live
    assert by_name["IMG_0001.JPG"].taken is not None and by_name["IMG_0001.JPG"].camera


def test_decisions_and_delete_go_to_trash(gallery):
    source, library = scan(gallery)
    by_name = {it.name: it for it in library.alive()}
    assert names(library.to_delete()) == ["IMG_0010.JPG", "IMG_0011.JPG", "IMG_0021.JPG"]

    library.decide([by_name["IMG_0010.JPG"].id], "keep")           # 흐려도 남기기로
    group = library.groups[0]
    assert not library.group_resolved(group)
    assert not library.resolve_group(group["id"], "keep", [987654])  # 이 묶음에 없는 사진만 고른 선택은 거부
    assert not library.group_resolved(group)
    assert library.resolve_group(group["id"], "keep", [by_name["IMG_0022.JPG"].id])
    assert library.group_resolved(group)
    library.decide([by_name["IMG_0001.JPG"].id], "delete")         # 라이브 포토도 지워 본다
    assert names(library.to_delete()) == ["IMG_0001.JPG", "IMG_0011.JPG", "IMG_0020.JPG", "IMG_0021.JPG"]

    result = actions.apply_delete(library, source)
    assert result["deleted"] == 4 and result["failed_count"] == 0 and result["sidecars"] == 1
    for gone in ("IMG_0001.JPG", "IMG_0001.MOV", "IMG_0011.JPG", "여행/IMG_0020.JPG", "여행/IMG_0021.JPG"):
        assert not (gallery / gone).exists()
    for kept in ("IMG_0010.JPG", "IMG_0002.JPG", "여행/IMG_0022.JPG", "여행/movie.mp4", "broken.jpg"):
        assert (gallery / kept).exists()
    assert library.to_delete() == [] and library.groups == []
    assert len(library.alive()) == 6


def test_similar_group_can_be_deleted_entirely(gallery):
    """비슷한 사진 묶음은 한 장도 남기지 않고 모두 지울 수 있다."""
    source, library = scan(gallery)
    group = library.groups[0]
    members = [library.items[i] for i in group["members"]]
    assert library.counts()["groups_none_kept"] == 0

    assert library.resolve_group(group["id"], "delete_all")
    assert library.group_resolved(group) and all(it.decision == "delete" for it in members)
    assert library.counts()["groups_none_kept"] == 1               # 삭제 전에 한 번 더 알려 줄 묶음 수
    assert set(names(members)) <= set(names(library.to_delete()))

    assert library.resolve_group(group["id"], "keep", [members[0].id])
    assert library.counts()["groups_none_kept"] == 0
    assert library.resolve_group(group["id"], "keep", [])           # 남길 사진을 비워 보내도 '모두 삭제'
    assert all(it.decision == "delete" for it in members) and library.counts()["groups_none_kept"] == 1

    result = actions.apply_delete(library, source)
    assert result["failed_count"] == 0
    for it in members:
        assert not (gallery / it.key).exists()
    assert library.groups == [] and library.counts()["groups_none_kept"] == 0


def test_state_survives_restart_and_rescan(gallery):
    source, library = scan(gallery)
    keep_id = next(it.id for it in library.alive() if it.name == "IMG_0010.JPG")
    library.decide([keep_id], "keep")
    library.set_category([keep_id], "food")
    library.close()

    source, library = scan(gallery)                                # 프로그램을 다시 켠 상황
    item = library.items[keep_id]
    assert item.decision == "keep" and library.category(item) == "food"
    assert len(library.alive()) == 10 and len(library.groups) == 1

    (gallery / "IMG_0002.JPG").unlink()                            # Finder 에서 직접 지운 파일
    scanner = Scanner()
    scanner.start(library, source, use_ai=False)
    scanner.join(120)
    assert len(library.alive()) == 9


def test_classify_move_and_undo(gallery):
    source, library = scan(gallery)
    by_name = {it.name: it for it in library.alive()}
    library.set_category([by_name["IMG_0001.JPG"].id, by_name["IMG_0002.JPG"].id], "food")
    library.set_category([by_name["IMG_0022.JPG"].id], "nature")
    before = sorted(str(p.relative_to(gallery)) for p in gallery.rglob("*") if p.is_file())

    result = actions.apply_classify_folder(library, source, "", ["food", "nature"], "move")
    assert result["total"] == 3 and result["failed_count"] == 0
    assert (gallery / "분류" / "음식" / "IMG_0001.JPG").exists()
    assert (gallery / "분류" / "음식" / "IMG_0001.MOV").exists()     # 라이브 포토 영상도 함께
    assert (gallery / "분류" / "풍경·자연" / "IMG_0022.JPG").exists()
    assert not (gallery / "IMG_0001.JPG").exists()
    assert (gallery / "IMG_0003.JPG").exists()                     # 선택하지 않은 분류는 그대로
    image, _ = source.open_image(by_name["IMG_0001.JPG"].key, 256)  # 옮긴 뒤에도 열린다
    assert image.size[0] > 0

    # 옮긴 뒤 다시 스캔해도 같은 사진으로 인식한다 (선택이 유지됨)
    scanner = Scanner()
    scanner.start(library, source, use_ai=False)
    scanner.join(120)
    assert len(library.alive()) == 10 and library.category(by_name["IMG_0001.JPG"]) == "food"

    assert actions.can_undo(library)
    undone = actions.undo_classify(library, source)
    assert undone["restored"] == 3 and undone["failed_count"] == 0
    after = sorted(str(p.relative_to(gallery)) for p in gallery.rglob("*") if p.is_file())
    assert after == before and not (gallery / "분류").exists()


def test_classify_copy_keeps_originals(gallery):
    source, library = scan(gallery)
    result = actions.apply_classify_folder(library, source, "", ["screenshot"], "copy")
    assert result["total"] == 1 and not result["can_undo"]
    assert (gallery / "IMG_0030.PNG").exists() and (gallery / "분류" / "스크린샷" / "IMG_0030.PNG").exists()


def test_folder_source_refuses_paths_outside_root(gallery):
    import pytest

    from gallery_cleaner.sources.base import SourceError

    source = FolderSource(str(gallery))
    with pytest.raises(SourceError):
        source.path("../secret.jpg")
