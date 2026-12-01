# 한 조립체로 모든 고객 요구를 만족할 수 있는가

전동화 부품 공급사의 첫 결정은 고객이 명시한 출력축에서 어떤 하드웨어와 제어가 토크를 전달할 수 있느냐다. PL은 원본 요구 중 미검증 항목을 보고, 설계자는 제약을 건드리는 변경을 고르고, 시험 담당자는 그 결정을 뒤집을 수 있는 파형을 취득한다. 연구 파일에는 원문, 모델 입력, 계산된 반례, 동일 시험품의 원시 근거와 다음 행동이 함께 남는다.

## 설계 검토의 행동 계약

| 업무 | 시스템 행동 | 판정 근거와 경계 |
|---|---|---|
| 원본 RFQ의 충족 여부 판단 | 같은 조립체·제어 개정에 대해 등록한 모든 직접 질의와 원본의 별도 요구를 대조한다. | 원본 실행 ID와 요구별 조건 지문을 저장한다. 같은 이름으로 30초를 1초로 줄이면 원래 30초는 열려 있다. |
| 설계 개선 | 원래 구동계에 허용한 제어 상한 또는 출처가 있는 냉각 부품을 바꾸고 모든 대상 조건을 재계산한다. | 소프트웨어의 상 피크 전류 설정과 인버터 하드웨어 정격을 분리한다. 이산 설정 중 첫 충족값의 근거가 된 운전점을 확인한다. |
| 고객과 요구 협의 | 한 요구의 부하 또는 휴지 시간을 바꾼 가정에서 다른 의무를 다시 검사한다. | 고객 동의가 필요한 제안으로 기록하고, 원문과 원래 판정은 연구에 보존한다. |
| 실물 공동 검증 | 조립체와 제어, 출력 포트, 실제 시편과 독립 검증 파형을 연결한다. | 서로 다른 두 시편이 서로 다른 요구를 통과하면 각 결과는 유효하다. 전체 요구를 증명한 시편이 생길 때까지 공동 실증은 미확정이다. |
| 다음 시험 준비 | 미확정 질문을 덮는 시편별 취득을 편성한다. 부하 이력의 공유 구간만 재사용한다. | 첫 세팅, 매회 준비·복원, 시편 교체, 실제 파형 시간을 따로 표시한다. 미입력 비용은 미확정이다. 시험 카드에서 측정 양식과 빈 CSV를 받을 수 있다. |
| 보호 기능 검증 | 정상 대조, 고장 자극, 독립 확인을 측정량·포트·단위·로깅 경로별로 대응한다. | 전압 고장 파형의 정상 대조에는 같은 전압 경로가 필요하다. 보호 명령, 실제 접촉기 상태, 공급축 토크의 판단에 사용한 원시 기록을 각각 확인한다. |

## 같은 예제를 데스크톱과 CLI에서 열기

**설계 판단 연구 → 고객 요구로 PE 부품 역설계**에서 예제 조건을 계산한다. M140 / I280 / G9 조합의 C140과 C30을 선택해 제품별 운전 가능 영역으로 인계하고 C30 제어 상한을 155 A peak로 지정한다. 전체 등록 요구 화면에서 원본 LOW·HIGH·REGEN과 계산·시험 기록·적격 실측을 확인한다. 조건 편집에서 제어 범위와 시험 조건을 입력한 뒤 재계산한다. 제안한 변경과 실물 시험 카드를 선택하면 각각의 조건과 근거를 볼 수 있다.

아래 명령은 저장소 루트에서 실행한다. 배포 압축 파일에서는 `twb` 자리에 동봉한 `twb.exe`를, `examples` 자리에 `_internal/examples`를 쓴다.

```console
twb study new customer.twb-study.json --example inverse_design
twb study run customer.twb-study.json inverse_design
twb study envelope customer.twb-study.json "M140 / I280 / G9 / C140" "M140 / I280 / G9 / C30" --alternative-limit-A 155
twb study duty-repair customer.twb-study.json --policy examples/duty/current-policy.json
twb study duty-decision customer.twb-study.json
twb study duty-plan customer.twb-study.json --settings examples/duty/bench-time.json
twb study duty-template customer.twb-study.json "설계 ID" "시험 카드 ID" bench.json --csv-header waveform.csv
twb study duty-apply customer.twb-study.json "변경안 ID" --out revised.twb-study.json
twb study duty-decision revised.twb-study.json
twb study duty-brief revised.twb-study.json decision.html
```

기준 합성 RFQ에서 250 rpm·900 N·m의 최소 전류는 165.34 A peak다. 1600 rpm·110 N·m에는 231.60 A peak가 필요하다. I280의 허용 설정을 160~245 A에서 5 A 간격으로 탐색하면 230 A는 고속 요구에서 탈락하고 235 A가 처음으로 전체 모델 조건을 만족한다. 실물 검증 전에는 실측을 미확정으로 표시한다. 수명, 소음 등 원문 요구에 모델이나 시험 근거가 없으면 해당 행이 계속 열린다.

## 시험 기록, 호환성과 검산

CSV에는 시간·단위가 있는 채널 헤더가 들어 있다. 실제 기록에 시험품 ID, 조립·제어 개정, 포트, 동기화, 허용 오차와 교정 근거를 붙인 뒤 `twb study duty-record revised.twb-study.json bench.json waveform.csv`로 반입한다. 불일치하거나 모순되는 근거는 원자료에서 확인한다.

0.8 연구는 **파일 열기**로 읽을 수 있다. 연결된 연구에서 현재 실행 환경으로 재검증하면 원본 RFQ 해석까지 다시 계산해 새 연구 파일에 저장한다. 명령행에서는 `twb study duty-revalidate archived.twb-study.json --out current.twb-study.json`을 쓴다. 원본 RFQ 자체가 편집된 경우 바뀐 요구로 새 인계를 수행한다. 같은 고객·RFQ 번호의 개정에서는 엔지니어가 따로 등록한 반복·경계 질의와 원시 파형을 가져오고, 서명한 원문 요구는 새 개정으로 교체한다. 원문과 같은 이름을 쓴 추가 조건은 별도 이름과 지문을 갖는다. 과거 버전에서 기록된 수치와 상태는 `twb study replay 파일 실행ID`로 비교한다. 기존 필드의 차이, 버전 지문, 새로 추가된 판정이 별도로 표시된다.

독립 합성 인수조건은 별도 파일에 고정했다. 수치 및 판정 대조를 다시 실행하려면 아래 명령을 쓴다. 회사의 R2026b 모델과 실제 부품 파형은 고객 환경에서 실행·취득해 같은 포트와 단위로 연결한다. 이 합성 인수는 실물 성능이나 판매 효과를 측정하지 않는다. [사전 고정한 입력과 기대값](../verification/pe_design_audit_protocol.json) · [보존된 네 가지 업무와 기존 기능 인수](rebuild-evidence/README.md)

```console
python verification/pe_design_audit.py engineering --out build/pe-design-audit/engineering.json
python verification/pe_design_audit.py decisions --out build/pe-design-audit/decisions.json
```
