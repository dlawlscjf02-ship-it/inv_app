# 같은 제품을 다른 업무에서 검토해도 같은 판단을 내릴 수 있는가

전동화 시스템 PL이 결정할 일은 한 조립체를 고객 요구에 제안할지, 어떤 부품이나 제어를 바꿀지, 어느 시험에 시간을 쓸지다. 0.9.0의 마지막 커밋을 대상으로 물리, 설계 탐색, 보호, 실측 상관, 업무 화면, 데이터 계보를 독립적으로 검토했다. 아래 수치는 실제 소프트웨어를 실행해 얻은 합성 인수 예다. [감사 시작 코드](https://github.com/dlawlscjf02-ship-it/inv_app/tree/c118a94266c16eff3ff7b41ab665aa4e88d75537)

| 설계자가 내려야 할 결정 | 0.9.0에서 재현한 문제 | 0.9.1에서 확인할 수 있는 근거 |
|---|---|---|
| 200 A peak RFQ에 어떤 인버터를 제안할 것인가 | 추가한 120 A 제품이 기준 제품의 600 A 정격으로 PASS했다. 새 영문 100 MΩ 절연 요구를 넣어도 PASS했다. | 각 후보에 자기 정격·주파수 근거를 붙이면 600/120/250 A 후보가 PASS/FAIL/PASS다. 평가할 수 없는 원문은 열어 두고, 고객 문서로 합의 제외한 조항은 RFQ 개정 때 다시 확인한다. |
| 작은 모터 또는 더 싼 후보를 채택할 것인가 | RFQ는 125 N·m 모터의 135 N·m 요구를 기각했지만 일반 설계 실험에서는 최적 후보로 표시했다. 후보를 복제하면 기존 가격도 자동 복사됐다. | 요구 검토와 실험이 같은 모터·인버터 정격을 사용한다. 118 N·m 대조는 통과한다. 새 가격을 입력할 때까지 비용 순위는 미정이며, 후보별 가격과 성능 양쪽이 있는 경우에만 두 목적을 비교한다. |
| 냉각과 전류 설정을 함께 바꾸면 해결되는가 | L135 냉각·160 A 제어에서 냉각만, 또는 전류만 바꾸면 원래 세 운전점을 만족하는 대안이 없었다. | 허용한 냉각 카드와 제어 범위를 함께 지정할 수 있다. 독립 사례에서 L035와 190 A 조합으로 세 점을 재계산해 PASS했다. 원본·변경 후 부품과 제어·시험 대기 상태를 각 연구 파일에서 확인한다. |
| 30초 동안 권선 온도·손실·효율이 허용되는가 | 시작점에서 2,170.6 W였다는 이유로 2,250 W 한계를 통과시켰다. 상류에서 유체가 가열될 때 유한 열용량의 권선 온도가 순간적으로 뛰었다. | 동일 부하에서 온도 피드백 후 손실은 약 2,362 W여서 FAIL이다. 2,400 W 한계는 PASS다. 65 °C에서 시작한 별도 0.1초 펄스의 권선은 65.417 °C다. 온도 법칙 근거가 없으면 열 판정을 보류한다. 공급사의 유효한 양방향 기어 손실표로도 출력축 요구를 역산한다. |
| 고장 뒤 25 µs 안에 상단 능동 단락이 이루어졌는가 | 평균 모델이 분율 PWM을 세 상의 연속 도통으로 읽어 300 µs 지연 경로를 즉시 PASS했다. 겹친 두 단선 중 하나만 해제돼도 경로가 복구됐다. | 정상 경로의 실제 도달은 7 µs로 PASS, 느린 경로는 302 µs로 FAIL이다. 평균·스위칭 해석기에서 일치한다. 단선 두 개와 같은 기간의 연속 단선이 동일한 토크·전압 파형을 낸다. |
| 부품 전압 여유와 고전류 전원 특성을 신뢰할 수 있는가 | 같은 시편의 620 V·646 V가 반복 허용폭을 벗어나도 650 V 부품을 승인했다. 저전류에서 구한 저항을 외삽해 94.25 kW 구동 요구를 기각했다. | 반복성이 깨지면 부품 승인을 보류하고 654 V 직접 위반은 FAIL이다. 저항 모델 적용 범위와 절대 정격을 구별한다. 별도 40 mΩ 합성 팩에서는 독립 검증을 ±18 A에서 ±280 A까지 넓히자 같은 요구가 251.42 A·389.94 V에서 PASS했다. |
| 다음 담당자가 같은 연구를 이어받을 수 있는가 | 같은 별칭에 다른 정격이 재발행되면 과거 PASS를 그대로 채택할 수 있었다. Windows와 Linux의 같은 소스가 다른 지문을 가졌다. | 새 연구는 실제 사용한 참조 파일을 보존한다. 과거 파일에서 근거 없는 동일성을 검출하면 채택 전에 재검증하도록 표시한다. 출하 빌드에서 실행 파일의 코드 지문·동봉 MATLAB 템플릿·고객 예제와 Git 원본을 직접 비교한다. |

## 컨버터 통합 제품에서 회생 금지의 포트

감속기 출력 250 rpm·−50 N·m, 저전압 출력 1,400 W, 컨버터 효율 0.92인 예에서 감속기 축은 −1,308.997 W이고 인버터 DC 가지는 −910.360 W다. 저전압 가지가 1,521.739 W를 소비해 공통 DC 단자는 +611.379 W다. 고객 원문이 공통 DC 단자의 회생을 금지하면 이 점은 PASS다. 인버터 DC 단자의 회생까지 금지하면 FAIL이다. 요구 포트를 판단할 수 없는 경우와 전력 범위가 0 W 양쪽에 걸치는 경우에는 확인할 근거가 남는다. 전력의 양의 방향은 구동에 공급되는 방향이다. [서로 다른 포트와 네 사분면 검산](../tests/test_rfq_power_direction.py)

## 제공된 부품과 제어로 함께 재검산

다음 예에서 C30은 사용할 수 있는 냉각 부품을 제공한다. 변경할 조립체는 C140·155 A다. 대상 제품, 냉각 카드, 제어 개정, 허용한 설정만 정책 파일에 적었다. 명령은 저장소 루트에서 실행한다. Windows 포터블에서는 `twb` 대신 `.\twb.exe`, `examples` 대신 `_internal\examples`를 쓴다.

```console
twb study new supplier.twb-study.json --example inverse_design
twb study run supplier.twb-study.json inverse_design
twb study envelope supplier.twb-study.json "M140 / I280 / G9 / C30" "M140 / I280 / G9 / C140" --alternative-limit-A 155
twb study duty-repair supplier.twb-study.json --policy examples/duty/cooling-and-current-policy.json
twb study duty-apply supplier.twb-study.json "출력한 변경안 ID" --out combined.twb-study.json
twb study duty-brief combined.twb-study.json decision.html
```

## 선택한 후보를 고객에게 설명하기

시스템 비교에서 후보를 선택한 뒤 고객 기술 회신을 저장한다. 연구를 다시 열어도 선택한 하드웨어·제어, 원 RFQ 개정과 문구, 해당 후보의 정격·미확정 항목, 적용한 고장 조건이 회신에 들어간다. RFQ 자체의 모델 판정과 고장을 포함한 후보의 시스템 판정을 각각 표시한다. 평가 후 제품이나 원 RFQ를 바꾼 경우에는 변경된 조건으로 먼저 재계산한다.

내부 시스템 비교 화면에서는 선택한 언어로 지배 제약, 요구값·제품 한계, 고장 운전점, 다음 검토 항목을 읽는다. 같은 연구의 한국어·영어 화면에서 수치와 근거 경로가 일치하고 직접 입력한 질문과 고객 원문은 입력한 언어로 표시된다.

아래는 별도 합성 RFQ에서 210 A peak를 검토한 예다. 비교 결과에 있는 후보의 이름을 그대로 사용한다. 영문 회신에서도 해당 제품이 만족하는 전류 조건과 증거가 필요한 97 MΩ 절연 조건을 각각 확인할 수 있다. 고객이 특정 후보에서 조항을 제외하는 데 합의했다면 첫 장의 판정 옆에 적용한 조항 수, 요구 번호, 합의 문서를 표시한다.

```console
twb study offer peer.twb-study.json selected.html --candidate "Meridian proposal B25" --language en
```

## 검산과 적용 범위

감사 전후에 같은 합성 원문·부품·운전점으로 다시 계산했다. 열 경계의 기존 수치를 바꾼 항목은 예전 임계에서의 결과와 독립 열용량 모델로 구한 새 최초 위반을 함께 시험한다. 기존 golden 문서와 원본 파형은 그대로 검산에 사용한다. GUI는 실제 비동기 Qt 작업을 수행하며 GitHub Actions의 `pe-design-audit`에 저장 연구, 독립 검산, 화면과 보고서를 남긴다. 개별 시험 결과는 `linux-test-results`, 동결한 Windows 실행 파일의 검증은 `selftest-windows`에서 확인한다.

```console
python verification/independent_fixture_check.py
python verification/pe_design_audit.py engineering --out build/pe-design-audit/engineering.json
python verification/pe_design_audit.py decisions --out build/pe-design-audit/decisions.json
python verification/pe_design_audit_desktop.py build/pe-design-audit/desktop --extended
python -m pytest -q
```

실제 회사 R2026b 모델의 연결, 부품·실차 시험, 고객의 기술 승인과 수주 실적은 별도의 현장 검증 대상이다. 기존 연구에는 과거의 선택과 실행이 남는다. 다른 버전으로 재생한 결과는 관측 수치·판정의 차이와 실행 환경의 차이를 기록하며, 재검증한 결과를 새 파일에 보관할 수 있다. [기존 연구의 재열기와 재검증](CUSTOMER_DECISION_KO.md) · [기존 기능별 검증 지도](ENGINEERING_STUDIES.md)
