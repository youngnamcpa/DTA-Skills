# -*- coding: utf-8 -*-
"""법인세 서식 세 장(세액조정계산서·소득금액조정합계표·자본금과적립금조정명세서(을))을 옮겨 적은 숫자를 검산한다.

  python scripts/form_check.py find  <서식.pdf>              세 서식이 있는 페이지 찾기 (글자 정보가 있는 PDF)
  python scripts/form_check.py text  <서식.pdf> 3,4,7        그 페이지의 글자를 꺼내 옮겨 적기 돕기
  python scripts/form_check.py check <forms.json> [--pdf 서식.pdf] [--engine input.json]

check는 서식 안의 등식과 서식끼리의 합계를 대조한다. --pdf를 주면 옮겨 적은 숫자가 PDF 글자에 실제로 있는지,
--engine을 주면 엔진 입력 JSON이 서식과 같은지도 대조한다. 숫자는 고치지 않고 불일치만 보고한다.
forms.json 형식은 references/11_서식검산.md를 본다."""
import sys, os, re, json, argparse, unicodedata

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

TITLES = {"세액조정계산서": "법인세과세표준및세액조정계산서",
          "소득금액조정합계표": "소득금액조정합계표",
          "자적을표": "자본금과적립금조정명세서(을)"}
UNITS = {"원": 1, "천원": 1_000, "백만원": 1_000_000}


# ── PDF 글자 읽기: pdfplumber → PyMuPDF → pypdf 순서로 있는 것을 쓴다
def pdf_pages(path):
    try:
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            return [(p.extract_text(layout=True) or "") for p in pdf.pages]
    except ImportError:
        pass
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        with fitz.open(path) as pdf:
            return [p.get_text() for p in pdf]
    except ImportError:
        pass
    try:
        from pypdf import PdfReader
        return [(p.extract_text() or "") for p in PdfReader(path).pages]
    except ImportError:
        raise SystemExit("PDF를 읽을 라이브러리(pdfplumber, PyMuPDF, pypdf)가 없습니다.")


def has_text(pages):
    """쪽마다 평균 20자 이상 글자가 있으면 글자 정보가 있는 PDF로 본다."""
    return sum(len(re.sub(r"\s", "", t)) for t in pages) >= 20 * max(1, len(pages))


def cmd_find(path):
    pages = pdf_pages(path)
    if not has_text(pages):
        print("이 PDF에는 글자 정보가 없습니다(스캔 이미지). 페이지 이미지를 읽어 옮겨 적고, check의 등식 대조로 확인합니다.")
        return
    for label, title in TITLES.items():
        hit = [i + 1 for i, t in enumerate(pages) if title in re.sub(r"\s", "", t)]
        print("%s: %s" % (label, ", ".join(map(str, hit)) if hit else "찾지 못함 (서식 제목 표기가 다를 수 있음)"))


def cmd_text(path, spec):
    pages = pdf_pages(path)
    for n in [int(x) for x in spec.split(",") if x.strip()]:
        print("==== %d쪽 ====" % n)
        lines = [ln.rstrip() for ln in pages[n - 1].split("\n")]
        out, blank = [], 0
        for ln in lines:                       # 빈 줄이 이어지면 하나로 줄인다
            blank = blank + 1 if not ln.strip() else 0
            if blank <= 1:
                out.append(ln)
        print("\n".join(out).strip("\n"))


