# -*- coding: utf-8 -*-
"""공개·출간 전 이론 백테스트 및 실무형 다계정 일시적차이·워킹파일 생성 통합 검증."""
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, "skills", "법인세-주석")
ENGINE = os.path.join(SKILL, "scripts", "tax_note_engine.py")
WORKPAPER = os.path.join(SKILL, "scripts", "workpaper.py")
EX = os.path.join(SKILL, "examples")
FIX = os.path.join(ROOT, "tests", "fixtures")


def _run_engine(tmp_path, src_path, mutate_fn=None, tag="bt"):
    d = json.load(open(src_path, encoding="utf-8"))
    if mutate_fn:
        mutate_fn(d)
    inp = tmp_path / f"{tag}_in.json"
    inp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / f"{tag}_out"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, ENGINE, str(inp), "-o", str(out)], capture_output=True, env=env)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    md = next(out.glob("*_tax_note.md")).read_text(encoding="utf-8")
    res = json.loads(next(out.glob("*_tax_result.json")).read_text(encoding="utf-8"))
    errs = [m for p in res for m in p["messages"] if m[0] == "오류"]
    assert errs == [], f"Unexpected engine errors: {errs}"
    return inp, out, md, res


def _assert_full_tieout(p):
    """유효세율 조정표 합계 == 법인세비용 대사 및 12개월 이내·이후 합계 == 기말 순이연법인세 대사 검증."""
    rc = p["recon"]
    recon_total = rc["base_tax"] + sum(v for _, v in rc["rows"])
    assert abs(recon_total - p["alloc"]["expense"]) < 1.0, f"ETR recon mismatch: {recon_total} vs {p['alloc']['expense']}"
    s12 = p["split12"]
    split_net = (s12["dta_within"] + s12["dta_after"]) + (s12["dtl_within"] + s12["dtl_after"])
    assert abs(split_net - p["journal"]["net_closing"]) < 1.0, f"Split12 mismatch: {split_net} vs {p['journal']['net_closing']}"


def test_bt01_sample_ifrs_2026_and_workpaper_xlsx(tmp_path):
    """2026 K-IFRS 기본 예제 대사(유효세율·12개월 구분 오차 0) 및 12시트 엑셀 워킹파일 생성·검산 검증."""
    src = os.path.join(EX, "sample_ifrs_2026.json")
    inp, out, md, res = _run_engine(tmp_path, src, tag="bt01")
    _assert_full_tieout(res[-1])
    wp_out = tmp_path / "bt01_workpaper.xlsx"
    r_wp = subprocess.run(
        [sys.executable, WORKPAPER, str(inp), "-o", str(wp_out), "--check"],
        capture_output=True,
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
    )
    assert r_wp.returncode == 0, r_wp.stderr.decode("utf-8", "replace")
    assert wp_out.is_file() and wp_out.stat().st_size > 8000


def test_bt02_comparative_2027_rollforward(tmp_path):
    """비교표시 2개 연도(2026~2027) 이연법인세 기초-기말 롤포워드 연속성 및 유효세율 조정표 대사 검증."""
    src = os.path.join(EX, "sample_ifrs_2027_comparative.json")
    _, _, md, res = _run_engine(tmp_path, src, tag="bt02")
    assert len(res) == 2
    p26, p27 = res[0], res[1]
    _assert_full_tieout(p26)
    _assert_full_tieout(p27)
    # 전기 기말 순이연법인세 == 당기 기초 순이연법인세 롤포워드 일치 검증
    assert round(p26["journal"]["net_closing"]) == round(p27["journal"]["net_opening"])


def test_bt03_minimum_tax_treasury_stock_equity_para63(tmp_path):
    """최저한세 적용 연도 자기주식처분이익 자본 직결 세액배분 및 T4 안내(제1012호 문단 61A·63) 수치 검증."""
    src = os.path.join(FIX, "test_practice_separate_2026.json")
    _, _, md, res = _run_engine(tmp_path, src, tag="bt03")
    cur = res[-1]
    _assert_full_tieout(cur)
    assert "자기주식" in json.dumps(cur["alloc"]["equity"], ensure_ascii=False)
    assert round(cur["alloc"]["equity"]["자기주식처분이익"]["current"]) == 387_200
    assert "| 자본에 직접 반영된 당기법인세 | (387,200) |" in md
    codes = [m[1] for m in cur["messages"]]
    assert "T4" in codes


