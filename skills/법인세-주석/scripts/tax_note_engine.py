#!/usr/bin/env python3
"""
법인세 주석 엔진 (일반기업회계기준 제22장 / K-IFRS 1012)

입력 JSON(references/input_schema.md 참조)을 받아 다음을 산출한다.
  1. 세무조정 분류 (일시적 / 손익 영구적 / 자본 영구적)
  2. 과세표준 · 당기법인세부담액 (누진세율 + 지방소득세)
  3. 이연법인세 (소멸 스케줄 · 연도별 세율 · 실현가능성 · 자본 귀속)
  4. 기말 통합 분개
  5. 주석 (일반기업: (1)~(5) / K-IFRS: 표 1~6, 표시 기준은 종전 제1001호 또는 제1118호)
  6. 검증 결과

사용법:
  python tax_note_engine.py input.json [-o out_dir]
출력: out_dir/<company>_tax_note.md, out_dir/<company>_tax_result.json
표준 라이브러리만 사용.
"""
import argparse
import json
import math
import os
import re
import sys
import unicodedata
from copy import deepcopy

# ---------------------------------------------------------------------------
# 기본값
# ---------------------------------------------------------------------------
# 법인세법 제55조 제1항 제1호 (법률 제21217호, 2025.12.23. 개정. 2026.1.1. 시행, 부칙 제5조: 시행 이후 개시하는
# 사업연도분부터 적용). 2026-12-12 국가법령정보센터 현행 조문으로 확인
BRACKETS_2026 = [[200_000_000, 0.10], [20_000_000_000, 0.20],
                 [300_000_000_000, 0.22], [None, 0.25]]          # 원 단위
# 같은 항 제2호 (법인세법 제60조의2 제1항 제1호에 해당하는 내국법인): 200억원 이하 20%. 같은 개정·시행일
BRACKETS_2026_ART55_1_2 = [[20_000_000_000, 0.20], [300_000_000_000, 0.22], [None, 0.25]]
# 법인지방소득세 표준세율은 위 구간 세율의 10분의 1 (지방세법 제103조의20 제1항, 법률 제21308호 2025.12.31. 개정,
# 2026.1.1. 시행, 부칙 제11조). 조례에 따른 가감(제2항)은 반영하지 않는다
# 법인 최저한세율 (조세특례제한법 제132조 제1항, 2026-12-12 현행 조문으로 확인. 2025.12.23. 개정분의 부칙 적용례는
# 원문 미확인): 과세표준 100억원 이하 부분 10%, 100억원 초과 1천억원 이하 부분 12%, 1천억원 초과 부분 17%.
# 중소기업 7% (중소기업에 해당하지 않게 된 뒤 유예기간 이후 3년 8%, 그 다음 2년 9%)
MIN_TAX_GENERAL = [[10_000_000_000, 0.10], [100_000_000_000, 0.12], [None, 0.17]]   # 원 단위
MIN_TAX_SME = 0.07
MIN_TAX_KNOWN = (0.07, 0.08, 0.09, 0.10, 0.12, 0.17)
# 이월결손금 공제 한도 (법인세법 제13조 제1항 단서, 현행 조문 확인): 각 사업연도 소득의 80%, 중소기업 등 100%
NOL_LIMIT_GENERAL = 0.8
# 80% 한도를 기본으로 쓰는 첫 사업연도. 개정 법률 부칙의 적용 사업연도는 원문 미확인이라 설정 값으로 둔다.
# meta.nol_limit_general_from_year 로 바꿀 수 있고, 이보다 앞선 사업연도는 경고 T14 와 함께 nol_limit_ratio 입력을 요구한다
NOL_LIMIT_GENERAL_FROM_YEAR = 2023
# 2023.1.1~2025.12.31 에 시작하는 사업연도 (법인세법 제55조, 2022.12 개정). 개정 전 세율표는 원문 미확인
BRACKETS_2023_2025 = [[200_000_000, 0.09], [20_000_000_000, 0.19],
                      [300_000_000_000, 0.21], [None, 0.24]]     # 원 단위
UNIT_KRW = {"원": 1, "천원": 1_000, "백만원": 1_000_000}
ADD_TYPES = {"익금산입", "손금불산입"}
SUB_TYPES = {"손금산입", "익금불산입"}
TEMP_DISP = {"유보", "△유보"}
OUTFLOW_DISP = {"기타사외유출", "상여", "배당", "기타소득"}
KNOWN_DISP = TEMP_DISP | OUTFLOW_DISP | {"기타"}
TOL = 1.0  # 반올림 허용오차 (입력 단위)


def r0(x):
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def fmt(x, dash_zero=True):
    if x is None:
        return ""
    if isinstance(x, str):
        return x
    v = r0(x)
    if v == 0 and dash_zero:
        return "-"
    return f"({abs(v):,})" if v < 0 else f"{v:,}"


def foot_ints(vals, total=None, keep=(), force=False):
    """주석 표 풋팅용 반올림. 칸을 따로 반올림한 합이 반올림한 합계와 다르면, 반올림 오차가 가장 큰 칸부터 1씩 고쳐
    합을 맞춘다(최대잉여법). 이미 맞으면 칸마다 반올림한 값 그대로다. keep 의 칸(예: 당기법인세부담액)과 0 칸은
    다른 칸이 없을 때만 고친다. total 이 칸 합과 1 넘게 다르면(반올림이 아닌 차이) 고치지 않는다(force 면 고친다)."""
    ints = [r0(v) for v in vals]
    if not vals:
        return ints
    raw = sum(vals) if total is None else total
    if not force and abs(sum(vals) - raw) > 1:
        return ints
    diff = r0(raw) - sum(ints)
    if diff == 0:
        return ints
    step = 1 if diff > 0 else -1
    nz = [i for i, v in enumerate(vals) if abs(v) >= 1e-9]
    cand = [i for i in nz if i not in keep] or nz or list(range(len(vals)))
    cand.sort(key=lambda i: (vals[i] - ints[i]) * step, reverse=True)
    k = 0
    while diff:
        ints[cand[k % len(cand)]] += step
        diff -= step
        k += 1
    return ints


def recon_ints(p):
    """유효세율 조정표(K-IFRS 표 2, 일반기업 (3))의 표시 정수. '기타' 행이 반올림 차이를 흡수해
    적용세율에 따른 법인세 + 조정 행 합계 = 법인세비용이 표시 숫자로 맞는다."""
    rows = p.res["recon"]["rows"]
    base, exp = r0(p.res["recon"]["base_tax"]), r0(p.res["alloc"]["expense"])
    ints = {k: r0(v) for k, v in rows}
    if "기타" in ints:
        ints["기타"] = exp - base - sum(v for k, v in ints.items() if k != "기타")
    return base, ints, exp


def josa(word, batchim, plain):
    """끝 글자 받침에 따라 조사를 고른다 (과/와, 은/는, 이/가)."""
    w = str(word).rstrip(" )")
    ch = w[-1:] if w else ""
    if "가" <= ch <= "힣":
        return word + (batchim if (ord(ch) - 0xAC00) % 28 else plain)
    return word + batchim + "(" + plain + ")"


def pct(x):
    if x is None:
        return "-"
    s = f"{x * 100:.2f}%"
    return "0.00%" if s == "-0.00%" else s


def income_tax_row(name, add_side):
    """소득금액조정합계표 행이 법인세비용(수익) 계정의 세무조정인지 이름으로 판정한다.
    가산(익금산입·손금불산입): 법인세비용·법인세등, 법인지방소득세·지방소득세, 농어촌특별세. 세전이익에서 출발하므로 뺀다.
    차감(손금산입·익금불산입): 법인세수익·법인세환급(액), 법인세등·법인세비용(결손 회사가 법인세수익을 법인세등 계정으로
    적은 경우), 지방소득세·농어촌특별세 환급. 빼야 할 수 있어 경고만 한다.
    form_check.py 의 E2 대조와 draft 도 같은 규칙을 쓴다."""
    n = re.sub(r"\s", "", nfc(str(name)))
    local = any(w in n for w in ("지방소득세", "농어촌특별세", "농특세"))
    if add_side:
        return ("법인세" in n and ("비용" in n or "등" in n)) or local
    if "이연법인세" in n:        # 전기 이연법인세자산 유보 추인 행은 법인세비용 계정이 아니다
        return local
    return ("법인세" in n and ("수익" in n or "환급" in n or "비용" in n or "등" in n)) or local


REC_METHODS = ("full", "none", "limited_to_dtl", "schedule", "manual")
# 복합금융상품의 자본요소로 볼 이름 (E4 안내를 낼지 정할 때만 쓴다)
COMPOUND_WORDS = ("전환권", "전환사채", "신주인수권", "교환권", "교환사채", "상환전환", "복합금융", "전환우선")


def recoverability_method(m):
    """실현가능성 방법 표기 정리: 대소문자·공백·하이픈. 모르는 값이면 None."""
    if m is None:
        return "full"
    k = re.sub(r"[\s\-]+", "_", nfc(str(m)).strip().lower())
    return k if k in REC_METHODS else None


# ---------------------------------------------------------------------------
# 입력 정규화: 읽자마자 한 곳에서 표기 차이를 정리한다 (계산 코드는 정리된 값만 본다)
# ---------------------------------------------------------------------------
UNIT_ALIASES = {
    "원": "원", "krw": "원", "won": "원", "₩": "원",
    "천원": "천원", "천": "천원", "krw천": "천원", "천krw": "천원", "krwthousand": "천원", "krwthousands": "천원",
    "thousandkrw": "천원", "thousandsofkrw": "천원", "inthousandsofkrw": "천원", "krw'000": "천원", "krw000": "천원",
    "krwk": "천원",
    "백만원": "백만원", "백만": "백만원", "krw백만": "백만원", "백만krw": "백만원", "krwmillion": "백만원",
    "krwmillions": "백만원", "millionkrw": "백만원", "millionsofkrw": "백만원", "inmillionsofkrw": "백만원",
    "krwmn": "백만원", "mnkrw": "백만원", "krwm": "백만원",
}
STANDARD_ALIASES = {"KGAAP": "KGAAP", "일반기업회계기준": "KGAAP", "일반기업": "KGAAP",
                    "KIFRS": "KIFRS", "IFRS": "KIFRS", "한국채택국제회계기준": "KIFRS"}
ADJ_TYPES = ("익금산입", "손금불산입", "손금산입", "익금불산입")
DISP_ALIASES = {"▲유보": "△유보", "∆유보": "△유보", "Δ유보": "△유보", "-유보": "△유보", "(-)유보": "△유보",
                "유보(-)": "△유보", "유보감소": "△유보", "유보(감소)": "△유보",
                "+유보": "유보", "(+)유보": "유보", "유보발생": "유보", "유보(발생)": "유보", "유보증가": "유보",
                "유보(증가)": "유보"}
# 숫자로 읽을 키. 값이 문자열이면 "1,234" "(1,234)" "△1,234" "24.2%" 를 숫자로 바꾼다
NUM_KEYS = {
    "amount", "pretax_income", "opening", "decrease", "increase", "opening_dt", "opening_rate",
    "opening_difference", "closing_difference", "dividend_exclusion_rate", "rate", "incurred", "used", "expired",
    "rural_special_tax_rate", "nol_opening_dt", "credit_opening_dt", "unrecognized_nol", "unrecognized_credits",
    "unrecognized_nol_opening", "unrecognized_credits_opening", "acquisition_dt", "fx_dt", "sbp_cumulative_cost",
    "sbp_opening_equity_dt", "land_revaluation_unrecognized", "rate_change_effect", "tax_fx_pl", "pretax_change",
    "income_tax_expense", "net_deferred_tax", "flat", "local_ratio", "default", "applied_rate", "subtotal_amount",
    "statutory_rate", "tax_effect", "nci_effect", "expected_taxable_income", "prepaid",
    # tax_computation
    "donation_excess", "donation_carryover_deduction", "nol_used", "nol_limit_ratio", "nontaxable",
    "income_deduction", "credits_min_tax", "credits_other", "penalty_tax", "additional_tax", "land_transfer_tax",
    "unreturned_income_tax", "rural_special_tax", "local_income_tax", "local_credits", "total_tax_override",
    "min_tax_rate", "equity_initial_amount", "net_opening",
}
INT_KEYS = {"year", "year_incurred", "expiry_year", "nol_remeasure_year", "first_1118_year",
            "nol_limit_general_from_year"}
# 값이 {키: 숫자} 인 키
NUM_MAP_KEYS = {"reversal_schedule", "opening_reversal_schedule", "expected_use", "future_taxable_income",
                "unrecognized_temp", "unrecognized_temp_opening", "unrecognized_dt_opening", "by_year"}
# 연도 키를 쓰는 금액 표: "2028~2029" 구간 키는 연도별로 똑같이 나눈다
YEAR_AMOUNT_MAPS = {"reversal_schedule", "opening_reversal_schedule", "expected_use", "future_taxable_income"}
# 비어 있으면(null) 키를 지워 기본값을 쓰게 하는 dict·list 키
CONTAINER_KEYS = {"recoverability", "tax_computation", "prior_year_adjustment", "reported", "mpm",
                  "tax_adjustments", "reserve_items", "loss_carryforwards", "credit_carryforwards", "outside_basis",
                  "equity_items", "unrecognized_other"}
# 1 을 넘으면 퍼센트로 적은 것으로 보고 100 으로 나눈다
RATE_KEYS = {"opening_rate", "rural_special_tax_rate", "dividend_exclusion_rate", "rate", "statutory_rate",
             "nol_limit_ratio", "min_tax_rate"}


def nfc(s):
    return unicodedata.normalize("NFC", s) if isinstance(s, str) else s


def parse_number(v):
    """문자열 숫자를 숫자로. 못 읽으면 ValueError. 이미 숫자면 그대로 둔다(정수·실수 구분 유지)."""
    if v is None or isinstance(v, bool) or isinstance(v, (int, float)):
        return v
    if not isinstance(v, str):
        raise ValueError(v)
    s = unicodedata.normalize("NFKC", v).strip().replace(",", "").replace(" ", "")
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
    per = s.endswith("%")
    if per:
        s = s[:-1]
    if not re.fullmatch(r"\d+(\.\d*)?|\.\d+", s):
        raise ValueError(v)
    x = float(s)
    if per:
        x = x / 100
    elif "." not in s:
        x = int(s)
    return -x if neg else x


def parse_year(v):
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, float) and v == int(v):
        return int(v)
    if isinstance(v, int):
        return v
    m = re.fullmatch(r"\s*(\d{4})\s*년?\s*", unicodedata.normalize("NFKC", str(v)))
    if not m:
        raise ValueError(v)
    return int(m.group(1))


def safe_file_name(name):
    """Windows·macOS 에서 파일 이름에 쓸 수 없는 글자를 '_' 로 바꾼다."""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name.replace(" ", "_")).strip(". ")
    return s or "company"


class InputNormalizer:
    """입력 JSON 의 표기 차이를 정리하고, 바꾼 것은 메시지로 남긴다. 고칠 수 없는 입력은 이유를 적고 멈춘다."""

    def __init__(self):
        self.notes = []          # (level, code, text): 마지막 기간 검증 결과 맨 앞에 붙인다
        self.converted = []      # (경로, 원래 값)
        self.errors = []
        self.renamed = []        # 소득처분·유형 표기 정리
        self.rate_pct = []

    def note(self, code, text, level="정보"):
        self.notes.append((level, code, text))

    def num(self, v, path):
        try:
            x = parse_number(v)
        except ValueError:
            self.errors.append(f"{path} = {v!r}")
            return v
        if isinstance(v, str):
            self.converted.append((path, v))
        return x

    def year(self, v, path):
        try:
            x = parse_year(v)
        except ValueError:
            self.errors.append(f"{path} = {v!r} (연도는 2026 처럼 네 자리)")
            return v
        if isinstance(v, str):
            self.converted.append((path, v))
        return x

    def year_key(self, k, path):
        """연도 키 정리: '2027년' 은 '2027'. 'later'·'이후'는 'later'. 그 밖은 그대로."""
        s = unicodedata.normalize("NFKC", str(k)).strip()
        if s.lower() in ("later", "이후", "그이후", "그 이후"):
            return "later"
        m = re.fullmatch(r"(\d{4})\s*년?", s)
        return m.group(1) if m else s

    def year_map(self, d, path, amounts):
        out = {}
        for k, v in d.items():
            key = self.year_key(k, path)
            m = re.fullmatch(r"(\d{4})\s*년?\s*[~\-–〜]\s*(\d{4})\s*년?", key)
            if m and amounts and v is not None:
                y0, y1 = int(m.group(1)), int(m.group(2))
                if y1 < y0:
                    self.errors.append(f"{path}.{k} (구간 연도 순서)")
                    continue
                n = y1 - y0 + 1
                for y in range(y0, y1 + 1):
                    out[str(y)] = out.get(str(y), 0) + v / n
                self.note("I4", f"{path} 의 구간 키 '{k}' 금액 {fmt(v)}을 {n}개 연도에 똑같이 나눴다"
                                f"(각 {fmt(v / n)}). 연도별 금액이 다르면 연도별로 적는다.", "경고")
                continue
            if m:
                self.errors.append(f"{path}.{k} (구간 키는 쓸 수 없다. 연도별로 적는다)")
                continue
            if key in out and v is not None:
                out[key] += v
            elif v is not None:
                out[key] = v
        return out

    def walk(self, o, path, keep_none=False):
        if isinstance(o, list):
            for i, x in enumerate(o):
                self.walk(x, f"{path}[{i}]", keep_none)
            return
        if not isinstance(o, dict):
            return
        for k in list(o.keys()):
            v = o[k]
            p = f"{path}.{k}" if path else str(k)
            if k in INT_KEYS:
                o[k] = self.year(v, p)
            elif k == "brackets" and isinstance(v, list):
                rows = []
                for i, b in enumerate(v):
                    if not isinstance(b, (list, tuple)) or len(b) != 2:
                        self.errors.append(f"{p}[{i}] = {b!r} ([상한, 세율] 두 칸)")
                        continue
                    rows.append([self.num(b[0], f"{p}[{i}][0]"), self.num(b[1], f"{p}[{i}][1]")])
                o[k] = rows
            elif k in NUM_MAP_KEYS and isinstance(v, dict):
                vals = {kk: self.num(vv, f"{p}.{kk}") for kk, vv in v.items()}
                if k in YEAR_AMOUNT_MAPS or k == "by_year":
                    vals = self.year_map(vals, p, amounts=k in YEAR_AMOUNT_MAPS)
                if k == "future_taxable_income":
                    for kk in vals:
                        if kk != "later" and not re.fullmatch(r"\d{4}", kk):
                            self.errors.append(f"{p}.{kk} (키는 2027 같은 연도 또는 later)")
                o[k] = {kk: vv for kk, vv in vals.items() if vv is not None}
            elif k in NUM_KEYS:
                if isinstance(v, dict):      # prepaid {"interim": ..}, expected_taxable_income {"2027": ..}
                    vals = {kk: self.num(vv, f"{p}.{kk}") for kk, vv in v.items()}
                    if k == "expected_taxable_income":
                        vals = self.year_map(vals, p, amounts=False)
                    o[k] = {kk: vv for kk, vv in vals.items() if vv is not None}
                else:
                    o[k] = self.num(v, p)
                if k in RATE_KEYS and isinstance(o[k], (int, float)) and not isinstance(o[k], bool) and o[k] > 1:
                    self.rate_pct.append((p, o[k]))
                    o[k] = o[k] / 100
            elif isinstance(k, str) and k == "tax_rates" and isinstance(v, dict):
                self.walk(v, p, keep_none=True)
                self.rates_pct(v, p)
            else:
                self.walk(v, p, keep_none)
            if k in o and o[k] is None and not keep_none and (k in NUM_KEYS or k in INT_KEYS or k in CONTAINER_KEYS):
                del o[k]

    def rates_pct(self, tr, p):
        """세율 설정에서 1 을 넘는 세율(24.2 처럼 퍼센트로 적은 값)을 소수로 바꾼다."""
        cur, dt = tr.get("current") or {}, tr.get("deferred") or {}
        cands = [(cur, "flat", f"{p}.current.flat"), (cur, "local_ratio", f"{p}.current.local_ratio"),
                 (dt, "default", f"{p}.deferred.default"), (tr, "applied_rate", f"{p}.applied_rate")]
        for d, k, path in cands:
            v = d.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 1:
                self.rate_pct.append((path, v))
                d[k] = v / 100
        by = dt.get("by_year")
        if isinstance(by, dict):
            for k, v in by.items():
                if isinstance(v, (int, float)) and v > 1:
                    self.rate_pct.append((f"{p}.deferred.by_year.{k}", v))
                    by[k] = v / 100
        for b in cur.get("brackets") or []:
            if isinstance(b, list) and isinstance(b[1], (int, float)) and b[1] > 1:
                self.rate_pct.append((f"{p}.current.brackets", b[1]))
                b[1] = b[1] / 100

    def text(self, s):
        return re.sub(r"\s", "", nfc(str(s)))

    def run(self, data):
        if not isinstance(data, dict):
            raise SystemExit("입력 JSON 의 맨 바깥은 { } 객체여야 한다 (meta, tax_rates, periods).")
        data = self._nfc_all(data)          # 사본을 만들며 문자열·키를 NFC 로 (macOS 에서 붙여 온 한글 대비)
        meta = data.get("meta")
        if not isinstance(meta, dict):
            meta = data["meta"] = {}
        # 단위
        u = meta.get("unit")
        if u is None or str(u).strip() == "":
            meta["unit"] = "원"
            self.note("I3", "meta.unit 이 없어 금액 단위를 '원'으로 보았다. 천원·백만원 단위 자료면 meta.unit 을 넣는다 "
                            "(세율 구간 환산이 달라진다).", "경고")
        else:
            key = re.sub(r"[\s()（）:：]|단위", "", unicodedata.normalize("NFKC", str(u))).lower()
            canon = UNIT_ALIASES.get(key)
            if canon is None:
                raise SystemExit(f"meta.unit '{u}'를 알아보지 못했다. '원', '천원', '백만원' 중 하나로 적는다.")
            if canon != u:
                self.note("I3", f"meta.unit '{u}'를 '{canon}'으로 읽었다.")
            meta["unit"] = canon
        # 기준
        st = meta.get("standard")
        if st is None or str(st).strip() == "":
            meta["standard"] = "KGAAP"
            self.note("I3", "meta.standard 가 없어 일반기업회계기준(KGAAP)으로 작성했다. K-IFRS 회사면 \"KIFRS\" 를 넣는다.", "경고")
        else:
            key = re.sub(r"[\s\-_·.]", "", unicodedata.normalize("NFKC", str(st))).upper()
            canon = STANDARD_ALIASES.get(key)
            if canon is None:
                raise SystemExit(f"meta.standard '{st}'를 알아보지 못했다. 'KGAAP'(일반기업회계기준) 또는 'KIFRS' 로 적는다.")
            if canon != st:
                self.note("I3", f"meta.standard '{st}'를 '{canon}'으로 읽었다.")
            meta["standard"] = canon
        # 기간
        periods = data.get("periods")
        if not isinstance(periods, list) or not periods:
            raise SystemExit("periods 가 비어 있다. 적어도 당기 한 기간(year, pretax_income)을 넣는다.")
        self.walk(data, "")
        for i, pd in enumerate(periods):
            if not isinstance(pd, dict):
                raise SystemExit(f"periods[{i}] 는 {{ }} 객체여야 한다.")
            if "year" not in pd:
                self.errors.append(f"periods[{i}].year (없음)")
            if "pretax_income" not in pd:
                self.errors.append(f"periods[{i}].pretax_income (없음. 법인세비용차감전순이익)")
            for j, a in enumerate(pd.get("tax_adjustments", [])):
                self._adjustment(a, f"periods[{i}].tax_adjustments[{j}]")
            rec = pd.get("recoverability")
            if isinstance(rec, dict) and isinstance(rec.get("method"), str):
                rec["method"] = rec["method"].strip()
            # 같은 이름의 유보 항목: 전기 이월·미인식 지정·자본 연결을 이름으로 찾으므로 뒤 행이 앞 행을 덮는다
            seen, dup = set(), []
            for r in list(pd.get("reserve_items") or []) + list(pd.get("outside_basis") or []):
                nm = r.get("name") if isinstance(r, dict) else None
                if nm in seen and nm not in dup:
                    dup.append(nm)
                seen.add(nm)
            if dup:
                self.note("I9", f"periods[{i}] 의 reserve_items·outside_basis 에 같은 이름이 두 번 이상 있다: "
                                + ", ".join(f"'{n}'" for n in dup[:8]) + (" 외" if len(dup) > 8 else "") +
                                ". 엔진은 항목을 이름으로 잇기 때문에 기초 이연법인세·미인식 금액이 뒤 행 값으로 덮인다. "
                                "'퇴직급여충당부채(DB)'·'퇴직급여충당부채(DC 미지급)'처럼 이름을 구분해 다시 돌린다. "
                                "이 결과를 쓰지 않는다.", "오류")
            um = UNIT_KRW[meta["unit"]]
            pt = pd.get("pretax_income")
            if um > 1 and isinstance(pt, (int, float)) and not isinstance(pt, bool) and abs(pt) * um >= 1e13:
                self.note("I11", f"periods[{i}].pretax_income {fmt(pt)}{meta['unit']}은 원으로 10조원을 넘는다. 원 단위 금액을 "
                                 f"meta.unit '{meta['unit']}'로 적은 것이 아닌지 확인한다(세율 구간 적용이 달라진다).", "경고")
        todo = data.get("_todo")
        if isinstance(todo, list) and todo:
            self.note("I10", f"입력에 _todo {len(todo)}건이 남아 있다(form_check.py draft 초안). 판단이 필요한 칸을 채우지 않은 "
                             "초안으로 계산한 결과이므로 쓰지 않는다. 칸을 채운 뒤 _todo 를 지우고 다시 돌린다. 첫 항목: "
                             + str(todo[0])[:80], "오류")
        if self.errors:
            raise SystemExit("숫자·연도로 읽을 수 없는 입력이 있다. 고친 뒤 다시 돌린다.\n  - " +
                             "\n  - ".join(self.errors[:20]) + ("\n  - …" if len(self.errors) > 20 else ""))
        if self.converted:
            ex = ", ".join(f"{p} {v!r}" for p, v in self.converted[:3])
            self.note("I2", f"문자열로 적은 숫자 {len(self.converted)}곳을 숫자로 읽었다 (예: {ex}).")
        if self.rate_pct:
            ex = ", ".join(f"{p} {v}" for p, v in self.rate_pct[:3])
            self.note("I5", f"1 을 넘는 세율 {len(self.rate_pct)}곳을 퍼센트로 보고 100 으로 나눴다 (예: {ex}). "
                            "세율은 0.242 처럼 소수로 적는다.", "경고")
        if self.renamed:
            ex = ", ".join(f"'{a}'를 '{b}'로" for a, b in list(dict.fromkeys(self.renamed))[:4])
            self.note("I6", f"세무조정 유형·소득처분 표기를 정리했다: {ex}.")
        return data

    def _nfc_all(self, o):
        if isinstance(o, list):
            return [self._nfc_all(x) for x in o]
        if isinstance(o, dict):
            return {nfc(k): self._nfc_all(v) for k, v in o.items()}
        return nfc(o)

    def _adjustment(self, a, path):
        if not isinstance(a, dict):
            self.errors.append(f"{path} = {a!r} (세무조정 한 행은 {{ }} 객체)")
            return
        t = a.get("type")
        tt = self.text(t) if t is not None else ""
        if tt not in ADJ_TYPES:
            self.errors.append(f"{path}.type = {t!r} (익금산입·손금불산입·손금산입·익금불산입 중 하나)")
        elif tt != t:
            self.renamed.append((t, tt))
            a["type"] = tt
        d = a.get("disposition")
        if d is None:
            a["disposition"] = ""
        elif isinstance(d, str):
            dd = self.text(d)
            dd = DISP_ALIASES.get(dd, dd)
            if dd != d:
                self.renamed.append((d, dd))
                a["disposition"] = dd
        if "amount" not in a:
            a["amount"] = 0
            self.note("I7", f"{path} ('{a.get('name', '')}') 금액이 비어 있어 0 으로 보았다.", "경고")
        if "name" not in a:
            a["name"] = f"(이름 없음 {path})"


