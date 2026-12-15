# -*- coding: utf-8 -*-
"""claude.ai 업로드용 스킬 zip 을 만든다: 자료/클로드스킬_법인세-주석.zip

    python tools/스킬zip_만들기.py

claude.ai 업로드 규칙에 맞춰 Claude Code 판(skills/법인세-주석)을 변환한다.
    · 스킬 이름(name)과 최상위 폴더: 영문 소문자·숫자·하이픈만, 64자 이하, 서로 같아야 한다 -> ZIP_NAME
    · description: 200자 이하, 꺾쇠(<, >) 없음 -> ZIP_DESCRIPTION
    · 앞머리(frontmatter) 키는 name, description 만 둔다 (업로드 검증은 모르는 키를 오류로 본다)
    · 안의 파일 이름도 영문으로 바꾸고, 본문에서 그 파일을 가리키는 경로를 같이 바꾼다
본문(지시·참고 문서·엔진)은 Claude Code 판과 같다.
만들기 전에 배포 전 점검을 돌리고, 통과하지 못하면 만들지 않는다.
"""
import os
import re
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "skills", "법인세-주석")
OUT = os.path.join(ROOT, "자료", "클로드스킬_법인세-주석.zip")
SKIP_DIR = {"__pycache__", ".pytest_cache"}
SKIP_EXT = {".pyc", ".log", ".bak"}
TEXT_EXT = {".md", ".py", ".json", ".txt"}

ZIP_NAME = "income-tax-note"
ZIP_DESCRIPTION = ("법인세 주석 스킬. 세무조정계산서·소득금액조정합계표·자적을표와 가결산 재무제표로 이연법인세 "
                   "워킹파일과 법인세 주석(표 1~6) 초안을 만들고 검증한다. K-IFRS 제1012호(종전 제1001호·제1118호 표시)와 "
                   "일반기업회계기준 제22장.")
RENAME = {
    "references/08_판단규칙총람.md": "references/08_judgment_rules.md",
    "references/09_연결이연법인세_실무.md": "references/09_consolidated_deferred_tax.md",
    "references/10_단일거래_리스와복구충당부채.md": "references/10_single_transaction_leases.md",
    "references/11_서식검산.md": "references/11_form_check.md",
    "references/12_제1118호_표시와_공시.md": "references/12_kifrs1118_presentation.md",
    "assets/워킹파일_양식.xlsx": "assets/workpaper_template.xlsx",
}

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def check_rules():
    """업로드 규칙을 만들기 전에 스스로 확인한다."""
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", ZIP_NAME) and len(ZIP_NAME) <= 64, ZIP_NAME
    assert not any(w in ZIP_NAME for w in ("anthropic", "claude")), ZIP_NAME
    assert 0 < len(ZIP_DESCRIPTION) <= 200, len(ZIP_DESCRIPTION)
    assert "<" not in ZIP_DESCRIPTION and ">" not in ZIP_DESCRIPTION


def frontmatter_swap(text):
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, "SKILL.md 앞머리가 없다"
    head = "---\nname: %s\ndescription: %s\n---\n" % (ZIP_NAME, ZIP_DESCRIPTION)
    return head + text[m.end():]


def rewrite_paths(text):
    for a, b in RENAME.items():
        text = text.replace(a, b)
        text = text.replace(os.path.basename(a), os.path.basename(b))     # 파일 이름만 적은 곳
    return text


def main():
    check_rules()
    args = [sys.executable, os.path.join(ROOT, "tools", "배포전_점검.py")] + sys.argv[1:]
    if subprocess.call(args) != 0:
        print("배포 전 점검을 통과하지 못해 zip 을 만들지 않았다")
        return 1
    n = 0
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(SRC):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIR)
            for f in sorted(files):
                ext = os.path.splitext(f)[1].lower()
                if ext in SKIP_EXT:
                    continue
                p = os.path.join(root, f)
                rel = os.path.relpath(p, SRC).replace(os.sep, "/")
                rel_out = RENAME.get(rel, rel)
                assert all(ord(c) < 128 for c in rel_out), "영문이 아닌 파일 이름: %s (RENAME 에 추가)" % rel
                with open(p, "rb") as fp:
                    data = fp.read()
                if ext in TEXT_EXT:
                    t = data.decode("utf-8").replace("\r\n", "\n")     # 줄바꿈 통일 (윈도에서 편집하면 CRLF 가 섞인다)
                    if rel == "SKILL.md":
                        t = frontmatter_swap(t)
                    data = rewrite_paths(t).encode("utf-8")
                zi = zipfile.ZipInfo(ZIP_NAME + "/" + rel_out, date_time=(2026, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(zi, data)
                n += 1
    print("만들었다: %s (%d개 파일, 스킬 이름 %s)" % (os.path.relpath(OUT, ROOT), n, ZIP_NAME))
    return 0


if __name__ == "__main__":
    sys.exit(main())
