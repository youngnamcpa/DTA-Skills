# -*- coding: utf-8 -*-
"""처음 쓰는 회계사가 넣을 만한 입력에서 엔진이 멈추거나 틀린 숫자를 조용히 내지 않는지 본다 (점검 항목마다 한 건).

입력은 배포 예시 sample_ifrs_2026.json(s26)을 테스트 안에서 바꾸거나, 항목별 재현 입력을 tests/fixtures/robust/ 에
둔 것이다. 기준 숫자: s26 법인세비용 2,124.1 · 당기법인세 2,172.6 · 순이연법인세 21.8 (백만원).
"""
import json
import os
import re
import subprocess
import sys
import unicodedata

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, "skills", "법인세-주석")
ENGINE = os.path.join(SKILL, "scripts", "tax_note_engine.py")
FORM_CHECK = os.path.join(SKILL, "scripts", "form_check.py")
EX = os.path.join(SKILL, "examples")
FIX = os.path.join(ROOT, "tests", "fixtures")
ROBUST = os.path.join(FIX, "robust")
S26 = os.path.join(EX, "sample_ifrs_2026.json")
S27 = os.path.join(EX, "sample_ifrs_2027_comparative.json")
SEP = os.path.join(FIX, "test_practice_separate_2026.json")
JP = os.path.join(FIX, "test_practice_japan_sub_2026.json")


def load(path):
    return json.load(open(path, encoding="utf-8"))


def run_raw(tmp_path, raw, name="in.json", env_extra=None, expect_ok=True, rc=0):
    """입력 바이트를 그대로 써서 엔진을 돌린다. (md, 결과, 완료 정보). rc: 기대 종료 코드(검증 [오류]가 남으면 2)"""
    inp = tmp_path / name
    inp.write_bytes(raw)
    out = tmp_path / ("out_" + name.replace(".json", ""))
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.update(env_extra or {})
    r = subprocess.run([sys.executable, ENGINE, str(inp), "-o", str(out)], capture_output=True, env=env)
    if not expect_ok:
        return None, None, r
    assert r.returncode == rc, r.stderr.decode("utf-8", "replace")
    md = next(out.glob("*_tax_note.md")).read_text(encoding="utf-8")
    res = json.loads(next(out.glob("*_tax_result.json")).read_text(encoding="utf-8"))
    return md, res, r


def run(tmp_path, src, mutate=None, name="in.json", **kw):
    d = load(src) if isinstance(src, str) else src
    if mutate:
        mutate(d)
    return run_raw(tmp_path, json.dumps(d, ensure_ascii=False).encode("utf-8"), name, **kw)


def codes(res, level=None, period=-1):
    return {m[1] for m in res[period]["messages"] if level is None or m[0] == level}


def all_codes(res, level=None):
    return {m[1] for p in res for m in p["messages"] if level is None or m[0] == level}


def expense(res):
    return round(res[-1]["alloc"]["expense"], 1)


def p0(d):
    return d["periods"][-1]


# ── 입력 정규화 ───────────────────────────────────────────────────────────────
def test_C1_numbers_as_strings(tmp_path):
    def f(d):
        p = p0(d)
        p["pretax_income"] = "10,000"
        p["year"] = "2026"
        p["tax_adjustments"][0]["amount"] = "200"
        p["tax_adjustments"][1]["amount"] = "(500)"          # 괄호 음수 → C4 경고로 이어지는지는 따로 본다
        p["tax_adjustments"][1]["amount"] = "500"
        p["reserve_items"][0]["opening"] = "500"
        p["reserve_items"][2]["opening"] = "△80"
        p["loss_carryforwards"] = [{"year_incurred": "2023", "opening": "0", "expiry_year": "2038년"}]
    _, res, _ = run(tmp_path, S26, f)
    assert expense(res) == 2124.1
    assert "I2" in codes(res, "정보")


def test_C1_unreadable_number_stops_with_path(tmp_path):
    def f(d):
        p0(d)["tax_adjustments"][0]["amount"] = "이백"
    _, _, r = run(tmp_path, S26, f, expect_ok=False)
    assert r.returncode != 0
    assert "tax_adjustments[0].amount" in r.stderr.decode("utf-8", "replace")