def read_input(path):
    """UTF-8(BOM 포함)으로 읽고, 안 되면 cp949(메모장 ANSI 저장)로 읽는다."""
    raw = open(path, "rb").read()
    notes = []
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("cp949")
        except UnicodeDecodeError:
            raise SystemExit(f"입력 파일 {path} 을 UTF-8 로도 cp949(ANSI)로도 읽지 못했다. UTF-8 로 다시 저장한다.")
        notes.append(("정보", "I1", "입력 파일이 UTF-8 이 아니어서 cp949(ANSI)로 읽었다. 한글이 깨져 보이면 UTF-8 로 다시 저장한다."))
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise SystemExit(f"입력 JSON 형식 오류: {e.msg} ({e.lineno}행 {e.colno}열). 쉼표·따옴표·괄호를 확인한다.")
    return data, notes


# ---------------------------------------------------------------------------
# 세율
# ---------------------------------------------------------------------------
class Rates:
    def __init__(self, cfg, unit_mult, fiscal_year):
        cfg = cfg or {}
        self.fy = fiscal_year
        self.unit_mult = unit_mult
        self.notes = []                                   # (level, code, text): 기간 검증 결과로 옮긴다
        self.fallback_keys = []                           # 측정세율이 없어 최고 한계세율을 쓴 연도 키
        self.eti_fallback = {}                            # expected_taxable_income 에 없는 연도 키 -> 대신 쓴 연도
        cur = cfg.get("current") or {}
        self.flat = cur.get("flat")                       # 지방세 포함 단일세율
        br = cur.get("brackets")
        if br is None and cur.get("art55_1_2") and int(fiscal_year) >= 2026:
            br = BRACKETS_2026_ART55_1_2
            if self.flat is None:
                self.notes.append(("정보", "T11", "tax_rates.current.art55_1_2 지정: 법인세법 제55조 제1항 제2호 구간"
                                                 "(200억원 이하 20%, 3,000억원 이하 22%, 초과 25%)을 썼다. 같은 법 제60조의2 "
                                                 "제1항 제1호에 해당하는 법인인지 확인한다."))
        elif br is None:
            if cur.get("art55_1_2"):
                self.notes.append(("경고", "T11", "tax_rates.current.art55_1_2 는 2026 이후 사업연도에만 기본 구간이 있다. "
                                                 "그 전 사업연도는 brackets 에 그 해 구간을 직접 넣는다. 일반 구간으로 계산했다."))
            if 2023 <= int(fiscal_year) <= 2025:
                br = BRACKETS_2023_2025
                if self.flat is None:
                    self.notes.append(("정보", "T11", f"{fiscal_year} 사업연도: 세율 구간 입력이 없어 2023~2025 사업연도 구간"
                                                     "(2억 9%, 200억 19%, 3,000억 21%, 초과 24%, 법인세법 제55조)을 썼다."))
            else:
                br = BRACKETS_2026
                if self.flat is None and int(fiscal_year) < 2023:
                    self.notes.append(("경고", "T11", f"{fiscal_year} 사업연도 세율 구간은 엔진 기본값에 없다(2023 이후만). "
                                                     "2026 구간을 썼으므로 tax_rates.current.brackets 에 그 해 구간을 넣는다."))
                elif self.flat is None and int(fiscal_year) >= 2028:
                    # 2027 사업연도까지는 책의 예제 범위다. 그 뒤는 개정 여부를 확인하도록 알린다
                    self.notes.append(("정보", "T11", f"{fiscal_year} 사업연도: 세율 구간 입력이 없어 2026 사업연도 구간(법인세법 제55조 "
                                                     "제1항, 2025.12.23. 개정)을 썼다. 그 뒤 개정이 있었는지 해당 사업연도 법령으로 확인한다."))
        elif self.flat is None and br:
            first = br[0][0]
            if unit_mult > 1 and first is not None and first < 1_000_000:
                self.notes.append(("경고", "T9", f"세율 구간 첫 상한 {first:,}이 원 단위로 보기에 너무 작다. 구간 상한은 입력 단위가 "
                                                "아니라 원 단위로 적는다(예: 2억원 = 200000000)."))
            if br[-1][0] is not None:
                self.notes.append(("경고", "T10", f"세율 구간 마지막 상한 {br[-1][0]:,}원을 넘는 과세표준에는 세금을 계산하지 않는다. "
                                                 "마지막 구간을 [null, 세율] 로 넣는다."))
        self.brackets = [[None if u is None else u / unit_mult, r] for u, r in br]
        lt = cur.get("local_tax")
        lt = str(lt).strip().lower() if lt is not None else None
        if lt not in (None, "auto", "none"):
            self.notes.append(("경고", "T8", f"local_tax '{cur.get('local_tax')}'를 알아보지 못해 지방소득세를 자동 계산하지 않았다. "
                                            "'auto' 또는 'none' 으로 적는다."))
            lt = "none"
        if self.flat is not None and lt == "auto":
            self.notes.append(("경고", "T8", "단일세율(flat)은 지방소득세를 포함한 세율이라 local_tax 'auto' 를 무시했다 "
                                            "(지방소득세를 두 번 더하지 않음). 국세만의 세율이면 brackets 로 넣는다."))
            lt = "none"
        self.local_mode = lt or ("auto" if self.flat is None else "none")
        lr = cur.get("local_ratio")
        self.local_ratio = 0.1 if lr is None else lr
        dt = cfg.get("deferred") or {}
        self.dt_by_year = {str(k): v for k, v in (dt.get("by_year") or {}).items()}
        self.dt_default = dt.get("default")
        self.dt_expected_income = dt.get("expected_taxable_income")  # 평균세율 계산용
        if isinstance(self.dt_expected_income, dict) and not self.dt_expected_income:
            self.dt_expected_income = None
        self.applied_rate = cfg.get("applied_rate")        # 주석 2 적용세율 (지정 시)
        # 직접 준 측정세율이 법정 구간에서 나올 수 없는 값인지 본다 (단일세율 flat 을 쓰는 해외 법인 등은 보지 않는다)
        if self.flat is None:
            m = 1 + (self.local_ratio if self.local_mode == "auto" else 0)
            lo = min(0.09, min(r for _, r in self.brackets))                 # 엔진이 아는 가장 낮은 구간 세율(지방소득세 제외)
            hi = max(0.25 * 1.1, max(r for _, r in self.brackets) * m)
            odd = [(k, v) for k, v in list(self.dt_by_year.items()) + [("default", self.dt_default)]
                   if isinstance(v, (int, float)) and not isinstance(v, bool) and (v < lo - 1e-9 or v > hi + 1e-9)]
            if odd:
                self.notes.append(("경고", "T13", "이연법인세 측정세율 " + ", ".join(f"{k} {pct(v)}" for k, v in odd) +
                                   f"이 법정 세율 구간에서 나올 수 있는 범위({pct(lo)}~{pct(hi)}, 지방소득세 포함 상한)를 벗어난다. "
                                   "세율 입력을 확인한다. 해외 법인처럼 단일세율이면 tax_rates.current.flat 을 쓴다. 입력대로 계산했다."))

    def progressive(self, base, ratio=1.0):
        if base <= 0:
            return 0.0
        tax, lower = 0.0, 0.0
        for upper, rate in self.brackets:
            top = base if upper is None else min(base, upper)
            if top > lower:
                tax += (top - lower) * rate * ratio
            if upper is None or base <= upper:
                break
            lower = upper
        return tax

    def national(self, base):
        return base * self.flat if self.flat is not None else self.progressive(base)

    def local(self, base):
        if self.local_mode == "auto":
            return self.progressive(base, self.local_ratio)
        return 0.0

    def combined_avg(self, base):
        if base <= 0:
            return self.marginal(0)
        return (self.national(base) + self.local(base)) / base

    def marginal(self, base):
        if self.flat is not None:
            return self.flat
        m = 1 + (self.local_ratio if self.local_mode == "auto" else 0)
        for upper, rate in self.brackets:
            if upper is None or base <= upper:
                return rate * m
        return self.brackets[-1][1] * m

    def dt_rate(self, year_key):
        """소멸 연도의 예상 세율 (지방세 포함)."""
        k = str(year_key)
        if k in self.dt_by_year:
            return self.dt_by_year[k]
        if self.dt_default is not None:
            return self.dt_default
        if self.dt_expected_income is not None:
            inc = self.dt_expected_income
            if isinstance(inc, dict):
                v = inc.get(k, inc.get("default"))
                if v is None:
                    # default 가 없으면 마지막 연도의 예상 과세표준을 쓴다 (검증 결과 T7)
                    yrs = sorted(x for x in inc if re.fullmatch(r"\d{4}", str(x)))
                    if yrs:
                        v = inc[yrs[-1]]
                        self.eti_fallback.setdefault(k, yrs[-1])
                inc = v
            if inc is not None:
                # 예상 과세표준의 평균세율은 소수 넷째 자리(% 둘째 자리)로 반올림해 쓴다 (by_year·default 와 같은 정밀도)
                return round(self.combined_avg(inc), 4)
        if k not in self.fallback_keys:
            self.fallback_keys.append(k)
        return self.marginal(float("inf"))


