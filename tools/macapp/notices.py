"""독립 실행형 맥 앱에 함께 담기는 다른 사람들의 소프트웨어 목록을 만든다. (build_standalone.sh 가 부른다)

쓰는 법:  python notices.py <site-packages 폴더> <파이썬 버전>  > THIRD-PARTY-NOTICES.txt

패키지마다 이름, 버전, 라이선스 표시, 라이선스 글이 들어 있는 위치를 적는다.
라이선스 글 자체는 각 패키지의 *.dist-info 폴더에 그대로 들어 있다.
"""
from __future__ import annotations

import sys
from email.parser import Parser
from pathlib import Path

HEADER = """갤러리 정리 맥 앱에 함께 들어 있는 소프트웨어
==================================================

이 앱에는 '갤러리 정리'(MIT 라이선스, app/LICENSE) 말고도 아래의 오픈소스 소프트웨어가
고치지 않은 배포본 그대로 들어 있습니다. 각각의 라이선스 글은 적어 둔 위치에 있습니다.
(위치는 이 앱의 Contents/Resources 폴더 기준입니다.)

알아 둘 점
- HEIC 사진을 읽는 pillow-heif 는 소스 코드가 BSD-3-Clause 이지만, 여기 들어 있는 배포본에는
  libheif·libde265(LGPLv3)와 x265(GPLv2)가 함께 들어 있어 배포본 전체는 GPLv2 조건을 따릅니다.
  자세한 내용과 각 라이브러리의 소스 위치는 그 패키지의 LICENSES_bundled.txt 에 있습니다.
- 갤러리 정리의 소스 코드: https://github.com/whizzkkid/iphone-gallery-cleaner

파이썬
- CPython %(python)s (python-build-standalone 배포본). 라이선스: PSF-2.0.
  라이선스 글: python/lib/python%(short)s/LICENSE.txt

패키지
"""


def license_of(meta) -> str:
    text = (meta.get("License-Expression") or "").strip()
    if text:
        return text
    text = (meta.get("License") or "").strip()
    if text and "\n" not in text and len(text) <= 80:
        return text
    names = [value.split("::")[-1].strip() for value in meta.get_all("Classifier", []) if value.startswith("License ::")]
    return ", ".join(dict.fromkeys(names)) or "패키지 안의 라이선스 글 참고"


def license_files(info: Path, site: Path) -> list:
    found = []
    for path in sorted(info.rglob("*")):
        name = path.name.upper()
        if path.is_file() and (name.startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")) or "LICENSES" in name):
            found.append(path.relative_to(site).as_posix())
    return found


def packages(site: Path) -> list:
    rows = []
    for info in sorted(site.glob("*.dist-info"), key=lambda p: p.name.lower()):
        metadata = info / "METADATA"
        if not metadata.is_file():
            continue
        meta = Parser().parsestr(metadata.read_text(encoding="utf-8", errors="replace"))
        rows.append((meta.get("Name", info.name), meta.get("Version", "?"), license_of(meta), license_files(info, site)))
    return rows


def render(site: Path, python_version: str) -> str:
    short = ".".join(python_version.split(".")[:2])
    lines = [HEADER % {"python": python_version, "short": short}]
    prefix = "python/lib/python%s/site-packages/" % short
    for name, version, license_text, files in packages(site):
        lines.append("- %s %s — %s" % (name, version, license_text))
        for file in files:
            lines.append("    %s%s" % (prefix, file))
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    sys.stdout.write(render(Path(sys.argv[1]), sys.argv[2]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