def test_bt04_foreign_sub_statutory_rate_change_para47(tmp_path):
    """해외 종속기업(일본 실효세율 30.62% -> 31.52% 변동, 제1012호 문단 47) 세율변동효과 및 증감표 대사 검증."""
    src = os.path.join(FIX, "test_practice_japan_sub_2026.json")
    _, _, md, res = _run_engine(tmp_path, src, tag="bt04")
    cur = res[-1]
    _assert_full_tieout(cur)
    assert any(abs(i.get("rate_change", 0)) > 0 for i in cur["dt_items"])
    assert cur["journal"]["net_closing"] != 0


def test_bt05_statutory_2026_4tier_brackets():
    """2026년 시행 법인세법 제55조·지방세법 제103조의20 4단계 합산 한계세율(11%·22%·24.2%·27.5%) 상수 정확성 검증."""
    sys.path.insert(0, os.path.join(SKILL, "scripts"))
    import tax_note_engine as tne
    nat_rates = [round(r, 4) for _, r in tne.BRACKETS_2026]
    comb_rates = [round(r * 1.1, 4) if r <= 0.25 else round(r, 4) for _, r in tne.BRACKETS_2026]
    assert len(tne.BRACKETS_2026) == 4
    assert comb_rates == [0.11, 0.22, 0.242, 0.275], f"Unexpected 2026 brackets: nat={nat_rates}, comb={comb_rates}"


def test_bt06_real_audit_style_scaled_stress_tieout(tmp_path):
    """다계정 일시적차이 스케일 변환(1.35배 스트레스) 시에도 유효세율 조정표·12개월 구분 대사 일치 유지 검증."""
    src = os.path.join(EX, "sample_ifrs_2026.json")
    def _scale(d):
        for p in d.get("periods", []):
            if isinstance(p.get("pretax_income"), (int, float)):
                p["pretax_income"] = round(p["pretax_income"] * 1.35)
    _, _, md, res = _run_engine(tmp_path, src, mutate_fn=_scale, tag="bt06")
    _assert_full_tieout(res[-1])


def test_input_and_limit_checks_d1_d2_d4_d5_d9(tmp_path):
    """입력 정규화·한도 연동 점검:
    D1(유니코드 마이너스·중첩 △·오염 문자열 차단), D2(차감 쪽 법인세환급 세전이익 역산),
    D4(자본 귀속 with-and-without 결손금 한도 연동), D5(실현가능성 스케줄 일반법인 80% 결손금 한도),
    D9(워킹파일 계산 시트 IFERROR 제거)."""
    import importlib.util
    import pytest
    import openpyxl

    fc_path = os.path.join(SKILL, "scripts", "form_check.py")
    spec = importlib.util.spec_from_file_location("fc_mod", fc_path)
    fc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fc)

    assert fc.num("−1,234") == -1234
    assert fc.num("∆2,500") == -2500
    assert fc.num("(△3,000)") == -3000
    assert fc.num("-") == 0
    with pytest.raises(ValueError):
        fc.num("1,234(주1)")

    forms = {
        "company": "가상제조주식회사",
        "unit": "백만원",
        "tax_return": {"net_income": 800},
        "adjustment_summary": {
            "add": [{"name": "법인세비용", "amount": 250, "disposition": "기타사외유출"}],
            "deduct": [{"name": "전기법인세환급액", "amount": 50, "disposition": "기타"}],
        },
        "reserve_statement": {"rows": []},
    }
    dr = fc.draft(forms, "백만원", "KIFRS", 2026)
    assert dr["periods"][0]["pretax_income"] == 1000
    assert len(dr["periods"][0]["tax_adjustments"]) == 0

    eng_spec = importlib.util.spec_from_file_location("tne_mod", ENGINE)
    tne = importlib.util.module_from_spec(eng_spec)
    eng_spec.loader.exec_module(tne)

    sample = json.load(open(os.path.join(SKILL, "examples", "sample_ifrs_2026.json"), encoding="utf-8"))
    sample["meta"]["sme"] = False
    p = sample["periods"][-1]
    p["loss_carryforwards"] = [{"year_incurred": 2025, "opening": 1000, "used": 0, "closing": 1000, "expiry_year": 2040}]
    p["recoverability"] = {"method": "schedule", "future_taxable_income": {"2027": 500}}
    p["reserve_items"] = []
    p["tax_adjustments"] = []
    out_res = tne.compute(sample)
    periods_res = out_res[0] if isinstance(out_res, tuple) and isinstance(out_res[0], list) else (out_res[1] if isinstance(out_res, tuple) else out_res)
    p_last = periods_res[-1].res if hasattr(periods_res[-1], "res") else periods_res[-1]
    assert round(p_last["nol"]["unrec"], 2) == 600.0

    inp_f = tmp_path / "d9_in.json"
    out_x = tmp_path / "d9_wp.xlsx"
    s2 = json.load(open(os.path.join(SKILL, "examples", "sample_ifrs_2026.json"), encoding="utf-8"))
    inp_f.write_text(json.dumps(s2, ensure_ascii=False), encoding="utf-8")
    r_wp = subprocess.run([sys.executable, WORKPAPER, str(inp_f), "-o", str(out_x)], capture_output=True, text=True)
    assert r_wp.returncode == 0
    wb = openpyxl.load_workbook(out_x, data_only=False)
    formulas = [str(ws_c.cell(rr, cc).value or "") for ws_c in wb.worksheets for rr in range(1, ws_c.max_row + 1) for cc in range(1, ws_c.max_column + 1)]
    assert not any("IFERROR(" in f for f in formulas)


