# -*- coding: utf-8 -*-
"""엔진 약점 보완(항목 F01~F22)의 회귀 시험. 항목 하나에 시험 하나 이상.

입력은 모두 가상 회사다(가상테스트(주)). 금액 단위는 천원, 세율은 2026 사업연도 법인세법 제55조 제1항 제1호
(2억 10%, 200억 20%, 3,000억 22%, 초과 25%)와 법인지방소득세(구간 세율의 10분의 1)를 쓴다.
LibreOffice 가 있어야 하는 시험은 없으면 건너뛰고, 없을 때의 동작은 환경 변수 DTA_SOFFICE 로 따로 본다.
"""
import copy
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, "skills", "법인세-주석")
SCRIPTS = os.path.join(SKILL, "scripts")
ENGINE = os.path.join(SCRIPTS, "tax_note_engine.py")
WORKPAPER = os.path.join(SCRIPTS, "workpaper.py")
FORM_CHECK = os.path.join(SCRIPTS, "form_check.py")
FIX = os.path.join(ROOT, "tests", "fixtures")
SEP = os.path.join(FIX, "test_practice_separate_2026.json")
FORMS = os.path.join(FIX, "forms_practice_separate_2026.json")
NO_SOFFICE = os.path.join(ROOT, "__no_such_soffice__")


def _load(name, path):
    if SCRIPTS not in sys.path:
        sys.path.insert(0, SCRIPTS)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


E = _load("tax_note_engine", ENGINE)
FC = _load("form_check_under_test", FORM_CHECK)


def _has_soffice():
    env = os.environ.get("DTA_SOFFICE")          # workpaper.find_soffice 와 같은 규칙
    if env is not None:
        return os.path.exists(env)
    return bool(shutil.which("soffice") or shutil.which("libreoffice") or any(
        os.path.exists(p) for p in ("/Applications/LibreOffice.app/Contents/MacOS/soffice",
                                    r"C:\Program Files\LibreOffice\program\soffice.exe")))


needs_soffice = pytest.mark.skipif(not _has_soffice(), reason="LibreOffice(soffice)가 없어 재계산 검산을 할 수 없다")


def base(**meta):
    """세전이익 10,000,000, 대손충당금 한도초과 1,000,000(유보) 한 건. 과세표준 11,000,000, 산출세액 2,180,000."""
    m = dict(company="가상테스트(주)", standard="KIFRS", unit="천원", note_no="20")
    m.update(meta)
    return dict(meta=m, tax_rates=dict(current=dict(local_tax="auto"), deferred=dict(default=0.22)),
                periods=[dict(label="당기", year=2026, pretax_income=10_000_000,
                              tax_adjustments=[dict(name="대손충당금 한도초과", type="손금불산입", disposition="유보",
                                                    amount=1_000_000, reserve_item="대손충당금")],
                              tax_computation={},
                              reserve_items=[dict(name="대손충당금", bs_account="매출채권", opening=500_000, decrease=0,
                                                  increase=1_000_000, opening_dt=110_000, opening_rate=0.22)],
                              loss_carryforwards=[], credit_carryforwards=[], equity_items=[],
                              recoverability=dict(method="full"))])


def calc(doc):
    _, periods = E.compute(copy.deepcopy(doc))
    return periods


def codes(p, level=None):
    return {c for lvl, c, _ in p.msgs if level is None or lvl == level}


def text_of(p, code):
    return " ".join(t for _, c, t in p.msgs if c == code)


def expense(p):
    return round(p.res["alloc"]["expense"])


def run_cli(script, args, env_extra=None):
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env.update(env_extra or {})
    r = subprocess.run([sys.executable, script] + [str(a) for a in args], capture_output=True, env=env)
    return r.returncode, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")


def write(tmp_path, name, doc):
    p = tmp_path / name
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return p


# ── F01 엔진 [오류]가 종료 코드와 워킹파일 검산에 반영된다 ─────────────────────────────
def test_f01_engine_exits_2_on_error_but_writes_outputs(tmp_path):
    d = base()
    d["periods"][0]["recoverability"] = {"method": "fulll"}          # V12 오류
    rc, out = run_cli(ENGINE, [write(tmp_path, "in.json", d), "-o", tmp_path / "out"])
    assert rc == 2 and "V12" in out
    assert list((tmp_path / "out").glob("*_tax_note.md")) and list((tmp_path / "out").glob("*_tax_result.json"))


def test_f01_book_example_still_exits_0(tmp_path):
    rc, out = run_cli(ENGINE, [SEP, "-o", tmp_path / "out"])
    assert rc == 0 and "법인세비용 5,375,144" in out and "검증메시지 2건" in out


def test_f01_workpaper_check_fails_on_engine_error_even_if_sheet_reconciles(tmp_path):
    d = base()
    d["periods"][0]["recoverability"] = {"method": "fulll"}
    d["periods"][0]["recent_losses_3y"] = True
    p = calc(d)[-1]
    j = p.res["journal"]
    d["periods"][0]["reported"] = dict(net_opening=round(j["net_opening"]), net_deferred_tax=round(j["net_closing"]),
                                       income_tax_expense=expense(p))
    inp = write(tmp_path, "in.json", d)
    for env in ({"DTA_SOFFICE": NO_SOFFICE}, {}):          # LibreOffice 가 없어도, 있어도 실패해야 한다
        rc, out = run_cli(WORKPAPER, [inp, "-o", tmp_path / "wp.xlsx", "--check", "--strict-check"], env)
        assert rc == 1, out
        assert "[엔진 오류] V12" in out and "[엔진 오류] V3" in out