# ---------------------------------------------------------------------------
# 한 회계기간 계산
# ---------------------------------------------------------------------------
class Period:
    def __init__(self, data, meta, rates, prior=None):
        self.d = data
        self.meta = meta
        self.R = rates
        self.prior = prior
        self.fy = data["year"]
        self.msgs = list(rates.notes)      # (level, code, text). 세율 설정에서 나온 메시지가 먼저
        self.res = {}

    def warn(self, code, text, level="경고"):
        self.msgs.append((level, code, text))

    # ---------------- 1. 세무조정 분류 ----------------
    def _split_initial_recognition(self, adjustments):
        """복합금융상품(equity_initial_only)의 최초 인식 세무조정을 자본항목에 묶는다.

        발행 연도에는 자본요소의 익금산입(기타)과 짝인 △유보 손금산입이 함께 있다. 둘을 같은 자본항목으로 묶어야
        with-and-without 이 둘을 함께 빼고, 자본 귀속 당기법인세가 0 이 된다. 묶지 않으면 익금산입(기타)만 자본으로 보여
        당기법인세가 자본에 배분되고, allocate() 의 최초 인식분 이연법인세와 겹쳐 자본 귀속 세효과가 두 번 잡힌다.
        묶는 금액은 equity_initial_amount 까지다. 같은 방향 조정이 그보다 크면 넘는 부분은 손익 조정으로 남긴다.
        """
        left = {}
        for r in self.d.get("reserve_items", []):
            amt = float(r.get("equity_initial_amount", 0) or 0)
            if r.get("equity_link") and r.get("equity_initial_only") and abs(amt) > TOL:
                left[r["name"]] = [r["equity_link"], amt]
        if not left:
            return list(adjustments)
        out = []
        for a in adjustments:
            key = a.get("reserve_item", a["name"])
            t = a.get("type")
            if key not in left or a.get("equity_item") or a.get("disposition") not in TEMP_DISP \
                    or t not in ADD_TYPES | SUB_TYPES:
                out.append(a)
                continue
            link, rem = left[key]
            amt = float(a["amount"])
            signed = (1 if t in ADD_TYPES else -1) * amt
            if amt <= 0 or abs(rem) <= TOL or signed * rem <= 0:
                out.append(a)
                continue
            take = min(amt, abs(rem))
            left[key][1] = rem - (take if rem > 0 else -take)
            out.append(dict(a, amount=take, equity_item=link, equity_initial_part=True))
            if amt - take > TOL:
                out.append(dict(a, amount=amt - take))
        for name, (link, rem) in left.items():
            if abs(rem) > TOL:
                self.warn("E8", f"'{name}' equity_initial_amount 중 {fmt(rem)}에 맞는 같은 방향 유보 세무조정을 찾지 못했다. "
                                "최초 인식분 세무조정(전환권조정 손금산입·△유보 등)에 reserve_item: \"" + name + "\" 을 넣는다. "
                                "이대로면 자본요소 쪽 당기법인세가 자본에 배분돼 자본 귀속 세효과가 겹칠 수 있다. 입력대로 계산했다.")
        return out

    def classify(self):
        adds, subs = 0.0, 0.0
        temp, perm_pl, perm_eq, excluded = [], [], [], []
        links = {r["name"]: r["equity_link"] for r in self.d.get("reserve_items", [])
                 if r.get("equity_link") and not r.get("equity_initial_only")}
        for a in self._split_initial_recognition(self.d.get("tax_adjustments", [])):
            if a.get("disposition") in TEMP_DISP and not a.get("equity_item") and a.get("reserve_item", a["name"]) in links:
                a = dict(a, equity_item=links[a.get("reserve_item", a["name"])])
            t, disp, amt = a["type"], a.get("disposition") or "", float(a["amount"])
            if t not in ADD_TYPES | SUB_TYPES:
                raise ValueError(f"세무조정 유형 오류: {a}")
            sign = 1 if t in ADD_TYPES else -1
            name = a["name"]
            if sign > 0 and income_tax_row(name, add_side=True) and not a.get("force_include"):
                excluded.append(a)
                self.warn("C1", f"'{name}' 손금불산입은 세전이익에서 출발하므로 제외함 (결산서 당기순이익에서 출발하는 경우 해당).", "정보")
                if "외국" in name:
                    self.warn("C3", f"'{name}': 외국법인세가 법인세비용에 들어 있지 않으면(판매비와관리비 등) 제외하면 안 된다. "
                                    "그 경우 force_include: true 를 넣는다.")
                continue
            if sign < 0 and income_tax_row(name, add_side=False) and not a.get("force_include"):
                self.warn("C3", f"'{name}' {t}은 법인세비용(수익) 계정의 세무조정으로 보인다. 세전이익에서 출발하면 "
                                "법인세비용에 들어 있는 금액은 입력에서 뺀다. 법인세비용과 무관하면 force_include: true 를 넣는다. "
                                "입력대로 계산했다.")
            if amt < 0:
                self.warn("C4", f"'{name}' 금액이 음수({fmt(amt)})다. 가산·차감 방향은 type 이 정하므로 금액은 양수로 적는다. "
                                "입력대로 계산했다.")
            if disp not in KNOWN_DISP:
                self.warn("C5", (f"'{name}' 소득처분이 비어 있어" if not disp else f"'{name}' 소득처분 '{disp}'를 알아보지 못해")
                          + " 영구적 차이로 처리했다. 유보·△유보·기타사외유출·상여·배당·기타소득·기타 중 하나로 적는다.")
            if sign > 0:
                adds += amt
            else:
                subs += amt
            item = dict(a, signed=sign * amt)
            if disp in TEMP_DISP:
                temp.append(item)
            elif a.get("equity_item"):
                perm_eq.append(item)
            else:
                if disp == "기타" and not a.get("pl_permanent"):
                    self.warn("C2", f"'{name}' 소득처분 '기타'인데 equity_item 지정이 없음: 손익 영구적 차이로 처리. 자본거래(자기주식처분손익, OCI 등)면 equity_item을 지정할 것.")
                perm_pl.append(item)
        self.res["adj"] = dict(adds=adds, subs=subs, temp=temp, perm_pl=perm_pl,
                               perm_eq=perm_eq, excluded=excluded)

    # ---------------- 2. 과세표준·세액 ----------------
    def _tax_for(self, income_before_nol, tc):
        """각사업연도소득: (과세표준, 국세, 지방세, 결손금 사용액, 당기 결손금)."""
        nol_avail = self.nol_available_opening()
        loss = 0.0
        if income_before_nol < 0:
            loss = -income_before_nol
            base, nol_used = 0.0, 0.0
        else:
            if tc.get("nol_used") is not None:
                nol_used = float(tc["nol_used"])
            else:
                # 중소기업 등 100%, 일반법인 80% (법인세법 제13조 제1항 단서). meta.sme 가 false 면 80% 를 기본으로 쓴다
                limit_ratio = tc.get("nol_limit_ratio")
                if limit_ratio is None:
                    limit_ratio = self.nol_default_ratio()
                nol_used = min(nol_avail, income_before_nol * limit_ratio)
            base = max(0.0, income_before_nol - nol_used - tc.get("nontaxable", 0) - tc.get("income_deduction", 0))
        nat = self.R.national(base)
        nat_after = nat - tc.get("credits_min_tax", 0) - tc.get("credits_other", 0) \
            + tc.get("penalty_tax", 0) + tc.get("additional_tax", 0)
        nat_after = max(nat_after, 0.0) if not tc.get("allow_negative") else nat_after
        if tc.get("local_income_tax") is not None:
            loc = float(tc["local_income_tax"])
        else:
            loc = max(0.0, self.R.local(base) - tc.get("local_credits", 0))
        return dict(base=base, national=nat, national_after=nat_after, local=loc,
                    nol_used=nol_used, loss=loss)

    def _check_min_tax(self, main, tc):
        """최저한세(조세특례제한법 제132조 제1항) 점검. 엔진은 최저한세를 계산하지 않고 credits_min_tax 를 그대로 쓰므로,
        입력한 공제감면세액이 최저한세를 넘겨 공제됐는지와 최저한세율이 회사 구분(meta.sme)과 맞는지를 경고로만 알린다.
        세율은 2026-12-12 현행 조문 기준이며 2025.12.23. 개정분의 부칙 적용례는 원문 미확인이다.
        비교 기준은 결손금·비과세·소득공제를 뺀 뒤의 과세표준(base)이다. 법령의 기준(감면 등을 받기 전 과세표준, 원문 미확인)보다
        작을 수 있어 최저한세를 작게 보는 근사다. 거짓 경고는 없고 놓칠 수는 있다."""
        cm = float(tc.get("credits_min_tax", 0) or 0)
        co = float(tc.get("credits_other", 0) or 0)
        nat, base = main["national"], main["base"]
        add = tc.get("penalty_tax", 0) + tc.get("additional_tax", 0)
        if cm + co > nat + add + TOL and not tc.get("allow_negative"):
            self.warn("M3", f"공제감면세액 합계 {fmt(cm + co)}이 산출세액 {fmt(nat)}(가산세 등 포함 {fmt(nat + add)})보다 커서 "
                            "차감 후 세액을 0으로 잘랐다. credits_min_tax·credits_other 에는 당기에 실제로 공제한 금액만 넣고, "
                            "공제하지 못한 금액은 credit_carryforwards 로 이월한다.")
        mr, sme = tc.get("min_tax_rate"), self.meta.get("sme")
        if mr is not None:
            mr = float(mr)
            if not any(abs(mr - k) < 1e-9 for k in MIN_TAX_KNOWN):
                self.warn("M2", f"min_tax_rate {pct(mr)}는 조세특례제한법 제132조 제1항의 최저한세율(7·8·9·10·12·17%)에 없다. "
                                "입력을 확인한다.")
            elif sme is False and abs(mr - MIN_TAX_SME) < 1e-9:
                self.warn("M2", "meta.sme 가 false(중소기업 아님)인데 min_tax_rate 가 중소기업 최저한세율 7%다. 일반법인은 과세표준 "
                                "100억원 이하 부분 10%, 1천억원 이하 부분 12%, 초과 부분 17%이고, 중소기업에 해당하지 않게 된 뒤 일정 "
                                "기간은 8%·9%다(조세특례제한법 제132조 제1항). 세액조정계산서·최저한세조정계산서와 대조한다.")
            elif sme is True and mr > MIN_TAX_SME + 1e-9:
                self.warn("M2", f"meta.sme 가 true(중소기업)인데 min_tax_rate 가 {pct(mr)}다. 중소기업 최저한세율은 7%다"
                                "(조세특례제한법 제132조 제1항). 회사 구분과 세율 중 어느 쪽이 맞는지 확인한다.")
        if cm <= 0 or self.R.flat is not None or base <= 0:
            return
        um = self.R.unit_mult
        if mr is not None:
            floor, how = base * mr, f"min_tax_rate {pct(mr)}"
        elif sme is False:
            floor, lower = 0.0, 0.0
            for upper, rate in MIN_TAX_GENERAL:
                top = base if upper is None else min(base, upper / um)
                if top > lower:
                    floor += (top - lower) * rate
                if upper is None or base <= upper / um:
                    break
                lower = upper / um
            how = "일반법인 구간 세율(100억원 이하 10%, 1천억원 이하 12%, 초과 17%)"
        elif sme is True:
            floor, how = base * MIN_TAX_SME, "중소기업 7%"
        else:
            floor, how = base * MIN_TAX_SME, "meta.sme 가 없어 가장 낮은 중소기업 7%"
        after = nat - cm
        if after < floor - max(TOL, abs(floor) * 0.0005):
            self.warn("M1", f"최저한세 적용대상 공제감면세액 {fmt(cm)}을 뺀 세액 {fmt(after)}이 최저한세 {fmt(floor)}"
                            f"(과세표준 {fmt(base)} × {how}, 조세특례제한법 제132조 제1항)보다 작다. credits_min_tax 에는 최저한세를 "
                            "반영한 뒤 실제로 공제한 금액을 넣는다. 회사 구분은 meta.sme, 세율은 tax_computation.min_tax_rate 로 "
                            "지정할 수 있다. 비교 기준은 결손금 등을 뺀 뒤의 과세표준이라 감면 전 과세표준 기준보다 최저한세를 작게 "
                            "보는 근사다. 입력대로 계산했다.")

    def nol_limit_from_year(self):
        return int(self.meta.get("nol_limit_general_from_year", NOL_LIMIT_GENERAL_FROM_YEAR))

    def nol_default_ratio(self):
        """nol_limit_ratio 가 없을 때의 이월결손금 공제 한도율. meta.sme 가 false 면 80%, 그 밖은 100%.
        80% 를 쓰는 사업연도 조건(NOL_LIMIT_GENERAL_FROM_YEAR)은 원문 미확인 설정 값이다. 앞선 사업연도도 80% 로 계산하고
        경고 T14 를 낸다."""
        return NOL_LIMIT_GENERAL if self.meta.get("sme") is False else 1.0

    def nol_available_opening(self):
        tot = 0.0
        for n in self.d.get("loss_carryforwards", []):
            if (n.get("expiry_year") or 9999) >= self.fy:
                tot += n.get("opening", 0)
        return tot

    def compute_current(self):
        adj = self.res["adj"]
        tc = self.d.get("tax_computation", {})
        pretax = float(self.d["pretax_income"])
        net_adj = adj["adds"] - adj["subs"]
        income = pretax + net_adj + tc.get("donation_excess", 0) - tc.get("donation_carryover_deduction", 0)
        main = self._tax_for(income, tc)
        if tc.get("nol_used") is not None and main["nol_used"] > self.nol_available_opening() + TOL:
            self.warn("N2", f"이월결손금 공제액 nol_used {fmt(main['nol_used'])}이 공제 가능한 기초 결손금 "
                            f"{fmt(self.nol_available_opening())}보다 크다. loss_carryforwards 의 기초 잔액·만료 연도와 "
                            "세액조정계산서의 이월결손금 공제액을 대조한다.")
        if self.meta.get("consolidated") and tc.get("total_tax_override") is None:
            self.warn("T12", "연결재무제표인데 total_tax_override 가 없어 연결 세전이익에 세율을 적용해 당기법인세를 계산했다. "
                             "연결 당기법인세는 법인별 신고 세액의 합계를 total_tax_override 로 넣는다.")
        if main["nol_used"] and tc.get("nol_used") is None and "nol_limit_ratio" not in tc and self.meta.get("sme") is False \
                and self.fy < self.nol_limit_from_year():
            self.warn("T14", f"{self.fy} 사업연도는 엔진이 일반법인 80% 한도를 기본으로 쓰는 사업연도({self.nol_limit_from_year()} 이후, "
                             "개정 법률 부칙의 적용 사업연도는 원문 미확인)보다 앞선다. 80% 로 계산했다. 그 사업연도의 한도율을 "
                             "확인해 nol_limit_ratio 로 넣거나, 세액조정계산서의 이월결손금 공제액을 nol_used 로 넣는다. "
                             "기준 연도가 다르면 meta.nol_limit_general_from_year 로 바꾼다.")
        if main["nol_used"] and tc.get("nol_used") is None and "nol_limit_ratio" not in tc and self.meta.get("sme") is False:
            self.warn("T5", f"이월결손금 공제 한도율(nol_limit_ratio) 입력이 없고 meta.sme 가 false 라 각 사업연도 소득의 80% 한도"
                            f"(법인세법 제13조 제1항 단서)로 {fmt(main['nol_used'])}을 공제했다. 회생계획 이행 중인 법인 등 100% 대상이면 "
                            "nol_limit_ratio: 1.0 을 넣거나, 세액조정계산서의 이월결손금 공제액을 nol_used 로 넣는다.", "정보")
        elif main["nol_used"] and tc.get("nol_used") is None and "nol_limit_ratio" not in tc:
            self.warn("T5", f"이월결손금 공제 한도율(nol_limit_ratio) 입력이 없어 각 사업연도 소득의 100%(중소기업 등) 한도로 "
                            f"{fmt(main['nol_used'])}을 공제했다. 일반법인은 80%(법인세법 제13조 제1항)이므로 0.8 을 넣거나, "
                            "세액조정계산서의 이월결손금 공제액을 nol_used 로 넣는다.")
        self._check_min_tax(main, tc)
        extras =tc.get("land_transfer_tax", 0) + tc.get("unreturned_income_tax", 0) + tc.get("rural_special_tax", 0)
        computed_total = main["national_after"] + main["local"] + extras
        total = computed_total
        if tc.get("total_tax_override") is not None:
            total = float(tc["total_tax_override"])
            if abs(total - computed_total) > max(TOL, abs(total) * 0.001):
                self.warn("T1", f"입력한 총부담세액 {fmt(total)} ≠ 엔진 계산 {fmt(computed_total)} (차이 {fmt(total - computed_total)}). 세액공제·최저한세·지방세 입력을 확인. 입력값을 사용함.")
        prepaid = sum(tc.get("prepaid", {}).values()) if isinstance(tc.get("prepaid"), dict) else tc.get("prepaid", 0)
        pya = self.d.get("prior_year_adjustment", {}) or {}
        pya_amt = float(pya.get("amount", 0))
        if pya_amt and pya.get("cause") == "temporary":
            self.warn("T2", "전기 추납·환급의 원인이 유보(일시적차이)면 이연법인세 재측정이 필요 (질의회신 01-061). 해당 유보 잔액이 자적을표에 반영됐는지 확인.")

        # 자본 귀속 당기법인세 (with-and-without)
        # 자본거래 세무조정 + 같은 자본항목에 연결된 유보 조정(예: FVOCI 익금산입 기타 ↔ 익금불산입 △유보)을 함께 제거
        eq_current = {}
        eq_nol_extra = 0.0
        eq_cr_extra = 0.0
        by_item = {}
        eq_adjs = adj["perm_eq"] + [a for a in adj["temp"] if a.get("equity_item")]
        flag_61a = bool(self.d.get("allocate_equity_nol_61a") or self.meta.get("allocate_equity_nol_61a"))
        if adj["perm_eq"]:
            base_total = main["national_after"] + main["local"]

            for a in eq_adjs:
                by_item.setdefault(a["equity_item"], 0.0)
                by_item[a["equity_item"]] += a["signed"]
            eq_sum = sum(by_item.values())

            def without(delta):
                tc_wo = dict(tc)
                if tc.get("nol_used") is not None:
                    inc_wo = income - delta
                    if inc_wo <= 0:
                        tc_wo["nol_used"] = 0.0
                    elif income > 0 and inc_wo < income:
                        ratio_wo = tc.get("nol_limit_ratio")
                        if ratio_wo is None:
                            if self.meta.get("sme") is False:
                                ratio_wo = self.nol_default_ratio()
                            elif float(tc["nol_used"]) < income - TOL:
                                ratio_wo = min(1.0, float(tc["nol_used"]) / income)
                            else:
                                ratio_wo = 1.0
                        tc_wo["nol_used"] = min(float(tc["nol_used"]), inc_wo * float(ratio_wo))
                    elif flag_61a and income > 0 and inc_wo > income:
                        # 자본 차감 항목(자기주식처분손실 등)이 없었다면 소득이 늘어 결손금을 더 썼을 것이다 (61A 배분을 켠 경우만)
                        ratio_wo = tc.get("nol_limit_ratio")
                        if ratio_wo is None:
                            ratio_wo = self.nol_default_ratio()
                        if float(tc["nol_used"]) >= min(self.nol_available_opening(), income * float(ratio_wo)) - TOL:
                            tc_wo["nol_used"] = max(float(tc["nol_used"]),
                                                    min(self.nol_available_opening(), inc_wo * float(ratio_wo)))
                wo = self._tax_for(income - delta, tc_wo)
                if tc.get("min_tax_rate") is not None and float(tc_wo.get("credits_min_tax", 0) or 0) > 0:
                    _max_cr_wo = max(0.0, wo["national"] - wo["base"] * float(tc["min_tax_rate"]))
                    if float(tc_wo["credits_min_tax"]) > _max_cr_wo:
                        tc_wo["credits_min_tax"] = _max_cr_wo
                        wo = self._tax_for(income - delta, tc_wo)
                if tc.get("local_income_tax") is not None:
                    # 입력한 지방소득세는 고정값이라 그대로 두면 자본거래의 지방소득세 증분이 0이 된다.
                    # 자동 계산의 증분만큼 조정한다
                    lc = tc.get("local_credits", 0)
                    auto_main = max(0.0, self.R.local(main["base"]) - lc)
                    auto_wo = max(0.0, self.R.local(wo["base"]) - lc)
                    wo["local"] = main["local"] + auto_wo - auto_main
                return wo
            wo = without(eq_sum)
            diff = base_total - (wo["national_after"] + wo["local"])
            eq_nol_extra = main.get("nol_used", 0.0) - wo.get("nol_used", 0.0)
            if not flag_61a or eq_nol_extra > 0:
                eq_nol_extra = max(0.0, eq_nol_extra)      # 음수(자본 차감 항목이 결손금을 아낀 금액)는 61A 배분을 켠 경우만 쓴다
            wo_cr_used = (wo["national"] + tc.get("penalty_tax", 0) + tc.get("additional_tax", 0)) - wo["national_after"]
            main_cr_used = (main["national"] + tc.get("penalty_tax", 0) + tc.get("additional_tax", 0)) - main["national_after"]
            eq_cr_extra = max(0.0, main_cr_used - wo_cr_used)
            if main["loss"] > 0 or wo["loss"] > 0:
                self.warn("T3", "결손 상태에서 자본거래 세무조정이 있음: 당기법인세 효과 대신 결손금 이연법인세에 영향. 실22.19(2)에 따라 처리 여부 검토.")
            if abs(eq_sum) > TOL / 10:
                for k, v in by_item.items():
                    eq_current[k] = diff * (v / eq_sum)
            else:
                # 자본항목끼리 세무조정이 정확히 상쇄되면 비례 배분이 0/0 이 된다. 항목마다 따로 빼 본 증분을 쓴다
                for k, v in by_item.items():
                    w = without(v)
                    eq_current[k] = base_total - (w["national_after"] + w["local"]) if abs(v) > TOL / 10 else 0.0
                if any(abs(x) >= 0.5 for x in eq_current.values()):
                    self.warn("E3", "자본항목별 세무조정 합계가 0이라 항목마다 따로 뺀 세액 증분(with-and-without)으로 "
                                    "자본 귀속 당기법인세를 나눴다: " +
                              ", ".join(f"{k} {fmt(v)}" for k, v in eq_current.items() if abs(v) >= 0.5), "정보")

        if adj["perm_eq"] and not flag_61a and str(self.meta.get("standard", "")).upper() != "KGAAP" \
                and (eq_nol_extra > TOL or eq_cr_extra > TOL):
            self.warn("E6", f"자본에 직접 인식하는 항목의 세무조정 때문에 당기에 이월결손금 {fmt(eq_nol_extra)}·세액공제 "
                            f"{fmt(eq_cr_extra)}을 더 썼다. 그만큼 줄어든 이연법인세자산은 손익(이연법인세비용)에 두었다. 당기손익 이외로 "
                            "인식하는 항목과 관련된 당기법인세와 이연법인세는 당기손익 이외의 항목으로 인식하므로(제1012호 문단 61A, "
                            "금액을 정하기 어려우면 문단 63의 합리적 배분), 자본에 배분하려면 allocate_equity_nol_61a: true 를 넣는다. "
                            "회계정책으로 정해 매기 같게 적용한다.")
        if adj["perm_eq"] and tc.get("credits_min_tax"):
            self.warn("T4", "최저한세가 걸린 해에 자본거래 세무조정이 있다. 자본 귀속 당기법인세는 자본거래가 없을 때의 "
                            "세액과 비교해(with-and-without) 산정했다. 최저한세 한도 때문에 실제 증분이 달라지는지 확인한다.", "정보")
        self.res["current"] = dict(
            pretax=pretax, net_adj=net_adj, income=income, **main, extras=extras,
            computed_total=computed_total, total=total, prepaid=prepaid,
            payable=total - prepaid, prior_adj=pya_amt, prior_adj_cause=pya.get("cause"),
            prior_adj_settled=pya.get("settled", "payable"),
            eq_current=eq_current, eq_nol_extra=eq_nol_extra, eq_cr_extra=eq_cr_extra, eq_by_item=by_item)

    # ---------------- 3. 이연법인세 ----------------
    def _items(self):
        items = []
        for it in self.d.get("reserve_items", []):
            it = dict(it)
            it["closing"] = it.get("opening", 0) - it.get("decrease", 0) + it.get("increase", 0)
            it.setdefault("kind", "temp")
            items.append(it)
        for ob in self.d.get("outside_basis", []):
            o = dict(ob)
            o["kind"] = "outside"
            o.setdefault("opening", ob.get("opening_difference", 0))
            o["closing"] = ob.get("closing_difference", 0)
            o["increase"] = o["closing"] - o["opening"]
            o["decrease"] = 0
            o.setdefault("bs_account", f"{ob['name']} 투자지분")
            items.append(o)
        return items

    def _schedule(self, it, amount):
        """소멸 스케줄 {연도키: 금액}. 합계를 기말잔액에 맞춤."""
        sch = it.get("reversal_schedule")
        if not sch:
            return {"later": amount}
        if amount == 0:
            self.warn("D1", f"'{it['name']}' 기말잔액이 0이라 소멸 스케줄을 쓰지 않았다(전기 스케줄이 남아 있는지 확인).", "정보")
            return {"later": 0.0}
        s = {str(k): float(v) for k, v in sch.items()}
        tot = sum(s.values())
        if abs(tot - amount) > TOL:
            self.warn("D1", f"'{it['name']}' 소멸 스케줄 합계 {fmt(tot)} ≠ 기말잔액 {fmt(amount)}: 차액을 'later'에 반영.")
            s["later"] = s.get("later", 0) + amount - tot
        return s

    def _year_rate(self, key):
        return self.R.dt_rate(key if key != "later" else "default_later")

    def compute_deferred(self):
        items = self._items()
        opening_dt_prior = {}
        if self.prior:
            for pit in self.prior.res["dt_items"]:
                opening_dt_prior[pit["name"]] = pit["dt_closing"]

        if self.prior:
            prev_bal = {}
            for pit in self.prior.res["dt_items"]:
                prev_bal[pit["name"]] = prev_bal.get(pit["name"], 0.0) + pit.get("closing", 0)
            cur_open = {}
            for it in items:
                cur_open[it["name"]] = cur_open.get(it["name"], 0.0) + it.get("opening", 0)
            diffs = [(n, prev_bal.get(n, 0.0), cur_open.get(n, 0.0)) for n in list(dict.fromkeys(list(prev_bal) + list(cur_open)))
                     if abs(prev_bal.get(n, 0.0) - cur_open.get(n, 0.0)) > TOL]
            if diffs:
                ex = ", ".join(f"'{n}' 전기 기말 {fmt(a)} / 당기 기초 {fmt(b)}" for n, a, b in diffs[:5])
                self.warn("R4", f"당기 기초 잔액이 전기 기말 잔액과 다른 항목 {len(diffs)}개: {ex}{' 외' if len(diffs) > 5 else ''}. "
                                "기초 이연법인세는 전기 계산 기말을 그대로 이월하므로 잔액과 이연법인세가 어긋난다. 전기 확정 신고에서 "
                                "유보가 바뀌었으면 전기 입력을 신고 금액으로 고치고, 이름이 바뀐 항목은 이름을 맞춘다.")
        for it in items:
            o, od = it.get("opening", 0), it.get("opening_dt")
            if od is not None and it.get("kind", "temp") == "temp" and abs(od) > TOL and \
                    (abs(od) > abs(o) * 0.5 + TOL or (o and od * o < 0)):
                self.warn("D11", f"'{it['name']}' 기초 이연법인세 {fmt(od)}가 기초 잔액 {fmt(o)}에 견주어 맞지 않는다(잔액의 50% 초과 "
                                 "또는 부호 반대). opening_dt 에는 전기말 이연법인세 금액을, opening 에는 일시적차이 금액을 넣는다. "
                                 "입력대로 계산했다.")

        # (a) 총 이연법인세 (실현가능성 반영 전)
        for it in items:
            if it["kind"] == "outside":
                # rate 를 직접 주면 그 값이 실효세율(예: 원천세 5% + 국내 과세분 1.21% = 6.21%)이다. 익금불산입률을 또 곱하지 않는다
                explicit = it.get("rate") is not None
                excl = 0.0 if explicit else it.get("dividend_exclusion_rate", 0.0)
                if explicit and it.get("dividend_exclusion_rate"):
                    self.warn("O4", f"'{it['name']}' 세율 rate {pct(it['rate'])}를 직접 줬으므로 실효세율로 보고 "
                                    "dividend_exclusion_rate 는 곱하지 않았다. 측정 세율에 익금불산입을 적용하려면 rate 를 빼고 "
                                    "dividend_exclusion_rate 만 넣는다.", "정보")
                if it.get("recognize") is None:
                    self.warn("O1", f"'{it['name']}' outside basis 인식 여부 미지정: 미인식 처리. 1012.39/22.31 요건(배당·처분 계획) 검토 필요.")
                    it["recognize"] = False
                if not it.get("recognize") and it.get("dividend_history"):
                    self.warn("V4", f"'{it['name']}' 배당 이력이 있는데 이연법인세부채를 미인식: 감리지적 사례(금감원 2022). 무배당 결정·약정 근거를 확인.")
                if it.get("recognize") and it["closing"] < 0 and "dividend_exclusion_rate" not in it and not explicit:
                    self.warn("V5", f"'{it['name']}' 수입배당금 익금불산입률 미입력: 이연법인세부채 과대계상 위험 (한공회 반복 지적).")
                rate = float(it["rate"]) if explicit else self.R.dt_rate("later")
                it["gross_dt"] = -it["closing"] * rate * (1 - excl) if it["closing"] < 0 else it["closing"] * rate
                if it["closing"] > 0 and it.get("recognize") and not it.get("reverse_foreseeable"):
                    self.warn("V10b", f"'{it['name']}' 차감할 outside basis 차이: 예측가능한 미래 소멸 + 과세소득 요건 충족 시에만 인식 (1012.44).")
                if it["closing"] < 0:
                    it["gross_dt"] = -abs(it["gross_dt"])
                # 배당 예정 연도 등 소멸 스케줄을 주면 표 5 의 12개월 구분에 쓴다 (세율은 위의 경로 세율 하나)
                it["sched"] = self._schedule(it, it["closing"]) if it.get("reversal_schedule") else {"later": it["closing"]}
                it["rate_used"] = rate * (1 - excl) if it["closing"] < 0 else rate
                continue
            if it.get("exclude"):
                it["gross_dt"] = 0.0
                it["sched"] = {}
                continue
            sch = self._schedule(it, it["closing"])
            it["sched"] = sch
            it["gross_dt"] = sum(v * self._year_rate(k) for k, v in sch.items())
            it["rate_used"] = it["gross_dt"] / it["closing"] if it["closing"] else self._year_rate("later")

        # (b) 결손금·세액공제
        cur = self.res["current"]
        nols = []
        for n in self.d.get("loss_carryforwards", []):
            n = dict(n)
            nols.append(n)
        used = cur["nol_used"]
        user_used = any("used" in n for n in nols)
        for n in sorted(nols, key=lambda x: x.get("year_incurred", 0)):
            exp = n.get("expiry_year") or 9999
            avail = n.get("opening", 0) if exp >= self.fy else 0
            u = min(avail, used)
            n["used"] = n.get("used", u)
            used -= u
            if "expired" not in n and exp == self.fy and n.get("opening", 0) - n["used"] > TOL:
                # 공제기한이 당기인 결손금은 당기에 쓰고 남은 금액이 당기말에 소멸한다
                n["expired"] = n.get("opening", 0) - n["used"]
                self.warn("N4", f"{n.get('year_incurred')}년 발생 결손금 중 당기 미사용분 {fmt(n['expired'])}은 공제기한"
                                f"({exp}년)이 끝나 당기말 소멸로 처리했다.", "정보")
            if "expired" not in n and exp < self.fy and n.get("opening", 0) > TOL:
                self.warn("N1", f"{n.get('year_incurred')}년 발생 결손금 {fmt(n.get('opening', 0))}은 공제기한({exp}년)이 당기 전에 "
                                "끝났는데 기초 잔액에 남아 있다. 당기에 전액 소멸로 처리했다. 전기까지 소멸 처리했어야 하는 금액이면 "
                                "기초에서 빼고, 기한이 남았으면 expiry_year 를 고친다.")
            n["expired"] = n.get("expired", n.get("opening", 0) if exp < self.fy else 0)
            n.setdefault("incurred", 0)
        if user_used and abs(sum(n.get("used", 0) for n in nols) - cur["nol_used"]) > TOL:
            self.warn("N2", f"loss_carryforwards 에 적은 사용액 합계 {fmt(sum(n.get('used', 0) for n in nols))} ≠ "
                            f"세액 계산의 이월결손금 공제액 {fmt(cur['nol_used'])}. 결손금 표와 과세표준이 따로 놀므로 "
                            "used 를 지우거나 tax_computation.nol_used 를 맞춘다.")
        if cur["loss"] > 0:
            yrs = 15
            nols.append(dict(year_incurred=self.fy, opening=0, incurred=cur["loss"], used=0, expired=0,
                             expiry_year=self.fy + yrs))
        for n in nols:
            n["closing"] = n.get("opening", 0) + n.get("incurred", 0) - n.get("used", 0) - n.get("expired", 0)
        credits = [dict(c) for c in self.d.get("credit_carryforwards", [])]
        for c in credits:
            exp = c.get("expiry_year")
            # 공제기한(expiry_year)이 당기 이전인 이월액은 당기에 쓰고 남은 금액이 소멸한다 (결손금 N4 와 같은 처리).
            # 이월공제기간은 조세특례제한법 제144조 제1항(10년, 현행 조문 확인)이며 엔진은 입력한 expiry_year 만 본다
            if exp is not None and exp < self.fy and c.get("used", 0) > TOL:
                self.warn("N7", f"이월세액공제 '{c.get('name', '')}' 공제기한({exp}년)이 당기({self.fy}년) 전에 끝났는데 당기 "
                                f"사용액(used) {fmt(c['used'])}이 있다. 기한이 지난 공제는 쓸 수 없다. 세액조정계산서·공제감면세액 "
                                "명세와 대조해 expiry_year 나 used 를 고친다. 입력대로 계산했다.")
            if "expired" not in c and exp is not None and exp <= self.fy:
                left = c.get("opening", 0) - min(c.get("used", 0), max(c.get("opening", 0), 0))
                if left > TOL:
                    c["expired"] = left
                    self.warn("N5", f"이월세액공제 '{c.get('name', '')}' 기초 이월액 중 당기 미사용분 {fmt(left)}은 공제기한"
                                    f"({exp}년)이 끝나 당기말 소멸로 처리했다. 기한이 남았으면 expiry_year 를 고치고, 소멸액을 직접 "
                                    "정하려면 expired 를 넣는다.")
            c["closing"] = c.get("opening", 0) + c.get("incurred", 0) - c.get("used", 0) - c.get("expired", 0)
            if c["closing"] < -TOL:
                self.warn("N6", f"이월세액공제 '{c.get('name', '')}' 기말 잔액이 음수({fmt(c['closing'])})다. 사용액(used)·소멸액"
                                "(expired)이 기초 이월액과 당기 발생액의 합보다 크다. 이대로면 이연법인세자산이 음수가 되므로 "
                                "이 결과를 쓰지 않는다.", "오류")

        # (c) 실현가능성
        rec = self.d.get("recoverability", {"method": "full"})
        method = recoverability_method(rec.get("method"))
        if method is None:
            self.warn("V12", f"recoverability.method '{rec.get('method')}'를 알아보지 못했다. full / none / limited_to_dtl / "
                             "schedule / manual 중 하나로 적는다. 전액 인식(full)으로 계산했으므로 이 결과를 쓰지 않는다.", "오류")
            method = "full"
        unrec = {}          # name -> 미인식 차감할 차이(금액)
        unrec_dt = {}       # name -> 미인식 DT
        nol_unrec, nol_unrec_dt = 0.0, 0.0
        credit_unrec = 0.0
        temp_items = [i for i in items if i["kind"] == "temp" and not i.get("exclude")]

        def unrec_amount(k, v, it0):
            """미인식 지정 금액을 그 항목의 기말 차감할 차이 안으로 자른다."""
            v = float(v)
            cap = max(it0["closing"], 0.0)
            if v > cap + TOL:
                self.warn("D7", f"'{k}' 미인식 금액 {fmt(v)}이 기말 차감할 일시적차이 {fmt(cap)}보다 커서 {fmt(cap)}로 줄였다.")
                return cap
            return v
        if method != "manual" and rec.get("unrecognized_temp"):
            # 처분 계획이 없는 종속기업투자처럼 이유가 따로 있는 항목은 먼저 미인식으로 두고, 나머지만 한도 시험을 한다
            for k, v in rec["unrecognized_temp"].items():
                it0 = next((i for i in temp_items if i["name"] == k), None)
                if it0 is None:
                    self.warn("D5", f"미인식 지정 항목 '{k}'가 reserve_items 에 없다.")
                    continue
                unrec[k] = unrec_amount(k, v, it0)
                unrec_dt[k] = unrec[k] * (it0["rate_used"] if it0.get("rate_used") else self._year_rate("later"))
            temp_items = [i for i in temp_items if i["name"] not in unrec]
        nol_total = sum(n["closing"] for n in nols)
        nol_dt_gross = 0.0

        if method == "schedule":
            fti = {str(k): float(v) for k, v in rec.get("future_taxable_income", {}).items()}
            years = sorted([k for k in fti if k != "later"]) + ["later"]
            last_year = max([int(k) for k in years if k != "later"] or [self.fy])
            for it in temp_items:
                for k in it["sched"]:
                    if k not in years:
                        self.warn("D2", f"'{it['name']}' 소멸연도 {k}가 예상과세소득 연도에 없음: 'later'로 간주.")
            remaining_nol = sorted([dict(n) for n in nols if n["closing"] > 0], key=lambda x: x.get("year_incurred", 0))
            for y in years:
                cap = fti.get(y, 0.0)
                taxable_rev = sum(-v for it in temp_items for k, v in it["sched"].items()
                                  if (k if k in years else "later") == y and v < 0)
                cap += taxable_rev
                if cap < 0:
                    # 예상 결손 연도: 여력은 0 이다. 음수 그대로 두면 미인식액이 잔액을 넘어 차감할 차이에서 부채가 생긴다
                    if not getattr(self, "_warned_d9", False):
                        self._warned_d9 = True
                        self.warn("D9", f"실현가능성 스케줄의 {y} 예상 과세소득(가산할 차이 소멸분 포함)이 음수({fmt(cap)})라 그 해의 "
                                        "인식 여력을 0으로 보았다. 예상 결손은 이후 연도 소득에서 따로 빼지 않으므로 필요하면 "
                                        "future_taxable_income 에 반영해 넣는다.")
                    cap = 0.0
                ded = [(it, v) for it in temp_items for k, v in it["sched"].items()
                       if (k if k in years else "later") == y and v > 0]
                ded_total = sum(v for _, v in ded)
                if ded_total > cap:
                    short = ded_total - cap
                    for it, v in ded:
                        share = short * v / ded_total
                        unrec[it["name"]] = unrec.get(it["name"], 0) + share
                        unrec_dt[it["name"]] = unrec_dt.get(it["name"], 0) + share * self._year_rate(y)
                    cap = 0.0
                else:
                    cap -= ded_total
                tc_cur = self.d.get("tax_computation", {}) or {}
                nol_ratio_cfg = rec.get("nol_limit_ratio", tc_cur.get("nol_limit_ratio"))
                if nol_ratio_cfg is None and self.meta.get("sme") is False:
                    nol_ratio_cfg = 0.8
                nol_cap = cap if nol_ratio_cfg is None else min(cap, max(0.0, cap * float(nol_ratio_cfg)))
                for n in remaining_nol:
                    if n["closing"] <= 0 or nol_cap <= 0:
                        continue
                    if y != "later" and int(y) > (n.get("expiry_year") or 9999):
                        continue
                    if y == "later" and (n.get("expiry_year") or 9999) <= last_year:
                        continue        # 'later'(마지막 명시 연도 이후) 소득으로는 그 전에 만기가 오는 결손금을 쓸 수 없다
                    u = min(n["closing"], nol_cap)
                    nol_dt_gross += u * self._year_rate(y)
                    n["closing"] -= u
                    nol_cap -= u
                    cap -= u
                    if nol_ratio_cfg is None and u > 0 and not getattr(self, "_warned_n7", False):
                        self._warned_n7 = True
                        self.warn("N7", "실현가능성 스케줄에서 이월결손금 공제 한도율(nol_limit_ratio) 입력이 없어 차감 후 잔여 과세소득의 100%까지 결손금 사용을 허용했다. 일반법인은 0.8(법인세법 제13조 제1항)을 recoverability 또는 tax_computation 에 넣는다.")
            left = sum(n["closing"] for n in remaining_nol)
            nol_unrec = left
            nol_unrec_dt = left * self._year_rate("later")
            nol_dt_gross += nol_unrec_dt
            if credits:
                credit_unrec = sum(c["closing"] for c in credits) if rec.get("credits_recognizable") is False else 0.0
        else:
            nol_dt_gross = 0.0
            for n_row in nols:
                rem_c = max(0.0, float(n_row["closing"]))
                exp_u = n_row.get("expected_use") or {}
                if isinstance(exp_u, dict) and exp_u:
                    for yk in sorted(exp_u.keys()):
                        yamt = float(exp_u[yk] or 0.0)
                        if rem_c <= 0 or yamt <= 0:
                            continue
                        take = min(rem_c, yamt)
                        nol_dt_gross += take * self._year_rate(str(yk))
                        rem_c -= take
                if rem_c > 0:
                    nol_dt_gross += rem_c * self._year_rate("later")
            if method == "none":
                for it in temp_items:
                    if it["gross_dt"] > 0:
                        unrec[it["name"]] = it["closing"]
                        unrec_dt[it["name"]] = it["gross_dt"]
                nol_unrec, nol_unrec_dt = nol_total, nol_dt_gross
                credit_unrec = sum(c["closing"] for c in credits)
            elif method == "limited_to_dtl":
                dtl = -sum(i["gross_dt"] for i in temp_items if i["gross_dt"] < 0)
                dta_items = [i for i in temp_items if i["gross_dt"] > 0]
                dta = sum(i["gross_dt"] for i in dta_items) + nol_dt_gross
                if dta > dtl and dta > 0:
                    ratio = dtl / dta
                    for i in dta_items:
                        unrec_dt[i["name"]] = i["gross_dt"] * (1 - ratio)
                        unrec[i["name"]] = i["closing"] * (1 - ratio)
                    nol_unrec_dt = nol_dt_gross * (1 - ratio)
                    nol_unrec = nol_total * (1 - ratio)
                credit_unrec = sum(c["closing"] for c in credits)
            elif method == "manual":
                for k, v in (rec.get("unrecognized_temp") or {}).items():
                    it = next((i for i in temp_items if i["name"] == k), None)
                    if it is None:
                        self.warn("D5", f"미인식 지정 항목 '{k}'가 reserve_items 에 없거나 exclude 항목이다(이름 확인). "
                                        "미인식으로 반영하지 않았다.")
                        continue
                    unrec[k] = unrec_amount(k, v, it)
                    unrec_dt[k] = unrec[k] * it["rate_used"]
                nol_unrec = float(rec.get("unrecognized_nol", 0))
                if nol_unrec > max(nol_total, 0.0) + TOL:
                    self.warn("D7", f"미인식 결손금 {fmt(nol_unrec)}이 기말 결손금 {fmt(nol_total)}보다 커서 {fmt(max(nol_total, 0.0))}로 줄였다.")
                    nol_unrec = max(nol_total, 0.0)
                nol_unrec_dt = nol_unrec * (nol_dt_gross / nol_total) if nol_total > 0 else nol_unrec * self._year_rate("later")
                credit_unrec = float(rec.get("unrecognized_credits", 0))

        # (d) 항목별 인식 DT
        dt_items = []
        for it in items:
            gross = it.get("gross_dt", 0.0)
            if it["kind"] == "outside":
                dt = gross if it.get("recognize") else 0.0
            else:
                dt = gross - unrec_dt.get(it["name"], 0.0)
            op = it.get("opening_dt")
            op_src = op                 # 세율변동효과 계산에 쓰는 기초 DT (입력값, 또는 opening_rate 로 추정한 값)
            if op is not None and it["name"] in opening_dt_prior and abs(op - opening_dt_prior[it["name"]]) > TOL:
                self.warn("D6", f"'{it['name']}' 입력한 opening_dt {fmt(op)} ≠ 전기 계산 기말 이연법인세 "
                                f"{fmt(opening_dt_prior[it['name']])}. 입력값을 썼다. 전기 입력을 복사하며 남은 값이면 지운다.")
            if op is None:
                op = opening_dt_prior.get(it["name"])
            if op is None:
                o = it.get("opening", 0)
                if it.get("exclude"):
                    op = 0.0            # 이연법인세 비대상 항목은 기초에도 이연법인세가 없다
                elif it["kind"] == "outside":
                    op = 0.0
                    if it.get("recognize") and o:
                        # 기말과 같은 식: 가산할 차이는 세율 × (1 − 수입배당금 익금불산입률)
                        if it.get("rate") is not None:
                            r, ex = float(it["rate"]), 0.0
                        else:
                            r, ex = self.R.dt_rate(it.get("opening_rate_key", "opening")), it.get("dividend_exclusion_rate", 0.0)
                        op = o * r * (1 - ex) if o < 0 else o * r
                elif it.get("opening_rate") is not None:
                    op = o * it["opening_rate"]
                    op_src = op
                else:
                    op = o * self.R.dt_rate(it.get("opening_rate_key", "opening"))
                if o and not it.get("exclude") and not (it["kind"] == "outside" and not it.get("recognize")):
                    how = "기초 차이 × 전기 세율(opening_rate)" if op_src is not None else "기초 차이 × 세율"
                    self.warn("D3", f"'{it['name']}' 기초 이연법인세 미입력: {how}로 추정. 전기 주석 금액을 opening_dt로 넣는 것을 권장.", "정보")
            it["dt_closing"] = dt
            it["dt_opening"] = op
            # 세율 변경 효과: 기초 잔액(전기말 소멸 스케줄)을 당기 세율표로 재측정한 금액 − 전기말 DT
            rc = 0.0
            if it["kind"] == "temp" and it.get("opening") and not it.get("exclude") and \
                    (not unrec_dt.get(it["name"]) or (op_src or 0) != 0):
                pit = None
                if self.prior:
                    pit = next((x for x in self.prior.res["dt_items"] if x["name"] == it["name"]), None)
                if pit and pit.get("sched") and not self.prior.res["unrec"]["temp_dt"].get(it["name"]):
                    remeasured = sum(v * self._year_rate(k) for k, v in pit["sched"].items())
                    rc = remeasured - pit["gross_dt"]
                elif it.get("opening_reversal_schedule") and op_src is not None:
                    # 기초 잔액의 소멸 스케줄이 기말과 다를 때 (예: 일부만 단기에 소멸) 기초 잔액을 그 스케줄로 재측정
                    osch = {str(k): float(v) for k, v in it["opening_reversal_schedule"].items()}
                    if abs(sum(osch.values()) - it["opening"]) > TOL:
                        self.warn("D4", f"'{it['name']}' 기초 소멸 스케줄 합계 {fmt(sum(osch.values()))} ≠ 기초잔액 {fmt(it['opening'])}.")
                    rc = sum(v * self._year_rate(k) for k, v in osch.items()) - op_src
                elif it.get("opening_rate") is not None and op_src is not None:
                    new_rate = self._year_rate("later") if not it.get("reversal_schedule") else it["rate_used"]
                    rc = it["opening"] * new_rate - op_src
                if abs(rc) < TOL:
                    rc = 0.0
            it["rate_change"] = rc
            dt_items.append(it)
        # 결손금·세액공제 DT 행
        nol_dt = nol_dt_gross - nol_unrec_dt
        prior_nol_dt = 0.0
        prior_credit_dt = 0.0
        if self.prior:
            prior_nol_dt = self.prior.res["nol"]["dt_closing"]
            prior_credit_dt = self.prior.res["credits"]["dt_closing"]
        nol_dt_opening = self.d.get("nol_opening_dt", prior_nol_dt)
        credit_total = sum(c["closing"] for c in credits)
        # 농어촌특별세 과세대상 공제(통합투자세액공제 등)는 공제받을 때 20%를 다시 내므로 순효과로 측정
        credit_dt_gross = sum(c["closing"] * (1 - float(c.get("rural_special_tax_rate", 0))) for c in credits)
        # 미인식 세액공제(금액)를 이연법인세 단위(농특세 차감 후)로 바꿔 뺀다. 둘의 단위가 다르면 음수 DT 가 생긴다
        credit_unrec_dt = 0.0
        if credit_unrec:
            if credit_unrec > max(credit_total, 0.0) + TOL:
                self.warn("D7", f"미인식 세액공제 {fmt(credit_unrec)}이 기말 이월세액공제 {fmt(credit_total)}보다 커서 "
                                f"{fmt(max(credit_total, 0.0))}로 줄였다.")
                credit_unrec = max(credit_total, 0.0)
            credit_unrec_dt = credit_unrec * (credit_dt_gross / credit_total) if credit_total else 0.0
        credit_dt = credit_dt_gross - credit_unrec_dt
        if "credit_opening_dt" in self.d:
            credit_dt_opening = self.d["credit_opening_dt"]
        elif self.prior:
            credit_dt_opening = prior_credit_dt
        else:
            cr_open = sum(c.get("opening", 0) for c in credits)
            credit_dt_opening = sum(c.get("opening", 0) * (1 - float(c.get("rural_special_tax_rate", 0))) for c in credits)
            if cr_open > TOL:
                self.warn("D3", f"이월세액공제 기초 이연법인세 미입력: 기초 이월액 {fmt(cr_open)} × (1 − 농특세율)로 추정"
                                f"({fmt(credit_dt_opening)}). 전기 주석 금액을 credit_opening_dt 로 넣는 것을 권장. "
                                "기초에 인식하지 않았으면 0 을 넣는다.", "정보")
            else:
                credit_dt_opening = prior_credit_dt
        if self.prior:
            for key, given, prev in (("nol_opening_dt", self.d.get("nol_opening_dt"), prior_nol_dt),
                                     ("credit_opening_dt", self.d.get("credit_opening_dt"), prior_credit_dt)):
                if given is not None and abs(given - prev) > TOL:
                    self.warn("D6", f"입력한 {key} {fmt(given)} ≠ 전기 계산 기말 {fmt(prev)}. 입력값을 썼다. "
                                    "전기 입력을 복사하며 남은 값이면 지운다.")
        # 결손금 이연법인세 기초 잔액의 세율 재측정 (전기 세율 -> 사용 예정 연도 세율). 미인식분이 있으면 하지 않는다
        nol_open_amt = sum(n.get("opening", 0) for n in nols)
        nol_rc = 0.0
        if nol_open_amt > 0 and nol_dt_opening and not nol_unrec:
            yk = str(self.d.get("nol_remeasure_year", self.fy + 1))
            nol_rc = nol_open_amt * self._year_rate(yk) - nol_dt_opening
            if abs(nol_rc) < TOL:
                nol_rc = 0.0
        self.res["nol"] = dict(rows=nols, closing=nol_total, dt_gross=nol_dt_gross, unrec=nol_unrec, rate_change=nol_rc,
                               unrec_dt=nol_unrec_dt, dt_closing=nol_dt, dt_opening=nol_dt_opening,
                               opening=sum(n.get("opening", 0) for n in nols),
                               incurred=sum(n.get("incurred", 0) for n in nols),
                               used=sum(n.get("used", 0) + n.get("expired", 0) for n in nols))
        self.res["credits"] = dict(rows=credits, closing=credit_total, unrec=credit_unrec,
                                   dt_closing=credit_dt, dt_opening=credit_dt_opening)
        self.res["credit_unrec_dt"] = credit_unrec_dt     # 결과 JSON 에는 넣지 않는 보조값 (표 2 세액공제 행)
        self.res["dt_items"] = dt_items
        self.res["unrec"] = dict(temp=unrec, temp_dt=unrec_dt)
        self.res["rec_method"] = method

    # ---------------- 4. 손익/자본 배분 ----------------
    def allocate(self):
        cur = self.res["current"]
        eq = {}   # equity item -> {"kind","current","deferred"}
        for e in self.d.get("equity_items", []):
            eq[e["name"]] = dict(kind=e.get("kind", "OCI"), current=0.0, deferred=0.0,
                                 pretax_change=e.get("pretax_change"), reclass=e.get("reclassifiable"))
        guessed = []
        # equity_items 에 없는 자본항목: 연결 유보 항목의 equity_kind(기본 OCI)를 자본 귀속 당기법인세의 기본값(자본)보다 먼저 쓴다
        for it in self.res["dt_items"]:
            link = it.get("equity_link")
            if link and link not in eq:
                eq[link] = dict(kind=it.get("equity_kind", "OCI"), current=0.0, deferred=0.0, pretax_change=None, reclass=None)
                guessed.append(f"{link}({'기타포괄손익' if eq[link]['kind'] == 'OCI' else '자본'})")
        for k in cur["eq_current"]:
            if k not in eq:
                guessed.append(f"{k}(자본)")
        if guessed:
            self.warn("E2", "equity_items 에 없는 자본항목의 표시 구분을 추정했다: " + ", ".join(guessed) +
                      ". 주석 표의 기타포괄손익·자본 구분이 맞는지 보고 equity_items 에 name·kind 를 넣는다.")
        for k, v in cur["eq_current"].items():
            eq.setdefault(k, dict(kind="equity", current=0.0, deferred=0.0, pretax_change=None, reclass=None))
            eq[k]["current"] += v
        for _k, _amt in (cur.get("eq_by_item") or {}).items():
            if _k in eq and eq[_k].get("pretax_change") is None:
                eq[_k]["pretax_change"] = _amt
        dt_pl = 0.0
        dt_pl_rate = 0.0
        other_cols = {"acquisition": 0.0, "fx": 0.0}
        for it in self.res["dt_items"]:
            chg = it["dt_closing"] - it["dt_opening"]
            acq = float(it.get("acquisition_dt", 0))
            fx = float(it.get("fx_dt", 0))
            base_chg = chg - acq - fx
            link = it.get("equity_link")
            it["col_acq"], it["col_fx"] = acq, fx
            it["col_oci"] = it["col_eq"] = it["col_pl"] = 0.0
            if link and it.get("equity_initial_only"):
                # 복합금융상품(전환사채 등): 최초 인식한 일시적차이의 이연법인세만 자본요소에 직접 반영하고,
                # 그 뒤의 변동(상각·세율 변경)은 당기손익으로 인식한다 (제1012호 문단 23, 61A, 62A)
                eq.setdefault(link, dict(kind=it.get("equity_kind", "equity"), current=0.0, deferred=0.0,
                                         pretax_change=None, reclass=None))
                rate = it.get("rate_used") or self._year_rate("later")
                init = float(it.get("equity_initial_amount", 0) or 0) * rate
                if it.get("dt_closing") == 0 and it.get("gross_dt"):
                    init = 0.0            # 전액 미인식이면 자본에 넣을 이연법인세도 없다
                eq[link]["deferred"] += init
                if eq[link]["kind"] == "OCI":
                    it["col_oci"] = init
                else:
                    it["col_eq"] = init
                it["col_pl"] = base_chg - init
                dt_pl += base_chg - init
                dt_pl_rate += it.get("rate_change", 0.0)
            elif link:
                eq.setdefault(link, dict(kind=it.get("equity_kind", "OCI"), current=0.0, deferred=0.0,
                                         pretax_change=None, reclass=None))
                eq[link]["deferred"] += base_chg
                if eq[link]["kind"] == "OCI":
                    it["col_oci"] = base_chg
                else:
                    it["col_eq"] = base_chg
            elif it.get("sbp_cumulative_cost") is not None:
                # 주식결제형 주식기준보상 (K-IFRS 1012.68A~68C): 추정 세무공제액(68B) 중 누적 보상원가까지는
                # 당기손익, 초과분의 세효과는 자본에 직접 인식
                rate = it.get("rate_used") or self._year_rate("later")
                cum = float(it["sbp_cumulative_cost"])
                eq_close = max(it["closing"] - cum, 0.0) * rate if it["dt_closing"] else 0.0
                eq_open = float(it.get("sbp_opening_equity_dt", 0.0))
                eq_chg = eq_close - eq_open
                name = it.get("sbp_equity_item", "주식선택권")
                eq.setdefault(name, dict(kind="equity", current=0.0, deferred=0.0, pretax_change=None, reclass=None))
                eq[name]["deferred"] += eq_chg
                it["col_eq"] = eq_chg
                it["col_pl"] = base_chg - eq_chg
                dt_pl += base_chg - eq_chg
                dt_pl_rate += it.get("rate_change", 0.0)
            else:
                it["col_pl"] = base_chg
                dt_pl += base_chg
                dt_pl_rate += it.get("rate_change", 0.0)
            other_cols["acquisition"] += acq
            other_cols["fx"] += fx
        nol, cr = self.res["nol"], self.res["credits"]
        nol["col_eq"] = 0.0
        cr["col_eq"] = 0.0
        nol_chg = (nol["dt_closing"] - nol["dt_opening"]) + (cr["dt_closing"] - cr["dt_opening"])
        eq_nol_cr_dt = 0.0
        _flag = self.d.get("allocate_equity_nol_61a") or self.meta.get("allocate_equity_nol_61a")
        if _flag and cur.get("eq_nol_extra", 0) < 0:
            # 자본 차감 항목(자기주식처분손실 등)이 당기 결손금 사용을 줄였다: 그만큼 남은 결손금 이연법인세자산은 자본에 귀속
            _ny = str(self.fy + 1)
            _nol_r = self._year_rate(_ny) if any((r.get("expected_use") or {}).get(_ny) for r in nol.get("rows", [])) else self._year_rate("later")
            _gain = -cur["eq_nol_extra"] * _nol_r
            _neg_items = {k: v for k, v in (cur.get("eq_by_item") or {}).items() if v < 0 and k in eq}
            _neg_sum = sum(_neg_items.values())
            if _neg_sum < 0:
                nol["col_eq"] = _gain
                for _k, _v in _neg_items.items():
                    _share = _gain * (_v / _neg_sum)
                    eq[_k]["deferred"] += _share
                    eq_nol_cr_dt += _share
        elif _flag and (cur.get("eq_nol_extra", 0) > 0 or cur.get("eq_cr_extra", 0) > 0):
            _ny = str(self.fy + 1)
            _nol_r = self._year_rate(_ny) if any((r.get("expected_use") or {}).get(_ny) for r in nol.get("rows", [])) else self._year_rate("later")
            _nol_eq_loss = -(cur.get("eq_nol_extra", 0.0) * _nol_r)
            _cr_eq_loss = -cur.get("eq_cr_extra", 0.0)
            _tot_eq_dt_loss = _nol_eq_loss + _cr_eq_loss
            _pos_items = {k: v for k, v in (cur.get("eq_by_item") or {}).items() if v > 0 and k in eq}
            _pos_sum = sum(_pos_items.values())
            if _pos_sum > 0:
                nol["col_eq"] = _nol_eq_loss
                cr["col_eq"] = _cr_eq_loss
                for _k, _v in _pos_items.items():
                    _share = _tot_eq_dt_loss * (_v / _pos_sum)
                    eq[_k]["deferred"] += _share
                    eq_nol_cr_dt += _share
        dt_pl_temp = dt_pl
        # 비용 관점 부호: DT 자산 증가: 비용 감소 (자본 귀속 결손금·세액공제 DTA 감소분은 제1012호 문단 61A에 따라 자본에 직접 배분)
        deferred_expense_temp = -dt_pl_temp
        deferred_expense_nol = -(nol_chg - eq_nol_cr_dt)
        eq_total_current = sum(v["current"] for v in eq.values())
        eq_total_deferred = sum(-v["deferred"] for v in eq.values())    # 자본에 부과된 세금(+)
        for v in eq.values():
            v["tax_charged"] = v["current"] - v["deferred"]               # 자본 차감(+)
        current_pl = cur["total"] - eq_total_current
        expense = current_pl + cur["prior_adj"] + deferred_expense_temp + deferred_expense_nol
        self.res["alloc"] = dict(
            equity=eq, dt_pl_temp=dt_pl_temp, deferred_expense_temp=deferred_expense_temp,
            deferred_expense_nol=deferred_expense_nol, rate_change_expense=-dt_pl_rate,
            eq_total_current=eq_total_current, eq_total_deferred=eq_total_deferred,
            current_pl=current_pl, expense=expense, other_cols=other_cols)

    # ---------------- 5. 분개 ----------------
    def journal(self):
        cur, al = self.res["current"], self.res["alloc"]
        dta_c = sum(max(i["dt_closing"], 0) for i in self.res["dt_items"]) + self.res["nol"]["dt_closing"] + self.res["credits"]["dt_closing"]
        dtl_c = -sum(min(i["dt_closing"], 0) for i in self.res["dt_items"])
        net_c = dta_c - dtl_c
        net_o = sum(i["dt_opening"] for i in self.res["dt_items"]) + self.res["nol"]["dt_opening"] + self.res["credits"]["dt_opening"]
        d_net = net_c - net_o
        lines = []
        dr, cr = [], []
        dr.append(("법인세비용", al["expense"]))
        if cur["prepaid"]:
            cr.append(("선납세금(선급법인세)", cur["prepaid"]))
        cr.append(("당기법인세부채(미지급법인세)", cur["payable"]))
        if cur["prior_adj"]:
            acct = ("현금및현금성자산(전기분 추납·환급 정산)" if cur.get("prior_adj_settled") == "cash"
                    else "당기법인세부채(전기 추납·환급)")
            (cr if cur["prior_adj"] > 0 else dr).append((acct, abs(cur["prior_adj"])))
        if d_net >= 0:
            dr.append(("이연법인세자산(부채) 순증", d_net))
        else:
            cr.append(("이연법인세자산(부채) 순감", -d_net))
        for k, v in al["equity"].items():
            t = v["tax_charged"]
            if abs(t) < TOL / 10:
                continue
            (dr if t > 0 else cr).append((f"{k} (법인세효과)", abs(t)))
        # 사업결합·환산으로 생긴 이연법인세 변동의 상대계정 (법인세비용이 아니다)
        oc = al["other_cols"]
        for key, acct in (("acquisition", "영업권(사업결합으로 인식한 이연법인세)"), ("fx", "해외사업환산손익(이연법인세 환산차이)")):
            v = oc.get(key, 0.0)
            if abs(v) >= TOL / 10:
                (cr if v > 0 else dr).append((acct, abs(v)))
        # 대차 확인
        sdr, scr = sum(x[1] for x in dr), sum(x[1] for x in cr)
        if abs(sdr - scr) > TOL:
            self.warn("J1", f"분개 대차 불일치 차변 {fmt(sdr)} / 대변 {fmt(scr)} — 입력의 기초 DT·자본 연결을 확인.", "오류")
        self.res["journal"] = dict(dr=dr, cr=cr, dta=dta_c, dtl=dtl_c, net_closing=net_c, net_opening=net_o)

    # ---------------- 6. 유효세율 조정표 ----------------
    def _unrec_opening_amount(self, name, closing_amt, it):
        """미인식 차감할 일시적차이의 기초 금액. 전기 계산: 입력: 기초·기말 비율 추정 순."""
        if self.prior:
            return self.prior.res["unrec"]["temp"].get(name, 0.0)
        given = self.d.get("recoverability", {}).get("unrecognized_temp_opening", {})
        if name in given:
            return float(given[name])
        if it is None or not it.get("opening"):
            return 0.0
        # 기초 이연법인세가 있으면 그것으로 덮인 차이를 뺀 나머지가 기초 미인식분이다
        if it.get("opening_dt") is not None:
            r = it.get("opening_rate") or self.R.dt_rate("opening")
            covered = it["opening_dt"] / r if r else 0.0
            return max(it["opening"] - covered, 0.0) if it["opening"] > 0 else 0.0
        if not it.get("closing"):
            return 0.0
        return it.get("opening", 0) * closing_amt / it["closing"]

    def _opening_unrec(self, key, opening_amount, opening_dt, label):
        """전기 계산이 없을 때 기초 미인식 금액. 입력이 있으면 그 값, 기초 잔액이 있는데 기초 이연법인세가 0이면
        기초 잔액 전액을 미인식으로 본다(유효세율 조정표 '미인식 변동'이 기초분까지 당기 변동으로 잡히지 않게)."""
        if key in self.d:
            return float(self.d[key])
        if opening_amount > TOL and abs(opening_dt or 0) < TOL:
            self.warn("U1", f"기초 {label} {fmt(opening_amount)}의 이연법인세가 0이라 전액 미인식으로 보았다. "
                            f"일부만 인식했으면 {key} 에 기초 미인식 금액을 넣는다.", "정보")
            return float(opening_amount)
        return 0.0

    def reconciliation(self):
        """법인세비용차감전순이익 × 적용세율에서 실제 법인세비용까지의 조정.

        적용세율은 당기 과세표준의 평균세율(법인세 + 지방소득세, 소수 넷째 자리 반올림)이다.
        일시적차이(유보)는 같은 세율이면 당기법인세와 이연법인세에서 상쇄되므로 조정항목이 아니다.
        세무조정과 이연법인세가 1:1로 대응하지 않는 항목(주식기준보상, 신고조정을 하지 않은 감가상각의제 등 자적을표 밖 차이)과
        미인식 변동, 세액공제, 농어촌특별세, 세율변동효과, 전기분 추납·환급을 별도 행으로 두고 남는 것만 '기타'로 둔다.
        """
        cur, al = self.res["current"], self.res["alloc"]
        pretax = cur["pretax"]
        tc = self.d.get("tax_computation", {})
        if self.R.applied_rate is not None:
            rate, basis = self.R.applied_rate, "지정"
        elif self.R.flat is not None:
            rate, basis = self.R.flat, "단일세율"
        elif cur["base"] > 0:
            rate, basis = round(self.R.combined_avg(cur["base"]), 4), "과세표준"
        else:
            # 당기 과세표준이 없으면(결손·결손금 전액 공제) 이연법인세 측정에 쓴 예상 평균세율을 쓴다
            rate, basis = round(self.R.dt_rate("later"), 4), "예상세율"
        base_tax = pretax * rate
        adj = self.res["adj"]
        rows = []

        def add(k, v):
            if abs(v) >= 0.5:
                rows.append((k, v))

        def grp(a):
            g = a.get("recon_group")
            if g:
                return g
            if any(w in a["name"] for w in ("주식보상", "주식기준보상")):
                return "주식기준보상"
            return None

        perm = adj["perm_pl"]
        nondeduct = sum(a["signed"] for a in perm if a["signed"] > 0 and not grp(a))
        nontax = -sum(a["signed"] for a in perm if a["signed"] < 0 and not grp(a)) \
            + tc.get("nontaxable", 0) + tc.get("income_deduction", 0)
        add("비공제비용", nondeduct * rate)
        add("비과세수익", -nontax * rate)
        groups = {}
        for a in perm:
            g = grp(a)
            if g and g != "주식기준보상":
                groups[g] = groups.get(g, 0.0) + a["signed"]
        for g, v in groups.items():
            add(g, v * rate)
        sbp_adj = sum(a["signed"] for a in perm if grp(a) == "주식기준보상")

        cr = self.res["credits"]
        credits_used = cur["national"] + tc.get("penalty_tax", 0) + tc.get("additional_tax", 0) - cur["national_after"]
        # 세액공제 행은 미인식 전 총액 기준 변동, 미인식분은 아래 '미인식 이연법인세자산의 변동'에서 한 번만 반영
        cr_unrec_dt = self.res.get("credit_unrec_dt", 0.0)
        cr_open = sum(c.get("opening", 0) for c in cr["rows"])
        cr_unrec_open = self.prior.res["credits"]["unrec"] if self.prior else self._opening_unrec(
            "unrecognized_credits_opening", cr_open, cr["dt_opening"], "이월세액공제")
        if self.prior:
            cr_unrec_dt_open = self.prior.res.get("credit_unrec_dt", 0.0)
        else:
            cr_open_dt = sum(c.get("opening", 0) * (1 - float(c.get("rural_special_tax_rate", 0))) for c in cr["rows"])
            cr_unrec_dt_open = cr_unrec_open * (cr_open_dt / cr_open) if cr_open else cr_unrec_open
        add("세액공제", -(credits_used + ((cr["dt_closing"] + cr_unrec_dt) - (cr["dt_opening"] + cr_unrec_dt_open))))
        add("농어촌특별세", tc.get("rural_special_tax", 0))
        add("토지등양도소득·미환류소득 법인세", tc.get("land_transfer_tax", 0) + tc.get("unreturned_income_tax", 0))

        # 미인식 이연법인세자산의 변동 (차이 금액의 증감 × 적용세율; 세율 재측정분은 손익 영향이 없다)
        unrec_eff = (tc.get("donation_excess", 0) - tc.get("donation_carryover_deduction", 0)) * rate
        by_name = {i["name"]: i for i in self.res["dt_items"]}
        for nm, u in self.res["unrec"]["temp"].items():
            it = by_name.get(nm)
            if it is not None and it.get("equity_link"):
                continue
            unrec_eff += (u - self._unrec_opening_amount(nm, u, it)) * rate
        nol = self.res["nol"]
        nol_unrec_open = self.prior.res["nol"]["unrec"] if self.prior else self._opening_unrec(
            "unrecognized_nol_opening", nol["opening"], nol["dt_opening"], "이월결손금")
        unrec_eff += (nol["unrec"] - nol_unrec_open) * rate
        unrec_eff += cr_unrec_dt - cr_unrec_dt_open
        add("미인식 이연법인세자산의 변동", unrec_eff)

        # 자적을표 밖의 일시적차이: 세무조정과 이연법인세가 1:1로 대응하지 않는다
        sbp_done = False
        for it in self.res["dt_items"]:
            if it["kind"] != "temp" or it.get("equity_link") or it.get("exclude") or not it.get("outside_yubo"):
                continue
            label = it.get("recon_label") or it.get("name")
            if it.get("sbp_cumulative_cost") is not None:
                add(it.get("recon_label") or "주식기준보상", sbp_adj * rate - it["col_pl"])
                sbp_done = True
            else:
                add(label, -it["col_pl"])
        if sbp_adj and not sbp_done:
            add("주식기준보상", sbp_adj * rate)

        outside = sum(-(i["dt_closing"] - i["dt_opening"]) for i in self.res["dt_items"]
                      if i["kind"] == "outside" and not i.get("equity_link"))
        add("종속기업·관계기업 투자 관련 이연법인세", outside)

        rc = sum(i.get("rate_change", 0.0) for i in self.res["dt_items"]
                 if i["kind"] == "temp" and (not i.get("equity_link") or i.get("equity_initial_only")) and not i.get("exclude"))
        rc += nol.get("rate_change", 0.0)
        add("세율변동효과", -rc + float(self.d.get("rate_change_effect", 0)))
        pa = cur["prior_adj"]
        add("법인세추납액" if pa > 0 else "법인세환급액", pa)
        explained = base_tax + sum(v for _, v in rows)
        other = al["expense"] - explained
        rows.append(("기타", other))
        self.res["recon"] = dict(rate=rate, rate_basis=basis, base_tax=base_tax, rows=rows, other=other,
                                 effective=al["expense"] / pretax if pretax else None)
        lim = max(abs(al["expense"]) * 0.01, 10 * TOL)
        sme = self.meta.get("sme_special") and str(self.meta.get("standard", "KGAAP")).upper() == "KGAAP"
        if abs(other) > lim and not sme:     # 중소기업 특례는 유효세율 조정표를 공시하지 않는다
            hint = ""
            if cur.get("nol_used") and self.R.applied_rate is None:
                hint = (f" 당기에 이월결손금 {fmt(cur['nol_used'])}을 공제해 과세표준이 낮아졌고, 적용세율(과세표준의 평균세율 "
                        f"{pct(rate)})도 함께 낮아졌다. 이 차이가 '기타'에 모였을 수 있다. 회사가 쓰는 적용세율이 따로 있으면 "
                        "tax_rates.applied_rate 로 지정한다.")
            self.warn("V11", f"유효세율 조정표 '기타' {fmt(other)}가 법인세비용의 1%를 넘음: 원인을 찾아 별도 행으로 표시 "
                             "(영구적차이 분류, 자본 귀속 누락, 소멸 연도 세율, 기초 이연법인세 입력 확인)." + hint)

    # ---------------- 7. 검증 ----------------
    # ---------------- 12개월 구분 (K-IFRS 제1118호 문단 97 / 종전 제1001호 문단 61) ----------------
    def split12(self):
        """보고기간 후 12개월 이내·이후에 회수·결제될 이연법인세 (상계 전 총액).
        일시적차이는 소멸 스케줄의 다음 연도 금액에 그 연도 세율을 곱해 나누고,
        결손금·세액공제는 expected_use에 적은 다음 연도 사용 예정액으로 나눈다(없으면 전액 12개월 후)."""
        ny = str(self.fy + 1)
        a12 = al = l12 = ll = 0.0
        for i in self.res["dt_items"]:
            d = i["dt_closing"]
            if not d:
                continue
            near = 0.0
            if i["kind"] == "temp" and i.get("gross_dt"):
                near = i.get("sched", {}).get(ny, 0) * self._year_rate(ny) * (d / i["gross_dt"])
            elif i["kind"] == "outside" and i.get("gross_dt"):
                near = i.get("sched", {}).get(ny, 0) * i["rate_used"] * (d / i["gross_dt"])
            near = min(max(near, 0.0), d) if d > 0 else max(min(near, 0.0), d)
            if d > 0:
                a12 += near; al += d - near
            else:
                l12 += near; ll += d - near
        nol, cr = self.res["nol"], self.res["credits"]
        nol_near = cr_near = 0.0
        if nol["dt_closing"] > 0 and nol["dt_gross"]:
            use = sum(min(float(n.get("expected_use", {}).get(ny, 0)), n["closing"]) for n in nol["rows"])
            rec_cfg = self.d.get("recoverability", {}) or {}
            tc_cfg = self.d.get("tax_computation", {}) or {}
            nr12 = rec_cfg.get("nol_limit_ratio", tc_cfg.get("nol_limit_ratio"))
            if nr12 is None and self.meta.get("sme") is False:
                nr12 = 0.8
            fti_ny = (rec_cfg.get("future_taxable_income") or {}).get(ny)
            if nr12 is not None and isinstance(fti_ny, (int, float)) and fti_ny >= 0:
                use = min(use, float(fti_ny) * float(nr12))
            nol_near = min(use * self._year_rate(ny) * nol["dt_closing"] / nol["dt_gross"], nol["dt_closing"])
        cr_gross = sum(c["closing"] * (1 - float(c.get("rural_special_tax_rate", 0))) for c in cr["rows"])
        if cr["dt_closing"] > 0 and cr_gross:
            use = sum(min(float(c.get("expected_use", {}).get(ny, 0)), c["closing"])
                      * (1 - float(c.get("rural_special_tax_rate", 0))) for c in cr["rows"])
            cr_near = min(use * cr["dt_closing"] / cr_gross, cr["dt_closing"])
        a12 += nol_near + cr_near
        al += nol["dt_closing"] - nol_near + cr["dt_closing"] - cr_near
        self.res["split12"] = dict(dta_within=a12, dta_after=al, dtl_within=l12, dtl_after=ll)

    def balance_tolerance(self):
        """결산 금액 대사(B1·B2, 워킹파일 잔액 대사)의 허용오차. 원 단위는 이연법인세 항목 수(결손금·세액공제 포함)."""
        if UNIT_KRW.get(self.meta.get("unit", "원"), 1) > 1:
            return TOL
        n = sum(1 for i in self.res.get("dt_items", []) if not i.get("exclude")) + 2
        return float(max(TOL, n))

    def validate(self):
        adj = self.res["adj"]
        # 자적을표 ↔ 유보 세무조정 대사
        temp_sum = sum(a["signed"] for a in adj["temp"])
        # 자적을표 밖에서 가져온 일시적차이(주식기준보상 추정손금, 신고조정을 하지 않은 감가상각의제 등)는 유보 조정과 짝이 없으므로 대사에서 뺀다
        rs = sum(i.get("increase", 0) - i.get("decrease", 0) for i in self.d.get("reserve_items", [])
                 if not i.get("outside_yubo"))
        outside = [i["name"] for i in self.d.get("reserve_items", []) if i.get("outside_yubo")]
        if outside:
            self.warn("R3", "자본금과적립금조정명세서(을) 밖의 일시적차이 " + ", ".join(outside) +
                      " — 세무기준액 산정 근거를 조서에 남길 것.", "정보")
        if self.d.get("reserve_items") is not None and abs(temp_sum - rs) > TOL:
            self.warn("R1", f"유보 세무조정 순액 {fmt(temp_sum)} ≠ 자적을표 당기증감 {fmt(rs)} (차이 {fmt(temp_sum - rs)}). 과세표준 영향이 0인 자본 관련 유보(재평가·OCI)는 짝이 되는 '기타' 조정과 함께 입력했는지 확인 (KICPA-2023-04).")
        for i in self.d.get("reserve_items", []):
            if i.get("equity_link") and not any(a.get("equity_item") == i["equity_link"] for a in adj["perm_eq"]) \
                    and i.get("increase", 0) - i.get("decrease", 0) != 0:
                self.warn("R2", f"'{i['name']}'이 자본('{i['equity_link']}')과 연결됐는데 대응하는 '기타' 세무조정(equity_item)이 없음. 확인 필요.", "정보")
        # 보고 금액 대사
        rep = self.d.get("reported", {})
        al, j = self.res["alloc"], self.res["journal"]
        # 원 단위 자료는 회사 워킹파일이 항목마다 원 미만을 반올림하므로 항목 수만큼 끝수 차이를 허용한다 (천원·백만원은 1)
        tol_b = self.balance_tolerance()
        if rep.get("income_tax_expense") is not None and abs(rep["income_tax_expense"] - al["expense"]) > tol_b:
            self.warn("B1", f"손익계산서 법인세비용 {fmt(rep['income_tax_expense'])} ≠ 계산 {fmt(al['expense'])} (차이 {fmt(rep['income_tax_expense'] - al['expense'])}).", "오류")
        if rep.get("net_deferred_tax") is not None and abs(rep["net_deferred_tax"] - j["net_closing"]) > tol_b:
            self.warn("B2", f"재무상태표 순이연법인세 {fmt(rep['net_deferred_tax'])} ≠ 계산 {fmt(j['net_closing'])}.", "오류")
        # 결산서 법인세비용을 따로 주지 않았으면 소득금액조정합계표의 법인세비용 손금불산입(엔진이 뺀 행)과 대사한다.
        # 세무조정계산서는 결산 확정 뒤 작성하므로 보통 같다. 다르면 부호·자본 귀속·측정세율을 다시 본다
        if rep.get("income_tax_expense") is None:
            booked = sum(float(a["amount"]) for a in self.res["adj"]["excluded"] if a["type"] in ADD_TYPES)
            if booked and abs(booked - al["expense"]) > TOL + 1:
                self.warn("B3", f"소득금액조정합계표의 법인세비용 손금불산입 {fmt(booked)} ≠ 계산 법인세비용 {fmt(al['expense'])} "
                                f"(차이 {fmt(booked - al['expense'])}). 세무조정계산서를 결산 확정 뒤 작성했으면 두 금액이 같다. "
                                "일시적차이의 부호(가산할 차이는 음수), 자본 귀속(equity_link), 소멸 연도 세율을 다시 본다. "
                                "가결산 추정 법인세비용으로 세무조정했으면 차이가 날 수 있으니 그 사실을 적는다.")
        # 감가상각의제는 세무기준액을 줄이므로 가산할 일시적차이(음수)다
        for i in self.d.get("reserve_items", []):
            if "이연법인세" in re.sub(r"\s", "", str(i["name"])) and not i.get("exclude") and \
                    (i.get("opening", 0) or i.get("increase", 0) or i.get("decrease", 0)):
                self.warn("D12", f"'{i['name']}'은 자본금과적립금조정명세서(을)에 적힌 이연법인세자산(부채) 자체의 유보로 보인다. "
                                 "일시적차이가 아니라서 여기에 세율을 곱하면 이연법인세를 이중으로 잡는다. 이 항목에 exclude: true 를 "
                                 "넣는다. 입력대로 계산했다.")
            # 즉시상각의제(자산으로 볼 지출을 비용 처리해 손금불산입한 유보)는 차감할 차이라 양수가 정상이다
            if ("상각의제" in i["name"] or "감가상각 의제" in i["name"]) and "즉시상각" not in re.sub(r"\s", "", i["name"]):
                closing = i.get("opening", 0) + i.get("increase", 0) - i.get("decrease", 0)
                if closing > TOL:
                    self.warn("D8", f"'{i['name']}' 기말 {fmt(closing)}이 양수(차감할 차이)다. 감가상각의제는 의제액만큼 세무기준액이 "
                                    "장부금액보다 작아 가산할 일시적차이이므로 음수로 넣는다(법인세법 시행령 제30조). "
                                    "부호를 바꾸면 이연법인세자산이 아니라 이연법인세부채가 된다.")
        # 결손금 만기
        for n in self.res["nol"]["rows"]:
            if n.get("expiry_year") and n["expiry_year"] < self.fy + 1 and n["closing"] > 0:
                self.warn("N1", f"{n.get('year_incurred')}년 발생 결손금 {fmt(n['closing'])}이 만기 도래: 소멸 처리 확인.")
        # 감면 소득
        if self.d.get("tax_exempt_business"):
            self.warn("V1", "감면·비과세 대상 사업의 소득 구간에서 소멸하는 차감할 차이는 세효과 0 (금감원 2017). 이연법인세자산 인식 대상에서 제외했는지 확인.")
        # 실현가능성 근거
        if self.res["rec_method"] == "full" and self.d.get("recent_losses_3y"):
            self.warn("V3", "최근 3년 연속 결손인데 이연법인세자산을 전액 인식: 실22.9 / 1012.35 설득력 있는 증거 필요 (금감원 2018).", "오류")
        # 자본과 연결된 유보 항목인데 연결된 유보 세무조정이 없다 (이름이 달라 연결이 끊긴 경우)
        for i in self.d.get("reserve_items", []):
            if not i.get("equity_link") or i.get("outside_yubo") or i.get("increase", 0) - i.get("decrease", 0) == 0:
                continue
            if not any(a.get("reserve_item", a["name"]) == i["name"] for a in adj["temp"]):
                self.warn("E1", f"'{i['name']}'은 자본('{i['equity_link']}')과 연결됐는데 이 항목에 연결된 유보·△유보 세무조정이 없다. "
                                f"소득금액조정합계표의 해당 행에 reserve_item: \"{i['name']}\" 을 넣는다(이름이 다르면 자본 귀속 "
                                "당기법인세가 틀린다).")
        # 복합금융상품 유보를 자본에 연결했는데 최초 인식분만 자본에 두는 구분이 없다: 상각·세율 변경분까지 자본으로 간다
        for i in self.d.get("reserve_items", []):
            # 발행 연도(기초 0, 감소 0)는 변동 전부가 최초 인식분이라 결과가 같다. 그 뒤 변동이 있을 때만 알린다
            if i.get("equity_link") and not i.get("equity_initial_only") and (i.get("opening", 0) or i.get("decrease", 0)) and \
                    any(w in str(i["name"]) + str(i["equity_link"]) for w in COMPOUND_WORDS + ("전환권조정",)):
                self.warn("E7", f"'{i['name']}'을 자본('{i['equity_link']}')에 연결했다. 이대로면 이 항목의 이연법인세 변동 전부(상각에 따른 "
                                "소멸, 세율 변경 포함)가 자본으로 간다. 복합금융상품은 최초 인식한 일시적차이의 이연법인세만 자본요소에 "
                                "직접 반영하고 그 뒤 변동은 당기손익으로 인식한다(제1012호 문단 23). equity_initial_only: true 와 "
                                "equity_initial_amount(당기에 최초 인식한 일시적차이, 가산할 차이는 음수. 발행 연도가 아니면 0)를 넣는다. 발행 "
                                "연도면 최초 인식 세무조정(전환권조정 손금산입·△유보)에도 reserve_item 을 적어 자본 귀속 당기법인세가 "
                                "겹치지 않게 한다. 입력대로 계산했다.")
        # 자본항목 '기타' 세무조정과 같은 금액·반대 방향의 유보 세무조정이 짝인데 그 유보에 equity_link 가 없다
        # (예: 전환사채 전환권대가 익금산입·기타 ↔ 전환권조정 손금산입·△유보). 이대로면 자본요소의 세효과가
        # 당기법인세 한계세율로 자본에 가고, 유보의 이연법인세는 손익으로 간다
        reserves = {r["name"]: r for r in self.d.get("reserve_items", [])}
        for a in adj["perm_eq"]:
            for t in adj["temp"]:
                r = reserves.get(t.get("reserve_item", t["name"]))
                if r is None or r.get("equity_link") or t.get("equity_item"):
                    continue
                words = "".join(str(x) for x in (a["name"], a["equity_item"], t["name"], r["name"]))
                if not any(w in words for w in COMPOUND_WORDS):
                    continue          # 금액만 우연히 같은 짝(자기주식처분이익과 충당금 추인 등)에는 알리지 않는다
                if a["signed"] * t["signed"] < 0 and abs(abs(a["signed"]) - abs(t["signed"])) <= TOL:
                    self.warn("E4", f"'{a['name']}'(소득처분 기타, 자본 '{a['equity_item']}')과 같은 금액의 반대 방향 유보 "
                                    f"'{t['name']}'이 짝을 이룬다(복합금융상품의 자본요소 등). 자본요소를 분리해 최초 인식하며 생긴 "
                                    "일시적차이의 이연법인세는 자본요소의 장부금액에 직접 반영하고, 그 뒤 이연법인세부채의 변동은 "
                                    "당기손익으로 인식한다(제1012호 문단 23). "
                                    f"reserve_items '{r['name']}'에 equity_link: \"{a['equity_item']}\", equity_kind: \"equity\", "
                                    "equity_initial_only: true, equity_initial_amount: <당기에 최초 인식한 일시적차이 금액(가산할 "
                                    "차이는 음수)> 을 넣는다. 금액이 우연히 같을 뿐이면 무시한다. 입력대로 계산했다.")
        # OCI 항목의 세전 발생액과 연결 유보의 당기 증감이 다르다 (기말 잔액이나 한쪽 증감만 넣은 경우)
        for e in self.d.get("equity_items", []):
            if e.get("kind") != "OCI" or e.get("pretax_change") is None:
                continue
            linked = [r for r in self.d.get("reserve_items", []) if r.get("equity_link") == e["name"] and not r.get("outside_yubo")]
            if not linked:
                continue
            mv = sum(r.get("increase", 0) - r.get("decrease", 0) for r in linked)
            if abs(abs(mv) - abs(float(e["pretax_change"]))) > TOL:
                self.warn("E5", f"기타포괄손익 '{e['name']}' 세전 발생액(pretax_change) {fmt(e['pretax_change'])}이 연결 유보의 당기 증감 "
                                f"{fmt(abs(mv))}과 다르다. pretax_change 는 당기 발생액(기말 − 기초)이다. 재분류(처분)로 당기손익에 옮긴 "
                                "금액처럼 차이의 이유가 있으면 그대로 두고 근거를 적는다.")
        # 이월세액공제 사용액 ↔ 세액조정계산서 공제감면세액
        tc = self.d.get("tax_computation", {})
        cr_used = sum(c.get("used", 0) for c in self.d.get("credit_carryforwards", []))
        tc_cr = tc.get("credits_min_tax", 0) + tc.get("credits_other", 0)
        if tc.get("total_tax_override") is None and cr_used > tc_cr + TOL:
            self.warn("N3", f"이월세액공제 표의 당기 사용액 합계 {fmt(cr_used)}이 세액 계산의 공제감면세액(credits_min_tax + "
                            f"credits_other) {fmt(tc_cr)}보다 크다. 쓴 공제만큼 당기 세액이 줄었는지 대조한다.")
        # 이연법인세 측정세율
        measured = any(not i.get("exclude") and (i.get("closing") or i.get("opening")) for i in self.res["dt_items"]) \
            or self.res["nol"]["closing"] or self.res["nol"]["opening"] or self.res["recon"]["rate_basis"] == "예상세율"
        if self.R.fallback_keys and measured:
            ks = ", ".join({"default_later": "later", "opening": "기초 추정"}.get(k, k) for k in self.R.fallback_keys)
            self.warn("T6", f"이연법인세 측정세율(tax_rates.deferred)이 없는 연도({ks})에 최고 한계세율 "
                            f"{pct(self.R.marginal(float('inf')))}를 썼다. 소멸 연도의 예상 세율(default, by_year) 또는 "
                            "예상 과세표준(expected_taxable_income)을 넣는다.")
        if self.R.eti_fallback:
            ks = ", ".join({"default_later": "later", "opening": "기초 추정"}.get(k, k) for k in self.R.eti_fallback)
            y = list(self.R.eti_fallback.values())[-1]
            self.warn("T7", f"expected_taxable_income 에 default 가 없어 {ks} 에는 마지막 연도({y})의 예상 과세표준을 썼다. "
                            "default 를 넣는다.")

    def run(self):
        self.classify()
        self.compute_current()
        self.compute_deferred()
        self.allocate()
        self.journal()
        self.split12()
        self.reconciliation()
        self.validate()
        return self