def test_C2_utf8_bom_and_cp949(tmp_path):
    d = load(S26)
    text = json.dumps(d, ensure_ascii=False)
    _, res, _ = run_raw(tmp_path, b"\xef\xbb\xbf" + text.encode("utf-8"), "bom.json")
    assert expense(res) == 2124.1
    _, res, _ = run_raw(tmp_path, text.encode("cp949"), "ansi.json")
    assert expense(res) == 2124.1
    assert "I1" in codes(res)


def test_C3_company_name_with_slash(tmp_path):
    def f(d):
        d["meta"]["company"] = "에이/비:씨(주)"
    _, res, _ = run(tmp_path, S26, f)
    assert (tmp_path / "out_in" / "에이_비_씨(주)_tax_note.md").exists()
    assert "I8" in codes(res)


def test_C4_expected_income_without_default(tmp_path):
    def f(d):
        d["tax_rates"]["deferred"] = {"expected_taxable_income": {"2027": 10000}}
    _, res, _ = run(tmp_path, S26, f)
    assert expense(res) == 2124.1          # default 10,000 과 같은 값을 마지막 연도에서 가져온다
    assert "T7" in codes(res, "경고")


def test_C5_future_income_range_key(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "C5b_fti_range_key_nol.json"))
    assert "I4" in codes(res, "경고")
    assert round(res[-1]["nol"]["dt_closing"], 2) == 130.68     # 100 + 150 + 150 + later 0 = 400 + 가산할 차이 소멸분


def test_C5_future_income_unknown_key_stops(tmp_path):
    def f(d):
        p0(d)["recoverability"] = {"method": "schedule", "future_taxable_income": {"장기": 100}}
    _, _, r = run(tmp_path, S26, f, expect_ok=False)
    assert r.returncode != 0 and "future_taxable_income" in r.stderr.decode("utf-8", "replace")


def test_C6_prior_adjustment_amount_null(tmp_path):
    def f(d):
        p0(d)["prior_year_adjustment"] = {"amount": None, "cause": "permanent"}
    _, res, _ = run(tmp_path, S26, f)
    assert expense(res) == 2124.1


@pytest.mark.parametrize("enc", ["cp1252", "ascii"])
def test_C7_non_utf8_console(tmp_path, enc):
    def f(d):
        d["meta"]["company"] = "샘플·테크 Ⓡ"
    _, res, r = run(tmp_path, S26, f, env_extra={"PYTHONIOENCODING": enc})
    assert r.returncode == 0 and expense(res) == 2124.1


def test_C8_type_with_space_and_nfd(tmp_path):
    def f(d):
        adj = p0(d)["tax_adjustments"]
        adj[0]["type"] = "손금 불산입"
        adj[1]["type"] = unicodedata.normalize("NFD", adj[1]["type"])
        adj[2]["disposition"] = unicodedata.normalize("NFD", adj[2]["disposition"])
    _, res, _ = run(tmp_path, S26, f)
    assert expense(res) == 2124.1
    assert "R1" not in codes(res)


@pytest.mark.parametrize("disp", ["▲유보", "(-)유보", "유보감소", "△ 유보", "Δ유보"])
def test_K5_disposition_variants(tmp_path, disp):
    def f(d):
        for a in p0(d)["tax_adjustments"]:
            if a["disposition"] == "△유보" and a["name"] == "미수수익":
                a["disposition"] = disp
    _, res, _ = run(tmp_path, S26, f)
    assert expense(res) == 2124.1
    assert "R1" not in codes(res) and "V11" not in codes(res)


def test_C7a_missing_disposition_warns(tmp_path):
    def f(d):
        p0(d)["tax_adjustments"][0].pop("disposition")
    _, res, _ = run(tmp_path, S26, f)
    assert "C5" in codes(res, "경고")


@pytest.mark.parametrize("unit", ["백만 원", "KRW million", "(단위: 백만원)"])
def test_U1_unit_aliases(tmp_path, unit):
    def f(d):
        d["meta"]["unit"] = unit
    md, res, _ = run(tmp_path, S26, f)
    assert expense(res) == 2124.1               # '원'으로 보면 1,193.3
    assert round(res[-1]["current"]["total"], 1) == 2172.6
    assert "(단위: 백만원)" in md


