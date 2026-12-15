# 입력 스키마 — `scripts/tax_note_engine.py`

금액은 모두 `meta.unit` 단위 (원 / 천원 / 백만원). 세율 구간은 **원 단위**로 적으면 엔진이 환산함.
부호 규칙: **차감할 일시적차이·유보 = (+)**, **가산할 일시적차이·△유보 = (−)** (자적을표 부호 그대로).

입력을 읽을 때 엔진이 표기 차이를 먼저 정리한다 (바꾼 것은 검증 결과에 정보·경고로 남는다).
- 파일 인코딩: UTF-8(BOM 있어도 됨). UTF-8 이 아니면 cp949(메모장 ANSI)로 읽고 정보 I1
- 숫자: 금액·세율·연도 칸에 문자열 `"1,234"`, `"(1,234)"`, `"△1,234"`, `"-"`(0), `"24.2%"`, `"2026"`, `"2038년"` 을 써도 숫자로 읽는다(정보 I2).
  못 읽는 값은 위치를 적고 멈춘다. 금액 칸이 `null` 이면 그 키가 없는 것으로 본다(기본값 0 또는 자동). 세율 칸이 1 을 넘으면(24.2) 퍼센트로 보고 100 으로 나눈다(경고 I5)
- 문자열은 NFC 로 정리(macOS 에서 붙여 온 한글). `type`·`disposition` 은 공백도 지운다(`"손금 불산입"` = `"손금불산입"`)
- 소득처분 표기 변형: `▲유보`·`Δ유보`·`(-)유보`·`-유보`·`유보감소`·`유보(감소)` 는 `△유보`, `유보(발생)`·`유보증가` 는 `유보` (정보 I6)
- 연도 키: `"2027년"` 은 `"2027"`. 금액 표(`reversal_schedule`, `opening_reversal_schedule`, `expected_use`, `future_taxable_income`)의
  구간 키 `"2028~2029"` 는 연도별로 똑같이 나누고 경고 I4. 세율 표(`by_year`, `expected_taxable_income`)의 구간 키는 멈춘다.
  `future_taxable_income` 의 키는 연도 또는 `later` 만 쓴다
- 결과 파일 이름: 회사명의 `/ \ : * ? " < > |` 는 `_` 로 바꾼다(정보 I8)

