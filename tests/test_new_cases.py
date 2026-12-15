# -*- coding: utf-8 -*-
"""처음 보는 입력에서 엔진이 끝까지 도는지 보는 가상 회사 시험 사례.

정답은 엔진과 따로 손으로 계산했다. 계산 과정은 각 테스트의 주석에 적는다.
세율은 법인세법 제55조(2026 사업연도: 2억 10%, 200억 20%, 3,000억 22%, 초과 25%)와
지방세법의 법인지방소득세(국세 구간의 10분의 1)를 쓴다.
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "skills", "법인세-주석", "scripts", "tax_note_engine.py")
CASES = os.path.join(ROOT, "tests", "fixtures", "new_cases")


def run(tmp_path, name, mutate=None, rc=0):
    """rc: 기대 종료 코드. 검증 [오류]가 남으면 엔진은 산출물을 쓰고 2 로 끝난다."""
    d = json.load(open(os.path.join(CASES, name), encoding="utf-8"))
    if mutate:
        mutate(d)
    inp = tmp_path / name
    inp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, ENGINE, str(inp), "-o", str(out)], capture_output=True, env=env)
    assert r.returncode == rc, r.stderr.decode("utf-8", "replace")
    md = next(out.glob("*_tax_note.md")).read_text(encoding="utf-8")
    res = json.loads(next(out.glob("*_tax_result.json")).read_text(encoding="utf-8"))
    return md, res[-1]


def codes(p, level=None):
    return {m[1] for m in p["messages"] if level is None or m[0] == level}


# ── 사례 1. 일반기업회계기준, 이월결손금 전액 사용, 세율 인상 재측정 (천원)
def test_case1_kgaap_nol_fully_used(tmp_path):
    # 소득금액 = 1,000,000 + 50,000 - 40,000 + 30,000 = 1,040,000
    # 결손금 공제 = min(800,000, 1,040,000 x 80% = 832,000) = 800,000 -> 과세표준 240,000
    # 국세 = 200,000 x 10% + 40,000 x 20% = 28,000, 지방세 2,800 -> 당기법인세 30,800
    # 이연법인세 세율 = 예상 과세표준 1,000,000 의 평균: (20,000 + 800,000 x 20%) / 1,000,000 x 1.1 = 19.8%
    # 대손충당금 DTA 50,000 x 19.8% = 9,900 (기초 7,480), 결손금 DTA 기초 149,600 -> 0
    # 법인세비용 = 30,800 + (7,480 + 149,600 - 9,900) = 177,980
    # 세율변동효과 = 40,000 x (19.8% - 18.7%) + 800,000 x (19.8% - 18.7%) = 440 + 8,800 = 9,240 (비용 감소)
    md, p = run(tmp_path, "c1_kgaap_nol.json")
    assert round(p["current"]["total"]) == 30_800
    assert round(p["current"]["nol_used"]) == 800_000
    assert round(p["alloc"]["expense"]) == 177_980
    assert round(p["journal"]["net_closing"]) == 9_900
    assert "| - 세율변동효과 | (9,240) |" in md
    assert "법인세비용이 9,240 감소하였습니다" in md          # 서술과 표 (3)의 금액이 같다
    assert "{이연법인세자산을 인식하지 않은 결손금" not in md    # 미인식 결손금이 없으면 자리표시를 쓰지 않는다
    assert "| 유동 | 9,900 | - |" in md
    assert "V11" in codes(p)                                   # 결손금 공제로 적용세율이 낮아져 '기타'가 크다
    assert "이월결손금 800,000을 공제해" in md                 # 그 원인을 경고에 적는다
    assert not codes(p, "오류")


# ── 사례 2. 세율 구간 경계와 단위 환산
@pytest.mark.parametrize("unit,mult", [("원", 1), ("천원", 1_000), ("백만원", 1_000_000)])
def test_case2_bracket_200억_boundary(tmp_path, unit, mult):
    # 과세표준 200억원 = 20% 구간의 상한. 2억 x 10% + 198억 x 20% = 39.8억, 지방세 3.98억 -> 43.78억, 21.89%
    def f(d):
        d["meta"]["unit"] = unit
        d["periods"][0]["pretax_income"] = 20_000_000_000 // mult
    md, p = run(tmp_path, "c2_bracket_200.json", f)
    assert round(p["current"]["total"]) == 4_378_000_000 // mult
    assert round(p["alloc"]["expense"]) == 4_378_000_000 // mult
    assert "적용세율(21.89%)" in md
    assert "| 기타 | - |" in md


def test_case2_bracket_3000억_boundary(tmp_path):
    # 과세표준 3,000억원 = 22% 구간의 상한. 법인세법 제55조 표의 "655억8천만원"과 같아야 한다
    # 국세 = 0.2억 + 39.6억 + 2,800억 x 22% = 655.8억, 지방세 65.58억 -> 721.38억
    # 적용세율 = 721.38 / 3,000 = 24.046% -> 넷째 자리 반올림 24.05%
    def f(d):
        d["periods"][0]["pretax_income"] = 300_000_000_000
    md, p = run(tmp_path, "c2_bracket_200.json", f)
    assert round(p["current"]["national"]) == 65_580_000_000
    assert round(p["current"]["total"]) == 72_138_000_000
    assert "적용세율(24.05%)" in md


# ── 사례 3. 자본·기타포괄손익에 직접 반영하는 법인세와 미인식 차감할 차이 (천원)
def test_case3_equity_and_unrecognized(tmp_path):
    # 소득금액 = 1,000,000 + 100,000 - 100,000 + 200,000 - 200,000 + 50,000 + 300,000 = 1,350,000
    # 국세 = 20,000 + 1,150,000 x 20% = 250,000, 지방세 25,000 -> 275,000
    # 자기주식처분이익을 뺀 과세표준 1,300,000 의 세액 = (20,000 + 220,000) x 1.1 = 264,000 -> 자본 귀속 11,000
    # FVOCI DTL 100,000 x 19.8% = 19,800 (OCI), 토지 재평가 DTL 200,000 x 19.8% = 39,600 (OCI)
    # 종속기업투자 손상 부인 300,000 은 미인식 (DTA 59,400 인식 안 함)
    # 법인세비용 = 275,000 - 11,000 = 264,000, 자본 반영 합계 = 11,000 + 19,800 + 39,600 = 70,400
    md, p = run(tmp_path, "c3_equity_unrec.json")
    assert round(p["alloc"]["expense"]) == 264_000
    eq = p["alloc"]["equity"]
    assert round(eq["자기주식처분이익"]["current"]) == 11_000
    assert round(eq["FVOCI 채무상품 평가손익"]["deferred"]) == -19_800
    assert round(eq["재평가잉여금"]["deferred"]) == -39_600
    assert "| 합 계 | (70,400) |" in md
    assert round(p["journal"]["net_closing"]) == -59_400
    assert "| 종속기업투자주식 | 300,000 | - | 처분 계획이 없어 예측 가능한 미래에 소멸하지 않음 |" in md
    assert "| 유효세율 (법인세비용 ÷ 법인세비용차감전순이익) | 26.40% |" in md
    assert not codes(p, "오류")


# ── 사례 4. 결손 연도, 최근 결손 이력, 가산할 차이 한도까지만 인식 (천원)
def test_case4_loss_year_limited_to_dtl(tmp_path):
    # 소득금액 = -500,000 + 100,000 - 50,000 = -450,000 -> 당기 결손금 450,000, 당기법인세 0
    # 가산할 차이: 미수수익 50,000 x 19.8% = 9,900
    # 차감할 항목: 재고 100,000 + 결손금 (300,000 + 450,000) = 850,000 x 19.8% = 168,300
    # 가산할 차이 한도만큼 인식 9,900 -> 순이연법인세 0, 미인식 158,400
    # 기초 결손금 300,000 은 이미 미인식(기초 이연법인세 0) -> 미인식 변동 = 158,400 - 59,400 = 99,000
    # 유효세율 조정: -500,000 x 19.8% = (99,000) + 미인식 변동 99,000 = 0 (기타 0)
    md, p = run(tmp_path, "c4_loss_year.json")
    assert round(p["current"]["total"]) == 0
    assert round(p["current"]["loss"]) == 450_000
    assert round(p["alloc"]["expense"]) == 0
    assert round(p["journal"]["net_closing"]) == 0
    assert round(p["nol"]["unrec_dt"] + sum(i["gross_dt"] - i["dt_closing"] for i in p["dt_items"])) == 158_400
    assert "| 미인식 이연법인세자산의 변동 | 99,000 |" in md
    assert "| 기타 | - |" in md
    assert "-0.00%" not in md
    assert "2040년~2041년" in md                             # 미인식 결손금의 만료 시기를 입력에서 채운다
    assert "U1" in codes(p)
    assert not codes(p, "오류")


def test_case4_full_recognition_after_losses_is_error(tmp_path):
    # 최근 3년 연속 결손인데 전액 인식하면 감리지적 유형(V3) 오류
    def f(d):
        d["periods"][0]["recoverability"] = {"method": "full"}
    _, p = run(tmp_path, "c4_loss_year.json", f, rc=2)        # [오류]가 남으면 종료 코드 2
    assert "V3" in codes(p, "오류")


# ── 사례 5. 연결, 외부일시적차이, 필라2 (천원)
def test_case5_outside_basis_and_pillar2(tmp_path):
    # 해외종속A: 1,000,000 x 19.8% x (1 - 95%) = 9,900
    # 관계기업B: 200,000 x 19.8% x (1 - 30%) = 27,720
    # 국내종속C: 미인식(배당 이력 있음 -> V4 경고), 미인식 차이 500,000 공시
    # 법인세비용 = 1,000,000 x 19.8% = 198,000 + 37,620 = 235,620
    md, p = run(tmp_path, "c5_consol_outside_pillar2.json")
    assert round(p["alloc"]["expense"]) == 235_620
    assert round(p["journal"]["net_closing"]) == -37_620
    assert "| 종속기업·관계기업 투자 관련 이연법인세 | 37,620 |" in md
    assert "| 국내종속C 투자지분 | 500,000 | - | 배당하지 않기로 결정 |" in md
    assert "필라2" in md and "예외규정을 적용" in md
    assert "V4" in codes(p)
    assert not codes(p, "오류")


# ── 사례 6. 일반기업회계기준 제31장 중소기업 특례 (문단 31.12) (천원)
def test_case6_sme_special_no_deferred_tax(tmp_path):
    # 소득금액 = 1,000,000 + 50,000 + 30,000 = 1,080,000
    # 국세 = 20,000 + 880,000 x 20% = 196,000, 지방세 19,600 -> 215,600 = 법인세비용 (이연법인세 없음)
    md, p = run(tmp_path, "c6_kgaap_sme.json")
    assert round(p["alloc"]["expense"]) == 215_600
    assert round(p["journal"]["net_closing"]) == 0
    assert "당기 법인세비용: 215,600" in md
    assert "| (차) 법인세비용 | 215,600 |" in md                 # 분개도 주석과 같은 금액
    assert "S1" in codes(p)
    assert "V11" not in codes(p)
    assert not codes(p, "오류")


def test_case6_sme_flag_ignored_for_kifrs(tmp_path):
    def f(d):
        d["meta"]["standard"] = "KIFRS"
    _, p = run(tmp_path, "c6_kgaap_sme.json", f)
    assert "S2" in codes(p)
    assert round(p["journal"]["net_closing"]) == 9_900          # K-IFRS 는 이연법인세를 인식한다


# ── 서식 검산을 통과한 forms.json 으로 엔진 입력 초안(옮겨 적기 부분)을 만든다
def test_form_draft_matches_answer_input(tmp_path):
    fc = os.path.join(ROOT, "skills", "법인세-주석", "scripts", "form_check.py")
    out = tmp_path / "draft.json"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, fc, "draft", os.path.join(ROOT, "tests", "fixtures", "forms_practice_separate_2026.json"),
                        "--year", "2026", "-o", str(out)], capture_output=True, env=env)
    assert r.returncode == 0, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
    d = json.loads(out.read_text(encoding="utf-8"))
    a = json.load(open(os.path.join(ROOT, "tests", "fixtures", "test_practice_separate_2026.json"), encoding="utf-8"))
    pd, pa = d["periods"][0], a["periods"][-1]
    assert round(pd["pretax_income"]) == pa["pretax_income"]          # 당기순이익 + 법인세비용 행
    cls = lambda t: (t["name"], t["disposition"] in ("유보", "△유보"))
    da = {cls(t): t for t in pd["tax_adjustments"]}
    for t in pa["tax_adjustments"]:                                    # 금액·소득처분은 정답 입력과 같다
        x = da[cls(t)]
        assert round(x["amount"]) == round(t["amount"]) and x["disposition"] == t["disposition"], t["name"]
        assert (x["type"] in ("익금산입", "손금불산입")) == (t["type"] in ("익금산입", "손금불산입")), t["name"]
    temp = [t for t in pa["tax_adjustments"] if t.get("reserve_item") and t["disposition"] in ("유보", "△유보")]
    linked = sum(1 for t in temp if da[cls(t)].get("reserve_item") == t["reserve_item"])
    assert linked >= len(temp) - 2      # 유보 행은 FVOCI 두 행만 이름이 달라 사람이 잇는다 (기타 행의 자본 연결은 판단)
    dr = {x["name"]: x for x in pd["reserve_items"]}
    for x in pa["reserve_items"]:
        if x.get("outside_yubo"):
            continue
        assert [round(dr[x["name"]][k]) for k in ("opening", "decrease", "increase")] == \
               [round(x.get(k, 0)) for k in ("opening", "decrease", "increase")], x["name"]
    tc = pd["tax_computation"]
    assert round(tc["nol_used"]) == 9_600_000 and round(tc["credits_min_tax"]) == 3_048_000
    assert round(sum(tc["prepaid"].values())) == sum(pa["tax_computation"]["prepaid"].values())
    assert d["_todo"]


def test_form_draft_refuses_when_check_fails(tmp_path):
    fc = os.path.join(ROOT, "skills", "법인세-주석", "scripts", "form_check.py")
    f = json.load(open(os.path.join(ROOT, "tests", "fixtures", "forms_practice_separate_2026.json"), encoding="utf-8"))
    f["reserve_statement"]["rows"][0]["closing"] += 1000              # 옮겨 적기 실수
    p = tmp_path / "forms.json"
    p.write_text(json.dumps(f, ensure_ascii=False), encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, fc, "draft", str(p), "--year", "2026", "-o", str(tmp_path / "d.json")],
                       capture_output=True, env=env)
    assert r.returncode != 0 and not (tmp_path / "d.json").exists()


# ── 제1118호 적용 판정은 회계연도 '시작일' 기준 (문단 C1). 비역년 결산
@pytest.mark.parametrize("year,start,basis,first", [(2027, "2026-04-01", "1001", False),
                                                    (2027, "2027-04-01", "1118", True),
                                                    (2028, "2027-04-01", "1118", True),
                                                    (2027, None, "1118", True)])
def test_presentation_by_fiscal_year_start(tmp_path, year, start, basis, first):
    src = os.path.join(ROOT, "skills", "법인세-주석", "examples", "sample_ifrs_2026.json")
    d = json.load(open(src, encoding="utf-8"))
    d["periods"][-1]["year"] = year
    if start:
        d["periods"][-1]["start_date"] = start
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    subprocess.run([sys.executable, ENGINE, str(inp), "-o", str(tmp_path)], capture_output=True, env=env, check=True)
    md = next(tmp_path.glob("*_tax_note.md")).read_text(encoding="utf-8")
    res = json.loads(next(tmp_path.glob("*_tax_result.json")).read_text(encoding="utf-8"))
    assert ("표시: K-IFRS 제1118호" in md) == (basis == "1118")
    assert ("P5" in codes(res[-1])) == first


# ── 결손금 공제 한도율을 넣지 않으면 100% 로 공제하고 경고한다 (일반법인은 80%)
def test_nol_limit_ratio_missing_warns(tmp_path):
    def f(d):
        d["periods"][0]["tax_computation"].pop("nol_limit_ratio")
    _, p = run(tmp_path, "c1_kgaap_nol.json", f)
    assert "T5" in codes(p, "경고")
    assert round(p["current"]["nol_used"]) == 800_000        # 100% 한도여도 이 사례는 결손금 잔액이 더 작다


# ── 워킹파일 생성기: 엔진 입력으로 12시트 양식을 채우고 시트끼리 수식으로 잇는다
WP = os.path.join(ROOT, "skills", "법인세-주석", "scripts", "workpaper.py")
WP_INPUTS = [os.path.join(ROOT, "tests", "fixtures", "test_practice_separate_2026.json"),
             os.path.join(ROOT, "tests", "fixtures", "test_practice_japan_sub_2026.json")] + \
            sorted(os.path.join(CASES, f) for f in os.listdir(CASES) if f.endswith(".json"))


@pytest.mark.parametrize("path", WP_INPUTS, ids=os.path.basename)
def test_workpaper_builds_and_ties(tmp_path, path):
    try:
        import openpyxl
    except ImportError:
        return                       # openpyxl 이 없는 환경에서는 건너뛴다
    import shutil
    out = tmp_path / "wp.xlsx"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    args = [sys.executable, WP, path, "-o", str(out)]
    has_lo = (os.path.exists(os.environ["DTA_SOFFICE"]) if "DTA_SOFFICE" in os.environ else
              bool(shutil.which("soffice") or shutil.which("libreoffice")
                   or os.path.exists("/Applications/LibreOffice.app/Contents/MacOS/soffice")))
    if has_lo:
        args.append("--check")
    r = subprocess.run(args, capture_output=True, env=env)
    log = r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
    assert r.returncode == 0, log
    wb = openpyxl.load_workbook(out)
    for s in ("Input_자적을표", "Input_세액조정", "세무조정분류", "소멸스케줄", "세율표", "이연법인세계산",
              "자본효과", "기말분개", "검증", "UTP점검표"):
        assert s in wb.sheetnames
    assert wb["기말분개"]["B5"].value.startswith("=SUM(")            # 법인세비용 = 대차차액 수식
    if has_lo:
        assert "확인 필요 0건, 수식 오류 0칸" in log


def test_workpaper_before_after_fs(tmp_path):
    try:
        import openpyxl
    except ImportError:
        return
    import shutil
    out = tmp_path / "wp.xlsx"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    args = [sys.executable, WP, os.path.join(ROOT, "tests", "fixtures", "test_practice_separate_2026.json"), "-o", str(out),
            "--fs", os.path.join(ROOT, "tests", "fixtures", "fs", "practice_separate_2026.json")]
    has_lo = (os.path.exists(os.environ["DTA_SOFFICE"]) if "DTA_SOFFICE" in os.environ else
              bool(shutil.which("soffice") or shutil.which("libreoffice")
                   or os.path.exists("/Applications/LibreOffice.app/Contents/MacOS/soffice")))
    r = subprocess.run(args + (["--check"] if has_lo else []), capture_output=True, env=env)
    log = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 0, log + r.stderr.decode("utf-8", "replace")
    ws = openpyxl.load_workbook(out)["재무제표전후대비"]
    labels = [c.value for c in ws["A"] if c.value]
    assert "이익잉여금" in labels and "법인세비용" in labels
    assert not any(str(v).startswith("재무제표 과목에 잇지 못한") for v in labels)
    if has_lo:
        assert "검증 9건 중 확인 필요 0건" in log           # 대차, 이익잉여금 감소액 = 법인세비용 포함


def test_workpaper_half_rate_and_auto_equity_mapping(tmp_path):
    """예상 과세표준 40,000,000 의 평균세율 23.045% 는 엔진이 23.04% 로 쓴다. 워킹파일 세율표가 엑셀 ROUND(23.05%)로
    다시 계산하면 계산 시트가 엔진과 1,586 어긋난다(종단 측정에서 찾음). 적용 세율은 엔진 값을 쓰고, 전후 대비표의
    FVOCI 법인세효과는 map 없이도 자본(기타포괄손익누계액)에 붙어야 한다."""
    try:
        import openpyxl
    except ImportError:
        return
    import shutil
    d = json.load(open(os.path.join(ROOT, "tests", "fixtures", "test_practice_separate_2026.json"), encoding="utf-8"))
    d["tax_rates"]["deferred"] = {"expected_taxable_income": {"2027": 28_000_000, "2028": 28_000_000,
                                                              "2029": 28_000_000, "default": 40_000_000}}
    inp = tmp_path / "eti.json"
    inp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "wp.xlsx"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    has_lo = (os.path.exists(os.environ["DTA_SOFFICE"]) if "DTA_SOFFICE" in os.environ else
              bool(shutil.which("soffice") or shutil.which("libreoffice")
                   or os.path.exists("/Applications/LibreOffice.app/Contents/MacOS/soffice")))
    r = subprocess.run([sys.executable, WP, str(inp), "-o", str(out),
                        "--fs", os.path.join(ROOT, "tests", "fixtures", "fs", "practice_separate_2026.json")]
                       + (["--check"] if has_lo else []), capture_output=True, env=env)
    log = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 0, log + r.stderr.decode("utf-8", "replace")
    assert "법인세비용 5,375,144" in log
    ws = openpyxl.load_workbook(out)["재무제표전후대비"]
    row = next(r_ for r_ in ws.iter_rows() if r_[0].value == "기타포괄손익누계액")
    assert "FVOCI" in str(row[5].value)
    if has_lo:
        assert "확인 필요 0건" in log