def test_U1_unit_missing_warns_and_unknown_stops(tmp_path):
    def f(d):
        d["meta"].pop("unit")
    _, res, _ = run(tmp_path, S26, f, name="missing.json")
    assert "I3" in codes(res, "경고")

    def g(d):
        d["meta"]["unit"] = "만원"
    _, _, r = run(tmp_path, S26, g, name="unknown.json", expect_ok=False)
    assert r.returncode != 0 and "meta.unit" in r.stderr.decode("utf-8", "replace")


@pytest.mark.parametrize("std,kgaap", [("K-GAAP", True), ("일반기업회계기준", True), ("일반기업", True),
                                       ("K-IFRS", False), ("IFRS", False)])
def test_S1_standard_aliases(tmp_path, std, kgaap):
    def f(d):
        d["meta"]["standard"] = std
    md, _, _ = run(tmp_path, S26, f)
    assert ("법인세 주석 (일반기업회계기준)" in md) == kgaap


def test_S1_sme_special_with_kgaap_hyphen(tmp_path):
    def f(d):
        d["meta"]["standard"] = "K-GAAP"
        d["meta"]["sme_special"] = True
    _, res, _ = run(tmp_path, S26, f)
    assert expense(res) == 2172.6 and "S1" in codes(res)


# ── 세율 ─────────────────────────────────────────────────────────────────────
def test_R1_no_deferred_rate_warns(tmp_path):
    def f(d):
        d["tax_rates"].pop("deferred")
    _, res, _ = run(tmp_path, S26, f)
    assert "T6" in codes(res, "경고")
    assert round(res[-1]["journal"]["net_closing"], 1) == 27.5     # 숫자는 그대로 (27.5% 사용 사실을 알린다)


def test_R1_no_warning_without_deferred_items(tmp_path):
    d = {"meta": {"company": "최소", "standard": "KIFRS", "unit": "원"},
         "periods": [{"year": 2026, "pretax_income": 1_000_000}]}
    _, res, _ = run(tmp_path, d)
    assert "T6" not in codes(res)


def test_RR1_expected_income_rate_rounded_to_4_decimals(tmp_path):
    # 실전 테스트 1 을 by_year·default 대신 예상 과세표준으로: 2027~2029 28,000,000 -> 22.55%, default 40,000,000 -> 23.045%
    # 23.045% 를 round(x, 4) 로 0.2304 (책과 같은 세율). 반올림하지 않으면 법인세비용 5,373,900
    def f(d):
        d["tax_rates"]["deferred"] = {"expected_taxable_income": {"2027": 28_000_000, "2028": 28_000_000,
                                                                  "2029": 28_000_000, "default": 40_000_000}}
    _, res, _ = run(tmp_path, SEP, f)
    assert round(res[-1]["alloc"]["expense"]) == 5_375_144
    assert round(res[-1]["journal"]["net_closing"]) == 4_581_314


def test_T1_period_rates_merge_with_top_level(tmp_path):
    def f(d):
        p0(d)["tax_rates"] = {"deferred": {"default": 0.3152}}
    _, res, _ = run(tmp_path, JP, f)
    assert round(res[-1]["current"]["total"]) == 502_168       # 단일세율 30.62% 유지 (병합 전에는 338,800)
    assert not all_codes(res, "오류")


def test_R3_flat_with_local_auto(tmp_path):
    def f(d):
        d["tax_rates"]["current"]["flat"] = 0.242            # local_tax "auto" 는 예시에 그대로 남아 있다
    _, res, _ = run(tmp_path, S26, f)
    c = res[-1]["current"]
    assert c["local"] == 0 and round(c["total"], 1) == 2424.1   # 10,430 × 24.2% − 세액공제 100
    assert "T8" in codes(res, "경고")


def test_U2_brackets_in_input_unit(tmp_path):
    def f(d):
        d["tax_rates"]["current"]["brackets"] = [[200, 0.10], [20000, 0.20], [300000, 0.22], [None, 0.25]]
    _, res, _ = run(tmp_path, S26, f)
    assert "T9" in codes(res, "경고")


def test_R5_brackets_without_open_top(tmp_path):
    def f(d):
        d["tax_rates"]["current"]["brackets"] = [[200000000, 0.10], [20000000000, 0.20], [300000000000, 0.22]]
    _, res, _ = run(tmp_path, S26, f)
    assert "T10" in codes(res, "경고")