def test_bt08_workpaper_unreported_shows_daesa_bulga(tmp_path):
    """D10 검증: reported.net_deferred_tax 미입력 시 자기 대조 '통과' 대신 '미입력'/'대사 불가'로 표기하고, 입력 시에만 대사."""
    import json, openpyxl, subprocess, sys
    sample_p = os.path.join(os.path.dirname(__file__), "..", "skills", "법인세-주석", "examples", "sample_ifrs_2026.json")
    data = json.load(open(sample_p, encoding="utf-8"))
    for p in data.get("periods", []):
        p.pop("reported", None)
    in_p = tmp_path / "no_rep.json"
    out_xlsx = tmp_path / "no_rep.xlsx"
    in_p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    wp_script = os.path.join(os.path.dirname(__file__), "..", "skills", "법인세-주석", "scripts", "workpaper.py")
    r = subprocess.run([sys.executable, wp_script, str(in_p), "-o", str(out_xlsx)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    ws = wb["검증"]
    # Row 7 (single period, no prev) & Row 8 (no reported.net_deferred_tax) right cells must be "미입력"
    assert ws.cell(7, 3).value == "미입력"
    assert ws.cell(8, 3).value == "미입력"
    assert "대사 불가" in str(ws.cell(8, 4).value)
    assert "대사 불가" in str(ws.cell(8, 5).value)


def test_bt09_nol_expected_use_year_rate_matches_split12(tmp_path):
    """K-IFRS 1012.47: 이월결손금 기말 잔액에 expected_use 연도가 지정되면 해당 연도 한계세율로 측정하여 표 3과 표 5(12개월 이내/이후)가 일치해야 한다."""
    doc = {
        "meta": {"company": "테스트법인(주)", "standard": "KIFRS", "unit": "천원", "sme_special": False},
        "tax_rates": {
            "current": {"local_tax": "auto"},
            "deferred": {"by_year": {"2027": 0.22}, "default": 0.231},
        },
        "periods": [
            {
                "label": "당기",
                "year": 2026,
                "pretax_income": 10000000,
                "tax_adjustments": [],
                "tax_computation": {"nol_limit_ratio": 0.8},
                "reserve_items": [],
                "loss_carryforwards": [
                    {"year_incurred": 2024, "opening": 10000000, "expiry_year": 2039, "expected_use": {"2027": 2000000}}
                ],
                "nol_opening_dt": 2200000,
                "recoverability": {"method": "manual"},
            }
        ],
    }
    inp = tmp_path / "bt09_in.json"
    inp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "bt09_out"
    r = subprocess.run([sys.executable, ENGINE, str(inp), "-o", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    res = json.loads(next(out.glob("*_tax_result.json")).read_text(encoding="utf-8"))
    p_res = res[0]
    assert abs(p_res["nol"]["closing"] - 2000000) < 0.5
    assert abs(p_res["nol"]["dt_closing"] - 440000) < 0.5  # 2,000,000 * 22% = 440,000 (not 23.1% = 462,000)
    assert abs(p_res["split12"]["dta_within"] - 440000) < 0.5
    assert abs(p_res["split12"]["dta_after"] - 0) < 0.5


def _has_soffice():
    env = os.environ.get("DTA_SOFFICE")          # workpaper.find_soffice 와 같은 규칙
    if env is not None:
        return os.path.exists(env)
    return bool(shutil.which("soffice") or shutil.which("libreoffice") or any(
        os.path.exists(p) for p in ("/Applications/LibreOffice.app/Contents/MacOS/soffice",
                                    r"C:\Program Files\LibreOffice\program\soffice.exe")))


# LibreOffice 로 다시 계산해야 하는 시험. 없는 환경(CI 기본 이미지 등)에서는 건너뛴다.
# LibreOffice 가 없을 때의 동작은 tests/test_weakness_fixes.py 가 DTA_SOFFICE 로 따로 본다
needs_soffice = pytest.mark.skipif(not _has_soffice(), reason="LibreOffice(soffice)가 없어 재계산 검산을 할 수 없다")


@needs_soffice
def test_bt10_strict_check_cached_values_and_61a_equity_allocation(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    """workpaper --check 캐시값(<v>) 저장, '일곱 개' 안내문, --strict-check rc=3 게이트, K-IFRS 1012.61A 자본 결손금·세액공제 배분 검증."""
    doc = {
        "meta": {
            "company": "검증테크(주)",
            "standard": "KIFRS",
            "unit": "천원",
            "sme": False,
            "sme_special": False,
            "early_adopt_1118": True,
            "include_1118_c1_note": True,
            "allocate_equity_nol_61a": True,
        },
        "tax_rates": {
            "current": {"local_tax": "auto"},
            "deferred": {"expected_taxable_income": {"2027": 25000000, "default": 40000000}},
        },
        "periods": [
            {
                "label": "당기",
                "year": 2026,
                "pretax_income": 10000000,
                "allocate_equity_nol_61a": True,
                "tax_adjustments": [
                    {"name": "자기주식처분이익", "type": "익금산입", "disposition": "기타", "amount": 1000000, "equity_item": "자기주식처분이익"}
                ],
                "tax_computation": {"nol_used": 8800000, "nol_limit_ratio": 0.8, "credits_min_tax": 200000, "min_tax_rate": 0.10},
                "reserve_items": [],
                "loss_carryforwards": [
                    {"year_incurred": 2024, "opening": 10000000, "expiry_year": 2039, "expected_use": {"2027": 1200000}}
                ],
                "credit_carryforwards": [
                    {"name": "연구인력개발비 세액공제", "opening": 0, "incurred": 300000, "used": 200000, "expired": 0, "expiry_year": 2036, "expected_use": {"2027": 100000}}
                ],
                "equity_items": [{"name": "자기주식처분이익", "kind": "equity", "note_label": "자기주식처분이익"}],
                "nol_opening_dt": 2090000,
                "recoverability": {"method": "manual"},
            }
        ],
    }
    inp = tmp_path / "bt10_in.json"
    inp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    out_dir = tmp_path / "bt10_out"
    r_e = subprocess.run([sys.executable, ENGINE, str(inp), "-o", str(out_dir)], capture_output=True, text=True)
    assert r_e.returncode == 0, r_e.stderr
    note_md = next(out_dir.glob("*_tax_note.md"))
    assert "문단 C1" in note_md.read_text(encoding="utf-8")

    # Without reported, --strict-check must exit with code 3 because 대사 불가 > 0
    out_xlsx = tmp_path / "bt10_wp.xlsx"
    r_strict_fail = subprocess.run(
        [sys.executable, WORKPAPER, str(inp), "-o", str(out_xlsx), "--note", str(note_md), "--check", "--strict-check"],
        capture_output=True, text=True,
    )
    assert r_strict_fail.returncode == 3

    # Cached <v> values and '일곱 개' header must exist when opened with data_only=True
    wb_val = openpyxl.load_workbook(out_xlsx, data_only=True)
    assert "일곱 개" in str(wb_val["검증"].cell(2, 1).value)
    assert wb_val["검증"].cell(5, 5).value == "통과"
    assert wb_val["자본효과"].cell(5, 3).value == 1000000

    # Lock reported -> --strict-check must pass with RC=0 and 7/7 통과
    res0 = json.loads(next(out_dir.glob("*_tax_result.json")).read_text(encoding="utf-8"))[0]
    assert res0["alloc"]["equity"]["자기주식처분이익"]["deferred"] < 0
    doc["periods"][0]["reported"] = {
        "net_opening": round(res0["journal"]["net_opening"]),
        "net_deferred_tax": round(res0["journal"]["net_closing"]),
        "income_tax_expense": round(res0["alloc"]["expense"]),
    }
    inp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    subprocess.run([sys.executable, ENGINE, str(inp), "-o", str(out_dir)], check=True, capture_output=True, text=True)
    r_strict_ok = subprocess.run(
        [sys.executable, WORKPAPER, str(inp), "-o", str(out_xlsx), "--note", str(note_md), "--check", "--strict-check"],
        capture_output=True, text=True,
    )
    assert r_strict_ok.returncode == 0, r_strict_ok.stdout + r_strict_ok.stderr