# ---------------------------------------------------------------------------
# 주석 렌더링
# ---------------------------------------------------------------------------
def table(headers, rows, align=None):
    """align: 열마다 'l' 또는 'r' 문자열 (예: "lrll"). 없으면 첫 열 왼쪽, 나머지 오른쪽."""
    align = align or ("l" + "r" * (len(headers) - 1))
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join("---" if a == "l" else "---:" for a in align) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(out)


def cols(periods, fn):
    """당기, 전기 순서 값 리스트."""
    return [fmt(fn(p)) for p in reversed(periods)]


def render_kgaap(periods, meta):
    P = list(periods)
    cur = P[-1]
    hdr = ["구분", "당기"] + (["전기"] if len(P) > 1 else [])
    u = meta.get("unit", "원")
    L = [f"## {meta.get('note_no', 'XX')}. 이연법인세", "", "### (1) 법인세비용의 산출내역", f"(단위: {u})", ""]

    def cur_tax(p):
        return p.res["current"]["total"] + p.res["current"]["prior_adj"]
    # 표시 숫자로 풋팅: 당기법인세 + 이연(일시적) + 이연(결손금 등) + 자본 직접 반영 = 법인세비용
    k1 = {id(p): foot_ints([cur_tax(p), -sum(i["dt_closing"] - i["dt_opening"] for i in p.res["dt_items"]),
                            p.res["alloc"]["deferred_expense_nol"],
                            -(p.res["alloc"]["eq_total_current"] + p.res["alloc"]["eq_total_deferred"])],
                           p.res["alloc"]["expense"], keep=(0,)) for p in P}
    rows = [
        ["당기법인세부담액" + ("(*)" if any(p.res["current"]["prior_adj"] for p in P) else "")] + cols(P, lambda p: k1[id(p)][0]),
        ["일시적차이로 인한 이연법인세 변동액"] + cols(P, lambda p: k1[id(p)][1]),
        ["세무상 결손금 등으로 인한 이연법인세 변동액"] + cols(P, lambda p: k1[id(p)][2]),
    ]
    rows.append(["총 법인세효과"] + cols(P, lambda p: sum(k1[id(p)][:3])))
    rows.append(["자본에 직접 반영된 법인세"] + cols(P, lambda p: k1[id(p)][3]))
    if meta.get("discontinued"):
        rows.append(["중단사업손익에 직접 반영된 법인세비용"] + ["XXX"] * len(P))
    rows.append(["법인세비용"] + cols(P, lambda p: p.res["alloc"]["expense"]))
    L.append(table(hdr, rows))
    for p in reversed(P):
        pa = p.res["current"]["prior_adj"]
        if pa:
            L.append(f"\n(*) {p.d.get('label', p.fy)}: 전기 법인세 {'추납액' if pa > 0 else '환급액'} {fmt(abs(pa))}을 {'가산' if pa > 0 else '차감'}한 금액입니다.")

    # (2) 자본에 직접 반영된 법인세
    names = []
    for p in P:
        for k in p.res["alloc"]["equity"]:
            if k not in names:
                names.append(k)
    L += ["", "### (2) 자본에 직접 반영된 법인세", f"(단위: {u})", ""]
    if names:
        rows = [[k] + [fmt(-p.res["alloc"]["equity"].get(k, {}).get("tax_charged", 0)) for p in reversed(P)] for k in names]
        L.append(table(hdr, rows))
    else:
        L.append("해당사항 없음")

    # (3) 관계 설명
    L += ["", "### (3) 법인세비용차감전순손익과 법인세비용간의 관계", f"(단위: {u})", ""]
    labels = []
    for p in P:
        for k, _ in p.res["recon"]["rows"]:
            if k not in labels:
                labels.append(k)
    ri = {id(p): recon_ints(p) for p in P}
    rows = [["법인세비용차감전순이익"] + cols(P, lambda p: p.res["current"]["pretax"]),
            ["적용세율에 따른 법인세"] + cols(P, lambda p: ri[id(p)][0]),
            ["조정사항"] + cols(P, lambda p: ri[id(p)][2] - ri[id(p)][0])]
    for k in labels:
        rows.append([f"- {k}"] + [fmt(ri[id(p)][1].get(k, 0)) for p in reversed(P)])
    rows.append(["법인세비용"] + cols(P, lambda p: ri[id(p)][2]))
    rows.append(["유효세율(*)"] + [pct(p.res["recon"]["effective"]) for p in reversed(P)])
    L.append(table(hdr, rows))
    L.append("\n(*) 법인세비용 / 법인세비용차감전순이익")
    L.append(f"\n적용세율은 법인세율과 지방소득세율을 합산한 {pct(cur.res['recon']['rate'])}입니다.")

    # (4) 증감
    for p in reversed(P):
        L += ["", f"### (4) 일시적차이 및 이연법인세자산(부채)의 증감 — {p.d.get('label', p.fy)}", f"(단위: {u})", ""]
        groups = {}
        for i in p.res["dt_items"]:
            if i["kind"] == "outside" and not i.get("recognize"):
                continue
            g = groups.setdefault(i.get("bs_account", i["name"]), [0, 0, 0, 0, 0, 0])
            inc, dec = i.get("increase", 0), i.get("decrease", 0)
            if i["kind"] == "outside":
                inc, dec = i["closing"] - i.get("opening", 0), 0
            for idx, v in enumerate([i.get("opening", 0), inc, dec, i["closing"], i["dt_opening"], i["dt_closing"]]):
                g[idx] += v
        nol = p.res["nol"]
        if nol["closing"] or nol["opening"]:
            groups["세무상결손금"] = [nol["opening"], nol["incurred"], nol["used"], nol["closing"], nol["dt_opening"], nol["dt_closing"]]
        cr = p.res["credits"]
        if cr["closing"] or cr["dt_opening"]:
            o = sum(c.get("opening", 0) for c in cr["rows"])
            groups["이월세액공제"] = [o, sum(c.get("incurred", 0) for c in cr["rows"]),
                                     sum(c.get("used", 0) + c.get("expired", 0) for c in cr["rows"]), cr["closing"],
                                     cr["dt_opening"], cr["dt_closing"]]
        tot = [sum(g[i] for g in groups.values()) for i in range(6)]
        # 표시 숫자로 풋팅: 열마다 반올림한 행의 합 = 반올림한 합계
        colints = [foot_ints([g[i] for g in groups.values()]) for i in range(6)]
        rows = [[k] + [fmt(colints[i][j]) for i in range(6)] for j, k in enumerate(groups)]
        rows.append(["합계"] + [fmt(v) for v in tot])
        L.append(table(["계정과목", "차이 기초", "증가", "감소", "차이 기말", "이연법인세 기초", "이연법인세 기말"], rows))
        unrec = p.res["unrec"]["temp"]
        if unrec or nol["unrec"]:
            parts = [f"{k} {fmt(v)}" for k, v in unrec.items()]
            if nol["unrec"]:
                parts.append(f"세무상결손금 {fmt(nol['unrec'])}")
            L.append(f"\n※ 실현가능성이 불확실하여 다음 차감할 일시적차이 등에 대하여는 이연법인세자산을 인식하지 않았습니다: {', '.join(parts)}")
        L.append("\n※ 차감할 일시적차이는 (+), 가산할 일시적차이는 (−)로 표시하였습니다.")

    # (5) 상계전 총액
    L += ["", "### (5) 상계전 총액기준에 의한 이연법인세자산 및 이연법인세부채", f"(단위: {u})", ""]
    rows = []
    for cls in ["유동", "비유동"]:
        r = [cls]
        for p in reversed(P):
            dta = sum(max(i["dt_closing"], 0) for i in p.res["dt_items"] if (i.get("classification", "비유동") == cls))
            dtl = sum(min(i["dt_closing"], 0) for i in p.res["dt_items"] if (i.get("classification", "비유동") == cls))
            if cls == p.d.get("nol_classification", "비유동"):
                dta += p.res["nol"]["dt_closing"] + p.res["credits"]["dt_closing"]
            r += [fmt(dta), fmt(dtl)]
        rows.append(r)
    h = ["구분"] + sum([[f"{p.d.get('label', p.fy)} 자산", f"{p.d.get('label', p.fy)} 부채"] for p in reversed(P)], [])
    L.append(table(h, rows))
    L.append(f"\n당기말 재무상태표: 이연법인세 순액 {fmt(cur.res['journal']['net_closing'])} (동일 과세당국 · 동일 유동/비유동 구분 내 상계).")

    # 서술 블록
    L += ["", "### 서술 사항", ""]
    rec = cur.res["rec_method"]
    if rec == "full" and not cur.res["nol"]["unrec"] and not cur.res["unrec"]["temp"] and not cur.res["credits"]["unrec"]:
        L.append("[실현가능성] 이연법인세자산에 대한 미래 실현가능성은 일시적 차이가 실현되는 기간동안 과세소득을 창출할 수 있는 회사의 능력, 전반적인 경제환경과 산업에 대한 전망 등 다양한 요소들을 고려하여 평가합니다. 회사는 주기적으로 이러한 사항들을 검토하고 있으며, 당기말 현재 모든 차감할 일시적 차이에 대하여 실현가능성이 있다고 판단하여 이연법인세자산을 인식하였습니다.")
    elif rec == "none":
        L.append("[실현가능성] 이연법인세자산에 대한 미래 실현가능성은 회사의 성과, 전반적인 경제환경과 산업에 대한 전망, 향후 예상수익, 세액공제와 이월결손금의 공제가능기간 등 다양한 요소들을 고려하여 평가합니다. 회사는 주기적으로 이러한 사항들을 검토하고 있으며, {근거: 예) 최근 3년동안 누적 손실이 발생하여} 당기말 현재 모든 차감할 일시적 차이에 대하여 실현가능성이 없다고 판단하여 이연법인세자산을 인식하지 않았습니다.")
    else:
        L.append("[실현가능성] 이연법인세자산에 대한 미래 실현가능성은 회사의 성과, 전반적인 경제환경과 산업에 대한 전망, 향후 예상수익, 세액공제와 이월결손금의 공제가능기간 등 다양한 요소들을 고려하여 평가합니다. 당기말 현재 회사는 실현가능성이 없는 차감할 일시적차이 등을 제외한 일시적 차이에 대해서 이연법인세자산을 인식하였으며, 동 금액은 미래 과세소득에 대한 추정이 변경된다면 변경될 수 있습니다.")
    ob_un = [i for i in cur.res["dt_items"] if i["kind"] == "outside" and not i.get("recognize")]
    land = cur.d.get("land_revaluation_unrecognized")
    if ob_un or land:
        parts = [f"{i['name']} 관련 일시적차이 {fmt(abs(i['closing']))}" for i in ob_un]
        if land:
            parts.append(f"사업용 유형자산인 토지의 일시적차이 {fmt(land)}")
        L.append(f"\n[이연법인세부채로 인식되지 않은 일시적차이] {', '.join(parts)}에 대하여는 이연법인세부채를 인식하지 않았습니다.")
    un_rows = [[k, "-", fmt(v)] for k, v in cur.res["unrec"]["temp"].items()]
    for n in cur.res["nol"]["rows"]:
        pass
    if cur.res["nol"]["unrec"]:
        un_rows.append(["이월결손금", "만기별 기재", fmt(cur.res["nol"]["unrec"])])
    if cur.res["credits"]["unrec"]:
        un_rows.append(["이월세액공제", "만기별 기재", fmt(cur.res["credits"]["unrec"])])
    for o in cur.d.get("recoverability", {}).get("unrecognized_other", []):
        un_rows.append([o["name"], str(o.get("expiry", "-")), fmt(o.get("amount", 0))])
    if un_rows:
        L += ["", "[이연법인세자산으로 인식하지 않은 일시적차이 등]", "", table(["구분", "만기", "금액"], un_rows)]
    nol = cur.res["nol"]
    if nol["incurred"] or nol["opening"]:
        if not nol["incurred"]:
            line = "(1) 당기에 발생한 세무상결손금은 없습니다."
        elif nol["unrec"] + TOL >= nol["incurred"]:
            line = (f"(1) 당기에 발생한 세무상결손금 {fmt(nol['incurred'])}에 대하여는 실현가능성이 불확실하여 "
                    "이연법인세자산을 인식하지 않았습니다.")
        else:
            line = (f"(1) 당기에 발생한 세무상결손금 {fmt(nol['incurred'])}에 대하여 법인세효과 "
                    f"{fmt(max(nol['dt_closing'] - nol['dt_opening'], 0))}을 이연법인세자산으로 인식하였으며, "
                    "동 금액을 당기순이익에 반영하였습니다.")
        L += ["", "[세무상결손금과 관련된 사항]", line]
        if nol["unrec"]:     # 미인식 결손금이 있을 때만 (22.61의 결손금 관련 기재)
            L += ["(2) {이연법인세자산을 인식하지 않은 결손금의 이후 반영 가능성 기재}",
                  "(3) {이연법인세자산을 인식하지 않은 결손금 중 당기 소멸분 기재}"]
    # 서술의 금액은 표 (3)의 '세율변동효과' 행과 같아야 한다 (결손금 재측정 포함)
    rc = next((v for k, v in cur.res["recon"]["rows"] if k == "세율변동효과"), 0.0)
    if abs(rc) >= 1:
        L.append(f"\n[세법의 변경에 따른 변동] 누적일시적차이의 법인세효과는 당해 일시적차이가 소멸되는 회계연도의 미래예상세율을 적용하여 계산하였으며, 세율 변경에 따른 기초 이연법인세 재측정으로 법인세비용이 {fmt(abs(rc))} {'증가' if rc > 0 else '감소'}하였습니다.")
    if meta.get("pillar2"):
        L.append("\n### (6) 필라2 법인세\n회사는 필라2 규칙과 관련되는 이연법인세의 인식 및 공시에 대한 예외 규정을 적용하였습니다. 당기 중 필라2 법인세와 관련하여 인식한 당기법인세비용(수익)은 XX입니다.")
    return "\n".join(L)