def test_R2_default_brackets_2025(tmp_path):
    # 2023~2025 사업연도: 2억 9%, 200억 19%. 과세표준 10,430 백만원
    # 국세 18 + 10,230 × 19% = 1,961.7, 세액공제 100 차감 1,861.7, 지방세 196.17 -> 2,057.87
    def f(d):
        d["tax_rates"]["current"].pop("brackets")
        p0(d)["year"] = 2025
    _, res, _ = run(tmp_path, S26, f)
    assert round(res[-1]["current"]["national"], 1) == 1961.7
    assert round(res[-1]["current"]["total"], 2) == 2057.87
    assert "T11" in codes(res, "정보")


def test_R2_default_brackets_2026_unchanged(tmp_path):
    def f(d):
        d["tax_rates"]["current"].pop("brackets")
    _, res, _ = run(tmp_path, S26, f)
    assert round(res[-1]["current"]["total"], 1) == 2172.6 and "T11" not in codes(res)


# ── 실현가능성 방법 ──────────────────────────────────────────────────────────
def test_V1_method_case_insensitive(tmp_path):
    def none_(d):
        p0(d)["recoverability"] = {"method": "None"}
        p0(d)["recent_losses_3y"] = True
    _, res, _ = run(tmp_path, S26, none_, name="none.json")
    assert expense(res) == 2494.4                 # method "none" 과 같은 결과

    def unknown(d):
        p0(d)["recoverability"] = {"method": "limited"}
    _, res, _ = run(tmp_path, S26, unknown, name="unknown.json", rc=2)     # [오류]가 남으면 종료 코드 2
    assert "V12" in codes(res, "오류")


# ── 법인세 관련 세무조정 행 ──────────────────────────────────────────────────
@pytest.mark.parametrize("name", ["법인지방소득세", "지방소득세 손금불산입", "농어촌특별세"])
def test_K1_local_and_rural_tax_addbacks_excluded(tmp_path, name):
    def f(d):
        p0(d)["tax_adjustments"].append({"name": name, "type": "손금불산입", "disposition": "기타사외유출", "amount": 207})
    _, res, _ = run(tmp_path, S26, f)
    assert expense(res) == 2124.1 and "C1" in codes(res, "정보")


@pytest.mark.parametrize("name", ["법인세수익", "법인세환급액"])
def test_K1_tax_income_deductions_warn(tmp_path, name):
    def f(d):
        p0(d)["tax_adjustments"].append({"name": name, "type": "익금불산입", "disposition": "기타", "amount": 300,
                                         "pl_permanent": True})
    _, res, _ = run(tmp_path, S26, f)
    assert "C3" in codes(res, "경고")


def test_FC1_form_check_corp_tax_row_named_deung(tmp_path):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, FORM_CHECK, "check", os.path.join(ROBUST, "FC1_forms_법인세등.json"),
                        "--engine", SEP], capture_output=True, env=env)
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 0, out
    assert "불일치 0건" in out


def test_K4_negative_amount_warns(tmp_path):
    def f(d):
        for a in p0(d)["tax_adjustments"]:
            if a["name"] == "수입배당금 익금불산입":
                a["amount"] = -150
    _, res, _ = run(tmp_path, S26, f)
    assert "C4" in codes(res, "경고")


# ── 이연법인세 계산 ──────────────────────────────────────────────────────────
def test_exclude_item_without_opening_dt(tmp_path):
    # 실전 테스트 1 의 상환전환우선주(exclude)에서 opening_dt 를 빼도 기초 DT 는 0 이다 (B1 오경보가 나던 것)
    def f(d):
        for it in p0(d)["reserve_items"]:
            if it.get("exclude"):
                it.pop("opening_dt")
    _, res, _ = run(tmp_path, SEP, f)
    item = next(i for i in res[-1]["dt_items"] if i["name"] == "상환전환우선주")
    assert item["dt_opening"] == 0
    assert round(res[-1]["alloc"]["expense"]) == 5_375_144
    assert not all_codes(res, "오류")


def test_V4_credit_with_rural_tax_not_negative(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "V4_credit_rural_none.json"), name="none.json")
    assert res[-1]["credits"]["dt_closing"] == 0 and expense(res) == 2494.4     # 수정 전 -200, 2,694.4
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "V4_credit_rural_limited_to_dtl.json"), name="ltd.json")
    assert res[-1]["credits"]["dt_closing"] == 0