```jsonc
{
  "meta": {
    "company": "회사명",
    "standard": "KGAAP" | "KIFRS",  // "K-GAAP"·"일반기업회계기준"·"일반기업" = KGAAP, "K-IFRS"·"IFRS" = KIFRS. 없으면 KGAAP 로 보고 경고 I3. 그 밖은 멈춤
    "unit": "백만원",                // "원"|"천원"|"백만원". "백만 원"·"천 원"·"KRW million"·"KRW thousand" 등 동의어 허용. 없으면 원으로 보고 경고 I3. 그 밖은 멈춤
    "note_no": "23",                 // 주석 번호
    "consolidated": false,           // K-IFRS 문구 "연결회사/회사". true 인데 total_tax_override 가 없으면 경고 T12 (연결 세전이익에 세율을 매기므로)
    "sme": null,                     // 세법상 중소기업 여부(조세특례제한법 제6조 제1항). false 면 이월결손금 공제 한도 기본값이 80%
                                     // (법인세법 제13조 제1항), 최저한세 점검에 일반법인 구간 세율을 쓴다. true 면 100%·7%. 없으면 종전대로 100%·7%
    "nol_limit_general_from_year": 2023, // (선택) 일반법인 80% 한도를 기본으로 쓰는 첫 사업연도. 기본 2023 은 원문 미확인 설정 값이다.
                                     // 이보다 앞선 사업연도에 nol_limit_ratio·nol_used 없이 결손금을 공제하면 80% 로 계산하고 경고 T14
    "allocate_equity_nol_61a": false, // true 면 자본에 직접 인식한 항목 때문에 달라진 이월결손금·세액공제 사용액의 세효과를 자본에 배분
                                     // (제1012호 문단 61A·63). 기본값 false 는 손익에 둔다. periods[i] 에 적으면 그 기간만. 아래 "문단 61A 배분"
    "sme_special": false,            // 일반기업 31장 특례(31.12) → 법인세비용 = 납부할 법인세, 이연법인세·자본 배분 없음, 주석 간소화. K-IFRS 면 무시(S2)
    "pillar2": false,                // 필라2 문단 출력. 문단에 채울 자리표시(…, XXX)가 있어 경고 P7
    "discontinued": false,           // 중단사업 라인 출력(일반기업)
    "presentation": "auto",          // K-IFRS 표시 기준: "auto" | "1118" | "1001". auto = 2027년 이후 시작 회계연도면 1118
    "early_adopt_1118": false,       // 2027년 전 회계연도에 제1118호 조기 적용
    "first_1118_year": 2027,         // 제1118호 최초 적용 연도 (비교기간 재작성 확인 메시지 P5)
    "pretax_label": "법인세비용차감전순이익"  // 손익계산서의 실제 표시 이름 (표 2 첫 줄)
  },

  "tax_rates": {                     // 기간별 periods[i].tax_rates 는 이 값 위에 키 단위로 병합(current·deferred 안쪽 키까지). 기간 쪽 null 은 그 키를 지움
    "current": {
      "brackets": [[200000000,0.10],[20000000000,0.20],[300000000000,0.22],[null,0.25]], // 없으면 연도별 기본값 (아래)
      // 기본값: 2026 이후 사업연도 10/20/22/25% (법인세법 제55조 제1항 제1호, 법률 제21217호, 2026.1.1. 이후 개시 사업연도),
      // 2023~2025 사업연도 9/19/21/24% (개정 전 세율표는 원문 미확인, 정보 T11),
      // 2022 이전은 기본값이 없어 2026 구간을 쓰고 경고 T11. 2028 이후 사업연도는 2026 구간을 그대로 쓰고 정보 T11 (그 사이 개정은 직접 확인). 상한은 원 단위: 천원·백만원 단위에서 첫 상한이 100만 미만이면 경고 T9,
      // 마지막 구간이 [null, 세율] 이 아니면 경고 T10 (최상위 상한을 넘는 과세표준에 세금이 계산되지 않는다)
      "art55_1_2": false,            // true 면 법인세법 제55조 제1항 제2호 구간(200억원 이하 20%, 3,000억원 이하 22%, 초과 25%. 2026 이후 사업연도).
                                     // 제2호 대상 법인인지는 사람이 판단한다. brackets 를 직접 주면 무시
      "local_tax": "auto" | "none",  // auto = 과세표준 × 국세구간 × 10%. 모르는 값이면 none 으로 보고 경고 T8
      "flat": null                   // 단일세율(지방세 포함)을 쓸 때 0.30 등 → local 자동 none. local_tax "auto" 와 같이 주면 auto 를 무시하고 경고 T8
    },
    "deferred": {                    // 이연법인세 측정 세율(지방세 포함). 셋 다 없어 최고 한계세율(2026 구간 27.5%)을 쓰면 경고 T6
                                     // by_year·default 로 직접 준 세율이 당기 세율 구간의 범위(최저 구간 세율 ~ 최고 한계세율) 밖이면 경고 T13 (flat 을 쓰면 보지 않는다)
      "by_year": {"2027": 0.242},    // 소멸연도별 세율
      "default": 0.242,              // 그 밖의 연도 (by_year 만 주면 later·기초 추정에 최고 한계세율이 쓰이므로 default 도 넣는다)
      "expected_taxable_income": {"default": 10000}  // default 대신: 예상 과세소득으로 누진 평균세율 산출.
      // 평균세율은 round(값, 4) 로 반올림해 쓴다(by_year·default 와 같은 정밀도). 반올림은 Python round 결과 그대로라
      // 23.045% 는 0.2304 가 된다. default 가 없으면 마지막 연도 값을 쓰고 경고 T7
    },
    "applied_rate": null             // 표 2 적용세율 지정. 없으면 당기 과세표준의 평균세율(지방세 포함, 소수 넷째 자리)
  },

  "periods": [                       // 오래된 순서. 전기 → 당기. 전기 기말 DT가 당기 기초로 자동 이월
    {
      "label": "당기", "year": 2026,  // year = 회계연도 시작 연도. 비역년이면 "start_date": "2026-04-01" 도 적는다(제1118호 적용 판정)
      "pretax_income": 10000,        // 법인세비용차감전순이익 (결산서 당기순이익 아님)

      "tax_adjustments": [           // 소득금액조정합계표 전 항목
        {"name": "대손충당금 한도초과", "type": "손금불산입", "disposition": "유보", "amount": 300},
        {"name": "기업업무추진비 한도초과", "type": "손금불산입", "disposition": "기타사외유출", "amount": 200},
        {"name": "수입배당금 익금불산입", "type": "익금불산입", "disposition": "기타", "amount": 150, "pl_permanent": true},
        {"name": "자기주식처분이익", "type": "익금산입", "disposition": "기타", "amount": 200, "equity_item": "자기주식처분이익"},
        {"name": "FVOCI 평가이익", "type": "익금산입", "disposition": "기타", "amount": 500, "equity_item": "FVOCI 지분상품 평가손익"},
        {"name": "FVOCI 금융자산", "type": "익금불산입", "disposition": "△유보", "amount": 500}
        // type: 익금산입 | 손금불산입 | 손금산입 | 익금불산입
        // disposition: 유보 | △유보 | 기타사외유출 | 상여 | 배당 | 기타소득 | 기타
        // equity_item: 자본거래(자기주식처분손익·OCI 등) 영구적 차이 → 당기법인세를 자본에 귀속 (with-and-without)
        // pl_permanent: 소득처분 '기타'지만 손익 영구적 차이(수입배당금 익금불산입 등)일 때 true
        // 가산 쪽 법인세비용·법인세등·법인지방소득세·지방소득세·농어촌특별세 행은 자동 제외 (세전이익에서 출발하므로, 정보 C1)
        // 차감 쪽 법인세수익·법인세환급(액)·지방소득세·농어촌특별세 행은 빼지 않고 경고 C3. 법인세비용에 들어 있는 금액이면 지운다
        // 위 이름 규칙에 걸리지만 법인세비용과 무관한 행은 force_include: true. form_check.py E2 도 같은 이름 규칙을 쓴다
        // amount 는 양수로 적는다 (방향은 type). 음수면 입력대로 계산하고 경고 C4. 비어 있으면 0 으로 보고 경고 I7
        // disposition 이 비었거나 알아보지 못하면 영구적 차이(손익)로 처리하고 경고 C5
      ],

      "tax_computation": {           // 세액조정계산서 (별지 제3호) 대응
        "donation_excess": 0,        // 105 기부금 한도초과액
        "donation_carryover_deduction": 0, // 106
        "nol_used": null,            // 109 이월결손금 공제 (null이면 자동: 한도비율 적용)
        "nol_limit_ratio": 0.8,      // 기본값: meta.sme 가 false 면 0.8(정보 T5), 그 밖은 1.0(넣지 않고 결손금을 공제하면 경고 T5).
                                     // 일반법인 80%, 중소기업 등 100% (법인세법 제13조 제1항. 사업연도별 경과규정은 원문 미확인.
                                     // 80% 기본값은 meta.nol_limit_general_from_year(기본 2023) 이후 사업연도에만 경고 없이 쓴다)
        "nontaxable": 0,             // 110 비과세소득
        "income_deduction": 0,       // 111 소득공제
        "credits_min_tax": 0,        // 121 최저한세 적용대상 공제감면 (최저한세 반영 후 실제 공제액)
        "min_tax_rate": null,        // (선택) 최저한세 점검에 쓸 세율. 없으면 meta.sme 에 따라 정한다. 아래 "최저한세 점검"
        "credits_other": 0,          // 123 최저한세 적용제외 공제감면
        "penalty_tax": 0,            // 124 가산세
        "additional_tax": 0,         // 133 감면분 추가납부
        "land_transfer_tax": 0,      // 토지 등 양도소득 법인세
        "unreturned_income_tax": 0,  // 미환류소득 법인세
        "rural_special_tax": 0,      // 농어촌특별세
        "local_income_tax": null,    // 지방소득세 실제 신고액 (null이면 자동)
        "local_credits": 0,
        "prepaid": {"interim": 800, "withholding": 20},   // 선급법인세 (중간예납·원천·수시)
        "total_tax_override": null   // 세무조정계산서 총부담세액(지방세 등 포함 합계)을 그대로 쓸 때 — 권장
      },

      "prior_year_adjustment": {"amount": 0, "cause": "permanent" | "temporary"},
      // 전기 추납(+) / 환급(−). cause=temporary면 유보 재측정 경고 (질의회신 01-061)

      "reserve_items": [             // 자본금과적립금조정명세서(을)
        {"name": "대손충당금", "bs_account": "매출채권",
         "opening": 500, "decrease": 500, "increase": 300,     // 기말 = 기초 − 감소 + 증가 (부호 포함)
         "reversal_schedule": {"2027": 300},                   // 소멸 스케줄 (없으면 전액 'later')
         "classification": "유동" | "비유동",                   // 일반기업 (5) 유동/비유동
         "opening_dt": 121,          // 전기말 인식 이연법인세 (첫 해 필수 권장). 비교기간이면 전기 계산 기말과 다를 때 경고 D6 (입력값을 씀)
         "opening_rate": 0.242,      // 전기말 측정 세율 → 세율변경효과 계산. opening_dt 가 없으면 기초 차이 × opening_rate 로 기초 DT 추정(정보 D3)
         "equity_link": null,        // OCI·자본과 연결된 유보면 자본항목 이름 (예: "FVOCI 지분상품 평가손익")
         "equity_kind": "OCI",       // equity_link 항목이 equity_items에 없을 때 OCI | equity
         "exclude": false,           // 최초인식 예외 등 이연법인세 비대상. opening_dt 가 없어도 기초 DT 0.
                                     // 을표에 적힌 이연법인세자산(부채) 자체의 유보 행도 true 로 둔다(이름에 '이연법인세'가 있는데 빼지 않으면 경고 D12)
         "equity_initial_only": false, // 복합금융상품 자본요소(전환권대가 등)와 연결된 유보: true 면 최초 인식분의 이연법인세만 자본에,
                                     // 이후 변동(상각·전환·상환)은 손익에 둔다 (제1012호 문단 23). 아래 "복합금융상품"
         "equity_initial_amount": 0, // equity_initial_only 일 때 당기에 최초 인식한 차이 금액(부호 포함, 가산할 차이는 음수). 발행 연도에만 적는다
         "acquisition_dt": 0, "fx_dt": 0,  // K-IFRS 롤포워드 사업결합·환산 열 (DT 금액). 분개 상대계정은 영업권, 해외사업환산손익
         // equity_link 항목은 소득금액조정합계표의 유보·△유보 행 중 reserve_item(또는 같은 이름)으로 이어진 행이 있어야 한다. 없으면 경고 E1
         "outside_yubo": false,      // 자적을표 밖에서 가져온 일시적차이(주식기준보상 추정손금, 신고조정을 하지 않은 감가상각의제 등) → R1 대사 제외
         "sbp_cumulative_cost": null, // 주식결제형 주식기준보상: 누적 보상원가. 추정 세무공제액 중 이 금액까지는 손익, 초과분 세효과는 자본 (1012.68A~68C)
         "sbp_equity_item": "주식선택권", "sbp_opening_equity_dt": 0   // 초과분을 귀속할 자본항목 / 전기말 자본 인식분
        }
      ],

      "loss_carryforwards": [        // 이월결손금 (자적 갑 Ⅱ)
        {"year_incurred": 2023, "opening": 1000, "expiry_year": 2038,
         "expected_use": {"2027": 400}}   // (선택) 다음 연도 사용 예정액 → 12개월 이내 DTA로 분류
        // 당기 결손은 자동 추가. used는 자동 배분 (FIFO). expected_use가 없으면 전액 12개월 후
        // used 를 직접 적었는데 합계가 세액 계산의 공제액과 다르면 경고 N2. tax_computation.nol_used 가 공제 가능한 기초 결손금보다 커도 경고 N2
        // expiry_year 가 당기면 당기에 쓰고 남은 금액을 당기말 소멸로 처리(정보 N4). expired 를 직접 적으면 그 값을 쓴다
        // expiry_year 가 당기 전인데 기초 잔액이 남아 있으면 경고 N1 (공제하지 않고 소멸 처리)

      ],
      "credit_carryforwards": [      // 이월세액공제 (DTA = 금액 그대로). used 합계가 credits_min_tax + credits_other 보다 크면 경고 N3
        // expiry_year 가 당기 이하이면 기초 이월액 중 당기에 쓰지 못한 금액을 소멸로 처리(경고 N5. expired 를 직접 적으면 그 값).
        // 기말 잔액(기초 + 발생 − 사용 − 소멸)이 음수면 오류 N6. expiry_year 가 당기보다 앞서는데 used 가 있으면 경고 N7
        // 전기 계산·credit_opening_dt 가 없고 기초 이월액이 있으면 기초 DT = 기초 × (1 − 농특세율)로 추정(정보 D3).
        // 기초에 인식하지 않았으면 credit_opening_dt: 0 (그러면 기초분을 미인식으로 본다, 정보 U1)
        {"name": "연구인력개발비 세액공제", "opening": 0, "incurred": 0, "used": 0, "expired": 0, "expiry_year": 2040},
        {"name": "통합투자세액공제", "opening": 0, "incurred": 0, "used": 0, "expiry_year": 2040,
         "rural_special_tax_rate": 0.20,   // 농어촌특별세 과세대상 공제 → DTA = 이월액 × (1 − 0.20)
         "expected_use": {"2027": 392}}    // (선택) 다음 연도 사용 예정액. 이월분은 당기 발생분보다 먼저 공제(법인세법 §59)
      ],

      "outside_basis": [             // 종속·관계기업 투자 일시적차이
        {"name": "종속회사S", "type": "subsidiary" | "associate" | "jv",
         "opening_difference": -1500, "closing_difference": -2000,
         "recognize": false,         // 1012.39 / 22.31 판단 결과
         "dividend_history": false,  // 배당 이력 → 미인식이면 경고 (금감원 2022)
         "dividend_exclusion_rate": 1.0,   // 수입배당금 익금불산입률 (인식 시 필수)
         "reason": "미배당이익은 영구적으로 재투자예정",
         "rate": null,               // (선택) 이 차이에 곱할 세율을 직접 줄 때. 해외 종속기업 배당은 현지 원천세 + 국내 과세분을
                                     // 합친 실효세율(예: 0.0621)을 넣는다. rate 를 주면 그 값이 실효세율이라 dividend_exclusion_rate 는
                                     // 곱하지 않는다(둘 다 주면 정보 O4). 없으면 측정 세율 × (1 − dividend_exclusion_rate)
         "reversal_schedule": null,  // (선택) 배당 예정 연도 등 {연도: 금액}. 다음 연도분은 표 5 의 12개월 이내로 간다. 없으면 전액 12개월 후
         "opening_dt": null}         // (선택) 전기말 인식 이연법인세. recognize: true 인데 없으면 기말과 같은 식(기초 차이 × 세율
                                     // × (1 − 익금불산입률))으로 추정(정보 D3). 미인식이면 0
        // 미인식 가산할 차이(closing_difference < 0, recognize: false)는 K-IFRS 표 4 에서 차감할 일시적차이 표와 따로 적는다
      ],

      "equity_items": [              // 주석 OCI/자본 표 라벨과 세전 변동액. 세무조정·유보 항목이 가리키는 자본항목이 여기 없으면
                                     // 연결 유보 항목의 equity_kind(기본 OCI), 그 밖은 자본으로 보고 경고 E2
        {"name": "FVOCI 지분상품 평가손익", "kind": "OCI", "pretax_change": 500, "reclassifiable": false},
        {"name": "자기주식처분이익", "kind": "equity"}
      ],

      "recoverability": {
        "method": "full" | "none" | "limited_to_dtl" | "schedule" | "manual",  // 대소문자·공백 무관. 모르는 값이면 full 로 계산하고 오류 V12
        "future_taxable_income": {"2027": 500, "2028": 500, "later": 500},  // schedule: 세무조정 반영 전 예상 과세소득
        "unrecognized_temp": {"항목명": 100}, "unrecognized_nol": 0, "unrecognized_credits": 0,  // manual
        // 항목명이 reserve_items 에 없으면 반영하지 않고 경고 D5. 기말 차감할 차이(결손금·세액공제 잔액)보다 크면 그 금액으로 줄이고 경고 D7
        // 미인식 세액공제는 이연법인세 단위(× (1 − 농특세율))로 빼므로 세액공제 이연법인세가 음수가 되지 않는다. 주석 표에는 공제 금액으로 적는다
        // 기초 미인식 결손금·세액공제는 periods[i] 의 unrecognized_nol_opening, unrecognized_credits_opening
        "unrecognized_reason": {"항목명": "처분 계획이 없어 예측 가능한 미래에 소멸하지 않음"},  // (선택) 미인식 사유 문구
        "unrecognized_other": [      // (선택) 일시적차이·결손금·세액공제가 아닌 미인식 이월 항목 (1012.81(5), 22.61(6))
          {"name": "기부금 한도초과 이월액", "amount": 2560, "expiry": "2036년",
           "reason": "이월공제 기한 안에 공제 여력이 생길지 불확실"}]
      },
      // 12개월 구분(1118.97, 종전 1001.61): 일시적차이는 reversal_schedule의 다음 연도 금액 × 그 연도 세율로 나눈다.
      // 결과 JSON의 split12 = {dta_within, dta_after, dtl_within, dtl_after} (상계 전 총액)

      "land_revaluation_unrecognized": null,   // 일반기업 경과규정 토지 미인식 차이 (22.61(7))
      "tax_exempt_business": false,            // 감면사업 → V1 경고
      "recent_losses_3y": false,               // 최근 3년 연속 결손 → V3 경고
      "rate_change_effect": 0,                 // 세율변경효과를 직접 줄 때 (선택)
      "reported": {"income_tax_expense": null, "net_deferred_tax": null, "net_opening": null}
      // 결산 금액 대사(오류 B1·B2). net_opening = 전기말 재무상태표 이연법인세 순액(워킹파일 검증 시트의 기초 대사에 쓴다).
      // 허용오차는 1. 단위가 원이면 반올림 끝수를 감안해 (이연법인세 대상 항목 수 + 2)원
    }
  ]
}
```