# ---------------------------------------------------------------------------
# K-IFRS 표시 기준: 종전 제1001호 / 제1118호 (2027.1.1 이후 시작 회계연도, 조기적용 가능)
# 법인세 주석의 숫자는 제1012호가 정하므로 두 기준에서 같다. 달라지는 것은
# 문단 인용, 법인세 범주(외환차이), 경영진이 정의한 성과측정치(MPM)의 법인세효과, 최초 적용 연도의 비교기간 조정이다.
# ---------------------------------------------------------------------------
CITE = {
    "1001": {"name": "제1001호", "noncurrent": "제1001호 문단 56", "split12": "제1001호 문단 61",
             "oci_tax": "제1001호 문단 90·91", "reclass": "제1001호 문단 92", "reval_reclass": "제1001호 문단 96"},
    "1118": {"name": "제1118호", "noncurrent": "제1118호 문단 98", "split12": "제1118호 문단 97",
             "oci_tax": "제1118호 문단 93~95", "reclass": "제1118호 문단 90", "reval_reclass": "제1118호 문단 B89",
             "tax_category": "제1118호 문단 67", "fx_general": "제1118호 문단 B65·B68",
             "mpm": "제1118호 문단 123⑷·⑸, B141, B142", "transition": "제1118호 문단 C2·C3"},
}