def test_V5_unrecognized_credits_not_doubled_in_recon(tmp_path):
    md, res, _ = run(tmp_path, os.path.join(ROBUST, "V4b_credit_norural_manual.json"))
    assert "V11" not in codes(res)
    rows = dict(res[-1]["recon"]["rows"])
    assert round(rows["세액공제"]) == -1100 and abs(rows["기타"]) < 1


def test_CR_credit_opening_dt_estimated(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "CR2_credit_opening_dt_missing.json"))
    assert res[-1]["credits"]["dt_opening"] == 300 and round(res[-1]["alloc"]["expense"], 1) == 2224.1
    assert "D3" in codes(res, "정보")


def test_O1_outside_basis_opening_estimated(tmp_path):
    # 기초 −1,500 × 21.78% × (1 − 30%) = −228.7 → 당기 변동은 −76.2 만 손익
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "O1_outside_recognized_no_opening_dt.json"))
    ob = next(i for i in res[-1]["dt_items"] if i["kind"] == "outside")
    assert round(ob["dt_opening"], 1) == -228.7
    assert round(res[-1]["alloc"]["expense"], 1) == 2200.3          # 수정 전 2,429.0


def test_M2_manual_unrecognized_clamped(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "M2_manual_unrec_exceeds_balance.json"))
    item = next(i for i in res[-1]["dt_items"] if i["name"] == "대손충당금")
    assert item["dt_closing"] == 0                                    # 수정 전 −43.6 (부채)
    assert "D7" in codes(res, "경고")


def test_V2_manual_unknown_name(tmp_path):
    def f(d):
        p0(d)["recoverability"] = {"method": "manual", "unrecognized_temp": {"대손 충당금": 300}}
    md, res, _ = run(tmp_path, S26, f)
    assert "D5" in codes(res, "경고")
    assert "| 대손 충당금 |" not in md and "V11" not in codes(res)


def test_N4_loss_expiring_this_year(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "N4_expiring_this_year.json"))
    row = next(n for n in res[-1]["nol"]["rows"] if n["year_incurred"] == 2011)
    assert row["closing"] == 0 and row["expired"] == 3000
    assert "N4" in codes(res, "정보") and "N1" not in codes(res)


def test_N2_nol_used_exceeds_available(tmp_path):
    def f(d):
        p0(d)["tax_computation"]["nol_used"] = 5000
    _, res, _ = run(tmp_path, S26, f)
    assert "N2" in codes(res, "경고")


def test_N2_user_used_differs_from_tax_computation(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "N2b_user_used_vs_auto_isolated.json"))
    assert "N2" in codes(res, "경고")


def test_N3_credit_used_exceeds_tax_computation(tmp_path):
    def f(d):
        p0(d)["credit_carryforwards"] = [{"name": "연구인력개발비 세액공제", "opening": 300, "used": 300,
                                          "expiry_year": 2035}]
        p0(d)["credit_opening_dt"] = 300
        p0(d)["tax_computation"]["credits_min_tax"] = 0
    _, res, _ = run(tmp_path, S26, f)
    assert "N3" in codes(res, "경고")


def test_N6_schedule_later_skips_expiring_loss(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "N6b_schedule_expiring_nol_isolated.json"))
    assert res[-1]["nol"]["dt_closing"] == 0                          # 2027 소득 0, 2027 만기 → 인식 못 함
    assert round(res[-1]["alloc"]["expense"], 1) == 217.8


def test_E3_opposite_equity_adjustments(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "E3_opposite_equity_items_net0.json"))
    eq = res[-1]["alloc"]["equity"]
    assert round(eq["자기주식처분이익"]["current"]) == 44 and round(eq["해외사업환산손익"]["current"]) == -44
    assert "E3" in codes(res, "정보")


def test_E1_reserve_link_by_name_missing(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "E1_link_by_name_miss.json"))
    assert "E1" in codes(res, "경고")


def test_E2_equity_items_missing(tmp_path):
    def f(d):
        p0(d).pop("equity_items")
    md, res, _ = run(tmp_path, S26, f)
    assert "E2" in codes(res, "경고")
    t6 = md[md.index("(6) 당기 중 기타포괄손익"):]
    assert t6.index("기타포괄손익:") < t6.index("FVOCI 지분상품 평가손익") < t6.index("자본잉여금 및 자본조정:")