# ── 숫자 다루기
def num(v):
    """1,234 / △1,234 / ▲1,234 / ∆1,234 / −1,234 / (△1,234) / (1,234) / (-)1,234 / - (=0) 파싱.
    '1,234(주1)'처럼 숫자가 아닌 꼬리가 붙으면 조용히 합치지 않고 ValueError 를 낸다."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v) if isinstance(v, float) and v == int(v) else v
    s = unicodedata.normalize("NFKC", str(v)).strip().replace(",", "").replace(" ", "")
    if s == "":
        return None
    if s in ("-", "‐", "–", "—", "−", "－"):
        return 0
    neg = False
    while s:
        if s.startswith("(-)"):
            neg, s = True, s[3:]
        elif s.startswith("(") and s.endswith(")"):
            neg, s = True, s[1:-1]
        elif s[0] in "△▲∆Δ-−－":
            neg, s = True, s[1:]
        elif s[0] == "+":
            s = s[1:]
        else:
            break
    if not s or not re.fullmatch(r"\d+(\.\d*)?|\.\d+", s):
        raise ValueError(f"숫자로 읽을 수 없는 서식 값: {v!r}")
    x = float(s)
    x = int(x) if x == int(x) else x
    return -x if neg and x != 0 else x


def fmt(x):
    return ("(-)" if x < 0 else "") + format(abs(round(x)), ",")


def load_json(path):
    """UTF-8(BOM 포함)으로 읽고, 안 되면 cp949(메모장 ANSI 저장)로 읽는다."""
    raw = open(path, "rb").read()
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return json.loads(raw.decode("cp949"))


def income_tax_row(name, add_side=True):
    """합계표 행이 법인세비용(수익) 계정의 세무조정인지 이름으로 판정한다. tax_note_engine.py 의 같은 함수와 같은 규칙이다.
    가산: 법인세비용·법인세등, 법인지방소득세·지방소득세, 농어촌특별세 (세전이익에서 출발하므로 엔진 입력에서 뺀다)
    차감: 법인세수익·법인세환급(액), 법인세등·법인세비용(결손 회사가 법인세수익을 법인세등 계정으로 적은 경우)"""
    n = re.sub(r"\s", "", unicodedata.normalize("NFC", str(name)))
    local = any(w in n for w in ("지방소득세", "농어촌특별세", "농특세"))
    if add_side:
        return ("법인세" in n and ("비용" in n or "등" in n)) or local
    if "이연법인세" in n:        # 전기 이연법인세자산 유보 추인 행은 법인세비용 계정이 아니다
        return local
    return ("법인세" in n and ("수익" in n or "환급" in n or "비용" in n or "등" in n)) or local


# 법인세법 제55조 제1항 (2026.1.1. 이후 개시 사업연도: 제1호 2억 10%·200억 20%·3,000억 22%·초과 25%, 제2호 200억 이하 20%.
# 법률 제21217호, 2026-12-12 현행 조문 확인). 2023~2025 사업연도 구간(9·19·21·24%)은 개정 전 세율표 원문 미확인
BRACKET_SETS = (
    ("2026 이후 사업연도(제55조 제1항 제1호)", [[200_000_000, 0.10], [20_000_000_000, 0.20], [300_000_000_000, 0.22], [None, 0.25]]),
    ("2026 이후 사업연도(제55조 제1항 제2호)", [[20_000_000_000, 0.20], [300_000_000_000, 0.22], [None, 0.25]]),
    ("2023~2025 사업연도", [[200_000_000, 0.09], [20_000_000_000, 0.19], [300_000_000_000, 0.21], [None, 0.24]]),
)
MIN_TAX_LOWEST = 0.07      # 조세특례제한법 제132조 제1항의 가장 낮은 최저한세율(중소기업). 현행 조문 확인


def bracket_tax(base, brackets, mult=1):
    """과세표준(서식 단위)에 구간 세율을 적용한 산출세액. mult: 서식 단위 1 이 몇 원인지."""
    tax, lower = 0.0, 0.0
    for upper, rate in brackets:
        up = None if upper is None else upper / mult
        top = base if up is None else min(base, up)
        if top > lower:
            tax += (top - lower) * rate
        if up is None or base <= up:
            break
        lower = up
    return tax


def key(name):
    return re.sub(r"[\s·ㆍ\-]", "", str(name))


class Report:
    def __init__(self):
        self.ok, self.bad, self.warn = [], [], []

    def eq(self, code, label, left, right, tol=0):
        if left is None or right is None:
            return
        d = left - right
        (self.ok if abs(d) <= tol else self.bad).append(
            (code, label, left, right, d))

    def show(self):
        for code, label, l, r, d in self.bad:
            print("[불일치] %s %s: %s ≠ %s (차이 %s)" % (code, label, fmt(l), fmt(r), fmt(d)))
        for code, msg in self.warn:
            print("[확인] %s %s" % (code, msg))
        print("통과 %d건 · 불일치 %d건 · 확인 %d건" % (len(self.ok), len(self.bad), len(self.warn)))
        if not self.bad:
            print("서식 숫자 검산 통과. 이 숫자로 엔진 입력을 작성합니다." if not self.warn
                  else "등식은 모두 맞습니다. [확인] 항목만 원본에서 직접 보고 넘어갑니다.")
        return 1 if self.bad else 0


def check(forms, pdf=None, engine=None):
    R = Report()
    if not isinstance(forms, dict):
        forms = {}
    rs = forms.get("reserve_statement") or {}
    adj = forms.get("adjustment_summary") or {}
    tr = {k: num(v) for k, v in (forms.get("tax_return") or {}).items()}
    # S1 세 서식이 모두 있어야 서로 대사할 수 있다. 하나라도 비면 통과로 보지 않는다
    missing = [lab for lab, has in (("자본금과적립금조정명세서(을) reserve_statement.rows", bool(rs.get("rows"))),
                                    ("소득금액조정합계표 adjustment_summary.add/deduct", bool(adj.get("add") or adj.get("deduct"))),
                                    ("세액조정계산서 tax_return", bool(tr)))
               if not has]
    if len(missing) == 3:
        R.bad.append(("S1", "forms.json 에 세 서식의 숫자가 하나도 없다. 검산할 것이 없으므로 통과로 보지 않는다", 0, 3, -3))
    elif missing:
        R.warn.append(("S1", "옮겨 적지 않은 서식: %s — 이 서식과의 대사는 하지 못했습니다. 해당 서식이 정말 없는지 확인합니다."
                       % ", ".join(missing)))
    cols = ("opening", "decrease", "increase", "closing")
    rows = [{**r, **{c: num(r.get(c)) for c in cols}} for r in rs.get("rows", [])]

    # R1 자적을표 행마다 기초 − 감소 + 증가 = 기말
    for r in rows:
        if None not in (r["opening"], r["decrease"], r["increase"], r["closing"]):
            R.eq("R1", "자적을표 [%s] 기초 − 감소 + 증가 = 기말" % r["name"],
                 r["opening"] - r["decrease"] + r["increase"], r["closing"])
    # R2 열 합계 = 합계 행
    tot = {c: num((rs.get("total") or {}).get(c)) for c in cols}
    for c, lab in zip(cols, ("기초잔액", "감소", "증가", "기말잔액")):
        if rows and tot[c] is not None:
            R.eq("R2", "자적을표 %s 열 합계 = 합계 행" % lab, sum(r[c] or 0 for r in rows), tot[c])

    add = [{**a, "amount": num(a.get("amount"))} for a in adj.get("add", [])]
    ded = [{**a, "amount": num(a.get("amount"))} for a in adj.get("deduct", [])]
    add_t, ded_t = num(adj.get("add_total")), num(adj.get("deduct_total"))
    # A1·A2 합계표 행 합 = 합계
    if add and add_t is not None:
        R.eq("A1", "소득금액조정합계표 익금산입·손금불산입 행 합 = 합계", sum(a["amount"] for a in add), add_t)
    if ded and ded_t is not None:
        R.eq("A2", "소득금액조정합계표 손금산입·익금불산입 행 합 = 합계", sum(a["amount"] for a in ded), ded_t)
    add_v = add_t if add_t is not None else (sum(a["amount"] for a in add) if add else None)
    ded_v = ded_t if ded_t is not None else (sum(a["amount"] for a in ded) if ded else None)
    # X1·X2 합계표 = 세액조정계산서 익금산입·손금산입 란
    R.eq("X1", "합계표 익금산입·손금불산입 합계 = 세액조정계산서 익금산입", add_v, tr.get("add"))
    R.eq("X2", "합계표 손금산입·익금불산입 합계 = 세액조정계산서 손금산입", ded_v, tr.get("deduct"))
    # X3 자적을표 (증가 − 감소) 합계 = 합계표 유보 순합계
    if rows and (add or ded):
        yubo = lambda xs: sum(a["amount"] for a in xs if "유보" in str(a.get("disposition", "")))
        before = len(R.bad)
        inner_ok = not any(b[0] in ("R1", "R2", "A1", "A2") for b in R.bad)
        R.eq("X3", "자적을표 (증가 − 감소) 합계 = 합계표 유보 순합계(가산 유보 − 차감 유보)",
             sum((r["increase"] or 0) - (r["decrease"] or 0) for r in rows), yubo(add) - yubo(ded))
        if len(R.bad) > before and inner_ok:
            # 서식마다의 등식은 맞는데 서식끼리만 어긋나면, 숫자를 잘못 읽은 것보다 합계표를 거치지 않은 변동일 수 있다
            R.warn.append(("X3", "합병·분할 승계나 전기 오류 수정처럼 합계표를 거치지 않는 유보 변동이 있었는지 회사에 확인합니다."))

    # T1~T6 세액조정계산서 안의 등식 (적힌 란만)
    g = tr.get
    if None not in (g("net_income"), g("add"), g("deduct")):
        R.eq("T1", "결산서상 당기순손익 + 익금산입 − 손금산입 = 차가감소득금액",
             g("net_income") + g("add") - g("deduct"), g("adjusted_income"))
    if g("adjusted_income") is not None:
        R.eq("T2", "차가감소득금액 + 기부금한도초과 − 기부금한도초과이월액 손금산입 = 각사업연도소득금액",
             g("adjusted_income") + (g("donation_excess") or 0) - (g("donation_carryover") or 0), g("income"))
    if g("income") is not None:
        R.eq("T3", "각사업연도소득금액 − 이월결손금 − 비과세소득 − 소득공제 = 과세표준",
             g("income") - (g("loss_carryforward") or 0) - (g("nontaxable") or 0) - (g("income_deduction") or 0), g("tax_base"))
    if g("computed_tax") is not None:
        after = g("computed_tax") - (g("credits_min_tax") or 0)
        if g("tax_after_credits") is not None:
            R.eq("T4", "산출세액 − 최저한세 적용대상 공제감면세액 = 차감세액", after, g("tax_after_credits"))
            after = g("tax_after_credits")
        R.eq("T5", "차감세액 − 최저한세 적용제외 공제감면세액 + 가산세 = 가감계",
             after - (g("credits_other") or 0) + (g("penalty_tax") or 0), g("total_tax"))
    if g("total_tax") is not None and g("prepaid_total") is not None:
        R.eq("T6", "가감계 − 기납부세액 + 감면분 추가납부세액 = 차감납부할세액",
             g("total_tax") - g("prepaid_total") + (g("additional_tax") or 0), g("payable"))

    # T7 산출세액 = 과세표준 × 법인세율 (법인세법 제55조). 사업연도가 1년 미만이거나 다른 세율이면 맞지 않을 수 있어 [확인]
    mult = UNITS.get(forms.get("unit", "원"), 1)
    if g("tax_base") is not None and g("computed_tax") is not None and g("tax_base") > 0:
        cands = [(lab, bracket_tax(g("tax_base"), br, mult)) for lab, br in BRACKET_SETS]
        tol = max(1.0, 1000 / mult)             # 과세표준·세액의 천원 미만 절사 차이
        hit = [lab for lab, t in cands if abs(t - g("computed_tax")) <= tol]
        if not hit:           # 맞으면 통과 건수에 넣지 않는다(기존 검산 건수를 그대로 둔다). 안 맞을 때만 알린다
            R.warn.append(("T7", "산출세액 %s 이 과세표준 %s 에 법인세율 구간을 적용한 금액(%s)과 맞지 않습니다 — 과세표준·산출세액을 "
                                 "원본에서 다시 읽고, 사업연도가 1년 미만이거나 다른 세율이 적용되는 법인인지 확인합니다."
                           % (fmt(g("computed_tax")), fmt(g("tax_base")),
                              ", ".join("%s %s" % (lab, fmt(t)) for lab, t in cands))))
    # T8 최저한세: 최저한세 적용대상 공제감면세액을 뺀 세액이 과세표준 × 7%(가장 낮은 최저한세율)보다 작으면 [확인]
    if g("tax_base") is not None and g("computed_tax") is not None and (g("credits_min_tax") or 0) > 0 and g("tax_base") > 0:
        after_min = g("computed_tax") - g("credits_min_tax")
        if after_min < g("tax_base") * MIN_TAX_LOWEST - max(1.0, 1000 / mult):
            R.warn.append(("T8", "최저한세 적용대상 공제감면세액을 뺀 세액 %s 이 과세표준 × 7%% (%s, 조세특례제한법 제132조 제1항의 "
                                 "가장 낮은 최저한세율)보다 작습니다 — 공제감면세액 란을 최저한세 적용대상(121)과 적용제외(123)로 "
                                 "바르게 나눠 읽었는지, 최저한세조정계산서와 맞는지 확인합니다."
                           % (fmt(after_min), fmt(g("tax_base") * MIN_TAX_LOWEST))))

    # P1 옮겨 적은 숫자가 PDF 글자에 있는지
    if pdf:
        pages = pdf_pages(pdf)
        if not has_text(pages):
            R.warn.append(("P1", "PDF에 글자 정보가 없어(스캔 이미지) 원문 대조는 하지 않았습니다. 위의 등식 대조가 확인 수단입니다."))
        else:
            digits = re.sub(r"[^\d]", " ", "\n".join(pages).replace(",", ""))
            found = set(digits.split())
            nums = [v for r in rows for v in (r["opening"], r["decrease"], r["increase"], r["closing"]) if v]
            nums += [a["amount"] for a in add + ded if a["amount"]] + [v for v in tr.values() if v]
            missing = sorted({abs(round(v)) for v in nums if abs(v) >= 1000 and str(abs(round(v))) not in found})
            if missing:
                R.warn.append(("P1", "원문 PDF 글자에서 찾지 못한 숫자 %d개: %s — 원본에서 직접 확인"
                               % (len(missing), ", ".join(format(m, ",") for m in missing[:12]) + (" 외" if len(missing) > 12 else ""))))
            else:
                R.ok.append(("P1", "옮겨 적은 숫자가 모두 원문 PDF 글자에 있음", 0, 0, 0))

    # E1·E2 엔진 입력 JSON과 서식 대조 (단위 환산)
    if engine:
        eng = load_json(engine)
        per = eng["periods"][-1]
        scale = UNITS.get(forms.get("unit", "원"), 1) / UNITS.get(eng["meta"].get("unit", "원"), 1)
        tol = 1 if scale < 1 else 0
        by = {key(r["name"]): r for r in rows}
        seen = set()
        for it in per.get("reserve_items", []):
            if it.get("outside_yubo"):
                continue
            k = key(it["name"])
            if k not in by:
                R.warn.append(("E1", "엔진 입력의 [%s]가 자적을표에 없음 — 이름이 다르면 맞춰 주고, 자적을표 밖 항목이면 outside_yubo: true" % it["name"]))
                continue
            seen.add(k)
            for c, lab in (("opening", "기초"), ("decrease", "감소"), ("increase", "증가")):
                if by[k][c] is not None and it.get(c) is not None:
                    R.eq("E1", "엔진 입력 [%s] %s = 자적을표" % (it["name"], lab), it[c], round(by[k][c] * scale), tol)
        for k, r in by.items():
            if k not in seen:
                R.warn.append(("E1", "자적을표의 [%s]가 엔진 입력 reserve_items에 없음" % r["name"]))
        ta = per.get("tax_adjustments", [])
        ttype = lambda t: re.sub(r"\s", "", unicodedata.normalize("NFC", str(t.get("type", ""))))
        e_add = sum(num(t["amount"]) or 0 for t in ta if ttype(t) in ("익금산입", "손금불산입"))
        e_ded = sum(num(t["amount"]) or 0 for t in ta if ttype(t) in ("손금산입", "익금불산입"))
        corp = sum(a["amount"] or 0 for a in add if income_tax_row(a.get("name")))
        if add_v is not None:
            d = e_add - round(add_v * scale)
            if corp and abs(d + round(corp * scale)) <= tol * max(1, len(ta)):
                R.ok.append(("E2", "엔진 입력 익금산입·손금불산입 합계 = 합계표 − 법인세비용·법인세등·지방소득세 행(세전이익에서 출발하므로 정상)", 0, 0, 0))
            else:
                R.eq("E2", "엔진 입력 익금산입·손금불산입 합계 = 합계표", e_add, round(add_v * scale), tol * max(1, len(ta)))
        corp_ded = sum(a["amount"] or 0 for a in ded if income_tax_row(a.get("name"), add_side=False))
        if ded_v is not None:
            d_ded = e_ded - round(ded_v * scale)
            if corp_ded and abs(d_ded + round(corp_ded * scale)) <= tol * max(1, len(ta)):
                R.ok.append(("E2", "엔진 입력 손금산입·익금불산입 합계 = 합계표 − 법인세수익·환급 행(세전이익에서 출발하므로 정상)", 0, 0, 0))
            else:
                R.eq("E2", "엔진 입력 손금산입·익금불산입 합계 = 합계표", e_ded, round(ded_v * scale), tol * max(1, len(ta)))
    return R


# ── draft: 검산을 통과한 forms.json 에서 엔진 입력의 '옮겨 적기' 부분을 만든다
INCOME_WORDS = ("익금", "수익", "이익", "미수", "평가차익", "환입", "수입", "환급")
EXPENSE_WORDS = ("충당", "한도초과", "비용", "손실", "상각", "부인")


def guess_type(name, side):
    """합계표는 가산(익금산입·손금불산입)과 차감(손금산입·익금불산입) 두 칸뿐이다. 익금/손금은 이름으로 짐작한다.
    엔진 계산에는 가산/차감 방향만 쓰이고, 이 구분은 세무조정 분류표의 표시에만 쓰인다."""
    inc = any(w in name for w in INCOME_WORDS) and not any(w in name for w in EXPENSE_WORDS)
    if side == "add":
        return "익금산입" if inc else "손금불산입"
    return "익금불산입" if inc or "익금불산입" in name else "손금산입"


def base_name(name):
    s = re.sub(r"\((당기|전기)[^)]*\)", "", str(name))
    s = re.sub(r"^(전기|당기)\s*", "", s)
    s = re.sub(r"\s*(추인|발생|증가|감소)$", "", s)
    return key(s)


def draft(forms, unit, standard, year, company=None):
    """판단이 필요 없는 칸만 채운다. 판단 칸은 _todo 목록으로 남긴다."""
    scale = UNITS.get(forms.get("unit", "원"), 1) / UNITS[unit]
    sc = lambda v: (round(v * scale, 3) if v is not None else None)
    rs = forms.get("reserve_statement", {}).get("rows", [])
    adj = forms.get("adjustment_summary", {})
    tr = forms.get("tax_return", {})
    todo = []
    # 같은 이름의 자적을표 행이 둘 이상이면 엔진이 이름으로 잇지 못한다(엔진 오류 I9). 둘째 행부터 번호를 붙인다
    seen_names, out_names = {}, []
    for r in rs:
        nm = str(r["name"])
        seen_names[nm] = seen_names.get(nm, 0) + 1
        out_names.append(nm if seen_names[nm] == 1 else "%s (%d)" % (nm, seen_names[nm]))
    dup_names = [n for n, c in seen_names.items() if c > 1]
    if dup_names:
        todo.append("reserve_items: 자적을표에 같은 이름의 행이 둘 이상 있어 둘째 행부터 ' (2)' 를 붙였다(%s). 내용에 맞는 이름으로 "
                    "바꾸고, 이 이름의 세무조정 행에는 어느 행의 조정인지 reserve_item 을 직접 적는다" % ", ".join(dup_names))
    reserves = {base_name(r["name"]): r["name"] for r in rs if seen_names[str(r["name"])] == 1}

    items, corp = [], 0
    for side in ("add", "deduct"):
        for a in adj.get(side, []):
            nm, amt, disp = a["name"], num(a.get("amount")) or 0, a.get("disposition", "")
            if side == "add" and income_tax_row(nm, add_side=True):
                corp += amt          # 세전이익에서 출발하므로 엔진 입력에서 뺀다
                continue
            if side == "deduct" and income_tax_row(nm, add_side=False):
                corp -= amt          # 차감 쪽 법인세수익·환급도 세전이익 역산에서 차감하고 세무조정에서 뺀다
                continue
            if side == "deduct" and disp == "유보":
                disp = "△유보"
            t = dict(name=nm, type=guess_type(nm, side), disposition=disp, amount=sc(amt))
            if disp in ("유보", "△유보") and any(base_name(nm) == base_name(d) for d in dup_names):
                todo.append(f"tax_adjustments [{nm}]: 같은 이름의 자적을표 행이 둘 이상이라 reserve_item 을 잇지 않았다")
            elif disp in ("유보", "△유보"):
                b = base_name(nm)
                r = reserves.get(b)
                if not r:     # 한쪽 이름이 다른 쪽을 품으면 같은 항목으로 본다 (예: 재고자산평가손실 ↔ 재고자산평가손실 부인)
                    hits = [v for k, v in reserves.items() if len(min(k, b, key=len)) >= 3 and (k in b or b in k)]
                    r = hits[0] if len(hits) == 1 else None
                if r:
                    t["reserve_item"] = r
                else:
                    todo.append(f"tax_adjustments [{nm}]: 자적을표 항목과 이름이 달라 reserve_item 을 잇지 못했다")
            if disp == "기타":
                todo.append(f"tax_adjustments [{nm}]: 소득처분 기타. 자본거래면 equity_item, 손익 영구적 차이면 pl_permanent: true")
            items.append(t)

    reserve_items = []
    dt_rows = []
    for r, out_nm in zip(rs, out_names):
        it = dict(name=out_nm, bs_account=r["name"],
                  opening=sc(num(r.get("opening")) or 0), decrease=sc(num(r.get("decrease")) or 0),
                  increase=sc(num(r.get("increase")) or 0))
        if "이연법인세" in key(r["name"]):
            # 을표에 적힌 이연법인세자산(부채) 자체의 유보: 일시적차이가 아니므로 이연법인세 계산에서 뺀다
            it["exclude"] = True
            dt_rows.append(out_nm)
        reserve_items.append(it)
    if dt_rows:
        todo.append("reserve_items [%s]: 이연법인세자산(부채) 자체의 유보로 보고 exclude: true 를 넣었다(세율을 곱하면 이중 계상). "
                    "일시적차이 항목이 맞으면 exclude 를 지운다" % ", ".join(dt_rows))
    todo.append("reserve_items 전부: bs_account(재무상태표 계정), reversal_schedule(소멸 연도와 근거), "
                "opening_dt·opening_rate(전기 주석). OCI·자본 연결 유보는 equity_link, 이연법인세 비대상은 exclude")
    todo.append("자적을표 밖의 일시적차이(주식기준보상, 신고조정을 누락한 감가상각의제 등)는 reserve_items 에 outside_yubo: true 로 더한다")

    tc = {}
    for k_in, k_out in (("donation_excess", "donation_excess"), ("donation_carryover", "donation_carryover_deduction"),
                        ("loss_carryforward", "nol_used"), ("nontaxable", "nontaxable"),
                        ("income_deduction", "income_deduction"), ("credits_min_tax", "credits_min_tax"),
                        ("credits_other", "credits_other"), ("penalty_tax", "penalty_tax"),
                        ("additional_tax", "additional_tax")):
        v = num(tr.get(k_in))
        if v:
            tc[k_out] = sc(v)
    if num(tr.get("prepaid_total")):
        tc["prepaid"] = {"total": sc(num(tr["prepaid_total"]))}
    todo.append("tax_computation: 법인지방소득세 신고액(local_income_tax, 없으면 자동 계산), 농어촌특별세(rural_special_tax), "
                "토지 등 양도소득·미환류소득 법인세는 이 세 서식에 없다. 별도 신고서에서 넣는다")

    pretax = None
    if num(tr.get("net_income")) is not None:
        pretax = sc(num(tr["net_income"]) + corp)
        todo.append("pretax_income: 결산서 당기순이익 + 합계표의 법인세비용 행으로 계산했다. "
                    "법인세 회계처리 전 가결산 재무제표의 법인세비용차감전순이익과 같은지 확인한다")
    else:
        todo.append("pretax_income: 법인세비용차감전순이익을 넣는다")

    period = dict(label="당기", year=year, pretax_income=pretax, tax_adjustments=items,
                  tax_computation=tc, reserve_items=reserve_items, loss_carryforwards=[], credit_carryforwards=[],
                  equity_items=[], recoverability={"method": "full"})
    if num(tr.get("loss_carryforward")):
        todo.append("loss_carryforwards: 자본금과적립금조정명세서(갑)의 결손금 발생 연도·잔액·만료 연도, 전기말 결손금 이연법인세(nol_opening_dt)")
    todo.append("tax_rates.deferred: 소멸 연도별 세율 또는 예상 과세표준(expected_taxable_income)")
    todo.append("recoverability: 실현가능성 판단 결과(full / manual 미인식 항목 / schedule)")
    return {"_todo": todo,
            "meta": {"company": company or forms.get("company", ""), "standard": standard, "unit": unit},
            "tax_rates": {"deferred": {}},
            "periods": [period]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find"); f.add_argument("pdf")
    t = sub.add_parser("text"); t.add_argument("pdf"); t.add_argument("pages")
    c = sub.add_parser("check"); c.add_argument("forms"); c.add_argument("--pdf"); c.add_argument("--engine")
    d = sub.add_parser("draft", help="검산을 통과한 forms.json 으로 엔진 입력 초안(옮겨 적기 부분)을 만든다")
    d.add_argument("forms"); d.add_argument("--unit", default="천원", choices=list(UNITS))
    d.add_argument("--standard", default="KIFRS", choices=["KIFRS", "KGAAP"])
    d.add_argument("--year", type=int, required=True); d.add_argument("--company"); d.add_argument("-o", "--out", required=True)
    a = ap.parse_args()
    if a.cmd == "find":
        cmd_find(a.pdf)
    elif a.cmd == "text":
        cmd_text(a.pdf, a.pages)
    elif a.cmd == "draft":
        forms = load_json(a.forms)
        r = check(forms)
        if r.bad:
            r.show()
            sys.exit("서식 검산에 불일치가 있어 초안을 만들지 않았다. 원본을 먼저 확인한다.")
        out = draft(forms, a.unit, a.standard, a.year, a.company)
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1)
        p = out["periods"][0]
        print("엔진 입력 초안: %s (세무조정 %d행, 자적을표 %d행). 사람이 채울 곳 %d가지는 _todo 에 있다."
              % (a.out, len(p["tax_adjustments"]), len(p["reserve_items"]), len(out["_todo"])))
    else:
        forms = load_json(a.forms)
        sys.exit(check(forms, a.pdf, a.engine).show())


if __name__ == "__main__":
    main()