## 주석 양식용 선택 항목 (표 1~6, 제1118호)

| 위치 | 키 | 쓰임 |
|---|---|---|
| `periods[i]` | `col_label` | 표 머리 열 이름 (예: "제12기(당기)") |
| `periods[i]` | `tax_fx_pl` | 법인세 관련 자산·부채의 외환차이(손익). 제1118호면 법인세 범주 문장 출력 |
| `periods[i]` | `mpm` | 경영진이 정의한 성과측정치. 아래 예시 |
| `periods[i]` | `nol_remeasure_year` | 결손금 이연법인세 기초 잔액을 재측정할 연도 (기본: 다음 연도) |
| `reserve_items[j]` | `note_label` | 주석 표 3·4의 계정과목 이름 (세무조정 이름 대신) |
| `reserve_items[j]` | `opening_reversal_schedule` | 기초 잔액의 소멸 스케줄이 기말과 다를 때 (세율변동효과 재측정용) |
| `reserve_items[j]` | `recon_label` | 자적을표 밖 일시적차이의 표 2 행 이름 (예: "감가상각의제") |
| `reserve_items[j]` | `sbp_equity_label` | 주식기준보상 자본 귀속분의 표 6 행 이름 |
| `tax_adjustments[k]` | `recon_group` | 표 2 행 지정 (예: "주식기준보상"). 없으면 비공제비용·비과세수익 |
| `equity_items[k]` | `note_label` | 표 6 행 이름. 순서는 `equity_items` 순서 |
| `recoverability` | `narrative` | 표 4 서술. `{net}` 자리에 재무상태표 이연법인세 순액 |
| `recoverability` | `unrecognized_label` | 미인식 항목의 표시 이름. 항목별 dict: `{"<항목 이름>": "종속기업투자"}` |
| `recoverability` | `unrecognized_footnote` | 표 3 각주 문장. 항목별 dict, 또는 문자열 하나(모든 미인식 항목에 같은 문장) |
| `recoverability` | `unrecognized_temp_opening`, `unrecognized_dt_opening` | 미인식 차이의 기초 금액·기초 이연법인세. 항목별 dict (전기 계산이 없을 때) |
| `loss_carryforwards[k]` | `expiry_year` | 공제 기한 연도. 모르면 키를 빼거나 null (만료 없음으로 본다) |