@pytest.mark.parametrize("case,acct", [("O3a_acquisition_dt", "영업권"), ("O3b_fx_dt", "해외사업환산손익")])
def test_O3_acquisition_and_fx_journal_balanced(tmp_path, case, acct):
    md, res, _ = run(tmp_path, os.path.join(ROBUST, case + ".json"))
    assert "J1" not in codes(res)
    assert re.search(r"\| \(대\) " + acct, md)


def test_X1_stale_opening_dt_in_comparative(tmp_path):
    def f(d):
        d["periods"][1]["reserve_items"][0]["opening_dt"] = 121
    _, res, _ = run(tmp_path, S27, f)
    assert "D6" in codes(res, "경고")


def test_Q1_opening_rate_only(tmp_path):
    def f(d):
        p0(d)["reserve_items"][0].pop("opening_dt")         # opening 500, opening_rate 0.242
    _, res, _ = run(tmp_path, S26, f)
    item = next(i for i in res[-1]["dt_items"] if i["name"] == "대손충당금")
    assert round(item["dt_opening"], 1) == 121.0 and expense(res) == 2124.1


def test_Z1_zero_balance_stale_schedule(tmp_path):
    _, res, _ = run(tmp_path, os.path.join(ROBUST, "Z1_zero_balance_stale_schedule.json"))
    item = next(i for i in res[-1]["dt_items"] if i["name"] == "대손충당금")
    assert item["dt_closing"] == 0                                    # 수정 전 −9.9


# ── 주석 문구 ────────────────────────────────────────────────────────────────
def test_T4M_unrecognized_taxable_outside_basis_separate(tmp_path):
    md, _, _ = run(tmp_path, S26)
    t4 = md[md.index("\n(4) "):md.index("\n(5) ")]
    head, tail = t4.split("이연법인세부채로 인식하지 않은 종속기업 등 투자 관련 가산할 일시적차이")
    assert "종속회사S" not in head and "| 종속회사S 투자지분 | 2,000 |" in tail


def test_KN1_kgaap_full_with_unrecognized_temp(tmp_path):
    md, _, _ = run(tmp_path, os.path.join(ROBUST, "V3_full_plus_unrec_kgaap.json"))
    assert "모든 차감할 일시적 차이에 대하여 실현가능성이 있다고" not in md


def test_KN2_kgaap_loss_unrecognized_wording(tmp_path):
    md, _, _ = run(tmp_path, os.path.join(ROBUST, "N5_loss_year_kgaap_none.json"))
    assert "세무상결손금 4,570에 대하여는 실현가능성이 불확실하여 이연법인세자산을 인식하지 않았습니다" in md
    assert "법인세효과 -을 이연법인세자산으로 인식하였으며" not in md


def test_Q2_oci_unrecognized_change_in_equity_column(tmp_path):
    md, _, _ = run(tmp_path, os.path.join(ROBUST, "Q2_oci_item_unrecognized.json"))
    assert "|   FVOCI 금융자산(*) | 242 | - | 85 | 327 |" in md
    assert "| 인식하지 않은 이연법인세자산(*) | (242) | - | (85) | (327) |" in md


def test_X3_prior_table_titles_without_col_label(tmp_path):
    def f(d):
        for p in d["periods"]:
            p.pop("col_label", None)
    md, _, _ = run(tmp_path, S27, f)
    assert "(3) 전기 중 일시적차이" in md and "(5) 전기말 현재" in md
    assert "(3) 당기 중 일시적차이" in md


def test_P2F_pillar2_placeholder_warning(tmp_path):
    def f(d):
        d["meta"]["pillar2"] = True
    _, res, _ = run(tmp_path, S26, f)
    assert "P7" in codes(res, "경고")


def test_CON_consolidated_without_override(tmp_path):
    def f(d):
        d["meta"]["consolidated"] = True
    _, res, _ = run(tmp_path, S26, f, name="con.json")
    assert "T12" in codes(res, "경고")

    def g(d):
        d["meta"]["consolidated"] = True
        p0(d)["tax_computation"]["total_tax_override"] = 2172.6
    _, res, _ = run(tmp_path, S26, g, name="con2.json")
    assert "T12" not in codes(res)


