# -*- coding: utf-8 -*-
"""엔진 회귀 테스트: 책의 실전 테스트 숫자, 표시 기준(종전 제1001호 / 제1118호), 일반기업회계기준."""
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, "skills", "법인세-주석")
ENGINE = os.path.join(SKILL, "scripts", "tax_note_engine.py")
EX = os.path.join(SKILL, "examples")
FIX = os.path.join(ROOT, "tests", "fixtures")


def run(tmp_path, src, mutate=None, name="in.json"):
    d = json.load(open(src, encoding="utf-8"))
    if mutate:
        mutate(d)
    inp = tmp_path / name
    inp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / ("out_" + name.replace(".json", ""))
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, ENGINE, str(inp), "-o", str(out)], capture_output=True, env=env)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    md = next(out.glob("*_tax_note.md")).read_text(encoding="utf-8")
    res = json.loads(next(out.glob("*_tax_result.json")).read_text(encoding="utf-8"))
    return md, res


def note_part(md):
    """주석 본문(표 1~6)만. 머리말·조서·검증은 뺀다."""
    a = md.index("## ")
    b = md.index("\n---\n")
    return md[a:b]


def errors(res):
    return [m for p in res for m in p["messages"] if m[0] == "오류"]


SEP = os.path.join(FIX, "test_practice_separate_2026.json")


# ── 실전 테스트 1: 책의 검증 기준 10줄과 주석 캡처(표 1~6)
def test_practice1_criteria(tmp_path):
    md, res = run(tmp_path, SEP)
    cur = res[-1]
    c = cur["current"]
    assert round(c["total"] + c["prior_adj"]) == 5_080_160                       # 1 당기법인세
    items = {i["name"]: i for i in cur["dt_items"]}
    assert round(items["상환전환우선주"]["dt_closing"]) == 0                    # 2 RCPS
    assert round(items["감가상각의제"]["dt_closing"]) == -331_776                # 3
    assert round(items["주식기준보상"]["dt_closing"]) == 1_010_240               # 4
    assert round(cur["alloc"]["equity"]["주식선택권"]["deferred"]) == 288_640
    assert round(cur["credits"]["dt_closing"]) == 313_600                        # 5
    assert "| 인식하지 않은 이연법인세자산(*) | (1,425,920) | (48,640) | - | (1,474,560) |" in md   # 6
    assert "| 합 계 | (4,508,038) |" in md                                        # 7
    assert round(cur["alloc"]["expense"]) == 5_375_144                           # 8
    assert "| 유효세율 (법인세비용 ÷ 법인세비용차감전순이익) | 16.00% |" in md
    assert "| 기부금 한도초과 이월액 | 2,560,000 | 2036년 |" in md                 # 9
    assert round(cur["split12"]["dta_within"]) == 2_207_800                      # 10
    assert not errors(res)


def test_practice1_note_tables_match_book(tmp_path):
    md, _ = run(tmp_path, SEP)
    expected = [
        "| 당기법인세부담액 | 4,720,160 |",
        "| 과거기간 법인세에 대하여 당기에 인식한 조정사항 | 360,000 |",
        "| 자본에 직접 반영된 당기법인세 | (387,200) |",
        "| 일시적차이로 인한 이연법인세 변동액 | (1,143,096) |",
        "| 이월결손금으로 인한 이연법인세 변동액 | 2,138,880 |",
        "| 이월세액공제로 인한 이연법인세 변동액 | (313,600) |",
        "| 적용세율(22.79%)(*)에 따른 법인세비용 | 7,657,440 |",
        "| 비공제비용 | 373,756 |", "| 비과세수익 | (154,972) |", "| 세액공제 | (3,361,600) |",
        "| 농어촌특별세 | 321,600 |", "| 미인식 이연법인세자산의 변동 | 583,424 |",
        "| 주식기준보상 | (448,120) |", "| 감가상각의제 | 331,776 |", "| 세율변동효과 | (238,388) |",
        "| 법인세추납액 | 360,000 |", "| 기타 | (49,772) |", "| 소 계 | (2,282,296) |",
        "| 소 계 | 10,810,256 | (633,544) | (4,120,838) | 6,055,874 |",
        "| 이연법인세자산(부채) 순액 | 9,384,336 | (682,184) | (4,120,838) | 4,581,314 |",
        "| 이연법인세자산 | 2,207,800 | 8,793,648 | 11,001,448 |",
        "| 이연법인세부채 | (315,700) | (6,104,434) | (6,420,134) |",
        "| 순 액 | 1,892,100 | 2,689,214 | 4,581,314 |",
    ]
    missing = [e for e in expected if e not in md]
    assert not missing, missing