def presentation_basis(meta, fy, start_date=None):
    """제1118호는 2027년 1월 1일 이후 최초로 시작하는 회계연도부터 적용한다(문단 C1).
    비역년 결산이면 기간의 start_date(예: "2026-04-01")로 판정한다. 없으면 year 를 시작 연도로 본다."""
    v = str(meta.get("presentation", "auto")).lower().replace("k-ifrs", "").replace("kifrs", "").strip()
    if v in ("1118", "ifrs18"):
        return "1118"
    if v in ("1001", "ias1"):
        return "1001"
    if meta.get("early_adopt_1118"):
        return "1118"
    if start_date:
        return "1118" if str(start_date)[:10] >= "2027-01-01" else "1001"
    return "1118" if int(fy) >= 2027 else "1001"


def period_word(P, p):
    """표 제목의 기간 이름: col_label 이 없으면 마지막 기간은 '당기', 그 앞은 '전기'."""
    return p.d.get("col_label") or ("당기" if p is P[-1] else "전기")


def col_head(P):
    out = []
    for idx, p in enumerate(reversed(P)):
        out.append(p.d.get("col_label") or ("당기" if idx == 0 else "전기"))
    return out


def render_ifrs(periods, meta):
    P = list(periods)
    cur = P[-1]
    n = len(P)
    hdr = ["구 분"] + col_head(P)
    u = meta.get("unit", "원")
    unit_txt = {"천원": "천원", "백만원": "백만원"}.get(u, "원")
    who = "연결회사" if meta.get("consolidated") else "회사"
    basis = presentation_basis(meta, cur.fy, cur.d.get("start_date"))
    blank = [""] * n
    pretax_label = meta.get("pretax_label", "법인세비용차감전순이익")
    L = [f"## {meta.get('note_no', 'XX')}. 법인세비용", ""]
    if basis == "1118" and meta.get("early_adopt_1118") and meta.get("include_1118_c1_note"):
        L += [f"{who}는 2027년 1월 1일 이후 최초로 시작하는 회계연도부터 시행되는 기업회계기준서 제1118호 '재무제표의 표시와 공시'를 당기부터 조기 적용하였습니다(기업회계기준서 제1118호 문단 C1).", ""]

    # 표 1 법인세비용의 구성
    ct = lambda p: p.res["current"]["total"]
    pa = lambda p: p.res["current"]["prior_adj"]
    eqc = lambda p: -p.res["alloc"]["eq_total_current"]
    d_tmp = lambda p: p.res["alloc"]["deferred_expense_temp"]
    d_nol = lambda p: -((p.res["nol"]["dt_closing"] - p.res["nol"]["dt_opening"]) - p.res["nol"].get("col_eq", 0.0))
    d_cr = lambda p: -((p.res["credits"]["dt_closing"] - p.res["credits"]["dt_opening"]) - p.res["credits"].get("col_eq", 0.0))
    nz = lambda f: any(abs(f(p)) >= 0.5 for p in P)
    # 표시 숫자로 풋팅: 여섯 칸의 반올림 합 = 반올림한 법인세비용 (당기법인세부담액은 되도록 고치지 않는다)
    t1 = {id(p): foot_ints([ct(p), pa(p), eqc(p), d_tmp(p), d_nol(p), d_cr(p)], p.res["alloc"]["expense"], keep=(0,))
          for p in P}
    c1 = lambda i: (lambda p: t1[id(p)][i])
    rows = [["당기법인세:", *blank], ["당기법인세부담액"] + cols(P, c1(0))]
    if nz(pa):
        rows.append(["과거기간 법인세에 대하여 당기에 인식한 조정사항"] + cols(P, c1(1)))
    if nz(eqc):
        rows.append(["자본에 직접 반영된 당기법인세"] + cols(P, c1(2)))
    rows.append(["소 계"] + cols(P, lambda p: sum(t1[id(p)][:3])))
    rows.append(["이연법인세:", *blank])
    rows.append(["일시적차이로 인한 이연법인세 변동액"] + cols(P, c1(3)))
    if nz(d_nol):
        rows.append(["이월결손금으로 인한 이연법인세 변동액"] + cols(P, c1(4)))
    if nz(d_cr):
        rows.append(["이월세액공제로 인한 이연법인세 변동액"] + cols(P, c1(5)))
    rows.append(["소 계"] + cols(P, lambda p: sum(t1[id(p)][3:])))
    rows.append(["법인세비용"] + cols(P, lambda p: p.res["alloc"]["expense"]))
    L += ["(1) 당기 중 법인세비용의 주요 구성요소는 다음과 같습니다.", f"(단위: {u})", "", table(hdr, rows)]
    for p in reversed(P):
        fx = float(p.d.get("tax_fx_pl", 0) or 0)
        if fx and basis == "1118":
            L.append(f"\n{p.d.get('col_label', p.fy)} 법인세 관련 자산·부채에서 생긴 외환차이 {fmt(fx)}{unit_txt}은 "
                     "손익계산서의 법인세 범주에 법인세비용과 구분하여 표시하였습니다.")

    # 표 2 유효세율 조정표
    labels = []
    for p in P:
        for k, _ in p.res["recon"]["rows"]:
            if k not in labels:
                labels.append(k)
    rate_lbl = (f"적용세율({pct(cur.res['recon']['rate'])})(*)에 따른 법인세비용" if n == 1
                else "적용세율(*)에 따른 법인세비용")
    ri = {id(p): recon_ints(p) for p in P}
    rows = [[pretax_label] + cols(P, lambda p: p.res["current"]["pretax"]),
            [rate_lbl] + cols(P, lambda p: ri[id(p)][0]),
            ["조정사항:", *blank]]
    for k in labels:
        rows.append([k] + [fmt(ri[id(p)][1].get(k, 0)) for p in reversed(P)])
    rows.append(["소 계"] + cols(P, lambda p: ri[id(p)][2] - ri[id(p)][0]))
    rows.append(["법인세비용"] + cols(P, lambda p: ri[id(p)][2]))
    rows.append([f"유효세율 (법인세비용 ÷ {pretax_label})"] + [pct(p.res["recon"]["effective"]) for p in reversed(P)])
    L += ["", f"(2) 당기 중 {josa(pretax_label, '과', '와')} 법인세비용 간의 관계는 다음과 같습니다.", f"(단위: {u})", "", table(hdr, rows)]
    rb = cur.res["recon"]["rate_basis"]
    foot = {"과세표준": "당기 과세표준에 적용되는 법인세율과 지방소득세율을 반영한 평균세율입니다.",
            "예상세율": "당기 과세표준이 없어 이연법인세 측정에 적용한 예상 평균세율(지방소득세 포함)을 적용하였습니다."}.get(
        rb, "법인세율과 지방소득세율을 합산한 세율입니다.")
    if n > 1:
        foot += " (" + ", ".join(f"{p.d.get('col_label', p.fy)} {pct(p.res['recon']['rate'])}" for p in reversed(P)) + ")"
    L.append(f"\n(*) {foot}")

    # 표 3 이연법인세자산(부채)의 변동
    for p in reversed(P):
        L += ["", f"(3) {period_word(P, p)} 중 일시적차이 등의 증감에 따른 이연법인세자산(부채)의 변동내역은 다음과 같습니다.",
              f"(단위: {u})", ""]
        unrec_dt = p.res["unrec"]["temp_dt"]
        ded, tax = [], []
        any_acq = any(abs(i.get("col_acq", 0)) >= 0.5 for i in p.res["dt_items"])
        any_fx = any(abs(i.get("col_fx", 0)) >= 0.5 for i in p.res["dt_items"])
        width = 4 + int(any_acq) + int(any_fx)
        un_open_t = un_close_t = un_eq_t = 0.0
        star = []
        for i in p.res["dt_items"]:
            if i.get("exclude") or (i["kind"] == "outside" and not i.get("recognize")):
                continue
            uc = unrec_dt.get(i["name"], 0.0)
            uo = 0.0
            if uc:
                if p.prior:
                    uo = p.prior.res["unrec"]["temp_dt"].get(i["name"], 0.0)
                else:
                    given = p.d.get("recoverability", {}).get("unrecognized_dt_opening", {})
                    if i["name"] in given:
                        uo = float(given[i["name"]])
                    else:
                        ua = p._unrec_opening_amount(i["name"], p.res["unrec"]["temp"].get(i["name"], 0.0), i)
                        r_open = i.get("opening_rate")
                        if r_open is None:
                            r_open = p.R.dt_rate("opening")
                        uo = ua * r_open
                star.append(i["name"])
            g_open, g_close = i["dt_opening"] + uo, i["dt_closing"] + uc
            if i.get("equity_link"):
                # 자본(OCI)과 연결된 항목의 미인식 변동은 자본 열에 둔다 (손익 효과가 없다)
                v = [g_open, i["col_pl"], i["col_oci"] + i["col_eq"] + (uc - uo)]
                eq_unrec = uc - uo
            else:
                v = [g_open, i["col_pl"] + (uc - uo), i["col_oci"] + i["col_eq"]]
                eq_unrec = 0.0
            if any_acq:
                v.append(i["col_acq"])
            if any_fx:
                v.append(i["col_fx"])
            v.append(g_close)
            if all(abs(x) < 0.5 for x in v):
                continue
            un_open_t += uo
            un_close_t += uc
            un_eq_t += eq_unrec
            lbl = i.get("note_label") or i["name"]
            if uc:
                lbl += "(*)"
            (tax if (g_close or g_open) < 0 else ded).append([lbl] + v)
        nolr, crr = p.res["nol"], p.res["credits"]
        carry = []
        for nm, o, c, eq_c in [("이월결손금", nolr["dt_opening"], nolr["dt_closing"], nolr.get("col_eq", 0.0)),
                               ("이월세액공제", crr["dt_opening"], crr["dt_closing"], crr.get("col_eq", 0.0))]:
            if abs(o) >= 0.5 or abs(c) >= 0.5:
                carry.append([nm, o, (c - o) - eq_c, eq_c] + [0.0] * (width - 4) + [c])
        tot = [0.0] * width
        grouped = [(title, grp_rows) for title, grp_rows in
                   [("차감할 일시적차이", ded), ("가산할 일시적차이", tax), ("이월결손금 및 이월세액공제", carry)] if grp_rows]
        body = [r for _, grp_rows in grouped for r in grp_rows]
        for r in body:
            for k in range(width):
                tot[k] += r[1 + k]
        un_row = None
        if star:
            if un_eq_t:
                un_row = [-un_open_t, -((un_close_t - un_open_t) - un_eq_t), -un_eq_t] + [0.0] * (width - 4) + [-un_close_t]
            else:
                un_row = [-un_open_t, -(un_close_t - un_open_t)] + [0.0] * (width - 3) + [-un_close_t]
        # 표시 정수로 풋팅: 기초·기말 열은 순액에, 행마다 변동 칸은 (기말 − 기초)에 맞춘다
        all_rows = [r[1:] for r in body] + ([un_row] if un_row else [])
        opens = foot_ints([r[0] for r in all_rows])
        closes = foot_ints([r[-1] for r in all_rows])
        ints = [[opens[j]] + foot_ints(r[1:-1], closes[j] - opens[j], force=True) + [closes[j]]
                for j, r in enumerate(all_rows)]
        col_sum = lambda rs: [sum(x[k] for x in rs) for k in range(width)]
        out = []
        j = 0
        for title, grp_rows in grouped:
            out.append([title] + [""] * width)
            for r in grp_rows:
                out.append(["  " + r[0]] + [fmt(x) for x in ints[j]])
                j += 1
        out.append(["소 계"] + [fmt(x) for x in col_sum(ints[:len(body)])])
        if un_row:
            out.append(["인식하지 않은 이연법인세자산(*)"] + [fmt(x) for x in ints[-1]])
            tot = [tot[k] + un_row[k] for k in range(width)]
        out.append(["이연법인세자산(부채) 순액"] + [fmt(x) for x in col_sum(ints)])
        h = ["구 분", "기초", "당기손익", "자본"] + (["사업결합"] if any_acq else []) + (["환산"] if any_fx else []) + ["기말"]
        L.append(table(h, out))
        if star:
            rec_p = p.d.get("recoverability", {})
            why, foot = rec_p.get("unrecognized_reason", {}), rec_p.get("unrecognized_footnote", {})
            if isinstance(foot, str):
                foot = {nm: foot for nm in star}
            for nm in star:
                it = next(x for x in p.res["dt_items"] if x["name"] == nm)
                if nm in foot:
                    L.append(f"\n(*) {foot[nm]}")
                else:
                    L.append(f"\n(*) {josa(it.get('note_label') or nm, '과', '와')} 관련한 차감할 일시적차이에 대하여는 "
                             f"이연법인세자산을 인식하지 않았습니다 (사유: {why.get(nm, '{사유 기재}')}).")
        if abs(tot[-1] - p.res["journal"]["net_closing"]) >= 0.5:
            p.warn("B3", f"표 3 순액 {fmt(tot[-1])} ≠ 분개의 순이연법인세 {fmt(p.res['journal']['net_closing'])}.", "오류")
        p.res["table3_net"] = tot[-1]

    # 표 4 실현가능성 판단과 미인식 내역
    rec = cur.d.get("recoverability", {})
    net = cur.res["journal"]["net_closing"]
    narrative = rec.get("narrative")
    if narrative:
        narrative = narrative.replace("{net}" + unit_txt, "{net}").replace("{net}", f"{fmt(net)}{unit_txt}")
    else:
        narrative = (f"{who}는 차감할 일시적차이 등이 소멸할 기간에 과세소득이 충분할 것으로 예상되는 범위에서 이연법인세자산을 "
                     "인식하였습니다. {실현가능성 판단의 근거: 예상 과세소득, 가산할 일시적차이의 소멸 일정 등} "
                     "당기말 현재 이연법인세자산으로 인식하지 않은 차감할 일시적차이 등은 다음과 같습니다.")
    L += ["", f"(4) {narrative}", f"(단위: {u})", ""]
    why = rec.get("unrecognized_reason", {})
    ulbl = rec.get("unrecognized_label", {})
    by_name = {i["name"]: i for i in cur.res["dt_items"]}
    un, un_dtl = [], []
    for i in cur.res["dt_items"]:
        if i["kind"] == "outside" and not i.get("recognize"):
            # 가산할 차이(이연법인세부채 미인식)는 차감할 차이 표와 따로 적는다
            (un_dtl if i["closing"] < 0 else un).append(
                [i.get("note_label") or (i["name"] + " 투자지분"), fmt(abs(i["closing"])), "-", i.get("reason", "{사유}")])
    for k, v in cur.res["unrec"]["temp"].items():
        it = by_name.get(k, {})
        un.append([ulbl.get(k) or it.get("note_label") or k, fmt(v), "-", why.get(k, "미래 과세소득의 불확실성")])
    def expiry_span(rows, given):
        """입력한 만료 연도가 있으면 그 범위를 쓴다(미인식분이 어느 연도분인지는 사람이 확정)."""
        if given:
            return given
        ys = sorted({int(r["expiry_year"]) for r in rows if r.get("expiry_year") and r.get("closing", 0) > 0})
        if not ys:
            return "{연도별 기재}"
        return f"{ys[0]}년" if len(ys) == 1 else f"{ys[0]}년~{ys[-1]}년"
    if cur.res["nol"]["unrec"]:
        un.append(["이월결손금", fmt(cur.res["nol"]["unrec"]), expiry_span(cur.res["nol"]["rows"], rec.get("nol_expiry")),
                   "미래 과세소득의 불확실성"])
    if cur.res["credits"]["unrec"]:
        un.append(["이월세액공제", fmt(cur.res["credits"]["unrec"]),
                   expiry_span(cur.res["credits"]["rows"], rec.get("credit_expiry")), "미래 과세소득의 불확실성"])
    for o in rec.get("unrecognized_other", []):
        un.append([o["name"], fmt(o.get("amount", 0)), str(o.get("expiry", "-")), o.get("reason", "{사유}")])
    L.append(table(["구 분", "금 액", "만료 시기", "인식하지 않은 사유"], un, "lrll") if un else "해당사항 없음")
    if un_dtl:
        L += ["", "당기말 현재 이연법인세부채로 인식하지 않은 종속기업 등 투자 관련 가산할 일시적차이는 다음과 같습니다.",
              f"(단위: {u})", "", table(["구 분", "금 액", "만료 시기", "인식하지 않은 사유"], un_dtl, "lrll")]

    # 표 5 회수·결제 시기 (12개월 구분)
    for p in reversed(P):
        s = p.res["split12"]
        # 표시 숫자로 풋팅: 합계 열(자산·부채)은 순액에, 12개월 이내 칸은 반올림, 12개월 후 칸은 합계 − 12개월 이내
        ta, tl = foot_ints([s["dta_within"] + s["dta_after"], s["dtl_within"] + s["dtl_after"]])
        aw, lw = r0(s["dta_within"]), r0(s["dtl_within"])
        rows = [["이연법인세자산", fmt(aw), fmt(ta - aw), fmt(ta)],
                ["이연법인세부채", fmt(lw), fmt(tl - lw), fmt(tl)],
                ["순 액", fmt(aw + lw), fmt(ta - aw + tl - lw), fmt(ta + tl)]]
        L += ["", f"(5) {period_word(P, p)}말 현재 이연법인세자산(부채)의 회수 및 결제 예상 시기는 다음과 같습니다.",
              f"(단위: {u})", "", table(["구 분", "12개월 이내", "12개월 후", "합 계"], rows),
              "\n위 금액은 상계 전 총액이며, 재무상태표에는 동일한 과세당국과 관련된 이연법인세자산과 부채를 상계한 순액을 표시하였습니다."]

    # 표 6 기타포괄손익과 자본에 직접 반영된 법인세
    lbl = {}
    for p in P:
        for e in p.d.get("equity_items", []):
            if e.get("note_label"):
                lbl[e["name"]] = e["note_label"]
        for r in p.d.get("reserve_items", []):
            if r.get("sbp_cumulative_cost") is not None and r.get("sbp_equity_label"):
                lbl[r.get("sbp_equity_item", "주식선택권")] = r["sbp_equity_label"]
    names = list(dict.fromkeys(k for p in P for k in p.res["alloc"]["equity"]))
    kind = {k: v["kind"] for p in P for k, v in p.res["alloc"]["equity"].items()}
    val = lambda p, k: -p.res["alloc"]["equity"].get(k, {}).get("tax_charged", 0.0)
    rows = []
    shown = []
    for title, sel in [("기타포괄손익:", lambda k: kind[k] == "OCI"), ("자본잉여금 및 자본조정:", lambda k: kind[k] != "OCI")]:
        ks = [k for k in names if sel(k) and any(abs(val(p, k)) >= 0.5 for p in P)]
        if ks:
            shown.append((title, ks))
    # 표시 숫자로 풋팅: 표에 나오는 행의 반올림 합 = 반올림한 합계
    order = [k for _, ks in shown for k in ks]
    t6 = {id(p): dict(zip(order, foot_ints([val(p, k) for k in order], sum(val(p, k) for k in names)))) for p in P}
    for title, ks in shown:
        rows.append([title, *blank])
        rows += [["  " + lbl.get(k, k)] + [fmt(t6[id(p)][k]) for p in reversed(P)] for k in ks]
    L += ["", "(6) 당기 중 기타포괄손익과 자본에 직접 반영된 법인세는 다음과 같습니다.", f"(단위: {u})", ""]
    if rows:
        rows.append(["합 계"] + [fmt(sum(val(p, k) for k in names)) for p in reversed(P)])
        L.append(table(hdr, rows))
    else:
        L.append("해당사항 없음")

    nxt = 7
    # 경영진이 정의한 성과측정치(MPM) 차이조정의 법인세효과 (제1118호만)
    mpm = cur.d.get("mpm") or meta.get("mpm")
    if mpm and basis == "1118":
        L += ["", render_mpm(cur, mpm, u, nxt)]
        nxt += 1
    elif mpm:
        cur.warn("P2", "MPM 입력이 있지만 표시 기준이 종전 제1001호이므로 MPM 법인세효과 공시를 만들지 않았다 "
                       "(MPM 공시는 제1118호에서 신설).", "정보")
    if meta.get("pillar2"):
        L.append(f"\n({nxt}) 필라2 법인세의 영향\n필라2 법률에 따라 … 관할국별 GloBE 유효세율과 최저한세율 15%의 차액에 대하여 "
                 "추가 세액을 납부해야 합니다. … 당기에 인식할 필라2 법인세비용은 XXX이며, 관련된 이연법인세 자산 부채의 인식 및 "
                 "공시에 대해서는 예외규정을 적용하였습니다.")
    return "\n".join(L)


