# -*- coding: utf-8 -*-
"""저장소를 올리기 전에 돌린다. 넘기면 안 되는 것이 섞였는지 본다.

    python tools/배포전_점검.py
    python tools/배포전_점검.py --names <이름목록 파일> --rules <추가 규칙 파일>
    python tools/배포전_점검.py --no-names-ok        (CI 전용: 이름 목록 없이 나머지만)

무엇을 보나

    1. 이름 목록에 적은 실제 회사·사람·법인·개인 환경 이름 (목록은 저장소 밖에 둔다)
    2. 인증키·토큰 (40자 16진수, gho_/ghp_/sk- 형식), 메일 주소, IP 주소
    3. 개인 경로 (C:\\Users\\..., /Users/...)
    4. MCP 도구 이름·서버 식별자 (mcp__..., 연결 설정)
    5. 스킬 폴더 안의 비공개 자료 표시 (일반 규칙 + 저장소 밖 추가 규칙 파일, 없으면 일반 규칙만)
    6. 허용 목록 밖의 외부 링크

찾은 것은 **경로와 종류만** 알린다. 값은 찍지 않는다.
엑셀(.xlsx)은 셀 문자열과 시트 이름, 문서 속성까지, 워드(.docx)는 본문과 문서 속성까지 꺼내 같은 검사를 한다.

종료코드 0 깨끗함 / 1 넘기면 안 되는 것이 있음
"""
import argparse
import io
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_NAMES = os.path.join(os.path.expanduser("~"), ".dta_scrub_names.txt")
DEFAULT_RULES = os.path.join(os.path.expanduser("~"), ".dta_scrub_rules.txt")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SKIP_DIR = {".git", "__pycache__", ".pytest_cache", ".venv", "node_modules", "_out"}
TEXT_EXT = {".py", ".md", ".json", ".txt", ".yml", ".yaml", ".cfg", ".toml", ".csv", ".gitignore"}
SELF = os.path.abspath(__file__)

TOKEN = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{40}(?![0-9A-Za-z])"
                   r"|gh[opsu]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|crtfc_key\s*=\s*[0-9a-f]{8,}")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
EMAIL_OK = set()
IP = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
USERPATH = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>]+|/Users/[^/\s\"'<>]+|/home/[^/\s\"'<>]+")
MCP = re.compile(r"mcp__\w+|mcpServers|\.mcp\.json|claude_desktop_config")

# 스킬 폴더 안에서만 본다: 비공개 자료 표시(일반 규칙). 더 볼 말은 저장소 밖 규칙 파일에 한 줄에 하나씩 적는다
# (문단번호·질의회신번호처럼 누구나 찾을 수 있는 공개 식별자는 남긴다)
SOURCE_TRACE_GENERAL = r"대외비|비공개\s*자료|내부\s*자료|confidential|do\s+not\s+distribute"

LINK = re.compile(r"https?://[^\s\)\]\">,']+")
LINK_OK = re.compile(
    r"^https?://(www\.)?("
    r"kifrs\.com/s/\d+"                 # 기준서 원문 (호 단위)
    r"|law\.go\.kr"                     # 법령
    r"|github\.com/youngnamcpa/DTA-Skills"
    r"|code\.claude\.com|docs\.claude\.com|support\.claude\.com"
    r"|pypi\.org|python\.org"
    r"|schemas\.openxmlformats\.org|schemas\.microsoft\.com|purl\.org|www\.w3\.org"
    r")")


def rel(p):
    return os.path.relpath(p, ROOT).replace(os.sep, "/")


def in_skill(p):
    r = rel(p)
    return r.startswith("skills/") or r.endswith("클로드스킬_법인세-주석.zip")


def load_rules(path):
    pats = [SOURCE_TRACE_GENERAL]
    for v in (load_names(path) or []):
        pats.append(v)
    return re.compile("|".join("(?:%s)" % x for x in pats), re.I)


def load_names(path):
    if not path or not os.path.exists(path):
        return None
    out = []
    for line in io.open(path, encoding="utf-8-sig"):
        v = line.strip()
        if v and not v.startswith("#"):
            out.append(v)
    return out


def xml_text(blob):
    s = blob.decode("utf-8", errors="ignore")
    s = re.sub(r"</w:p>|</a:p>|<w:br/>", "\n", s)
    return re.sub(r"<[^>]+>", " ", s)       # 칸 사이에 공백 (이웃 숫자가 붙어 IP·토큰으로 오인되지 않게)


def office_text(p):
    """xlsx·docx 의 문자열 전체(본문·시트명·공유문자열·문서 속성·주석)."""
    out = []
    with zipfile.ZipFile(p) as z:
        for n in z.namelist():
            if n.endswith(".xml") or n.endswith(".rels"):
                if n.startswith(("xl/", "word/", "docProps/")) or n == "[Content_Types].xml":
                    out.append(xml_text(z.read(n)))
    return "\n".join(out)