```jsonc
"mpm": {
  "name": "조정영업이익", "subtotal": "영업이익", "subtotal_amount": 40240000,
  "statutory_rate": 0.242,                 // 없으면 당기 과세표준의 한계세율
  "method_changed": false,                 // 산정 방법을 바꿨으면 true (문단 124 공시)
  "items": [
    {"name": "구조조정비용 가산", "amount": 1000000, "method": "statutory", "nci_effect": 0},
    {"name": "영업권 손상차손 가산", "amount": 500000, "deductible": false},
    {"name": "기타 조정", "amount": 300000, "method": "other", "tax_effect": -50000}
  ]
}
```
`method`: `statutory`(법정세율) / `pro_rata`(당기·이연법인세 비례배분, 엔진은 유효세율로 근사) / `other`(`tax_effect` 직접 입력).

## 문단 61A 배분 (`allocate_equity_nol_61a`)

자본에 직접 인식하는 항목(자기주식처분손익 등)의 세무조정 때문에 당기에 쓴 이월결손금·세액공제가 달라지면, 그 세효과를 어디에 둘지 정해야 한다.
- 기본값(false): 자본 항목에는 그 항목이 있을 때와 없을 때의 당기법인세 차이만 귀속하고, 결손금·세액공제 사용분의 이연법인세 변동은 손익에 둔다.
  K-IFRS 회사에서 그 금액이 있으면 경고 E6 이 금액과 함께 제1012호 문단 61A·63 을 적는다