# ── 표시 기준: 종전 제1001호와 제1118호에서 숫자가 같고, 인용·추가 공시만 다르다
def set_basis(b, **extra):
    def f(d):
        d["meta"]["presentation"] = b
        d["meta"].update(extra)
    return f


def test_presentation_numbers_identical(tmp_path):
    md01, r01 = run(tmp_path, SEP, set_basis("1001"), "b1001.json")
    md18, r18 = run(tmp_path, SEP, set_basis("1118", early_adopt_1118=True), "b1118.json")
    assert note_part(md01) == note_part(md18)
    assert round(r01[-1]["alloc"]["expense"]) == round(r18[-1]["alloc"]["expense"])
    assert "표시: 종전 K-IFRS 제1001호" in md01 and "제1001호 문단 61" in md01 and "제1001호 문단 96" in md01
    assert "표시: K-IFRS 제1118호" in md18
    for cite in ("제1118호 문단 97", "제1118호 문단 98", "제1118호 문단 93~95", "제1118호 문단 B89", "제1118호 문단 67"):
        assert cite in md18, cite
    assert "제1118호" not in note_part(md01)
    codes18 = {m[1] for m in r18[-1]["messages"]}
    assert {"P5", "P6"} <= codes18          # 최초 적용(비교기간 재작성), 조기 적용 공시


def test_presentation_auto_by_year(tmp_path):
    md26, _ = run(tmp_path, SEP, set_basis("auto"), "auto26.json")
    assert "종전 K-IFRS 제1001호" in md26

    def to2027(d):
        d["meta"]["presentation"] = "auto"
        d["periods"][-1]["year"] = 2027
    md27, r27 = run(tmp_path, SEP, to2027, "auto27.json")
    assert "K-IFRS 제1118호 「재무제표 표시와 공시」" in md27
    assert "P5" in {m[1] for m in r27[-1]["messages"]}


MPM = {"name": "조정영업이익", "subtotal": "영업이익", "subtotal_amount": 40_240_000,
       "items": [{"name": "구조조정비용 가산", "amount": 1_000_000, "method": "statutory"},
                 {"name": "영업권 손상차손 가산", "amount": 500_000, "deductible": False}]}


def test_mpm_and_fx_only_under_1118(tmp_path):
    def add(b):
        def f(d):
            set_basis(b, early_adopt_1118=(b == "1118"))(d)
            d["periods"][-1]["mpm"] = MPM
            d["periods"][-1]["tax_fx_pl"] = 12_345
        return f
    md18, _ = run(tmp_path, SEP, add("1118"), "m1118.json")
    md01, r01 = run(tmp_path, SEP, add("1001"), "m1001.json")
    assert "경영진이 정의한 성과측정치" in md18
    assert "| 구조조정비용 가산 | 1,000,000 | (242,000) | - |" in md18      # 법정세율 24.2%
    assert "| 영업권 손상차손 가산 | 500,000 | - | - |" in md18              # 손금 아님
    assert "법정세율을 적용하여 산정하였습니다" in md18
    assert "법인세 범주에 법인세비용과 구분하여 표시" in md18
    assert "경영진이 정의한 성과측정치" not in note_part(md01)
    assert "법인세 범주" not in note_part(md01)
    assert "P2" in {m[1] for m in r01[-1]["messages"]}


def test_mpm_multiple_methods_and_change(tmp_path):
    def f(d):
        set_basis("1118", early_adopt_1118=True)(d)
        m = json.loads(json.dumps(MPM))
        m["items"].append({"name": "기타 조정", "amount": 300_000, "method": "other", "tax_effect": -50_000})
        m["method_changed"] = True
        d["periods"][-1]["mpm"] = m
    md, res = run(tmp_path, SEP, f, "mm.json")
    assert "조정 항목별 법인세효과는 다음과 같이 산정하였습니다" in md          # 문단 B142
    assert "| 기타 조정 | 300,000 | (50,000) | - |" in md
    assert "P4" in {m[1] for m in res[-1]["messages"]}                       # 문단 124


# ── 2개년 비교 (2027 회계연도, 제1118호 최초 적용)
def test_comparative_2027_first_year(tmp_path):
    md, res = run(tmp_path, os.path.join(EX, "sample_ifrs_2027_comparative.json"))
    assert "| 구 분 | 2027년(당기) | 2026년(전기) |" in md
    assert "표시: K-IFRS 제1118호" in md
    assert "P5" in {m[1] for m in res[-1]["messages"]}
    assert not errors(res)
    # 전기 기말 = 당기 기초 (이월 일치)
    assert round(res[0]["journal"]["net_closing"]) == round(res[1]["journal"]["net_opening"])