MPM_METHOD = {
    "statutory": "해당 항목이 발생한 과세관할의 법정세율을 적용하여",
    "pro_rata": "해당 과세관할의 당기법인세와 이연법인세를 합리적으로 비례배분하여",
    "other": "{산정 방법 기재}",
}


def render_mpm(p, mpm, u, no):
    """MPM과 가장 직접 비교 가능한 중간합계의 차이조정, 조정 항목별 법인세효과·비지배지분 효과 (제1118호 문단 123⑷·⑸)."""
    eff = p.res["recon"]["effective"] or 0.0
    base = p.res["current"]["base"]
    default_rate = mpm.get("statutory_rate") or p.R.marginal(base if base > 0 else 0)
    rows = [[f"{mpm.get('subtotal', '영업이익')} (기준서상 중간합계)", fmt(mpm.get("subtotal_amount")), "", ""]]
    methods = []
    total = float(mpm.get("subtotal_amount", 0) or 0)
    for it in mpm.get("items", []):
        amt = float(it["amount"])
        m = it.get("method", "statutory")
        if it.get("tax_effect") is not None:
            tx = float(it["tax_effect"])
        elif not it.get("deductible", True):
            tx = 0.0
        elif m == "pro_rata":
            tx = -amt * eff
        elif m == "statutory":
            tx = -amt * float(it.get("rate", default_rate))
        else:
            tx = None
            p.warn("P3", f"MPM 조정 항목 '{it['name']}'의 법인세효과 산정 방법이 '{m}'인데 금액(tax_effect)이 없다.", "경고")
        nci = float(it.get("nci_effect", 0) or 0)
        methods.append((it["name"], m))
        total += amt
        rows.append([it["name"], fmt(amt), "{입력 필요}" if tx is None else fmt(tx), fmt(nci)])
    rows.append([f"{mpm.get('name', '조정영업이익')} (경영진이 정의한 성과측정치)", fmt(total), "", ""])
    L = [f"({no}) {josa(mpm.get('subtotal', '영업이익'), '과', '와')} 경영진이 정의한 성과측정치인 {mpm.get('name', '조정영업이익')} 간의 차이조정과 "
         "조정 항목별 법인세효과 및 비지배지분에 대한 효과는 다음과 같습니다.", f"(단위: {u})", "",
         table(["조정 항목", "금 액", "법인세효과", "비지배지분 효과"], rows)]
    used = list(dict.fromkeys(m for _, m in methods))
    if len(used) == 1:
        L.append(f"\n각 조정 항목의 법인세효과는 {MPM_METHOD.get(used[0], MPM_METHOD['other'])} 산정하였습니다.")
    elif used:
        L.append("\n조정 항목별 법인세효과는 다음과 같이 산정하였습니다. "
                 + " ".join(f"{nm}: {MPM_METHOD.get(m, MPM_METHOD['other'])} 산정." for nm, m in methods))
    if mpm.get("method_changed"):
        L.append("\n당기에 법인세효과 산정 방법을 변경하였습니다. {변경 내용과 그 이유 기재}")
        p.warn("P4", "MPM 법인세효과 산정 방법 변경: 그 변경과 영향을 이해할 수 있는 설명을 공시한다(제1118호 문단 124⑴). "
                     "이유(⑵)와 재작성 비교정보(⑶)의 문언은 MPM 자체의 변경·추가·중단을 다루므로 적용 여부를 판단한다.", "정보")
    return "\n".join(L)