- true: 그 금액 × 측정세율을 자본 항목에 배분한다. 자본 이익(결손금을 더 씀)은 자본에서 차감, 자본 손실(결손금을 덜 씀)은 자본에 가산한다
- 책의 예제는 기본값으로 계산했다. 어느 쪽으로 할지는 회사의 회계정책과 감사인 협의로 정한다

## 복합금융상품 (`equity_initial_only`)

전환사채·신주인수권부사채의 자본요소(전환권대가 등)에서 생기는 가산할 일시적차이는 최초 인식분의 이연법인세만 자본요소 장부금액에 직접 반영하고,
이후 이연법인세부채의 변동은 당기손익(이연법인세비용·수익)으로 인식한다(제1012호 문단 23).
- 발행 연도: 그 유보에 `equity_link`(자본항목 이름), `equity_initial_only: true`, `equity_initial_amount`(당기 최초 인식 차이, 음수)를 적는다.
  자본요소 익금산입(기타)에는 `equity_item`, 짝인 전환권조정 손금산입(△유보)에는 `reserve_item`(그 유보 이름)을 적는다.
  엔진은 같은 방향의 유보 세무조정을 `equity_initial_amount` 만큼 자본항목에 묶는다. 그래서 익금산입(기타)과 손금산입(△유보)이
  with-and-without 에서 함께 빠져 자본 귀속 당기법인세는 0 이다. 이연법인세는 `equity_initial_amount` × 측정세율만 자본에 두고
  나머지 당기 변동(상각분)은 손익에 둔다. 한 줄이 최초 인식분보다 크면 넘는 부분은 손익 조정으로 나눈다
- 예: 전환권대가 2,000,000, 같은 해 상각 200,000, 측정세율 22% 면 자본요소 차감 440,000(이연법인세), 자본 귀속 당기법인세 0.
  상각분은 당기법인세 +44,000 과 이연법인세 −44,000 이 손익에서 상쇄된다
- 묶을 같은 방향 유보 세무조정을 못 찾으면 경고 E8. 이때는 자본요소 쪽 당기법인세가 자본에 배분돼 자본 귀속 세효과가 겹칠 수 있다
- 발행 다음 연도부터: `equity_initial_amount` 를 빼고 `equity_initial_only: true` 만 둔다. 상각·전환에 따른 변동이 전부 손익으로 간다
- `equity_initial_only` 없이 `equity_link` 만 달면 그 유보의 이연법인세 변동 전부가 자본으로 간다(종전 동작. 발행 연도에 상각이 없을 때만 같은 답).
  이름에 전환권·전환사채·신주인수권·교환권·상환전환·복합금융이 있고 기초 잔액이나 당기 감소가 있는 유보가 이 상태면 경고 E7