def test_f01_workpaper_check_fails_on_reserve_mismatch_warning(tmp_path):
    d = base()
    d["periods"][0]["reserve_items"][0]["increase"] = 3_000_000      # 유보 조정 1,000,000 ≠ 자적을표 증가 3,000,000 (R1)
    rc, out = run_cli(WORKPAPER, [write(tmp_path, "in.json", d), "-o", tmp_path / "wp.xlsx", "--check"],
                      {"DTA_SOFFICE": NO_SOFFICE})
    assert rc == 1 and "[엔진 경고] R1" in out


def test_f01_workpaper_check_book_example_stays_0(tmp_path):
    rc, out = run_cli(WORKPAPER, [SEP, "-o", tmp_path / "wp.xlsx", "--check"], {"DTA_SOFFICE": NO_SOFFICE})
    assert rc == 0 and "검산 건너뜀" in out and "[엔진" not in out


# ── F02 수식 계산값 저장: lxml 유무(<v /> / <v></v>)와 무관 ──────────────────────────────
def _formula_book(path, empty_v):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "검증"
    ws["A1"], ws["A2"] = 2, 3
    ws["A3"] = "=A1+A2"
    ws["A4"] = '=IF(A3=5,"통과","확인")'
    wb.save(path)
    buf = io.BytesIO()
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for it in zin.infolist():
            raw = zin.read(it.filename)
            if it.filename.startswith("xl/worksheets/sheet"):
                txt = re.sub(r"</f>\s*(<v\s*/>|<v></v>)?", "</f>" + empty_v, raw.decode("utf-8"))
                raw = txt.encode("utf-8")
            zout.writestr(it, raw)
    open(path, "wb").write(buf.getvalue())


@pytest.mark.parametrize("empty_v", ["<v />", "<v></v>", "<v/>", ""])
def test_f02_cached_values_injected_for_every_empty_value_form(tmp_path, empty_v):
    openpyxl = pytest.importorskip("openpyxl")
    WP = _load("workpaper_under_test", WORKPAPER)
    path = str(tmp_path / "f.xlsx")
    _formula_book(path, empty_v)
    values = openpyxl.Workbook()
    vs = values.active
    vs.title = "검증"
    vs["A3"], vs["A4"] = 5, "통과"
    n_formula, n_done = WP.inject_cached_values(path, values)
    assert (n_formula, n_done) == (2, 2)
    got = openpyxl.load_workbook(path, data_only=True)["검증"]
    assert got["A3"].value == 5 and got["A4"].value == "통과"
    assert openpyxl.load_workbook(path)["검증"]["A3"].value == "=A1+A2"          # 수식은 그대로


def test_f02_no_silent_exception_swallowing():
    src = open(WORKPAPER, encoding="utf-8").read()
    assert not re.search(r"except Exception:\s*\n\s*pass", src)