# ── 풋팅: 주석 표의 표시 숫자가 합계와 맞는다 ─────────────────────────────────
def _num(s):
    s = s.strip()
    if s in ("-", ""):
        return 0
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace(",", "")
    try:
        v = int(s)
    except ValueError:
        return None
    return -v if neg else v


def _tables(md):
    out, cur, title, lines = [], [], "", md.split("\n")
    for i, ln in enumerate(lines):
        if ln.startswith("|"):
            if not cur:
                j = i - 1
                while j >= 0 and (not lines[j].strip() or lines[j].startswith("(단위")):
                    j -= 1
                title = lines[j]
            cur.append([c.strip() for c in ln.strip().strip("|").split("|")])
        elif cur:
            out.append((title, cur[2:]))
            cur = []
    return out


def _foot_errors(md):
    note = md[:md.index("\n---\n")]
    bad = []
    for title, body in _tables(note):
        ncol = len(body[0]) if body else 0
        if title.startswith("(1)"):
            for c in range(1, ncol):
                acc, subs = 0, []
                for r in body:
                    if r[0].endswith(":"):
                        acc = 0
                    elif r[0] == "소 계":
                        bad += [] if _num(r[c]) == acc else [("표1 소계", r[c], acc)]
                        subs.append(_num(r[c]))
                        acc = 0
                    elif r[0] == "법인세비용":
                        bad += [] if _num(r[c]) == sum(subs) else [("표1", r[c], sum(subs))]
                    else:
                        acc += _num(r[c])
        if title.startswith("(2)"):
            for c in range(1, ncol):
                rows = {r[0]: _num(r[c]) for r in body}
                on, adj = False, 0
                for r in body:
                    if r[0] == "조정사항:":
                        on = True
                    elif r[0] == "소 계":
                        break
                    elif on:
                        adj += _num(r[c])
                base = next(_num(r[c]) for r in body if r[0].startswith("적용세율"))
                if adj != rows["소 계"] or base + rows["소 계"] != rows["법인세비용"]:
                    bad.append(("표2", c))
        if title.startswith("(3)"):
            tot = [0] * (ncol - 1)
            for r in body:
                vals = [_num(x) for x in r[1:]]
                if None in vals or r[0].strip() in ("차감할 일시적차이", "가산할 일시적차이", "이월결손금 및 이월세액공제"):
                    continue
                if r[0] == "소 계":
                    bad += [] if vals == tot else [("표3 소계", vals, tot)]
                    continue
                if r[0] == "이연법인세자산(부채) 순액":
                    bad += [] if vals == tot else [("표3 순액", vals, tot)]
                    continue
                if sum(vals[:-1]) != vals[-1]:
                    bad.append(("표3 행", r[0]))
                tot = [a + b for a, b in zip(tot, vals)]
        if title.startswith("(5)"):
            v = [[_num(x) for x in r[1:]] for r in body]
            for r in v:
                bad += [] if r[0] + r[1] == r[2] else [("표5 행", r)]
            for k in range(3):
                bad += [] if v[0][k] + v[1][k] == v[2][k] else [("표5 열", k)]
    return bad


@pytest.mark.parametrize("src", [S26, S27, SEP, JP], ids=os.path.basename)
def test_FT_note_tables_foot_after_rounding(tmp_path, src):
    md, _, _ = run(tmp_path, src)
    assert not _foot_errors(md), _foot_errors(md)