def no_cached_values(p):
    """수식 셀 가운데 계산값(<v>)이 비었거나 없는 것이 있으면 True."""
    with zipfile.ZipFile(p) as z:
        for n in z.namelist():
            if n.startswith("xl/worksheets/") and n.endswith(".xml"):
                x = z.read(n).decode("utf-8", errors="ignore")
                if re.search(r"</f>(?:<v></v>|<v/>)?</c>", x):
                    return True
    return False


def walk():
    for root, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIR]
        for f in files:
            yield os.path.join(root, f)


def main():
    ap = argparse.ArgumentParser(description="배포 전 점검")
    ap.add_argument("--names", default=os.environ.get("DTA_SCRUB_NAMES", DEFAULT_NAMES))
    ap.add_argument("--no-names-ok", action="store_true")
    ap.add_argument("--rules", default=os.environ.get("DTA_SCRUB_RULES", DEFAULT_RULES))
    a = ap.parse_args()

    bad = []
    names = load_names(a.names)
    if names is None and not a.no_names_ok:
        bad.append("이름 목록(%s)이 없다. 실제 회사·사람·개인 환경 이름을 한 줄에 하나씩 적는다 "
                   "(저장소 밖에 둔다)" % os.path.basename(a.names))
    names = names or []
    source_trace = load_rules(a.rules)

    junk, warn = [], []
    for p in walk():
        ext = os.path.splitext(p)[1].lower()
        base = os.path.basename(p)
        if os.path.abspath(p) == SELF:
            continue
        if ext in (".pyc", ".log", ".bak") or base in (".dart_key", "dart_key.txt", ".env"):
            junk.append(p)
            continue
        try:
            if ext in (".xlsx", ".xlsm", ".docx", ".pptx"):
                t = office_text(p)
                if ext in (".xlsx", ".xlsm") and no_cached_values(p):
                    warn.append("%s : 수식에 계산값이 없다 (깃허브 미리보기에서 빈칸. tools/수식값_저장.py)" % rel(p))
            elif ext == ".zip":
                # 스킬 zip: 안의 파일 이름과 텍스트·엑셀 내용을 모두 꺼내 본다
                parts = []
                with zipfile.ZipFile(p) as z:
                    for n in z.namelist():
                        parts.append(n)
                        e = os.path.splitext(n)[1].lower()
                        if e in TEXT_EXT:
                            parts.append(z.read(n).decode("utf-8", errors="ignore"))
                        elif e in (".xlsx", ".docx"):
                            import io as _io
                            with zipfile.ZipFile(_io.BytesIO(z.read(n))) as zz:
                                parts += [xml_text(zz.read(m)) for m in zz.namelist() if m.endswith(".xml")]
                t = "\n".join(parts)
            elif ext in TEXT_EXT or base in (".gitignore",):
                t = io.open(p, encoding="utf-8", errors="ignore").read()
            else:
                continue
        except Exception as e:
            bad.append("%s : 읽지 못했다 (%s) — 검사 못 함" % (rel(p), type(e).__name__))
            continue
        r = rel(p)
        for nm in names:
            if nm in t:
                bad.append("%s : 이름 목록의 항목이 남아 있다 (%s…)" % (r, nm[:2]))
        if TOKEN.search(t):
            bad.append("%s : 인증키·토큰 형식 문자열" % r)
        for m in set(EMAIL.findall(t)) - EMAIL_OK:
            bad.append("%s : 메일 주소 (%s…)" % (r, m[:3]))
        for m in set(IP.findall(t)):
            if all(int(x) <= 255 for x in m.split(".")) and not m.startswith(("0.", "1.", "2.")):
                bad.append("%s : IP 주소" % r)
        if USERPATH.search(t):
            bad.append("%s : 개인 경로" % r)
        if MCP.search(t):
            bad.append("%s : MCP 도구·설정 흔적" % r)
        if in_skill(p):
            for m in sorted(set(source_trace.findall(t)))[:5]:
                bad.append("%s : 작성 경위·참고자료 흔적 ('%s')" % (r, m))
        for m in sorted(set(LINK.findall(t))):
            if not LINK_OK.match(m):
                bad.append("%s : 허용 목록 밖 링크 (%s)" % (r, m[:40]))

    for w in warn:
        print("[알림] " + w)
    if junk:
        print("[부산물] %d개" % len(junk))
        for p in junk:
            print("  " + rel(p))
        bad.append("부산물·키 파일이 있다")
    if bad:
        print("[넘기면 안 되는 것] %d건" % len(set(bad)))
        for b in sorted(set(bad)):
            print("  " + b)
        print("\n판정: 이 상태로 올리지 않는다")
        return 1
    print("판정: 깨끗하다 (이름 %d개 검사)" % len(names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