@needs_soffice
def test_f02_check_saves_cached_values_in_generated_workpaper(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    out = tmp_path / "wp.xlsx"
    rc, msg = run_cli(WORKPAPER, [SEP, "-o", out, "--check"])
    assert rc == 0, msg
    wf, wv = openpyxl.load_workbook(out), openpyxl.load_workbook(out, data_only=True)
    empty = [(ws.title, c.coordinate) for ws in wf for row in ws.iter_rows() for c in row
             if isinstance(c.value, str) and c.value.startswith("=") and wv[ws.title][c.coordinate].value is None]
    assert empty == []
    assert wv["검증"].cell(5, 5).value == "통과"


# ── F03 --strict-check 는 --check 를 포함하고, 검산을 못 하면 통과시키지 않는다 ──────────────
def test_f03_strict_without_libreoffice_exits_4(tmp_path):
    rc, out = run_cli(WORKPAPER, [SEP, "-o", tmp_path / "wp.xlsx", "--strict-check"], {"DTA_SOFFICE": NO_SOFFICE})
    assert rc == 4 and "검산 건너뜀" in out


def test_f03_plain_check_without_libreoffice_still_exits_0(tmp_path):
    rc, out = run_cli(WORKPAPER, [SEP, "-o", tmp_path / "wp.xlsx", "--check"], {"DTA_SOFFICE": NO_SOFFICE})
    assert rc == 0


@needs_soffice
def test_f03_strict_alone_runs_the_check(tmp_path):
    rc, out = run_cli(WORKPAPER, [SEP, "-o", tmp_path / "wp.xlsx", "--strict-check"])
    assert "검산: 검증 7건" in out and rc == 3            # 책 예제는 전기 미입력(대사 불가 1건)이라 strict 에서는 3


# ── F04 최저한세 점검 (조세특례제한법 제132조 제1항) ─────────────────────────────────────
def test_f04_min_tax_warnings():
    d = base(sme=False)
    d["periods"][0]["tax_computation"] = dict(credits_min_tax=1_900_000, min_tax_rate=0.07)
    p = calc(d)[-1]
    assert {"M1", "M2"} <= codes(p, "경고")                 # 일반법인인데 7%, 공제 후 280,000 < 770,000
    d["periods"][0]["tax_computation"] = dict(credits_min_tax=2_150_000)
    p = calc(d)[-1]
    assert "M1" in codes(p, "경고") and "1,120,000" in text_of(p, "M1")      # 100억원 × 10% + 10억원 × 12%
    d["periods"][0]["tax_computation"] = dict(credits_min_tax=1_000_000)   # 공제 후 1,180,000 ≥ 1,120,000
    assert not ({"M1", "M2", "M3"} & codes(calc(d)[-1]))
    d["periods"][0]["tax_computation"] = dict(credits_min_tax=5_000_000)
    assert "M3" in codes(calc(d)[-1], "경고")                # 공제액이 산출세액 초과


def test_f04_min_tax_general_brackets_and_sme():
    d = base(sme=False)
    p0 = d["periods"][0]
    p0["pretax_income"] = 19_000_000                        # 과세표준 20,000,000천원 = 200억원
    p0["tax_computation"] = dict(credits_min_tax=1_700_000)  # 산출세액 3,980,000 − 1,700,000 = 2,280,000
    p = calc(d)[-1]
    assert "2,200,000" in text_of(p, "M1") or "M1" not in codes(p)          # 100억 × 10% + 100억 × 12% = 2,200,000
    assert "M1" not in codes(p)
    p0["tax_computation"] = dict(credits_min_tax=1_800_000)  # 2,180,000 < 2,200,000
    assert "2,200,000" in text_of(calc(d)[-1], "M1")
    d["meta"]["sme"] = True                                 # 중소기업 7%: 1,400,000
    assert "M1" not in codes(calc(d)[-1])


def test_f04_book_example_has_no_min_tax_warning():
    assert not ({"M1", "M2", "M3"} & codes(calc(json.load(open(SEP, encoding="utf-8")))[-1]))


def test_f04_form_check_min_tax_and_computed_tax(tmp_path):
    tr = dict(net_income=9_000_000_000, add=1_500_000_000, deduct=500_000_000, adjusted_income=10_000_000_000,
              income=10_000_000_000, tax_base=10_000_000_000, computed_tax=1_980_000_000, credits_min_tax=1_900_000_000,
              total_tax=80_000_000, prepaid_total=0, payable=80_000_000)
    forms = dict(company="가상최저한세(주)", unit="원",
                 reserve_statement=dict(rows=[dict(name="대손충당금", opening=0, decrease=0, increase=1_000_000_000,
                                                   closing=1_000_000_000)],
                                        total=dict(opening=0, decrease=0, increase=1_000_000_000, closing=1_000_000_000)),
                 adjustment_summary=dict(add=[dict(name="대손충당금 한도초과", amount=1_000_000_000, disposition="유보"),
                                              dict(name="법인세비용", amount=500_000_000, disposition="기타사외유출")],
                                         deduct=[dict(name="수입배당금", amount=500_000_000, disposition="기타")],
                                         add_total=1_500_000_000, deduct_total=500_000_000), tax_return=tr)
    R = FC.check(forms)
    assert not R.bad and [c for c, _ in R.warn] == ["T8"]
    forms["tax_return"].update(computed_tax=980_000_000, credits_min_tax=900_000_000)
    assert {c for c, _ in FC.check(forms).warn} == {"T7", "T8"}


# ── F05 문단 61A 배분: 플래그 없으면 경고, 자본 차감 항목도 대칭 ─────────────────────────────
def _nol_equity_doc(adj_type, flag):
    d = base(sme=False)
    p0 = d["periods"][0]
    p0["tax_adjustments"].append(dict(name="자기주식처분손익", type=adj_type, disposition="기타", amount=1_000_000,
                                      equity_item="자기주식처분손익"))
    p0["equity_items"] = [dict(name="자기주식처분손익", kind="equity")]
    p0["loss_carryforwards"] = [dict(year_incurred=2023, opening=50_000_000, expiry_year=2038)]
    p0["nol_opening_dt"] = 11_000_000
    p0["tax_computation"] = dict(nol_limit_ratio=0.8)
    if flag:
        d["meta"]["allocate_equity_nol_61a"] = True
    return d


def test_f05_warns_when_flag_is_off_and_keeps_default_numbers():
    off = calc(_nol_equity_doc("익금산입", False))[-1]
    assert "E6" in codes(off, "경고") and "문단 61A" in text_of(off, "E6")
    assert round(off.res["alloc"]["equity"]["자기주식처분손익"]["deferred"]) == 0      # 기본 동작은 그대로
    on = calc(_nol_equity_doc("익금산입", True))[-1]
    assert "E6" not in codes(on)
    # 자기주식처분이익 1,000,000 때문에 결손금을 800,000 더 썼다: 800,000 × 22% = 176,000 을 자본에서 차감
    assert round(on.res["alloc"]["equity"]["자기주식처분손익"]["deferred"]) == -176_000
    assert expense(on) == expense(off) - 176_000


def test_f05_equity_loss_is_symmetric_with_flag():
    on = calc(_nol_equity_doc("손금산입", True))[-1]
    # 자기주식처분손실 1,000,000 이 없었다면 결손금을 800,000 더 썼을 것: 남은 결손금 이연법인세자산 176,000 은 자본 귀속
    assert round(on.res["alloc"]["equity"]["자기주식처분손익"]["deferred"]) == 176_000
    assert abs(sum(v for _, v in on.res["journal"]["dr"]) - sum(v for _, v in on.res["journal"]["cr"])) < 1
    off = calc(_nol_equity_doc("손금산입", False))[-1]
    assert round(off.res["alloc"]["equity"]["자기주식처분손익"]["deferred"]) == 0


# ── F06 복합금융상품: 최초 인식분만 자본, 이후 변동은 손익 (제1012호 문단 23) ────────────────────
def _cb_doc(**item):
    d = base()
    p0 = d["periods"][0]
    it = dict(name="전환권조정", opening=-1_000_000, decrease=-300_000, increase=0, opening_dt=-220_000, opening_rate=0.22)
    it.update(item)
    p0["reserve_items"].append(it)
    p0["tax_adjustments"].append(dict(name="전환권조정 상각", type="손금불산입", disposition="유보", amount=300_000,
                                      reserve_item="전환권조정"))
    p0["equity_items"] = [dict(name="전환권대가", kind="equity")]
    return d


def test_f06_later_year_amortisation_goes_to_profit_or_loss():
    plain = calc(_cb_doc())[-1]                                             # 자본 연결 없음: 법인세비용 2,178,000
    linked = calc(_cb_doc(equity_link="전환권대가", equity_kind="equity"))[-1]
    assert expense(linked) == expense(plain) + 66_000 and "E7" in codes(linked, "경고")     # 종전 동작 + 경고
    fixed = calc(_cb_doc(equity_link="전환권대가", equity_kind="equity", equity_initial_only=True))[-1]
    assert expense(fixed) == expense(plain) == 2_178_000
    assert round(fixed.res["alloc"]["equity"]["전환권대가"]["deferred"]) == 0
    assert "E7" not in codes(fixed)


def _cb_issue_doc(amortisation=200_000, initial_only=True, initial_amount=-2_000_000, merged=False):
    """발행 연도: 전환권대가 2,000,000 최초 인식(가산할 차이 −2,000,000), 같은 해 상각 amortisation."""
    d = base()
    p0 = d["periods"][0]
    it = dict(name="전환권조정", opening=0, decrease=-amortisation, increase=-2_000_000,
              equity_link="전환권대가", equity_kind="equity")
    if initial_only:
        it.update(equity_initial_only=True, equity_initial_amount=initial_amount)
    p0["reserve_items"].append(it)
    p0["tax_adjustments"].append(
        dict(name="전환권대가", type="익금산입", disposition="기타", amount=2_000_000, equity_item="전환권대가"))
    if merged:
        # 최초 인식분과 그 뒤 생긴 같은 방향 조정을 한 줄로 받은 경우: 최초 인식분만 자본으로 묶고 나머지는 손익
        p0["tax_adjustments"].append(dict(name="전환권조정", type="손금산입", disposition="△유보", amount=2_300_000,
                                          reserve_item="전환권조정"))
        p0["tax_adjustments"].append(dict(name="전환권조정 상각", type="손금불산입", disposition="유보",
                                          amount=300_000 + amortisation, reserve_item="전환권조정"))
    else:
        p0["tax_adjustments"].append(dict(name="전환권조정", type="손금산입", disposition="△유보", amount=2_000_000,
                                          reserve_item="전환권조정"))
        if amortisation:
            p0["tax_adjustments"].append(dict(name="전환권조정 상각", type="손금불산입", disposition="유보",
                                              amount=amortisation, reserve_item="전환권조정"))
    p0["equity_items"] = [dict(name="전환권대가", kind="equity")]
    return d


@pytest.mark.parametrize("amortisation", [200_000, 0])
def test_f06_issue_year_initial_amount_goes_to_equity_once(amortisation):
    # 맞는 값: 자본요소에서 이연법인세부채 −2,000,000 × 22% = 440,000 만 차감, 자본 귀속 당기법인세 0.
    # 상각분 200,000 은 당기법인세 +44,000 과 이연법인세 −44,000 이 손익에서 상쇄돼 법인세비용은 2,178,000 그대로
    plain = calc(base())[-1]
    p = calc(_cb_issue_doc(amortisation))[-1]
    eq = p.res["alloc"]["equity"]["전환권대가"]
    assert expense(plain) == 2_178_000
    assert expense(p) == 2_178_000
    assert round(eq["current"]) == 0
    assert round(eq["deferred"]) == -440_000
    assert round(eq["tax_charged"]) == 440_000
    item = next(i for i in p.res["dt_items"] if i["name"] == "전환권조정")
    assert round(item["col_eq"]) == -440_000
    assert round(item["col_pl"]) == round(amortisation * 0.22)
    assert not codes(p, "경고") and not codes(p, "오류")


def test_f06_issue_year_old_setting_warns_and_new_setting_matches_total():
    # equity_initial_only 없이 연결만 하면 상각분 당기법인세 44,000 이 자본으로 가 E7 경고. 자본 합계·비용은 같다
    old = calc(_cb_issue_doc(initial_only=False))[-1]
    new = calc(_cb_issue_doc())[-1]
    assert "E7" in codes(old, "경고")
    assert round(old.res["alloc"]["equity"]["전환권대가"]["current"]) == 44_000
    assert round(old.res["alloc"]["equity"]["전환권대가"]["tax_charged"]) == 440_000
    assert expense(old) == expense(new) == 2_178_000


def test_f06_issue_year_merged_adjustment_is_split_at_initial_amount():
    p = calc(_cb_issue_doc(merged=True))[-1]
    eq = p.res["alloc"]["equity"]["전환권대가"]
    assert expense(p) == 2_178_000
    assert round(eq["current"]) == 0 and round(eq["tax_charged"]) == 440_000
    parts = [a for a in p.res["adj"]["temp"] if a.get("reserve_item") == "전환권조정" and a["type"] == "손금산입"]
    assert sorted(round(a["signed"]) for a in parts) == [-2_000_000, -300_000]
    assert [a.get("equity_item") for a in parts if round(a["signed"]) == -2_000_000] == ["전환권대가"]


def test_f06_initial_amount_without_matching_adjustment_warns():
    d = _cb_issue_doc()
    p0 = d["periods"][0]
    p0["tax_adjustments"] = [a for a in p0["tax_adjustments"] if a["type"] != "손금산입"]
    p0["reserve_items"][-1]["increase"] = 0
    assert "E8" in codes(calc(d)[-1], "경고")


def test_f06_e4_message_follows_paragraph_23():
    d = base()
    p0 = d["periods"][0]
    p0["reserve_items"].append(dict(name="전환권조정", opening=0, decrease=0, increase=-2_000_000))
    p0["tax_adjustments"] += [
        dict(name="전환권대가", type="익금산입", disposition="기타", amount=2_000_000, equity_item="전환권대가"),
        dict(name="전환권조정", type="손금산입", disposition="△유보", amount=2_000_000, reserve_item="전환권조정")]
    t = text_of(calc(d)[-1], "E4")
    assert "equity_initial_only" in t and "당기손익" in t and "문단 23" in t


# ── F07 일반법인(meta.sme false)은 결손금 공제 한도 80% 가 기본 ───────────────────────────
@pytest.mark.parametrize("sme,used", [(False, 8_800_000), (True, 11_000_000), (None, 11_000_000)])
def test_f07_nol_limit_default_follows_sme(sme, used):
    d = base(**({} if sme is None else {"sme": sme}))
    p0 = d["periods"][0]
    p0["loss_carryforwards"] = [dict(year_incurred=2022, opening=50_000_000, expiry_year=2037)]
    p0["nol_opening_dt"] = 11_000_000
    p = calc(d)[-1]
    assert round(p.res["current"]["nol_used"]) == used
    assert "T5" in codes(p)


def _nol_doc(year, **meta):
    d = base(**meta)
    p0 = d["periods"][0]
    p0["year"] = year
    p0["loss_carryforwards"] = [dict(year_incurred=year - 4, opening=50_000_000, expiry_year=year + 11)]
    p0["nol_opening_dt"] = 11_000_000
    return d


def test_f06_missing_reserve_item_fails_workpaper_check(tmp_path):
    # 최초 인식 손금산입에 reserve_item 을 빠뜨리면 자본 귀속 세효과가 겹친다(880,000, 법인세비용 1,738,000).
    # 경고 E8 이 나고 --check 는 종료 코드 1 로 막는다
    d = _cb_issue_doc()
    adj = next(a for a in d["periods"][0]["tax_adjustments"] if a["type"] == "손금산입")
    adj.pop("reserve_item")
    adj["name"] = "전환권조정 발생"
    p = calc(d)[-1]
    assert "E8" in codes(p, "경고")
    assert expense(p) == 1_738_000 and round(p.res["alloc"]["equity"]["전환권대가"]["tax_charged"]) == 880_000
    rc, out = run_cli(WORKPAPER, [write(tmp_path, "in.json", d), "-o", tmp_path / "wp.xlsx", "--check"],
                      {"DTA_SOFFICE": NO_SOFFICE})
    assert rc == 1 and "[엔진 경고] E8" in out


def test_f07_nol_limit_year_condition_is_a_flagged_setting():
    # 80% 기본값은 설정 값(기본 2023, 원문 미확인) 이후 사업연도에만 경고 없이 쓴다. 앞선 사업연도는 80% 로 계산하고 T14
    p = calc(_nol_doc(2026, sme=False))[-1]
    assert round(p.res["current"]["nol_used"]) == 8_800_000 and "T14" not in codes(p)
    p = calc(_nol_doc(2022, sme=False))[-1]
    assert round(p.res["current"]["nol_used"]) == 8_800_000 and "T14" in codes(p, "경고")
    assert "원문 미확인" in text_of(p, "T14")
    p = calc(_nol_doc(2022, sme=False, nol_limit_general_from_year=2020))[-1]
    assert "T14" not in codes(p)
    d = _nol_doc(2022, sme=False)
    d["periods"][0]["tax_computation"] = {"nol_limit_ratio": 0.6}
    p = calc(d)[-1]
    assert round(p.res["current"]["nol_used"]) == 6_600_000 and "T14" not in codes(p)
    assert "T14" not in codes(calc(_nol_doc(2022, sme=True))[-1])


# ── F08 이월세액공제의 소멸과 음수 잔액 ───────────────────────────────────────────────
def test_f08_expired_credit_is_written_off():
    d = base()
    p0 = d["periods"][0]
    p0["credit_carryforwards"] = [dict(name="연구인력개발비 세액공제", opening=1_000_000, incurred=0, used=0, expiry_year=2024)]
    p0["credit_opening_dt"] = 1_000_000
    p = calc(d)[-1]
    assert "N5" in codes(p, "경고") and p.res["credits"]["closing"] == 0 and p.res["credits"]["dt_closing"] == 0
    p0["credit_carryforwards"][0]["expiry_year"] = 2030
    p = calc(d)[-1]
    assert "N5" not in codes(p) and p.res["credits"]["dt_closing"] == 1_000_000


def test_f08_used_after_expiry_warns():
    d = base()
    p0 = d["periods"][0]
    p0["credit_carryforwards"] = [dict(name="연구인력개발비 세액공제", opening=1_000_000, incurred=0, used=400_000,
                                       expiry_year=2025)]
    p0["credit_opening_dt"] = 1_000_000
    p0["tax_computation"] = {"credits_other": 400_000}
    assert "N7" in codes(calc(d)[-1], "경고")
    p0["credit_carryforwards"][0]["expiry_year"] = 2026          # 기한이 당기면 당기 사용은 정상
    assert "N7" not in codes(calc(d)[-1])
    p0["credit_carryforwards"][0].update(expiry_year=2025, used=0)
    p0["tax_computation"] = {}
    assert "N7" not in codes(calc(d)[-1])


def test_f08_negative_credit_balance_is_an_error(tmp_path):
    d = base()
    d["periods"][0]["credit_carryforwards"] = [dict(name="연구인력개발비 세액공제", opening=1_000_000, incurred=0,
                                                    used=3_000_000, expiry_year=2030)]
    assert "N6" in codes(calc(d)[-1], "오류")
    rc, _ = run_cli(ENGINE, [write(tmp_path, "in.json", d), "-o", tmp_path / "out"])
    assert rc == 2


# ── F09 schedule: 음수 예상 과세소득이 차감할 차이에서 부채를 만들지 않는다 ────────────────────
def test_f09_negative_future_income_does_not_create_liability():
    d = base(sme=False)
    p0 = d["periods"][0]
    p0["reserve_items"][0]["reversal_schedule"] = {"2027": 500_000, "2028": 1_000_000}
    p0["recoverability"] = dict(method="schedule", future_taxable_income={"2027": -500_000, "2028": 100_000})
    p = calc(d)[-1]
    assert "D9" in codes(p, "경고")
    assert p.res["unrec"]["temp"]["대손충당금"] == 1_400_000          # 500,000 + (1,000,000 − 100,000), 잔액 1,500,000 이내
    assert round(p.res["journal"]["dtl"]) == 0 and round(p.res["journal"]["dta"]) == 22_000


# ── F10 당기 기초 잔액 ≠ 전기 기말 잔액 ───────────────────────────────────────────────
def test_f10_opening_balance_must_equal_prior_closing(tmp_path):
    d = base()
    p0 = d["periods"][0]
    p1 = copy.deepcopy(p0)
    p0.update(label="전기", year=2025)
    p1["reserve_items"][0].update(opening=9_999_999)
    p1["reserve_items"][0].pop("opening_dt")
    d["periods"].append(p1)
    p = calc(d)[-1]
    assert "R4" in codes(p, "경고") and "1,500,000" in text_of(p, "R4") and "9,999,999" in text_of(p, "R4")
    p1["reserve_items"][0].update(opening=1_500_000)
    assert "R4" not in codes(calc(d)[-1])
    # strict 검산에서는 실패로 센다
    p1["reserve_items"][0].update(opening=9_999_999)
    inp = write(tmp_path, "in.json", d)
    rc, out = run_cli(WORKPAPER, [inp, "-o", tmp_path / "wp.xlsx", "--strict-check"], {"DTA_SOFFICE": NO_SOFFICE})
    assert rc == 1 and "[엔진 경고] R4" in out


def test_f10_comparative_sample_has_no_continuity_warning():
    s27 = json.load(open(os.path.join(SKILL, "examples", "sample_ifrs_2027_comparative.json"), encoding="utf-8"))
    assert "R4" not in codes(calc(s27)[-1])


# ── F11 같은 이름의 유보 행 ──────────────────────────────────────────────────────
def test_f11_duplicate_reserve_names_are_an_error(tmp_path):
    d = base()
    d["periods"][0]["reserve_items"].append(dict(name="대손충당금", opening=200_000, decrease=0, increase=0, opening_dt=44_000))
    p = calc(d)[-1]
    assert "I9" in codes(p, "오류") and "대손충당금" in text_of(p, "I9")
    rc, _ = run_cli(ENGINE, [write(tmp_path, "in.json", d), "-o", tmp_path / "out"])
    assert rc == 2


def _forms(rows, add, deduct, net_income):
    tot = {c: sum(r[c] for r in rows) for c in ("opening", "decrease", "increase", "closing")}
    a, dsum = sum(x["amount"] for x in add), sum(x["amount"] for x in deduct)
    return dict(company="가상서식(주)", unit="원", reserve_statement=dict(rows=rows, total=tot),
                adjustment_summary=dict(add=add, deduct=deduct, add_total=a, deduct_total=dsum),
                tax_return=dict(net_income=net_income, add=a, deduct=dsum, adjusted_income=net_income + a - dsum,
                                income=net_income + a - dsum, tax_base=net_income + a - dsum))


def test_f11_draft_renames_duplicate_rows():
    rows = [dict(name="퇴직급여충당부채", opening=0, decrease=0, increase=600, closing=600),
            dict(name="퇴직급여충당부채", opening=0, decrease=0, increase=400, closing=400)]
    forms = _forms(rows, [dict(name="퇴직급여충당부채", amount=1000, disposition="유보")], [], 10_000)
    assert not FC.check(forms).bad
    out = FC.draft(forms, "원", "KIFRS", 2026)
    names = [r["name"] for r in out["periods"][0]["reserve_items"]]
    assert names == ["퇴직급여충당부채", "퇴직급여충당부채 (2)"]
    assert "reserve_item" not in out["periods"][0]["tax_adjustments"][0]
    assert any("같은 이름" in t for t in out["_todo"])


# ── F12 차감 쪽 「법인세등」(법인세수익) ───────────────────────────────────────────────
def test_f12_deduct_side_income_tax_row():
    rows = [dict(name="대손충당금", opening=0, decrease=0, increase=1000, closing=1000)]
    forms = _forms(rows, [dict(name="대손충당금 한도초과", amount=1000, disposition="유보"),
                          dict(name="접대비", amount=500, disposition="기타사외유출")],
                   [dict(name="법인세등", amount=300, disposition="기타")], 9_300)
    assert not FC.check(forms).bad
    out = FC.draft(forms, "원", "KIFRS", 2026)
    p0 = out["periods"][0]
    assert p0["pretax_income"] == 9_000                       # 당기순이익 9,300 − 법인세수익 300
    assert [a["name"] for a in p0["tax_adjustments"]] == ["대손충당금 한도초과", "접대비"]
    assert E.income_tax_row("법인세등", False) and E.income_tax_row("법인세비용", False)
    assert not E.income_tax_row("전기 이연법인세자산", False) and not E.income_tax_row("이연법인세비용", False)
    d = base()
    d["periods"][0]["tax_adjustments"].append(dict(name="법인세등", type="익금불산입", disposition="기타", amount=300,
                                                   pl_permanent=True))
    assert "C3" in codes(calc(d)[-1], "경고")


# ── F13 을표의 이연법인세자산 유보 행 ─────────────────────────────────────────────────
def test_f13_deferred_tax_row_in_reserve_statement():
    rows = [dict(name="대손충당금", opening=0, decrease=0, increase=1000, closing=1000),
            dict(name="이연법인세자산", opening=-500, decrease=0, increase=-220, closing=-720)]
    forms = _forms(rows, [dict(name="대손충당금 한도초과", amount=1000, disposition="유보")],
                   [dict(name="이연법인세자산", amount=220, disposition="유보")], 10_000)
    out = FC.draft(forms, "원", "KIFRS", 2026)
    items = {r["name"]: r for r in out["periods"][0]["reserve_items"]}
    assert items["이연법인세자산"].get("exclude") is True and "exclude" not in items["대손충당금"]
    d = base()
    d["periods"][0]["reserve_items"].append(dict(name="유동성이연법인세자산", opening=-500_000, decrease=0, increase=0))
    p = calc(d)[-1]
    assert "D12" in codes(p, "경고")
    d["periods"][0]["reserve_items"][-1]["exclude"] = True
    assert "D12" not in codes(calc(d)[-1])


# ── F14 즉시상각의제는 감가상각의제가 아니다 ──────────────────────────────────────────
@pytest.mark.parametrize("name,warn", [("즉시상각의제(2026)", False), ("세금과공과(즉시상각의제)", False),
                                       ("감가상각의제", True), ("감가상각 의제액", True)])
def test_f14_d8_only_for_deemed_depreciation(name, warn):
    d = base()
    d["periods"][0]["reserve_items"].append(dict(name=name, opening=0, decrease=0, increase=400_000))
    d["periods"][0]["tax_adjustments"].append(dict(name=name, type="손금불산입", disposition="유보", amount=400_000))
    assert ("D8" in codes(calc(d)[-1])) is warn


# ── F15 원 단위 자료의 끝수 허용오차 ─────────────────────────────────────────────────
def test_f15_won_unit_rounding_tolerance():
    d = base(unit="원")
    p0 = d["periods"][0]
    for k in range(8):
        p0["reserve_items"].append(dict(name="충당부채%d" % k, opening=1_000_001, decrease=0, increase=0, opening_rate=0.22))
    net = calc(d)[-1].res["journal"]["net_closing"]
    p0["reported"] = dict(net_deferred_tax=round(net) + 10)           # 항목 9개 + 결손금·세액공제 2 = 허용 11
    assert "B2" not in codes(calc(d)[-1])
    p0["reported"] = dict(net_deferred_tax=round(net) + 12)
    assert "B2" in codes(calc(d)[-1], "오류")
    d["meta"]["unit"] = "천원"                                        # 천원 단위는 종전대로 1
    net = calc(d)[-1].res["journal"]["net_closing"]
    p0["reported"] = dict(net_deferred_tax=round(net) + 2)
    assert "B2" in codes(calc(d)[-1], "오류")


# ── F16 서식 검산: 빈 서식은 통과가 아니다 ───────────────────────────────────────────
def test_f16_empty_forms_fail(tmp_path):
    for forms in ({}, {"company": "가상(주)", "unit": "원"}):
        rc, out = run_cli(FORM_CHECK, ["check", write(tmp_path, "forms.json", forms)])
        assert rc == 1 and "S1" in out
    R = FC.check({"company": "가상(주)", "tax_return": {"net_income": 100, "add": 10, "deduct": 0, "adjusted_income": 110}})
    assert not R.bad and [c for c, _ in R.warn] == ["S1"]            # 일부만 있으면 [확인]


def test_f16_book_forms_unchanged(tmp_path):
    rc, out = run_cli(FORM_CHECK, ["check", FORMS])
    assert rc == 0 and "통과 27건 · 불일치 0건 · 확인 0건" in out


# ── F17 직접 준 측정세율의 범위 ─────────────────────────────────────────────────────
def test_f17_out_of_range_deferred_rate_warns():
    d = base()
    d["tax_rates"]["deferred"] = dict(by_year={"2027": 0.231, "2028": 0.9}, default=0.0)
    p = calc(d)[-1]
    t = text_of(p, "T13")
    assert "2028" in t and "default" in t and "2027" not in t
    d["tax_rates"] = dict(current=dict(flat=0.3062), deferred=dict(default=0.3062))     # 해외 법인 단일세율은 보지 않는다
    assert "T13" not in codes(calc(d)[-1])


# ── F18 _todo 가 남은 초안 ─────────────────────────────────────────────────────────
def test_f18_draft_with_todo_is_an_error(tmp_path):
    out = tmp_path / "draft.json"
    rc, _ = run_cli(FORM_CHECK, ["draft", FORMS, "--year", "2026", "-o", out])
    assert rc == 0
    rc, msg = run_cli(ENGINE, [out, "-o", tmp_path / "out"])
    assert rc == 2 and "I10" in msg
    d = json.loads(out.read_text(encoding="utf-8"))
    d.pop("_todo")
    assert "I10" not in codes(calc(d)[-1])


# ── F20 금액만 같은 짝에는 E4 를 내지 않는다 ─────────────────────────────────────────
def test_f20_e4_not_raised_for_coincidental_amounts():
    d = base()
    p0 = d["periods"][0]
    p0["tax_adjustments"].append(dict(name="자기주식처분이익", type="익금산입", disposition="기타", amount=500_000,
                                      equity_item="자기주식처분이익"))
    p0["tax_adjustments"].append(dict(name="대손충당금 전기 추인", type="손금산입", disposition="△유보", amount=500_000,
                                      reserve_item="대손충당금"))
    p0["reserve_items"][0]["decrease"] = 500_000
    p0["equity_items"] = [dict(name="자기주식처분이익", kind="equity")]
    assert "E4" not in codes(calc(d)[-1])


# ── F22 그 밖의 입력 점검 ─────────────────────────────────────────────────────────
def test_f22_expired_nol_left_in_opening_balance():
    d = base()
    d["periods"][0]["loss_carryforwards"] = [dict(year_incurred=2010, opening=5_000_000, expiry_year=2020)]
    p = calc(d)[-1]
    assert "N1" in codes(p, "경고") and p.res["nol"]["closing"] == 0


def test_f22_unit_and_opening_dt_sanity():
    d = base()
    p0 = d["periods"][0]
    p0["pretax_income"] = 10_000_000_000                  # 천원 단위로 10조원
    assert "I11" in codes(calc(d)[-1], "경고")
    d = base()
    d["periods"][0]["reserve_items"][0]["opening_dt"] = 900_000       # 기초 잔액 500,000 의 180%
    assert "D11" in codes(calc(d)[-1], "경고")
    assert "D11" not in codes(calc(base())[-1]) and "I11" not in codes(calc(base())[-1])


def test_f22_article_55_1_2_brackets_and_later_years():
    d = base()
    d["tax_rates"]["current"]["art55_1_2"] = True
    p = calc(d)[-1]
    assert round(p.res["current"]["national"]) == 2_200_000          # 11,000,000 × 20% (2억원 이하 10% 구간 없음)
    assert round(p.res["current"]["local"]) == 220_000
    d = base()
    d["periods"][0]["year"] = 2028
    d["meta"]["presentation"] = "1118"
    assert "T11" in codes(calc(d)[-1], "정보")
    d["periods"][0]["year"] = 2027
    assert "T11" not in codes(calc(d)[-1])