# ── 계산 입구 compute(data): main() 과 같은 계산을 렌더링 없이 (workpaper.py 등이 가져다 쓴다)
def test_compute_entry_point_matches_cli(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("tax_note_engine", ENGINE)
    E = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(E)
    d = load(SEP)
    meta, periods = E.compute(d)
    _, res, _ = run(tmp_path, SEP)
    assert round(periods[-1].res["alloc"]["expense"]) == round(res[-1]["alloc"]["expense"]) == 5_375_144
    assert [m[1] for m in periods[-1].msgs] == [m[1] for m in res[-1]["messages"]]
    assert meta["unit"] == "천원" and d["periods"][-1]["pretax_income"] == load(SEP)["periods"][-1]["pretax_income"]

    def pillar(x):
        x["meta"]["pillar2"] = True
        x["meta"]["unit"] = "백만 원"
    x = load(S26)
    pillar(x)
    meta, periods = E.compute(x)
    assert meta["unit"] == "백만원" and "P7" in {m[1] for m in periods[-1].msgs}


# ── 입력 실수 사례: 전환권대가 짝 연결 누락(E4), OCI 세전 발생액에 증가분만 넣음(E5)
def _compute(d):
    import importlib.util
    spec = importlib.util.spec_from_file_location("tax_note_engine", ENGINE)
    E = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(E)
    meta, periods = E.compute(d)
    return periods[-1]


def test_E4_compound_instrument_pair_without_equity_link():
    p = _compute(load(SEP))
    codes = {m[1] for m in p.msgs}
    assert "E4" not in codes and "E5" not in codes
    assert round(p.res["alloc"]["expense"]) == 5_375_144

    d = load(SEP)
    per = d["periods"][-1]
    for r in per["reserve_items"]:
        if r.get("equity_link") == "전환권대가":
            r.pop("equity_link")
    for a in per["tax_adjustments"]:
        if a.get("disposition") == "기타" and a.get("equity_item") == "전환권대가":
            a.pop("reserve_item", None)
    p = _compute(d)
    e4 = [m for m in p.msgs if m[1] == "E4"]
    assert e4 and e4[0][0] == "경고" and "전환권대가" in e4[0][2] and "문단 23" in e4[0][2]
    # 연결이 끊기면 자본요소 세효과가 당기법인세 한계세율로 자본에 가서 법인세비용이 달라진다
    assert round(p.res["alloc"]["expense"]) != 5_375_144


def test_E5_oci_pretax_change_differs_from_linked_reserve_movement():
    d = load(SEP)
    per = d["periods"][-1]
    oci = next(e for e in per["equity_items"] if e.get("kind") == "OCI" and "FVOCI" in e["name"])
    oci["pretax_change"] = 4_000_000
    p = _compute(d)
    e5 = [m for m in p.msgs if m[1] == "E5"]
    assert e5 and "2,400,000" in e5[0][2]


# ── 입력 실수 사례: 감가상각의제 부호(D8), 법인세비용 손금불산입 행과 계산 대사(B3)
def test_D8_B3_deemed_depreciation_sign_and_tax_return_crosscheck():
    d = load(SEP)
    per = d["periods"][-1]
    per.pop("reported", None)
    per["tax_adjustments"].append({"name": "법인세비용", "type": "손금불산입", "disposition": "기타사외유출", "amount": 5_375_144})
    p = _compute(d)
    codes = {m[1] for m in p.msgs}
    assert round(p.res["alloc"]["expense"]) == 5_375_144 and "B3" not in codes and "D8" not in codes

    for r in per["reserve_items"]:
        if "감가상각의제" in r["name"]:
            r["increase"] = -r["increase"]
            r["reversal_schedule"] = {k: -v for k, v in r["reversal_schedule"].items()}
    p = _compute(d)
    msgs = {m[1]: m for m in p.msgs}
    assert "D8" in msgs and msgs["D8"][0] == "경고"
    assert "B3" in msgs and "663,552" in msgs["B3"][2]


# ── 실전 테스트 2 입력에서 본 엔진 동작: 외부 차이에 rate 를 직접 주면 익금불산입률을 또 곱하지 않는다(O4),
#    reversal_schedule 을 주면 다음 연도분은 표 5 의 12개월 이내로 간다
def test_O4_outside_basis_explicit_rate_and_split12():
    d = load(SEP)
    per = d["periods"][-1]
    per["outside_basis"] = [{"name": "Shonan Red", "type": "subsidiary", "opening_difference": 0,
                             "closing_difference": -2_160_000, "recognize": True, "rate": 0.0621,
                             "dividend_exclusion_rate": 0.95, "reversal_schedule": {"2027": -2_160_000},
                             "opening_dt": 0}]
    p = _compute(d)
    ob = next(i for i in p.res["dt_items"] if i["kind"] == "outside")
    assert round(ob["gross_dt"]) == -134_136
    assert "O4" in {m[1] for m in p.msgs} and "V5" not in {m[1] for m in p.msgs}
    base = _compute(load(SEP)).res["split12"]
    assert round(p.res["split12"]["dtl_within"] - base["dtl_within"]) == -134_136