def render_workpaper(P, meta):
    u = meta.get("unit", "원")
    L = ["# 법인세 계산 조서", ""]
    for p in P:
        c, a, al, j = p.res["current"], p.res["adj"], p.res["alloc"], p.res["journal"]
        L += [f"## {p.d.get('label', p.fy)} ({p.fy})", "",
              "### 1. 세무조정 분류", ""]
        rows = []
        for grp, nm in [("temp", "일시적(유보)"), ("perm_pl", "영구적-손익"), ("perm_eq", "영구적-자본")]:
            for x in a[grp]:
                rows.append([x["name"], x["type"], x.get("disposition", ""), nm, fmt(x["signed"])])
        L.append(table(["과목", "조정", "소득처분", "분류", "금액(±)"], rows))
        L += ["", "### 2. 과세표준 및 세액", "",
              table(["항목", "금액"], [
                  ["법인세비용차감전순이익", fmt(c["pretax"])],
                  ["세무조정 순액", fmt(c["net_adj"])],
                  ["각 사업연도 소득금액", fmt(c["income"])],
                  ["이월결손금 공제", fmt(c["nol_used"])],
                  ["과세표준", fmt(c["base"])],
                  ["산출세액(국세)", fmt(c["national"])],
                  ["총부담세액(국세, 공제·가산세 반영)", fmt(c["national_after"])],
                  ["지방소득세", fmt(c["local"])],
                  ["토지등양도·미환류·농특세", fmt(c["extras"])],
                  ["당기법인세부담액", fmt(c["total"])],
                  ["기납부세액(선급법인세)", fmt(c["prepaid"])],
                  ["당기법인세부채", fmt(c["payable"])],
                  ["당기 결손금 발생", fmt(c["loss"])],
              ])]
        L += ["", "### 3. 이연법인세", ""]
        rows = []
        for i in p.res["dt_items"]:
            rows.append([i["name"], {"temp": "일시적", "outside": "외부"}.get(i["kind"], i["kind"]), fmt(i.get("opening", 0)), fmt(i["closing"]),
                         pct(i.get("rate_used")) if i.get("rate_used") is not None else "-",
                         fmt(i.get("gross_dt", 0)), fmt(p.res["unrec"]["temp_dt"].get(i["name"], 0)),
                         fmt(i["dt_opening"]), fmt(i["dt_closing"]), i.get("equity_link") or "손익"])
        n = p.res["nol"]
        rows.append(["세무상결손금", "결손금", fmt(n["opening"]), fmt(n["closing"]), "-", fmt(n["dt_gross"]),
                     fmt(n["unrec_dt"]), fmt(n["dt_opening"]), fmt(n["dt_closing"]), "손익"])
        L.append(table(["항목", "구분", "기초차이", "기말차이", "세율", "총 DT", "미인식 DT", "DT 기초", "DT 기말", "귀속"], rows))
        L += ["", "### 4. 기말 통합 분개", ""]
        jr = [[f"(차) {k}", fmt(v), ""] for k, v in j["dr"]] + [[f"(대) {k}", "", fmt(v)] for k, v in j["cr"]]
        L.append(table(["계정", "차변", "대변"], jr))
        L += ["", f"- 법인세비용 = 손익 귀속 당기법인세 {fmt(al['current_pl'])} + 전기조정 {fmt(c['prior_adj'])} "
              f"+ 이연(일시적) {fmt(al['deferred_expense_temp'])} + 이연(결손금·공제) {fmt(al['deferred_expense_nol'])} = **{fmt(al['expense'])}**",
              f"- 이연법인세 순액: 기초 {fmt(j['net_opening'])}, 기말 {fmt(j['net_closing'])} (자산 {fmt(j['dta'])} / 부채 {fmt(-j['dtl'])})", ""]
    return "\n".join(L)


def render_transition(P, meta, basis):
    """표시 기준별 확인 사항. 숫자는 두 기준에서 같고 인용 문단과 추가 공시만 다르다."""
    if basis is None:
        return ""
    c = CITE[basis]
    L = ["# 표시 기준 확인 사항", "",
         f"- 이연법인세자산·부채는 유동·비유동 구분 표시 때 비유동으로 분류한다 ({c['noncurrent']}).",
         f"- 12개월 이내·이후 회수·결제 예상액 구분 (표 5): {c['split12']}.",
         f"- 기타포괄손익 항목별 법인세 (표 6): {c['oci_tax']}. 재평가잉여금 등은 재분류조정이 생기지 않는다 ({c['reval_reclass']}).",
         "- 유효세율 조정표와 법인세비용의 구성은 제1012호 문단 79~81이 정하므로 두 표시 기준에서 숫자가 같다."]
    if basis == "1118":
        L += [f"- 손익계산서: 법인세비용(수익)과 관련 외환차이는 법인세 범주에 분류한다 ({c['tax_category']}). "
              f"외환차이 일반 원칙과 과도한 원가·노력 예외는 {c['fx_general']}.",
              "- 법인세비용차감전손익은 경영진이 정의한 성과측정치가 아닌 중간합계로 열거되어 있다(제1118호 문단 118⑸). "
              "다만 표시가 의무인 합계는 아니므로 손익계산서의 실제 표시 이름을 표 2 첫 줄에 쓴다 (meta.pretax_label).",
              f"- MPM을 공시하면 조정 항목별 법인세효과와 비지배지분 효과, 산정 방법을 공시한다 ({c['mpm']}). "
              "산정 방법을 바꾸면 그 변경과 영향을 이해할 수 있는 설명을 공시한다(문단 124⑴).",
              f"- 최초 적용 연도에는 비교기간 손익계산서를 재작성하고 항목별 조정을 공시한다 ({c['transition']})."]
    return "\n".join(L) + "\n"


def render_validation(P):
    L = ["# 검증 결과", ""]
    any_msg = False
    for p in P:
        if not p.msgs:
            continue
        any_msg = True
        L.append(f"## {p.d.get('label', p.fy)}")
        for lvl, code, t in p.msgs:
            L.append(f"- [{lvl}] {code}: {t}")
        L.append("")
    if not any_msg:
        L.append("- 발견사항 없음")
    return "\n".join(L)


def sme_period(pd):
    """일반기업회계기준 제31장 중소기업 특례(문단 31.12): 법인세비용 = 법령에 따라 납부할 금액.
    이연법인세를 인식하지 않고, 자본거래 세무조정의 당기법인세도 자본에 나누지 않는다.
    주석만 바꾸면 분개·워킹파일·결과 JSON 에 이연법인세가 남아 주석과 숫자가 달라지므로 입력 단계에서 정리한다."""
    pd = json.loads(json.dumps(pd))
    for it in pd.get("reserve_items", []):
        it["exclude"] = True
        it["opening_dt"] = 0
        it.pop("equity_link", None)
    for adj in pd.get("tax_adjustments", []):
        if adj.pop("equity_item", None) is not None:
            adj["pl_permanent"] = True
    pd["equity_items"] = []
    pd["outside_basis"] = []
    pd["nol_opening_dt"] = 0
    pd["credit_opening_dt"] = 0
    pd["recoverability"] = {"method": "none"}
    return pd


def merge_rates(top, per):
    """기간별 tax_rates 를 최상위 tax_rates 위에 키 단위로 덮어쓴다(current·deferred 는 한 단계 안쪽까지).
    기간 쪽 값이 null 이면 그 키를 지운다(예: 최상위 flat 을 이 기간에서만 쓰지 않을 때)."""
    if not per:
        return top
    out = dict(top or {})
    for k, v in per.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            inner = dict(out[k])
            for kk, vv in v.items():
                if vv is None:
                    inner.pop(kk, None)
                else:
                    inner[kk] = vv
            out[k] = inner
        else:
            out[k] = v
    return out


def compute(data):
    """입력 JSON(dict)을 받아 계산까지 한다: 입력 정규화, 중소기업 특례 정리, 기간별 세율 병합, 기간 계산(전기 기말을 당기 기초로 이월),
    계산 뒤 붙이는 검증 메시지(표시 기준 P1·P5·P6, 특례 S1·S2, 필라2 P7). 렌더링과 파일 쓰기는 하지 않는다.
    반환: (정규화한 meta, Period 목록). 주석·조서 렌더링과 다른 도구(workpaper.py 등)가 같은 계산 결과를 쓰게 하는 입구다."""
    norm = InputNormalizer()
    data = norm.run(data)
    meta = data["meta"]
    unit_mult = UNIT_KRW[meta["unit"]]
    periods_in = data["periods"]
    sme = bool(meta.get("sme_special")) and meta["standard"] == "KGAAP"
    if sme:
        periods_in = [sme_period(pd) for pd in periods_in]
    periods, prior = [], None
    for pd in periods_in:
        rates = Rates(merge_rates(data.get("tax_rates"), pd.get("tax_rates")), unit_mult, pd["year"])
        p = Period(pd, meta, rates, prior).run()
        periods.append(p)
        prior = p
    periods[-1].msgs[0:0] = norm.notes
    std = meta["standard"]
    basis = presentation_basis(meta, periods[-1].fy, periods[-1].d.get("start_date")) if std != "KGAAP" else None
    if std == "KGAAP" and str(meta.get("presentation", "")).strip() in ("1118", "1001"):
        periods[-1].warn("P1", "일반기업회계기준에는 K-IFRS 제1118호·제1001호가 적용되지 않는다(제1118호 문단 2). "
                               "presentation 지정을 무시했다.", "정보")
    start = str(periods[-1].d.get("start_date") or "")[:10]
    early = (start < "2027-01-01") if start else periods[-1].fy < 2027
    if basis == "1118" and early:
        periods[-1].warn("P6", "제1118호 조기 적용: 조기 적용한 사실을 공시한다(제1118호 문단 C1).", "정보")
    if basis == "1118":
        if "first_1118_year" in meta or meta.get("early_adopt_1118") or not start:
            first = int(meta.get("first_1118_year", periods[-1].fy if meta.get("early_adopt_1118") else 2027))
            is_first = periods[-1].fy == first
        else:     # 비역년: 2027년 1월 1일 이후 처음 시작하는 회계연도가 최초 적용 연도
            is_first = "2027-01-01" <= start < "2028-01-01"
        if is_first:
            periods[-1].warn("P5", "제1118호 최초 적용 연도: 비교표시 전기 손익계산서를 소급 재작성하고 종전 금액과 항목별로 "
                                   "조정한 내역을 공시한다(제1118호 문단 C2·C3). 법인세비용 금액은 제1012호가 정하므로 그대로이고, "
                                   "법인세 관련 외환차이를 법인세 범주로 옮긴 금액이 있으면 그만큼 범주 합계가 달라진다(문단 67).", "정보")
    if meta.get("sme_special") and std != "KGAAP":
        periods[-1].warn("S2", "sme_special 은 일반기업회계기준 제31장 특례다. K-IFRS 회사에는 적용하지 않았다.", "경고")
    if sme:
        periods[-1].warn("S1", "중소기업 특례(제31장 문단 31.12): 이연법인세를 인식하지 않고 납부할 법인세를 법인세비용으로 했다. "
                               "자본거래 세무조정의 당기법인세도 법인세비용에 포함했다. 특례를 그만두면 제5장에 따라 "
                               "회계정책 변경으로 처리한다(문단 31.17). 연결재무제표에는 이연법인세를 반영한다(문단 22.59).", "정보")
    if meta.get("pillar2") and not sme:
        periods[-1].warn("P7", "필라2 문단에 채울 자리표시(…, XXX 등)가 남아 있다. 적용 대상 여부, 관할국, 필라2 당기법인세 "
                               "금액을 확인해 문장을 고친다.", "경고")
    return meta, periods


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("-o", "--out", default=".")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):      # UTF-8 이 아닌 콘솔에서 결과 파일을 다 쓴 뒤 print 로 실패하지 않게
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raw, read_notes = read_input(args.input)
    meta, periods = compute(raw)
    periods[-1].msgs[0:0] = read_notes
    std = meta["standard"]
    basis = presentation_basis(meta, periods[-1].fy, periods[-1].d.get("start_date")) if std != "KGAAP" else None
    if meta.get("sme_special") and std == "KGAAP":
        note = ("## 법인세 (중소기업 회계처리 특례)\n\n회사는 일반기업회계기준 제31장 중소기업 회계처리 특례에 따라 "
                "법령에 의하여 납부하여야 할 금액을 법인세비용으로 계상하고 있습니다.\n\n"
                f"당기 법인세비용: {fmt(periods[-1].res['current']['total'] + periods[-1].res['current']['prior_adj'])}")
    else:
        note = render_kgaap(periods, meta) if std == "KGAAP" else render_ifrs(periods, meta)
    head = f"# {meta.get('company', '')} 법인세 주석 ({'일반기업회계기준' if std == 'KGAAP' else 'K-IFRS'})"
    if std == "KGAAP":
        sub = "> 작성 기준: 일반기업회계기준 제22장 「법인세회계」"
    else:
        sub = ("> 작성 기준: K-IFRS 제1012호 「법인세」 / 표시: " +
               ("K-IFRS 제1118호 「재무제표 표시와 공시」" if basis == "1118" else "종전 K-IFRS 제1001호 「재무제표 표시」"))
    company = str(meta.get("company") or "company")
    base = safe_file_name(company)
    if base != company.replace(" ", "_"):
        periods[-1].warn("I8", f"회사명에 파일 이름으로 쓸 수 없는 글자가 있어 결과 파일 이름을 '{base}'로 했다.", "정보")
    md = "\n\n".join([head, sub, note, "---", render_workpaper(periods, meta), "---",
                       render_transition(periods, meta, basis), render_validation(periods)])
    os.makedirs(args.out, exist_ok=True)
    mdp = os.path.join(args.out, f"{base}_tax_note.md")
    open(mdp, "w", encoding="utf-8").write(md)

    def clean(o):
        if isinstance(o, dict):
            return {k: clean(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [clean(v) for v in o]
        if isinstance(o, float):
            return round(o, 4)
        return o
    out = [dict(label=p.d.get("label"), year=p.fy, current=p.res["current"], alloc=p.res["alloc"],
                journal=p.res["journal"], recon=p.res["recon"],
                dt_items=[{k: v for k, v in i.items() if k not in ("reversal_schedule",)} for i in p.res["dt_items"]],
                nol=p.res["nol"], credits=p.res["credits"], split12=p.res["split12"],
                messages=p.msgs) for p in periods]
    jp = os.path.join(args.out, f"{base}_tax_result.json")
    json.dump(clean(out), open(jp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    last = periods[-1]
    print(f"법인세비용 {fmt(last.res['alloc']['expense'])} | 당기법인세 {fmt(last.res['current']['total'])} | "
          f"순이연법인세 {fmt(last.res['journal']['net_closing'])} | 검증메시지 {sum(len(p.msgs) for p in periods)}건")
    print(mdp)
    print(jp)
    errors = [(code, t) for p in periods for lvl, code, t in p.msgs if lvl == "오류"]
    if errors:
        # 산출물은 썼지만 [오류]가 남았다. 뒤따르는 자동화가 이 결과를 확정본으로 쓰지 않게 종료 코드로 알린다
        print(f"[오류] 검증 오류 {len(errors)}건({', '.join(dict.fromkeys(c for c, _ in errors))})이 남아 있다. "
              "해결 전에는 주석을 확정하지 않는다. 종료 코드 2.", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