# ── 일반기업회계기준: 제1118호가 적용되지 않는다
def test_kgaap_unaffected(tmp_path):
    def f(d):
        d["meta"]["standard"] = "KGAAP"
        d["meta"]["presentation"] = "1118"
    md, res = run(tmp_path, SEP, f, "kgaap.json")
    assert "일반기업회계기준 제22장" in md
    assert "제1118호" not in note_part(md)
    assert "P1" in {m[1] for m in res[-1]["messages"]}


# ── 실전 테스트 2: 일본 종속기업 이연법인세 (천엔)
def test_practice2_japan_sub(tmp_path):
    _, res = run(tmp_path, os.path.join(FIX, "test_practice_japan_sub_2026.json"))
    assert round(res[-1]["journal"]["net_closing"]) == 264_768
    assert not errors(res)


def test_form_check_example():
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, os.path.join(SKILL, "scripts", "form_check.py"), "check",
                        os.path.join(FIX, "forms_practice_separate_2026.json")], capture_output=True, env=env)
    assert r.returncode == 0, r.stdout.decode("utf-8", "replace")


ALL_INPUTS = sorted([os.path.join(EX, p) for p in os.listdir(EX) if p.endswith(".json")] +
                    [os.path.join(FIX, p) for p in os.listdir(FIX) if p.endswith(".json") and not p.startswith("forms")])


@pytest.mark.parametrize("path", ALL_INPUTS, ids=os.path.basename)
def test_all_examples_run_without_errors(tmp_path, path):
    _, res = run(tmp_path, path, name=os.path.basename(path))
    assert not errors(res), errors(res)


# ── claude.ai 업로드용 zip 이 업로드 규칙을 지키는가
def test_claude_ai_zip_rules():
    import re
    import zipfile
    zp = os.path.join(ROOT, "자료", "클로드스킬_법인세-주석.zip")
    with zipfile.ZipFile(zp) as z:
        names = z.namelist()
        tops = {n.split("/")[0] for n in names}
        assert len(tops) == 1, tops
        top = tops.pop()
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", top) and len(top) <= 64
        assert all(ord(c) < 128 for n in names for c in n), "영문이 아닌 파일 이름"
        skill = z.read(top + "/SKILL.md").decode("utf-8")
        m = re.match(r"---\n(.*?)\n---\n", skill, re.S)
        keys = dict(line.split(":", 1) for line in m.group(1).splitlines())
        assert set(keys) == {"name", "description"}, keys
        assert keys["name"].strip() == top
        desc = keys["description"].strip()
        assert 0 < len(desc) <= 200 and "<" not in desc and ">" not in desc
        # 본문이 가리키는 참고 파일이 zip 안에 실제로 있다
        for ref in set(re.findall(r"`((?:references|assets|scripts|examples)/[^`\s]+)`", skill)):
            assert top + "/" + ref in names, ref


# ── 지방소득세 실제 금액을 입력해도 자본 귀속 당기법인세가 같아야 한다 (종단 시험에서 찾은 버그)
def test_local_tax_override_keeps_equity_allocation(tmp_path):
    def f(d):
        d["periods"][-1]["tax_computation"]["local_income_tax"] = 676_960
    _, res = run(tmp_path, SEP, f, "local.json")
    eq = res[-1]["alloc"]["equity"]["자기주식처분이익"]
    assert round(eq["current"]) == 387_200
    assert round(res[-1]["alloc"]["expense"]) == 5_375_144


def test_prior_adjustment_paid_in_cash(tmp_path):
    md, _ = run(tmp_path, SEP)
    assert "(대) 현금및현금성자산(전기분 추납·환급 정산)" in md


# ── 특정 항목은 미인식으로 지정하고 나머지는 연도별 한도 시험(schedule)을 쓰는 경우
def test_unrecognized_item_with_schedule_method(tmp_path):
    def f(d):
        r = d["periods"][-1]["recoverability"]
        r["method"] = "schedule"
        r["future_taxable_income"] = {"2027": 28_000_000, "2028": 28_000_000, "2029": 28_000_000, "later": 40_000_000}
    md, res = run(tmp_path, SEP, f, "sched.json")
    assert round(res[-1]["alloc"]["expense"]) == 5_375_144       # 한도가 충분하면 manual 과 같다
    assert "| 인식하지 않은 이연법인세자산(*) | (1,425,920) | (48,640) | - | (1,474,560) |" in md
    assert not errors(res)
