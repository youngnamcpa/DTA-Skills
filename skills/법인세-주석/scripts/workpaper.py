# -*- coding: utf-8 -*-
"""엔진 입력 JSON 으로 이연법인세 워킹파일(엑셀)을 만든다. 시트끼리 수식으로 잇는다.

    python scripts/workpaper.py input.json -o out/워킹파일.xlsx [--note out/<회사>_tax_note.md] [--check]

- 출발점은 assets/워킹파일_양식.xlsx (12시트). 엔진(tax_note_engine.py)을 불러 같은 세율·같은 금액으로 채운다.
- 사람이 입력·판단하는 칸(자적을표 금액, 소멸 스케줄, 세율, 미인식 금액, 근거)은 노란 칸이고,
  나머지는 앞 시트를 참조하는 수식이다. 근거 열은 입력의 reversal_basis(항목별 문장)로 채우고, 없으면 비워 둔다.
- --note 를 주면 엔진이 만든 주석 표를 '주석' 시트로 옮긴다.
- --check: LibreOffice(soffice)가 있으면 다시 계산해 검증 시트의 차이가 모두 0인지, 이연법인세 순액이
  엔진과 같은지 확인하고 계산값을 파일에 저장한다. 없으면 건너뛴다(엑셀에서 열면 계산된다).
  엔진 검증 결과의 [오류]와 대사 불일치 경고(R1·N2·N3·E8)도 실패로 센다.
  종료 코드: 0 통과 / 1 확인 필요·수식 오류·엔진 오류·계산값 저장 실패 / 3·4 는 --strict-check 에서만.
- --strict-check: --check 를 포함한다. '대사 불가'(전기 또는 재무제표 계상액 미입력)가 남으면 3,
  LibreOffice 가 없어 검산을 못 하면 4, 당기 기초 잔액이 전기 기말과 다르면(R4) 1.
판단(인식 여부, 세율, 소멸 연도)은 이 스크립트가 하지 않는다. 엔진 입력에 이미 들어 있는 판단을 옮길 뿐이다.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tax_note_engine as E  # noqa: E402

try:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter as COL
except ImportError:
    sys.exit("openpyxl 이 필요하다: pip install openpyxl")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

TEMPLATE = os.path.join(os.path.dirname(HERE), "assets", "워킹파일_양식.xlsx")
if not os.path.exists(TEMPLATE):      # claude.ai 업로드판은 파일 이름이 영문이다
    TEMPLATE = os.path.join(os.path.dirname(HERE), "assets", "workpaper_template.xlsx")
NUM = "#,##0;[Red](#,##0);-"
PCT = "0.00%"
FONT = Font(name="맑은 고딕", size=10)
BOLD = Font(name="맑은 고딕", size=10, bold=True)
HEAD_FONT = Font(name="맑은 고딕", size=10, bold=True, color="FFFFFF")
HEAD_FILL = PatternFill("solid", fgColor="1F2A37")
INPUT_FILL = PatternFill("solid", fgColor="FFF7DB")
NOFILL = PatternFill(fill_type=None)
WRAP = Alignment(wrap_text=True, vertical="top")


# ---------------------------------------------------------------- 엔진 실행
def run_engine(data):
    """엔진의 compute()(입력 정규화·특례·세율 병합·기간 연결을 main() 과 똑같이 한다)를 쓴다.
    예전 엔진이면 같은 순서를 여기서 되풀이한다."""
    if hasattr(E, "compute"):
        return E.compute(data)
    meta = data.get("meta", {})
    unit_mult = E.UNIT_KRW.get(meta.get("unit", "원"), 1)
    pins = data["periods"]
    if getattr(E, "sme_period", None) and meta.get("sme_special") and \
            str(meta.get("standard", "KGAAP")).upper() == "KGAAP":
        pins = [E.sme_period(pd) for pd in pins]
    periods, prior = [], None
    for pd in pins:
        cfg = pd.get("tax_rates", data.get("tax_rates"))
        if hasattr(E, "merged_rates"):
            cfg = E.merged_rates(data.get("tax_rates"), pd.get("tax_rates"))
        rates = E.Rates(cfg, unit_mult, pd["year"])
        p = E.Period(pd, meta, rates, prior).run()
        periods.append(p)
        prior = p
    return meta, periods


# ---------------------------------------------------------------- 셀 도우미
def ref(sheet, cell):
    return "'%s'!%s" % (sheet, cell)


def put(ws, r, c, v, fmt=None, inp=False, bold=False, wrap=False):
    cell = ws.cell(r, c)
    cell.value = v
    cell.font = BOLD if bold else FONT
    cell.fill = INPUT_FILL if inp else NOFILL
    if fmt:
        cell.number_format = fmt
    elif isinstance(v, (int, float)) or (isinstance(v, str) and v.startswith("=")):
        cell.number_format = NUM
    if wrap:
        cell.alignment = WRAP
    return cell


def header(ws, row, names, widths=None):
    for i, n in enumerate(names, 1):
        c = ws.cell(row, i)
        c.value = n
        c.font = HEAD_FONT
        c.fill = HEAD_FILL
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    if widths:
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[COL(i)].width = w


def clear(ws, first=4):
    for row in ws.iter_rows(min_row=first, max_row=max(ws.max_row, first)):
        for c in row:
            c.value = None
            c.fill = NOFILL
            c.number_format = "General"


def r0(x):
    return round(float(x or 0), 6)


# ---------------------------------------------------------------- 시트별 작성
def sheet_reserve(wb, cur):
    ws = wb["Input_자적을표"]
    clear(ws)
    header(ws, 4, ["과목", "실현 구분\n(가능/불가능)", "기초잔액", "당기 감소", "당기 증가", "기말잔액", "비고"],
           [30, 12, 15, 15, 15, 15, 34])
    unrec = cur.res["unrec"]["temp"]
    rows = {}
    r = 5
    items = [i for i in cur.res["dt_items"] if i["kind"] == "temp"]
    for it in items:
        note = []
        if it.get("outside_yubo"):
            note.append("자적을표 밖 항목")
        if it.get("equity_link"):
            note.append("자본 연결: " + it["equity_link"])
        if it.get("exclude"):
            note.append("이연법인세 비대상")
        if unrec.get(it["name"]):
            note.append("미인식 %s" % E.fmt(unrec[it["name"]]))
        put(ws, r, 1, it["name"])
        put(ws, r, 2, "불가능" if (it.get("exclude") or unrec.get(it["name"])) else "가능", inp=True)
        put(ws, r, 3, r0(it.get("opening")), inp=True)
        put(ws, r, 4, r0(it.get("decrease")), inp=True)
        put(ws, r, 5, r0(it.get("increase")), inp=True)
        put(ws, r, 6, "=C%d-D%d+E%d" % (r, r, r))
        put(ws, r, 7, ", ".join(note), wrap=True)
        rows[it["name"]] = r
        r += 1
    last = r - 1
    put(ws, r, 1, "합계 (자적을표 행)", bold=True)
    for c in "CDEF":
        put(ws, r, " CDEF".index(c) + 2,
            "=SUMPRODUCT((%s5:%s%d)*(LEFT(G5:G%d,4)<>\"자적을표\"))" % (c, c, last, last) if last >= 5 else 0, bold=True)
    return rows, r


def sheet_tax(wb, cur):
    ws = wb["Input_세액조정"]
    clear(ws)
    header(ws, 4, ["항목", "금액", "출처(서식 란)"], [40, 18, 40])
    c = cur.res["current"]
    tc = cur.d.get("tax_computation", {})
    R = {}
    lines = [
        ("pretax", "법인세비용차감전순이익", c["pretax"], True, "가결산 손익계산서"),
        ("adj", "세무조정 순액 (법인세비용 손금불산입 행 제외)", c["net_adj"], True, "소득금액조정합계표"),
        ("don", "기부금 한도초과액 - 이월액 손금산입", r0(tc.get("donation_excess", 0)) - r0(tc.get("donation_carryover_deduction", 0)), True, "세액조정계산서"),
        ("income", "각사업연도소득금액", "={pretax}+{adj}+{don}", False, "세액조정계산서"),
        ("nol", "이월결손금 공제", c["nol_used"], True, "세액조정계산서"),
        ("ded", "비과세소득·소득공제", r0(tc.get("nontaxable", 0)) + r0(tc.get("income_deduction", 0)), True, "세액조정계산서"),
        ("base", "과세표준", "=MAX(0,{income}-{nol}-{ded})", False, "세액조정계산서"),
        ("nat", "산출세액 (국세)", c["national"], True, "세액조정계산서 (세율표 시트로 재계산)"),
        ("cred", "공제감면세액 - 가산세·추가납부", c["national"] - c["national_after"], True, "세액조정계산서"),
        ("natafter", "국세 총부담세액", "={nat}-{cred}", False, "세액조정계산서"),
        ("local", "법인지방소득세", c["local"], True, "법인지방소득세 신고서 (없으면 엔진 계산)"),
        ("extra", "농어촌특별세·토지등양도·미환류 법인세", c["extras"], True, "각 신고서"),
        ("total", "당기법인세부담액", "={natafter}+{local}+{extra}", False, "엔진 total 과 같아야 함"),
        ("prepaid", "기납부세액 (선납세금)", c["prepaid"], True, "세액조정계산서"),
        ("payable", "당기법인세부채 (미지급법인세)", "={total}-{prepaid}", False, ""),
        ("prior", "전기분 추납(+)·환급(-)", c["prior_adj"], True, "자료 5 등"),
    ]
    r = 5
    for key, _, _, _, _ in lines:
        R[key] = "B%d" % r
        r += 1
    r = 5
    for key, label, v, inp, src in lines:
        if isinstance(v, str):
            v = v.format(**R)
        put(ws, r, 1, label)
        put(ws, r, 2, v, inp=inp)
        put(ws, r, 3, src)
        r += 1
    if abs(c["total"] - c["computed_total"]) > 1:
        put(ws, r + 1, 1, "총부담세액을 입력값(total_tax_override)으로 썼다: %s" % E.fmt(c["total"]), wrap=True)
    return {k: ref("Input_세액조정", v) for k, v in R.items()}


def sheet_classify(wb, cur):
    ws = wb["세무조정분류"]
    clear(ws)
    header(ws, 4, ["과목", "영구/일시", "손익/자본 귀속", "자산/부채 방향", "분류 근거", "유보≠일시적차이 예외 검토", "금액(±)"],
           [30, 10, 22, 16, 28, 34, 15])
    adj = cur.res["adj"]
    r = 5
    for a in adj["temp"] + adj["perm_pl"] + adj["perm_eq"]:
        temp = a.get("disposition") in E.TEMP_DISP
        put(ws, r, 1, a["name"])
        put(ws, r, 2, "일시" if temp else "영구")
        put(ws, r, 3, ("자본: " + a["equity_item"]) if a.get("equity_item") else "손익")
        put(ws, r, 4, ("차감할(자산)" if a["signed"] > 0 else "가산할(부채)") if temp else "-")
        put(ws, r, 5, "%s·%s%s" % (a["type"], a.get("disposition", ""),
                                   " · " + a["recon_group"] if a.get("recon_group") else ""))
        put(ws, r, 6, "")
        put(ws, r, 7, r0(a["signed"]), inp=True)
        r += 1
    for a in adj["excluded"]:
        put(ws, r, 1, a["name"])
        put(ws, r, 2, "제외")
        put(ws, r, 6, "세전이익에서 출발하므로 엔진 입력에서 뺌")
        put(ws, r, 7, r0(a["amount"]), inp=True)
        r += 1
    for it in cur.res["dt_items"]:
        if it["kind"] == "temp" and (it.get("outside_yubo") or it.get("exclude")):
            put(ws, r, 1, it["name"])
            put(ws, r, 2, "일시" if not it.get("exclude") else "비대상")
            put(ws, r, 6, "자적을표 밖: 세무기준액 직접 판단" if it.get("outside_yubo") else "이연법인세 비대상(인식 예외·세무상 자본 등)")
            r += 1


def year_keys(cur):
    keys = set()
    for it in cur.res["dt_items"]:
        keys.update(str(k) for k in (it.get("sched") or {}))
    years = sorted(int(k) for k in keys if k.isdigit())
    fy = cur.fy
    base = [fy + i for i in range(1, 6)]
    years = sorted(set(years) | set(base))
    return [str(y) for y in years] + ["later"]


def sheet_rates(wb, cur, keys):
    ws = wb["세율표"]
    clear(ws)
    br = cur.R.brackets

    def won(u):        # 입력 단위로 환산된 구간 상한을 원 기준 '억원'으로 표시
        v = u * cur.R.unit_mult / 1e8
        return "{:,.0f}억원".format(v) if v >= 1 else "{:,.0f}원".format(u * cur.R.unit_mult)
    heads = ["연도", "예상 과세표준"] + [("%s 이하 %s" % (won(u), "{:.0%}".format(t)) if u else "초과 {:.0%}".format(t))
                                       for u, t in br] + ["산출세액", "평균세율(지방세 포함)", "적용 세율"]
    header(ws, 4, heads + ["적용 세율 근거"], [12, 16] + [14] * len(br) + [16, 14, 12, 30])
    rate_col = len(br) + 5
    R = {}
    exp = cur.R.dt_expected_income
    r = 5
    loc = 1 + (cur.R.local_ratio if cur.R.local_mode == "auto" else 0)

    def bracket_row(r, base_value, base_inp=True):
        put(ws, r, 2, base_value, inp=base_inp)
        lower = 0
        for j, (u, t) in enumerate(br):
            top = "B%d" % r if u is None else "MIN(B%d,%s)" % (r, u)
            put(ws, r, 3 + j, "=MAX(0,%s-%s)*%s" % (top, lower, t))
            lower = u
        put(ws, r, 3 + len(br), "=SUM(%s%d:%s%d)" % (COL(3), r, COL(2 + len(br)), r))
        put(ws, r, 4 + len(br), "=IF(B%d>0,%s%d/B%d*%s,0)" % (r, COL(3 + len(br)), r, r, loc), fmt=PCT)

    for k in keys:
        label = "그 이후" if k == "later" else k
        put(ws, r, 1, label)
        kk = "default_later" if k == "later" else k
        engine_rate = cur.R.dt_rate(kk)
        src = None
        if k in cur.R.dt_by_year:
            src = "by_year"
        elif cur.R.dt_default is not None:
            src = "default"
        elif exp is not None:
            v = exp.get(k, exp.get("default")) if isinstance(exp, dict) else exp
            if v is not None:
                bracket_row(r, v)     # 평균세율 계산식은 보여 주고, 적용 세율은 엔진 값을 쓴다
                src = "expected"
        # 적용 세율 = 엔진이 쓴 값. 엑셀 ROUND 는 23.045%를 23.05%로 올리지만 엔진(파이썬 round)은 23.04%를 써서
        # 수식으로 두면 계산 시트가 엔진과 어긋난다. 평균세율 열(수식)과 비교해 반올림 차이만 있는지 사람이 본다
        put(ws, r, rate_col, engine_rate, fmt=PCT, inp=True)
        put(ws, r, rate_col + 1, "평균세율을 % 소수 둘째 자리로" if src == "expected" else
            {"by_year": "연도별 지정", "default": "지정"}.get(src, "최고 한계세율"))
        R[k] = "$%s$%d" % (COL(rate_col), r)
        r += 1
    # 당기 적용세율 (유효세율 조정표)
    r += 1
    put(ws, r, 1, "당기 과세표준 (유효세율 조정표 적용세율)", bold=True)
    rc = cur.res["recon"]
    if rc["rate_basis"] == "과세표준":
        bracket_row(r + 1, cur.res["current"]["base"], base_inp=False)
        put(ws, r + 1, 1, str(cur.fy))
        put(ws, r + 1, rate_col, rc["rate"], fmt=PCT, inp=True)
        put(ws, r + 1, rate_col + 1, "과세표준 평균세율을 % 소수 둘째 자리로")
    else:
        put(ws, r + 1, 1, "%s (%s)" % (cur.fy, rc["rate_basis"]))
        put(ws, r + 1, rate_col, rc["rate"], fmt=PCT, inp=True)
    R["applied"] = ref("세율표", "$%s$%d" % (COL(rate_col), r + 1))
    return {k: (ref("세율표", v) if k != "applied" else v) for k, v in R.items()}


def sheet_schedule(wb, cur, keys, res_rows):
    ws = wb["소멸스케줄"]
    clear(ws)
    ycols = [("그 이후" if k == "later" else k) for k in keys]
    n = len(keys)
    header(ws, 4, ["과목", "기말잔액"] + ycols + ["검증(합계=기말)", "소멸 근거\n(계약·상환일정·노사합의·인터뷰 등)"],
           [30, 15] + [13] * n + [14, 44])
    basis = {r.get("name"): r.get("reversal_basis", "") for r in cur.d.get("reserve_items", [])}
    rows = {}
    r = 5
    for it in cur.res["dt_items"]:
        if it["kind"] != "temp" or it.get("exclude"):
            continue
        put(ws, r, 1, it["name"])
        rr = res_rows.get(it["name"])
        put(ws, r, 2, "=" + ref("Input_자적을표", "F%d" % rr) if rr else r0(it["closing"]))
        sched = {str(k): v for k, v in (it.get("sched") or {}).items()}
        for j, k in enumerate(keys):
            v = sched.get(k)
            put(ws, r, 3 + j, r0(v) if v else None, inp=True, fmt=NUM)
        put(ws, r, 3 + n, "=SUM(%s%d:%s%d)-B%d" % (COL(3), r, COL(2 + n), r, r))
        put(ws, r, 4 + n, basis.get(it["name"], ""), inp=True, wrap=True)
        rows[it["name"]] = r
        r += 1
    return rows, n


def sheet_recover(wb, cur, keys, sch_rows):
    """연도별 한도 표: 예상 과세소득 + 그 해 가산할 차이 소멸분 안에서 차감할 차이 소멸분을 인식(검토용)."""
    ws = wb["실현가능성"]
    clear(ws)
    header(ws, 4, ["연도", "예상 과세소득\n(회사 추정)", "가산할 차이 소멸분", "인식 한도", "차감할 차이 소멸분",
                   "인식 가능액", "미인식액", "이월결손금 공제\n(한도 80%)", "최저한세 확인\n(세액공제 공제 가능액)"],
           [12, 16, 16, 16, 16, 16, 14, 16, 18])
    rec = cur.d.get("recoverability", {}) or {}
    fti = {str(k): v for k, v in (rec.get("future_taxable_income") or {}).items()}
    rows = sorted(sch_rows.values()) or [5]
    lo, hi = rows[0], rows[-1]
    r = 5
    for j, k in enumerate(keys):
        col = COL(3 + j)
        rng = ref("소멸스케줄", "%s%d:%s%d" % (col, lo, col, hi))
        put(ws, r, 1, "그 이후" if k == "later" else k)
        put(ws, r, 2, r0(fti.get(k, fti.get("later" if k == "later" else k))) if fti else None, inp=True, fmt=NUM)
        put(ws, r, 3, '=-SUMIF(%s,"<0")' % rng)
        put(ws, r, 4, "=B%d+C%d" % (r, r))
        put(ws, r, 5, '=SUMIF(%s,">0")' % rng)
        put(ws, r, 6, "=MIN(D%d,E%d)" % (r, r) if fti else "=E%d" % r)
        put(ws, r, 7, "=E%d-F%d" % (r, r))
        r += 1
    r += 1
    put(ws, r, 1, "판단 방법: %s" % rec.get("method", "full"), bold=True)
    r += 1
    why = rec.get("unrecognized_reason", {}) or {}
    for nm, v in (cur.res["unrec"]["temp"] or {}).items():
        put(ws, r, 1, nm)
        put(ws, r, 2, r0(v), inp=True)
        put(ws, r, 3, why.get(nm, "{미인식 사유}"), wrap=True)
        r += 1
    for o in rec.get("unrecognized_other", []) or []:
        put(ws, r, 1, o.get("name"))
        put(ws, r, 2, r0(o.get("amount")), inp=True)
        put(ws, r, 3, "%s (만료 %s)" % (o.get("reason", "{사유}"), o.get("expiry", "-")), wrap=True)
        r += 1
    if fti:
        put(ws, r + 1, 1, "표는 검토용이다. 엔진의 연도별 배정(schedule)은 결손금 사용과 만기까지 반영하므로 미인식액은 이연법인세계산 시트를 기준으로 한다.", wrap=True)


def sheet_calc(wb, cur, keys, sch_rows, rate_refs):
    ws = wb["이연법인세계산"]
    clear(ws)
    n = len(keys)
    heads = ["과목"] + [("그 이후" if k == "later" else k) + " 효과" for k in keys] + \
            ["총액", "미인식", "인식액(기말)", "기초", "증감", "자본·OCI 귀속분", "손익 귀속 증감", "귀속"]
    header(ws, 4, heads, [30] + [13] * n + [15, 14, 15, 15, 14, 15, 15, 12])
    cT, cU, cR, cO, cD, cE, cP, cA = [COL(1 + n + i) for i in range(1, 9)]
    unrec_dt = cur.res["unrec"]["temp_dt"]
    r = 5
    first = r
    for it in cur.res["dt_items"]:
        if it["kind"] == "temp" and it.get("exclude"):
            continue
        put(ws, r, 1, it["name"])
        if it["kind"] == "temp":
            sr = sch_rows[it["name"]]
            for j, k in enumerate(keys):
                put(ws, r, 2 + j, "=%s*%s" % (ref("소멸스케줄", "%s%d" % (COL(3 + j), sr)), rate_refs[k]))
            put(ws, r, 2 + n, "=SUM(B%d:%s%d)" % (r, COL(1 + n), r))
            put(ws, r, 3 + n, r0(unrec_dt.get(it["name"], 0)), inp=True)
        else:  # 외부일시적차이: 엔진이 경로별 세율로 잰 금액
            put(ws, r, 2 + n, r0(it.get("gross_dt", 0)) if it.get("recognize") else 0, inp=True)
            put(ws, r, 3 + n, 0, inp=True)
        put(ws, r, 4 + n, "=%s%d-%s%d" % (cT, r, cU, r))
        put(ws, r, 5 + n, r0(it.get("dt_opening")), inp=True)
        put(ws, r, 6 + n, "=%s%d-%s%d" % (cR, r, cO, r))
        side = r0(it.get("col_oci")) + r0(it.get("col_eq")) + r0(it.get("col_acq")) + r0(it.get("col_fx"))
        put(ws, r, 7 + n, side, inp=bool(side))
        put(ws, r, 8 + n, "=%s%d-%s%d" % (cD, r, cE, r))
        put(ws, r, 9 + n, "OCI" if it.get("col_oci") else ("자본" if it.get("col_eq") and not it.get("col_pl") else
                                                          ("손익·자본" if it.get("col_eq") else "손익")))
        r += 1
    nol, cr = cur.res["nol"], cur.res["credits"]
    for label, d in (("세무상결손금", nol), ("이월세액공제", cr)):
        if not (d.get("dt_closing") or d.get("dt_opening") or d.get("closing")):
            continue
        put(ws, r, 1, label)
        gross = d.get("dt_gross", d.get("dt_closing", 0) + d.get("unrec", 0))
        if label == "이월세액공제":
            gross = r0(d["dt_closing"])
            put(ws, r, 3 + n, 0, inp=True)
        else:
            put(ws, r, 3 + n, r0(d.get("unrec_dt", 0)), inp=True)
        put(ws, r, 2 + n, r0(gross), inp=True)
        put(ws, r, 4 + n, "=%s%d-%s%d" % (cT, r, cU, r))
        put(ws, r, 5 + n, r0(d.get("dt_opening")), inp=True)
        put(ws, r, 6 + n, "=%s%d-%s%d" % (cR, r, cO, r))
        _ceq = r0(d.get("col_eq", 0))
        put(ws, r, 7 + n, _ceq, inp=bool(_ceq))
        put(ws, r, 8 + n, "=%s%d-%s%d" % (cD, r, cE, r))
        put(ws, r, 9 + n, "손익·자본" if _ceq else "손익")
        r += 1
    last = r - 1
    tot = r
    put(ws, tot, 1, "합계", bold=True)
    empty = last < first       # 이연법인세 항목이 없는 회사 (중소기업 특례 등)
    for i, c in enumerate((cT, cU, cR, cO, cD, cE, cP)):
        put(ws, tot, 2 + n + i, 0 if empty else "=SUM(%s%d:%s%d)" % (c, first, c, last), bold=True)
    put(ws, tot + 1, 1, "이연법인세자산 (상계 전)")
    put(ws, tot + 1, 4 + n, 0 if empty else '=SUMIF(%s%d:%s%d,">0")' % (cR, first, cR, last))
    put(ws, tot + 2, 1, "이연법인세부채 (상계 전)")
    put(ws, tot + 2, 4 + n, 0 if empty else '=SUMIF(%s%d:%s%d,"<0")' % (cR, first, cR, last))
    put(ws, tot + 3, 1, "이연법인세자산(부채) 순액", bold=True)
    put(ws, tot + 3, 4 + n, "=%s%d+%s%d" % (cR, tot + 1, cR, tot + 2), bold=True)
    return {"net": ref("이연법인세계산", "%s%d" % (cR, tot + 3)), "open": ref("이연법인세계산", "%s%d" % (cO, tot)),
            "pl": ref("이연법인세계산", "%s%d" % (cP, tot))}


def sheet_equity(wb, cur):
    ws = wb["자본효과"]
    clear(ws)
    header(ws, 4, ["항목", "구분", "당기 세전 변동", "당기법인세 효과", "이연법인세 효과", "자본에서 차감할 세금\n(당기 - 이연)",
                   "재분류조정", "비고"], [30, 10, 16, 16, 16, 18, 10, 30])
    r = 5
    first = r
    for name, v in cur.res["alloc"]["equity"].items():
        put(ws, r, 1, name)
        put(ws, r, 2, v.get("kind"))
        put(ws, r, 3, r0(v["pretax_change"]) if v.get("pretax_change") is not None else None, inp=True, fmt=NUM)
        put(ws, r, 4, r0(v["current"]), inp=True)
        put(ws, r, 5, r0(v["deferred"]), inp=True)
        put(ws, r, 6, "=D%d-E%d" % (r, r))
        put(ws, r, 7, {True: "있음", False: "없음"}.get(v.get("reclass"), "-"))
        r += 1
    last = r - 1
    put(ws, r, 1, "합계 (주석 표 6 합계의 부호 반대)", bold=True)
    for c in "CDEF":      # 자본·OCI 항목이 없으면 0 (합계 행이 자기 자신을 더하지 않게)
        put(ws, r, " ABCDEF".index(c), "=SUM(%s%d:%s%d)" % (c, first, c, last) if last >= first else 0, bold=True)
    return {"cur": ref("자본효과", "D%d" % r), "def": ref("자본효과", "E%d" % r), "tot": ref("자본효과", "F%d" % r)}


def sheet_journal(wb, cur):
    ws = wb["기말분개"]
    clear(ws)
    header(ws, 4, ["차변 계정", "차변 금액", "대변 계정", "대변 금액", "비고"], [34, 16, 40, 16, 30])
    j = cur.res["journal"]
    dr = [x for x in j["dr"] if x[0] != "법인세비용"]
    cr = list(j["cr"])
    n = max(len(dr) + 1, len(cr))
    r0_ = 5
    put(ws, r0_, 1, "법인세비용")
    put(ws, r0_, 5, "대차차액")
    for i, (a, v) in enumerate(dr, 1):
        put(ws, r0_ + i, 1, a)
        put(ws, r0_ + i, 2, r0(v), inp=True)
    for i, (a, v) in enumerate(cr):
        put(ws, r0_ + i, 3, a)
        put(ws, r0_ + i, 4, r0(v), inp=True)
    last = r0_ + n - 1
    put(ws, r0_, 2, "=SUM(D%d:D%d)-SUM(B%d:B%d)" % (r0_, last, r0_ + 1, max(r0_ + 1, last)), bold=True)
    t = last + 1
    put(ws, t, 1, "합계", bold=True)
    put(ws, t, 2, "=SUM(B%d:B%d)" % (r0_, last), bold=True)
    put(ws, t, 4, "=SUM(D%d:D%d)" % (r0_, last), bold=True)
    put(ws, t + 1, 1, "차이 (0 이어야 함)")
    put(ws, t + 1, 2, "=B%d-D%d" % (t, t))
    cells = {"법인세비용": ("dr", ref("기말분개", "B%d" % r0_))}
    for i, (a, _) in enumerate(dr, 1):
        cells[a] = ("dr", ref("기말분개", "B%d" % (r0_ + i)))
    for i, (a, _) in enumerate(cr):
        cells[a] = ("cr", ref("기말분개", "D%d" % (r0_ + i)))
    return ref("기말분개", "B%d" % r0_), cells


TOLERANT_ROWS = (2, 3)        # 검증 시트의 이월 일치 대사·잔액 대사 (0부터 센 순번)
# --check 가 실패로 세는 엔진 경고: 서식끼리의 대사가 어긋난 것 (R1 유보 조정 ≠ 자적을표, N2·N3 결손금·세액공제 사용액),
# E8 복합금융상품 최초 인식 세무조정을 자본에 묶지 못함 (자본 귀속 세효과가 겹친다)
GATE_WARN = ("R1", "N2", "N3", "E8")
# --strict-check 에서만 실패로 세는 엔진 경고 (R4 당기 기초 잔액 ≠ 전기 기말 잔액)
GATE_WARN_STRICT = ("R4",)


def won_tolerance(cur):
    """원 단위 자료의 끝수 허용오차(엔진 B1·B2 와 같은 기준). 천원·백만원 단위는 0 (수식을 책 양식 그대로 둔다)."""
    if E.UNIT_KRW.get(cur.meta.get("unit", "원"), 1) > 1 or not hasattr(cur, "balance_tolerance"):
        return 0
    return int(cur.balance_tolerance())


def find_soffice():
    """LibreOffice 실행 파일. 환경 변수 DTA_SOFFICE 로 경로를 정할 수 있다(없는 경로를 주면 '없음'으로 본다: 시험용)."""
    env = os.environ.get("DTA_SOFFICE")
    if env is not None:
        return env if os.path.exists(env) else None
    return shutil.which("soffice") or shutil.which("libreoffice") or \
        next((p for p in ("/Applications/LibreOffice.app/Contents/MacOS/soffice",
                          r"C:\Program Files\LibreOffice\program\soffice.exe") if os.path.exists(p)), None)


# 수식 셀: <c r="A1" ...><f ...>수식</f>(<v>값</v> 또는 <v/> 또는 없음)</c>. lxml 유무에 따라 openpyxl 이 빈 값을
# <v></v> 또는 <v /> 로 쓰므로 둘 다 받는다
FORMULA_CELL = re.compile(r'<c r="([A-Z]+[0-9]+)"([^>]*)>\s*<f([^>]*)>(.*?)</f>\s*(?:<v\s*/>|<v>.*?</v>)?\s*</c>', re.S)


def inject_cached_values(path, wb_values):
    """LibreOffice 가 계산한 값(wb_values: data_only 로 읽은 통합문서)을 path 의 수식 셀 <v> 에 써 넣는다.
    계산하지 않는 뷰어(미리보기·모바일·openpyxl data_only)에서도 값이 보이게 한다. 서식·수식은 건드리지 않는다.
    반환: (수식 셀 수, 값을 넣은 셀 수)."""
    import html
    import io
    import zipfile
    n_formula = n_done = 0
    with zipfile.ZipFile(path) as zin:
        wb_xml = zin.read("xl/workbook.xml").decode("utf-8")
        rels_xml = zin.read("xl/_rels/workbook.xml.rels").decode("utf-8")
        rid = dict(re.findall(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rels_xml))
        rid.update({a: b for b, a in re.findall(r'<Relationship[^>]*Target="([^"]+)"[^>]*Id="([^"]+)"', rels_xml)})
        by_part = {}
        for nm, r in re.findall(r'<sheet [^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wb_xml):
            t = rid[r].lstrip("/")
            nm = html.unescape(nm)
            by_part[t if t.startswith("xl/") else "xl/" + t] = nm
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename in by_part and by_part[item.filename] in wb_values.sheetnames:
                    ws = wb_values[by_part[item.filename]]
                    txt = raw.decode("utf-8")
                    counts = [0, 0]

                    def put_value(m, ws=ws, counts=counts):
                        coord, attrs, fattrs, fbody = m.groups()
                        counts[0] += 1
                        val = ws[coord].value
                        if val is None or (isinstance(val, str) and val.startswith("#")):
                            return m.group(0)
                        counts[1] += 1
                        attrs2 = re.sub(r'\s+t="[^"]*"', "", attrs)
                        if isinstance(val, bool):
                            return f'<c r="{coord}"{attrs2} t="b"><f{fattrs}>{fbody}</f><v>{int(val)}</v></c>'
                        if isinstance(val, (int, float)):
                            vnum = int(val) if float(val).is_integer() else repr(float(val))
                            return f'<c r="{coord}"{attrs2}><f{fattrs}>{fbody}</f><v>{vnum}</v></c>'
                        sval = str(val).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                        return f'<c r="{coord}"{attrs2} t="str"><f{fattrs}>{fbody}</f><v>{sval}</v></c>'
                    raw = FORMULA_CELL.sub(put_value, txt).encode("utf-8")
                    n_formula += counts[0]
                    n_done += counts[1]
                zout.writestr(item, raw)
    if n_done:
        with open(path, "wb") as fh:
            fh.write(buf.getvalue())
    return n_formula, n_done


def sheet_check(wb, cur, T, CALC, EQ, EXP, res_last_row, sch_rows, prev=None):
    ws = wb["검증"]
    clear(ws)
    ws.cell(1, 1).value = "검증: 일곱 개의 대사가 전부 0이어야 통과"
    put(ws, 2, 1, "일곱 개의 대사가 전부 0이어야 통과 (전기 또는 재무제표 계상액 미입력 항목은 '대사 불가')")
    header(ws, 4, ["대사", "왼쪽 값", "오른쪽 값", "차이 (0 이어야 함)", "판정"], [60, 18, 18, 16, 10])
    rc = cur.res["recon"]
    c = cur.res["current"]
    # 유효세율 조정표 블록 (검산 5의 왼쪽 값)
    rb = 20
    put(ws, rb - 1, 1, "유효세율 조정표 (엔진 결과)", bold=True)
    put(ws, rb, 1, "법인세비용차감전순이익 × 적용세율")
    put(ws, rb, 2, "=%s*%s" % (T["pretax"], CALC["applied"]))
    rr = rb + 1
    for name, v in rc["rows"]:
        put(ws, rr, 1, name)
        put(ws, rr, 2, r0(v), inp=True)
        rr += 1
    ws_r = wb["Input_자적을표"]
    yubo_rows = [r for r in range(5, res_last_row) if not str(ws_r.cell(r, 7).value or "").startswith("자적을표")]
    parts = []
    for r in yubo_rows:        # 소멸스케줄에 있는 항목은 그 시트 값을, 비대상 항목은 자적을표 값을 더한다
        nm = ws_r.cell(r, 1).value
        parts.append(ref("소멸스케줄", "B%d" % sch_rows[nm]) if nm in sch_rows else ref("Input_자적을표", "F%d" % r))
    rep = cur.d.get("reported") or {}
    rep_open = rep.get("net_opening")
    if prev is not None:
        open_right = r0(prev.res["journal"]["net_closing"])
        open_lbl = "이월 일치 대사: 전기 워킹파일 기말 잔액 = 당기 기초 잔액"
    elif rep_open is not None:
        open_right = r0(rep_open)
        open_lbl = "이월 일치 대사: 전기 보고 기말 잔액 = 당기 기초 잔액"
    else:
        open_right = None
        open_lbl = "이월 일치 대사: 전기 워킹파일 기말 잔액 = 당기 기초 잔액 (전기 미입력)"

    rep_net = rep.get("net_deferred_tax")
    if rep_net is not None:
        net_right = r0(rep_net)
        net_lbl = "잔액 대사: 계산 시트 기말 잔액 = 재무제표 계상액"
    else:
        net_right = None
        net_lbl = "잔액 대사: 계산 시트 기말 잔액 = 재무제표 계상액 (계상액 미입력)"

    checks = [
        ("유보 합계 대사: Input 유보 기말 잔액 합계 = 분류·스케줄 시트의 합계 (비대상 항목은 자적을표 값)",
         ref("Input_자적을표", "F%d" % res_last_row), "=" + ("+".join(parts) or "0")),
        ("분개 손익 대사: 대차차액으로 구한 법인세비용 = 손익 반영 당기법인세 + 손익 반영 이연법인세 변동 (전기분 추납 포함)",
         EXP, "=%s-%s+%s-%s" % (T["total"], EQ["cur"], T["prior"], CALC["pl"])),
        (open_lbl, CALC["open"], open_right),
        (net_lbl, CALC["net"], net_right),
        ("유효세율 검산: 세전이익 × 적용세율 ± 조정 항목 = 법인세비용",
         "=SUM(B%d:B%d)" % (rb, rr - 1), EXP),
        ("당기법인세 대사: Input_세액조정 당기법인세부담액 = 엔진 계산", T["total"], r0(c["total"])),
        ("자본 반영 대사: 자본효과 합계 = 분개의 자본 항목 법인세효과 순액", EQ["tot"],
         r0(sum(v["tax_charged"] for v in cur.res["alloc"]["equity"].values()))),
    ]
    for i, (label, left, right) in enumerate(checks):
        r = 5 + i
        put(ws, r, 1, label, wrap=True)
        put(ws, r, 2, left if str(left).startswith("=") or not isinstance(left, str) else "=" + left)
        if right is None:
            put(ws, r, 3, "미입력", inp=True)
        else:
            put(ws, r, 3, right if (not isinstance(right, str) or right.startswith("=")) else "=" + right)
        put(ws, r, 4, '=IF(ISNUMBER(C%d),ROUND(B%d-C%d,0),"대사 불가")' % (r, r, r))
        tol = won_tolerance(cur) if i in TOLERANT_ROWS else 0
        if tol:      # 원 단위 자료의 이월·잔액 대사: 회사 워킹파일의 항목별 원 미만 반올림 차이(항목 수 이내)는 통과로 본다
            put(ws, r, 5, '=IF(ISNUMBER(D%d),IF(ABS(D%d)<=%d,"통과","확인"),"대사 불가")' % (r, r, tol))
        else:
            put(ws, r, 5, '=IF(ISNUMBER(D%d),IF(D%d=0,"통과","확인"),"대사 불가")' % (r, r))
    return 5 + len(checks) - 1


def fs_target(acct, lines, override):
    """분개 계정 -> 재무제표 과목. 덮어쓰기(map) > 이름 규칙. 못 찾으면 None."""
    if acct in override:
        return override[acct]
    names = [l["name"] for l in lines]
    pick = lambda *keys: next((n for n in names if any(k in n for k in keys)), None)
    if "선납세금" in acct or "선급법인세" in acct:
        return pick("선납세금", "선급법인세")
    if "당기법인세부채" in acct or "미지급법인세" in acct:
        return pick("미지급법인세", "당기법인세부채")
    if "현금" in acct:
        return pick("현금")
    if acct.startswith("이연법인세자산(부채)"):
        return pick("이연법인세자산") or pick("이연법인세부채")
    if "(법인세효과)" in acct:
        base = acct.replace("(법인세효과)", "").strip()
        equity = [l["name"] for l in lines if l.get("section") == "자본"]     # 법인세효과는 자본 과목에만 붙인다
        exact = next((n for n in equity if n == base), None)
        if exact:
            return exact
        part = next((n for n in equity if base in n or n in base), None)
        return part or next((n for n in equity if "기타포괄손익누계액" in n), None)
    return None


def sheet_fs(wb, cur, fs, jcells):
    """가결산 재무제표 + 기말분개(시트 참조) = 반영 후. 대차와 이익잉여금 감소 = 법인세비용을 검증한다.
    fs: {"bs": [{"name", "amount", "section": 자산|부채|자본}], "pl": [{"name", "amount"}], "map": {분개 계정: 과목}}"""
    ws = wb.create_sheet("재무제표전후대비", index=wb.sheetnames.index("기말분개") + 1)
    put(ws, 1, 1, "재무제표 전후 대비: 가결산 재무제표에 법인세 기말분개 반영", bold=True)
    put(ws, 2, 1, "가결산 금액은 입력값(노란 칸), 분개 열은 기말분개 시트를 참조한다. 이익잉여금 감소액 = 법인세비용.")
    header(ws, 4, ["과목", "구분", "가결산", "법인세 분개", "반영 후", "분개 계정"], [36, 8, 18, 16, 18, 40])
    bs = [l for l in fs.get("bs", []) if "총계" not in l["name"]]
    pl = fs.get("pl", [])
    override = fs.get("map", {})
    effect = {}           # 과목 -> [(부호, 셀, 계정)]
    unmapped = []
    for acct, (side, cell) in jcells.items():
        if acct == "법인세비용":
            continue
        tgt = fs_target(acct, bs, override)
        if not tgt:
            unmapped.append(acct)
            continue
        sec = next(l.get("section", "자산") for l in bs if l["name"] == tgt)
        sign = (1 if side == "dr" else -1) * (1 if sec == "자산" else -1)
        effect.setdefault(tgt, []).append((sign, cell, acct))
    exp_cell = jcells["법인세비용"][1]
    re_line = next((l["name"] for l in bs if "이익잉여금" in l["name"]), None)
    if re_line:
        effect.setdefault(re_line, []).append((-1, exp_cell, "법인세비용 (당기순이익 감소)"))
    r = 5
    sec_rows = {"자산": [], "부채": [], "자본": []}
    for sec in ("자산", "부채", "자본"):
        for l in [x for x in bs if x.get("section", "자산") == sec]:
            put(ws, r, 1, l["name"])
            put(ws, r, 2, sec)
            put(ws, r, 3, r0(l["amount"]), inp=True)
            eff = effect.get(l["name"], [])
            put(ws, r, 4, ("=" + "".join(("+" if s > 0 else "-") + c for s, c, _ in eff)) if eff else 0)
            put(ws, r, 5, "=C%d+D%d" % (r, r))
            put(ws, r, 6, ", ".join(a for _, _, a in eff), wrap=True)
            sec_rows[sec].append(r)
            r += 1
        rows = sec_rows[sec]
        put(ws, r, 1, sec + "총계", bold=True)
        for c in "CDE":
            put(ws, r, " ABCDE".index(c), "=" + ("+".join("%s%d" % (c, x) for x in rows) or "0"), bold=True)
        sec_rows[sec + "총계"] = r
        r += 1
    t = r
    put(ws, t, 1, "차이 (0 이어야 함): 자산총계 - 부채총계 - 자본총계", bold=True)
    for c in "CE":
        put(ws, t, " ABCDE".index(c), "=%s%d-%s%d-%s%d" % (c, sec_rows["자산총계"], c, sec_rows["부채총계"], c, sec_rows["자본총계"]))
    r = t + 2
    pl_rows = {}
    neg = any((l.get("amount") or 0) < 0 for l in pl)     # 비용을 음수로 적는 손익계산서면 법인세비용도 음수로
    for l in pl:
        put(ws, r, 1, l["name"])
        put(ws, r, 2, "손익")
        put(ws, r, 3, r0(l["amount"]), inp=True)
        if l["name"].strip() == "법인세비용":
            put(ws, r, 4, ("=-" if neg else "=") + exp_cell)
        elif "당기순이익" in l["name"] or "당기순손익" in l["name"]:
            put(ws, r, 4, "=-" + exp_cell)
        else:
            put(ws, r, 4, 0)
        put(ws, r, 5, "=C%d+D%d" % (r, r))
        pl_rows[l["name"]] = r
        r += 1
    r += 1
    if re_line:
        rr = next(x for x in sec_rows["자본"] if ws.cell(x, 1).value == re_line)
        put(ws, r, 1, "차이 (0 이어야 함): 이익잉여금 감소액 - 법인세비용", bold=True)
        put(ws, r, 5, "=(C%d-E%d)-%s" % (rr, rr, exp_cell))
        r += 1
    if unmapped:
        put(ws, r + 1, 1, "재무제표 과목에 잇지 못한 분개 계정(fs.json 의 map 으로 지정): " + ", ".join(unmapped), wrap=True)
    return unmapped


def sheet_note(wb, note_md):
    if not note_md or not os.path.exists(note_md):
        return
    md = open(note_md, encoding="utf-8").read()
    a = md.find("## ")
    b = md.find("\n---\n", a)
    body = md[a:b if b > 0 else len(md)]
    ws = wb.create_sheet("주석", index=wb.sheetnames.index("검증"))
    ws.column_dimensions["A"].width = 46
    for c in "BCDEFG":
        ws.column_dimensions[c].width = 16
    r = 1
    lines = body.split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                if not re.match(r"^\|[\s:|-]+\|$", lines[i]):
                    rows.append([x.strip() for x in lines[i].strip("|").split("|")])
                i += 1
            for k, row in enumerate(rows):
                for j, v in enumerate(row, 1):
                    m = re.fullmatch(r"\(?-?[\d,]+\)?", v)
                    if m and v not in ("-",):
                        num = float(v.strip("()").replace(",", "")) * (-1 if v.startswith("(") else 1)
                        cell = put(ws, r, j, num)
                    else:
                        cell = put(ws, r, j, v)
                    if k == 0:
                        cell.font, cell.fill = HEAD_FONT, HEAD_FILL
                r += 1
            r += 1
            continue
        if ln.strip():
            put(ws, r, 1, ln.lstrip("# ").strip(), bold=ln.startswith("#"))
            r += 1
        i += 1


def house_style(wb):
    """나눔바른고딕 11, 머리행(남색 바탕) 검은 바탕 흰 굵은 글씨. 숫자 형식은 그대로 둔다."""
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                f = c.font
                head = c.fill is not None and c.fill.fill_type == "solid" and \
                    str(c.fill.fgColor.rgb).upper().endswith("1F2A37")
                c.font = Font(name="나눔바른고딕", size=11, bold=bool(f.b) or head,
                              color="FFFFFF" if head else (f.color if f.color else None))
                if head:
                    c.fill = PatternFill("solid", fgColor="FF000000")


# ---------------------------------------------------------------- 검산 (LibreOffice)
def recalc_check(path, cur):
    """LibreOffice 로 다시 계산해 검증 시트를 읽는다. LibreOffice 가 없으면 None.
    반환: (대사 건수, 확인 필요 목록, 수식 오류 목록, 대사 불가 건수, 계산값을 넣은 셀 수, 수식 셀 수)"""
    so = find_soffice()
    if not so:
        return None
    tmp = tempfile.mkdtemp(prefix="wpcalc_")
    try:
        prof = "-env:UserInstallation=file://" + os.path.join(tmp, "p").replace(os.sep, "/")
        subprocess.run([so, prof, "--headless", "--calc", "--convert-to", "xlsx", "--outdir", tmp, path],
                       check=True, capture_output=True, timeout=180)
        calc_xlsx = os.path.join(tmp, os.path.basename(path))
        wb = openpyxl.load_workbook(calc_xlsx, data_only=True)
        # 계산값(<v>)을 원래 파일의 수식 셀에 써 넣는다: 미리보기·모바일·openpyxl 에서도 값이 보이게
        try:
            n_formula, n_cached = inject_cached_values(path, wb)
        except (OSError, KeyError, ValueError, UnicodeDecodeError) as e:
            print("  [확인] 계산값 저장 실패: %s: %s" % (type(e).__name__, e))
            n_formula, n_cached = -1, 0
        ws = wb["검증"]
        tol = won_tolerance(cur)
        bad = []
        n_na = 0
        r = 5
        while ws.cell(r, 1).value:
            d = ws.cell(r, 4).value
            ok_tail = tol and (r - 5) in TOLERANT_ROWS and isinstance(d, (int, float)) and abs(d) <= tol
            if d == "대사 불가":
                n_na += 1
            elif ok_tail:
                pass
            elif d is None or (isinstance(d, (int, float)) and abs(d) >= 1) or isinstance(d, str):
                bad.append((ws.cell(r, 1).value[:30], d))
            r += 1
        n_checks = r - 5
        if "재무제표전후대비" in wb.sheetnames:       # 전후 대비 시트의 '차이 (0 이어야 함)' 행
            fs = wb["재무제표전후대비"]
            for row in fs.iter_rows(min_row=5):
                if str(row[0].value or "").startswith("차이 (0 이어야 함)"):
                    n_checks += 1
                    for c in row[2:5]:
                        if isinstance(c.value, (int, float)) and abs(c.value) >= 1 or isinstance(c.value, str):
                            bad.append((row[0].value[:30], c.value))
        errs = [(s.title, c.coordinate) for s in wb for row in s.iter_rows() for c in row
                if isinstance(c.value, str) and c.value.startswith(("#REF", "#VALUE", "#NAME", "#DIV", "Err:"))]
        return n_checks, bad, errs, n_na, n_cached, n_formula
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def engine_gate(periods, strict):
    """엔진 검증 메시지 중 검산을 실패로 만들 것: [오류] 전부, 대사 불일치 경고(GATE_WARN), strict 면 GATE_WARN_STRICT 도."""
    codes = GATE_WARN + (GATE_WARN_STRICT if strict else ())
    out = []
    for p in periods:
        for lvl, code, text in p.msgs:
            if lvl == "오류" or (lvl == "경고" and code in codes):
                out.append((lvl, code, text))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--note")
    ap.add_argument("--fs", help="가결산 재무제표 JSON. 주면 '재무제표전후대비' 시트를 만든다")
    ap.add_argument("--check", action="store_true",
                    help="LibreOffice 로 다시 계산해 검증 시트와 엔진 검증 오류를 본다. 확인 필요·수식 오류·엔진 [오류]·"
                         "대사 불일치 경고(R1·N2·N3·E8)가 있으면 종료 코드 1")
    ap.add_argument("--strict-check", action="store_true",
                    help="--check 를 포함한다. 대사 불가 항목이 있으면 종료 코드 3, 검산을 못 하면(LibreOffice 없음) 4")
    ap.add_argument("--house", action="store_true",
                    help="하우스 서식: 나눔바른고딕 11, 머리행 검은 바탕 흰 굵은 글씨 (기본은 책 양식 서식)")
    a = ap.parse_args()
    data = json.load(open(a.input, encoding="utf-8-sig"))
    meta, periods = run_engine(data)
    cur = periods[-1]
    wb = openpyxl.load_workbook(TEMPLATE)
    ws = wb["안내"]
    ws["A2"] = "%s · %s 사업연도 · 단위 %s · 엔진 입력 %s 로 생성" % (
        meta.get("company", ""), cur.fy, meta.get("unit", "원"), os.path.basename(a.input))
    ws["A2"].font = BOLD

    res_rows, res_total = sheet_reserve(wb, cur)
    T = sheet_tax(wb, cur)
    sheet_classify(wb, cur)
    keys = year_keys(cur)
    rate_refs = sheet_rates(wb, cur, keys)
    sch_rows, _ = sheet_schedule(wb, cur, keys, res_rows)
    sheet_recover(wb, cur, keys, sch_rows)
    CALC =sheet_calc(wb, cur, keys, sch_rows, rate_refs)
    CALC["applied"] = rate_refs["applied"]
    EQ = sheet_equity(wb, cur)
    EXP, JCELLS = sheet_journal(wb, cur)
    sheet_check(wb, cur, T, CALC, EQ, EXP, res_total, sch_rows, prev=(periods[-2] if len(periods) >= 2 else None))
    sheet_note(wb, a.note)
    if a.fs:
        sheet_fs(wb, cur, json.load(open(a.fs, encoding="utf-8-sig")), JCELLS)
    for s in wb.worksheets:
        s.sheet_view.zoomScale = 100
    if a.house:
        house_style(wb)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    wb.properties.creator = "법인세-주석 스킬"
    wb.properties.lastModifiedBy = None
    wb.save(a.out)
    j = cur.res["journal"]
    print("워킹파일: %s (%d시트). 엔진: 법인세비용 %s, 이연법인세 순액 %s"
          % (a.out, len(wb.sheetnames), E.fmt(cur.res["alloc"]["expense"]), E.fmt(j["net_closing"])))
    if a.check or a.strict_check:
        gate = engine_gate(periods, a.strict_check)
        for lvl, code, text in gate:
            print("  [엔진 %s] %s %s" % (lvl, code, text[:150]))
        r = recalc_check(a.out, cur)
        if r is None:
            print("검산 건너뜀: LibreOffice 가 없다. 엑셀에서 열면 계산된다.")
            if gate:
                sys.exit(1)
            if a.strict_check:
                print("  [확인] --strict-check 인데 검산을 하지 못했다. LibreOffice 를 설치하거나 엑셀에서 검증 시트를 직접 확인한다. 종료 코드 4.")
                sys.exit(4)
            sys.exit(0)
        n, bad, errs, n_na, n_cached, n_formula = r
        n_pass = max(0, n - len(bad) - n_na)
        print("검산: 검증 %d건 중 확인 필요 %d건, 수식 오류 %d칸 (통과 %d건 · 대사 불가 %d건)" % (n, len(bad), len(errs), n_pass, n_na))
        for x in bad:
            print("  [확인]", x)
        for x in errs[:10]:
            print("  [수식 오류]", x)
        cache_fail = n_formula != 0 and n_cached == 0
        if cache_fail:
            print("  [확인] 수식 계산값을 파일에 저장하지 못했다(수식 셀 %s개 중 0개). 미리보기·모바일에서는 빈칸으로 보인다. "
                  "엑셀에서 열어 저장하면 값이 들어간다." % (n_formula if n_formula > 0 else "?"))
        if bad or errs or gate or cache_fail:
            sys.exit(1)
        if a.strict_check and n_na > 0:
            sys.exit(3)
        sys.exit(0)
    else:
        n_err = sum(1 for p in periods for lvl, _, _ in p.msgs if lvl == "오류")
        if n_err:
            print("  [엔진 오류] 검증 오류 %d건이 남아 있다. 엔진의 검증 결과를 해결하기 전에는 이 워킹파일을 확정본으로 쓰지 않는다." % n_err)


if __name__ == "__main__":
    main()
