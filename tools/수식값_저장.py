# -*- coding: utf-8 -*-
"""엑셀 양식의 수식 셀에 계산값을 넣어 저장한다.

openpyxl 로 만든 xlsx 는 수식만 있고 계산값(<v>)이 비어 있다. 엑셀에서 열면 다시 계산되지만,
깃허브 미리보기·모바일 뷰어처럼 계산하지 않는 곳에서는 빈칸으로 보인다.
LibreOffice 로 한 번 계산한 값을 원래 파일의 수식 셀에만 써 넣는다. 서식·열 너비·시트 구성은 건드리지 않는다.

    python tools/수식값_저장.py                 (저장소의 수식 있는 xlsx 전부)
    python tools/수식값_저장.py <파일.xlsx> ...

필요: LibreOffice(soffice), openpyxl. 엑셀이 있는 PC 라면 파일을 엑셀에서 열어 저장해도 된다.
"""
import glob
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# lxml 이 없으면 openpyxl 이 빈 값을 <v /> 로 쓴다. <v></v>, <v />, 값 없음 을 모두 받는다
CELL = re.compile(r'<c r="([A-Z]+[0-9]+)"([^>]*)><f>(.*?)</f>(?:<v\s*/>|<v>(.*?)</v>)?</c>', re.S)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def soffice():
    for c in ("soffice", "libreoffice", "/Applications/LibreOffice.app/Contents/MacOS/soffice",
              r"C:\Program Files\LibreOffice\program\soffice.exe"):
        p = shutil.which(c) or (c if os.path.exists(c) else None)
        if p:
            return p
    sys.exit("LibreOffice(soffice)를 찾지 못했다. 엑셀에서 열어 저장하는 방법을 쓴다.")


def sheet_paths(z):
    """시트 이름 → xl/worksheets/sheetN.xml"""
    wb = z.read("xl/workbook.xml").decode("utf-8")
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    rid = dict(re.findall(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rels))
    rid.update({a: b for b, a in re.findall(r'<Relationship[^>]*Target="([^"]+)"[^>]*Id="([^"]+)"', rels)})
    out = {}
    for name, r in re.findall(r'<sheet [^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wb):
        t = rid[r].lstrip("/")
        out[name] = t if t.startswith("xl/") else "xl/" + t
    return out


def fill(path):
    import openpyxl
    with zipfile.ZipFile(path) as z:
        if not any(CELL.search(z.read(n).decode("utf-8")) for n in z.namelist()
                   if n.startswith("xl/worksheets/sheet")):
            return 0
    tmp = tempfile.mkdtemp(prefix="xlcalc_")
    try:
        src = os.path.join(tmp, "src.xlsx")
        shutil.copy(path, src)
        out = os.path.join(tmp, "out")
        prof = "-env:UserInstallation=file://" + os.path.join(tmp, "profile").replace(os.sep, "/")
        subprocess.run([soffice(), prof, "--headless", "--calc", "--convert-to", "xlsx", "--outdir", out, src],
                       check=True, capture_output=True, timeout=180)
        calc = openpyxl.load_workbook(os.path.join(out, "src.xlsx"), data_only=True)
        n = 0
        with zipfile.ZipFile(path) as zin:
            names = sheet_paths(zin)
            by_part = {v: k for k, v in names.items()}
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename in by_part:
                        ws = calc[by_part[item.filename]]
                        text = data.decode("utf-8")

                        def rep(m):
                            nonlocal n
                            coord, attrs, f, _ = m.groups()
                            v = ws[coord].value
                            if v is None or (isinstance(v, str) and v.startswith("#")):
                                return m.group(0)
                            attrs = re.sub(r'\s+t="[^"]*"', "", attrs)
                            n += 1
                            if isinstance(v, bool):
                                return f'<c r="{coord}"{attrs} t="b"><f>{f}</f><v>{int(v)}</v></c>'
                            if isinstance(v, (int, float)):
                                v = int(v) if float(v).is_integer() else v
                                return f'<c r="{coord}"{attrs}><f>{f}</f><v>{v}</v></c>'
                            s = str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                            return f'<c r="{coord}"{attrs} t="str"><f>{f}</f><v>{s}</v></c>'

                        data = CELL.sub(rep, text).encode("utf-8")
                    zout.writestr(item, data)
        with open(path, "wb") as fh:
            fh.write(buf.getvalue())
        return n
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv):
    files = argv or sorted(glob.glob(os.path.join(ROOT, "**", "*.xlsx"), recursive=True))
    for f in files:
        if "_out" in f or os.sep + "." in f:
            continue
        n = fill(f)
        if n:
            print(f"{os.path.relpath(f, ROOT)}: 수식 {n}개 계산값 저장")


if __name__ == "__main__":
    main(sys.argv[1:])