- 연결하지 않은 채 자본 '기타' 세무조정과 같은 금액·반대 방향 유보가 있으면 경고 E4 (세무조정이나 유보 이름에 위 단어가 있을 때만)

## 최저한세 점검 (경고 M1~M3)

엔진은 최저한세를 계산해 공제액을 줄이지 않는다. `credits_min_tax` 에 넣은 공제액이 한도를 넘어 보이는지만 경고로 알린다.
- 최저한세 = 과세표준 × 최저한세율. 세율은 조세특례제한법 제132조 제1항: 중소기업 7%, 중소기업이 아니게 된 뒤 일정 기간 8%·9%,
  그 밖의 법인은 과세표준 100억원 이하 부분 10%, 100억원 초과 1천억원 이하 부분 12%, 1천억원 초과 부분 17%
  (2026-12 현행 조문. 2025.12.23. 개정분의 부칙 적용례는 원문 미확인이므로 해당 사업연도 법령으로 확인한다)
- 세율 선택: `min_tax_rate` 가 있으면 그 값, 없으면 `meta.sme` 가 false 일 때 일반법인 구간 세율, 그 밖(true 또는 미지정)은 7%.
  미지정이면 가장 낮은 세율로 보므로 일반법인의 한도 초과를 놓칠 수 있다. `meta.sme` 를 적는다
- M1: 산출세액 − `credits_min_tax` 가 최저한세보다 작다. M2: `min_tax_rate` 가 위 세율에 없거나 `meta.sme` 와 맞지 않는다.
  M3: 공제감면세액 합계가 산출세액보다 커서 0 으로 잘랐다
- 엔진의 비교는 근사다. 최저한세의 기준이 되는 과세표준은 최저한세 적용 대상 감면·비과세·소득공제·손금산입 등을 받기 전의
  과세표준인데(조세특례제한법 제132조 제1항, 원문 미확인), 엔진은 그 금액을 받지 않아 결손금·비과세·소득공제를 뺀 뒤의
  과세표준(`base`)에 세율을 곱한다. 그래서 최저한세를 실제보다 작게 볼 수 있다. M1 이 없다고 한도 안이라는 뜻은 아니고,
  M1 이 나오면 한도를 넘었을 가능성이 높다(거짓 경고 쪽이 아니라 놓침 쪽 오차)
- 감면 후 세액과 최저한세의 비교 대상(최저한세 적용 대상 감면의 범위), 감면 전 과세표준은 최저한세조정계산서로 사람이 확인한다

## 종료 코드

| 명령 | 코드 | 뜻 |
|---|---|---|
| `tax_note_engine.py` | 0 | [오류] 없음 |
| | 2 | [오류]가 한 건 이상. 주석·결과 파일은 쓰지만 확정하지 않는다 |
| `workpaper.py` (옵션 없음) | 0 | 파일 생성. 엔진 [오류] 건수를 화면에 적는다 |
| `workpaper.py --check` | 0 | 통과, 또는 LibreOffice 가 없어 검산을 건너뜀 |
| | 1 | 검증 시트 '확인'·수식 오류, 엔진 [오류], 대사 불일치 경고(R1·N2·N3·E8), 계산값 저장 실패 |
| `workpaper.py --strict-check` | 0·1 | `--check` 를 포함한다. R4(당기 기초 ≠ 전기 기말)도 1 |
| | 3 | '대사 불가'(전기 또는 재무제표 계상액 미입력)가 남음 |
| | 4 | LibreOffice 가 없어 검산을 하지 못함 |
| `form_check.py check` | 0 / 1 | 불일치 없음 / 불일치 있음(서식 세 장이 모두 비어 있어도 1, S1) |

LibreOffice 실행 파일은 `soffice`·`libreoffice` 를 PATH 와 기본 설치 위치에서 찾는다. 다른 위치면 환경 변수 `DTA_SOFFICE` 에 경로를 적는다.

## 자주 헷갈리는 키 (종단 시험에서 확인)

| 키 | 위치 | 쓰임 |
|---|---|---|
| `reserve_item` | `tax_adjustments[k]` | 이 세무조정이 속한 자적을표 항목 이름. 유보 대사(R1)와 자본 연결에 쓴다 |
| `nol_opening_dt`, `credit_opening_dt` | `periods[i]` | 전기말 결손금·세액공제 이연법인세 (전기 계산이 없을 때) |
| `opening_dt`, `opening_rate` | `reserve_items[j]` | 전기말 이연법인세와 그 세율. 전기 주석 금액을 그대로 넣는다 |
| `expected_taxable_income` | `tax_rates.deferred` | `{"2027": 28000000, "default": 40000000}` 처럼 연도별 예상 과세표준. 평균세율을 엔진이 계산한다 |
| `by_year`, `default` | `tax_rates.deferred` | 연도별 세율을 직접 줄 때. 세율은 % 소수 둘째 자리로 반올림한 값을 쓴다 (예: 23.045% -> 0.2304) |
| `reversal_schedule` | `reserve_items[j]` | 키는 연도(`"2027"`) 또는 `"later"`. 구간 키(`"2028~2029"`)는 쓰지 않고 연도별로 나눈다 |
| `local_income_tax` | `tax_computation` | 법인지방소득세 신고액. 넣지 않으면 엔진이 과세표준으로 계산한다. 넣어도 자본 귀속 당기법인세는 자동 계산의 증분으로 나눈다 |
| `rural_special_tax` | `tax_computation` | 농어촌특별세 |
| `credits_min_tax` | `tax_computation` | 최저한세를 반영한 뒤 실제로 공제한 세액공제 |
| `credit_carryforwards` | `periods[i]` | 이월세액공제: `incurred`, `used`, `expiry_year`, 농특세 과세대상이면 `rural_special_tax_rate: 0.2`, 다음 연도 공제 예정이면 `expected_use` |
| `unrecognized_nol_opening`, `unrecognized_credits_opening` | `periods[i]` | 전기 계산이 없을 때 기초에 미인식이던 결손금·세액공제 금액. 넣지 않으면 기초 이연법인세가 0인 경우 기초 잔액 전액을 미인식으로 본다(정보 U1). 유효세율 조정표 '미인식 변동'에 쓴다 |
| `start_date` | `periods[i]` | 회계연도 시작일. 비역년 결산이면 넣는다(제1118호 문단 C1 판정) |
| `prior_year_adjustment` | `periods[i]` | `{"amount": 360000, "cause": "permanent", "settled": "cash"}`. 당기 중 현금으로 낸 추납액이면 `settled: "cash"` (분개 상대계정이 현금) |

미인식 차감할 일시적차이(예: 처분 계획 없는 종속기업투자 손상차손 부인액)를 넣는 법
1. `reserve_items` 에 항목을 넣고 `opening_dt: 0`, `opening_rate`(전기 세율)를 준다
2. `recoverability` 를 `{"method": "manual", "unrecognized_temp": {"<항목 이름>": <금액>}, "unrecognized_reason": {...}}` 로 둔다
3. 표 3 각주 문장이 필요하면 `unrecognized_footnote`, 표 4 표시 이름은 `unrecognized_label` 에 적는다

## 실현가능성 `schedule` 방법 (연도별 배정 알고리즘)
연도별로
1. 처리 여력 = 예상 과세소득 + 그 해 소멸하는 가산할 차이
2. 그 해 소멸하는 차감할 차이를 여력 한도 안에서 인식하고, 모자라는 부분은 미인식(항목별 비례 배분)
3. 남은 여력으로 이월결손금 사용 (FIFO, 만기 연도 확인). `later` 소득으로는 마지막 명시 연도까지 만기가 오는 결손금을 쓰지 않는다
4. 끝까지 남은 결손금 → 미인식

## 다른 도구에서 엔진 계산을 쓰는 법
`tax_note_engine.compute(data)` 는 입력 dict 를 받아 렌더링 전까지(입력 정리, 중소기업 특례, 기간별 세율 병합, 기간 계산 이월,
계산 뒤 메시지) 하고 `(meta, periods)` 를 돌려준다. `periods[i].res` 에 계산 결과, `periods[i].msgs` 에 검증 메시지가 있다.
명령행 실행(`python tax_note_engine.py input.json`)도 같은 함수를 부른다.

## 검증 메시지 코드 (입력 점검)

| 코드 | 수준 | 뜻 |
|---|---|---|
| I1 | 정보 | 입력 파일을 cp949(ANSI)로 읽음 |
| I2 | 정보 | 문자열로 적은 숫자를 숫자로 읽음 |
| I3 | 정보·경고 | `meta.unit`·`meta.standard` 동의어를 정리함(정보), 없어서 원·일반기업으로 봄(경고) |
| I4 | 경고 | 금액 표의 구간 키를 연도별로 똑같이 나눔 |
| I5 | 경고 | 1 을 넘는 세율을 퍼센트로 보고 100 으로 나눔 |
| I6 | 정보 | 세무조정 유형·소득처분 표기를 정리함 |
| I7 | 경고 | 세무조정 금액이 비어 0 으로 봄 |
| I8 | 정보 | 회사명의 파일 이름 금지 글자를 바꿈 |
| I9 | 오류 | `reserve_items`·`outside_basis` 에 같은 이름이 두 번 이상 있음 (이름으로 잇는 계산이 한 행으로 합쳐진다. 이름을 구분한다) |
| I10 | 오류 | `form_check.py draft` 초안의 `_todo` 가 남아 있음. 판단 칸을 채운 뒤 `_todo` 를 지운다 |
| I11 | 경고 | 세전이익이 원으로 10조원을 넘음. 원 단위 금액을 천원·백만원 단위로 적은 것이 아닌지 확인 |
| C3 | 경고 | 차감 쪽 법인세수익·환급·법인세비용·법인세등 행, 또는 제외한 외국법인세 행 |
| C4 | 경고 | 세무조정 금액이 음수 |
| C5 | 경고 | 소득처분이 비었거나 알아보지 못해 영구적 차이로 처리 |
| B3 | 경고 | 소득금액조정합계표의 법인세비용 손금불산입(엔진이 뺀 행)과 계산 법인세비용이 다름 (reported 를 주지 않았을 때) |
| T6 | 경고 | 이연법인세 측정세율이 없어 최고 한계세율을 씀 |
| T7 | 경고 | `expected_taxable_income` 에 default 가 없어 마지막 연도 값을 씀 |
| T8 | 경고 | `flat` 과 `local_tax: "auto"` 를 같이 줌, 또는 모르는 `local_tax` |
| T9 | 경고 | 세율 구간 상한을 입력 단위로 적은 것으로 보임 |
| T10 | 경고 | 세율 구간 마지막이 `[null, 세율]` 이 아님 |
| T11 | 정보·경고 | 세율 구간 기본값을 연도별로 고름(2023~2025 정보, 2022 이전 경고) |
| T12 | 경고 | 연결인데 `total_tax_override` 없음 |
| T13 | 경고 | 직접 준 이연법인세 측정세율(`by_year`·`default`)이 당기 세율 구간의 범위 밖 |
| M1 | 경고 | 최저한세 적용대상 공제감면세액을 뺀 세액이 최저한세보다 작음 (조세특례제한법 제132조 제1항) |
| M2 | 경고 | `min_tax_rate` 가 최저한세율에 없거나 `meta.sme` 와 맞지 않음 |
| M3 | 경고 | 공제감면세액 합계가 산출세액보다 커서 0 으로 자름 |
| R4 | 경고 | 당기 기초 잔액이 전기 기말 잔액과 다른 유보 항목이 있음 (`--strict-check` 에서는 실패) |
| D6 | 경고 | 비교기간에서 입력한 기초 이연법인세가 전기 계산 기말과 다름 |
| D7 | 경고 | manual 미인식액이 잔액보다 커서 줄임 |
| D8 | 경고 | 감가상각의제 항목의 기말 금액이 양수(차감할 차이). 가산할 일시적차이이므로 음수로 넣는다. 즉시상각의제는 보지 않는다 |
| D9 | 경고 | schedule 방법에서 어느 해의 예상 과세소득(가산할 차이 소멸분 포함)이 음수라 그 해 한도를 0 으로 봄 |
| D11 | 경고 | 항목의 기초 이연법인세가 기초 잔액의 50%를 넘거나 부호가 반대 |
| D12 | 경고 | 이름에 '이연법인세'가 있는 유보 항목을 `exclude` 하지 않음 (이연법인세에 다시 세율을 곱하게 된다) |
| E1 | 경고 | 자본 연결 유보 항목에 이어진 유보 세무조정이 없음 |
| E2 | 경고 | `equity_items` 에 없는 자본항목의 표시 구분을 추정함 |
| E3 | 정보 | 자본항목 세무조정 합이 0이라 항목별로 자본 귀속 당기법인세를 나눔 |
| O4 | 정보 | 외부 차이에 rate 와 dividend_exclusion_rate 를 함께 줌: rate 를 실효세율로 보고 익금불산입률은 곱하지 않음 |
| E4 | 경고 | 복합금융상품 이름의 자본항목 '기타' 세무조정과 같은 금액·반대 방향 유보가 짝인데 유보에 equity_link 가 없음 (제1012호 문단 23) |
| E6 | 경고 | K-IFRS: 자본 직접 인식 항목 때문에 달라진 결손금·세액공제 사용분을 자본에 배분하지 않음 (제1012호 문단 61A·63, `allocate_equity_nol_61a`) |
| E7 | 경고 | 복합금융상품 유보를 `equity_initial_only` 없이 자본에 연결해 이후 변동까지 자본으로 감 (제1012호 문단 23) |
| E8 | 경고 | `equity_initial_amount` 에 맞는 같은 방향 유보 세무조정(`reserve_item` 연결)을 찾지 못함 |
| E5 | 경고 | OCI 항목의 pretax_change 가 연결 유보의 당기 증감과 다름 |
| N2 | 경고 | 결손금 사용액이 세액 계산과 다르거나 공제 가능액보다 큼 |
| N3 | 경고 | 세액공제 사용액이 세액 계산의 공제감면세액보다 큼 |
| N4 | 정보 | 공제기한이 당기인 결손금의 미사용분을 소멸 처리함 |
| N1 | 경고 | 공제기한이 지난 결손금이 기초 잔액에 남아 있음 (공제하지 않고 소멸 처리) |
| N5 | 경고 | 공제기한이 당기 이하인 이월세액공제의 미사용분을 소멸 처리함 |
| N6 | 오류 | 이월세액공제 기말 잔액이 음수 |
| N7 | 경고 | 공제기한이 당기보다 앞서 끝난 이월세액공제에 당기 사용액(`used`)이 있음 |
| V12 | 오류 | `recoverability.method` 를 알아보지 못함 |
| P7 | 경고 | 필라2 문단의 자리표시를 채워야 함 |
| T5 | 정보·경고 | 결손금을 공제했는데 `nol_limit_ratio` 가 없음: `meta.sme` 가 false 면 80% 로 봄(정보), 그 밖은 100% 로 봄(경고. 일반법인은 0.8) |
| T14 | 경고 | `meta.sme` false, `nol_limit_ratio` 없음, 사업연도가 `meta.nol_limit_general_from_year`(기본 2023, 원문 미확인 설정 값)보다 앞섬: 80% 로 계산했으니 그 해 한도율 확인 |
| U1 | 정보 | 전기 계산이 없고 기초 결손금·세액공제의 이연법인세가 0이라 기초분을 미인식으로 봄 |
| S1 | 정보 | 일반기업 제31장 중소기업 특례: 이연법인세 없이 납부할 법인세를 법인세비용으로 |
| S2 | 경고 | K-IFRS 회사에 `sme_special` 을 줌(무시함) |

주석 표의 숫자는 반올림한 칸의 합이 반올림한 합계와 맞게 표시한다(반올림 오차가 가장 큰 칸에서 1 조정, 표 2·일반기업 (3)은 '기타' 행).

## 엔진이 하지 않는 것 (사람이 판단해 입력)
- 최저한세 계산 → `credits_min_tax`에 **최저한세 반영 후** 실제 공제액을 입력 (엔진은 경고 M1~M3 으로 점검만 한다)
- 결손금 소급공제 (중소기업) → 환급세액과 당기법인세자산은 별도 조정. 엔진에 소급공제 입력 칸이 없다
- 기초 미인식 일시적차이를 합계 한 줄로 입력하는 것 → 항목별(`unrecognized_temp_opening`, `unrecognized_dt_opening`)로만 받는다
- 분기·반기 결산처럼 소득금액조정합계표가 없는 자료 → `form_check.py` 와 초안 생성은 서식 세 장을 전제로 한다. 엔진 입력을 직접 쓴다
- 이름이 같은 유보 행의 자동 병합 → 오류 I9 로 멈춘다. 행마다 이름을 구분해 적는다
- outside basis 인식 여부 판단 → `recognize`와 `reason` 입력
- 불확실한 법인세 처리(2123 / 실22.26) 금액
- 필라2 당기법인세 금액
