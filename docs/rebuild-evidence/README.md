# 0.6.0 설계 판단과 공급사 인수 기록

PL이 내리는 결정은 어떤 공급 경계에서 무엇을 제안하고, 어떤 설계를 다음 시험으로 보낼지다. 고객이 감속기 출력축의 성능을 물었을 때 모터축 해석값만 제시하면 제안을 검토할 수 없다. 이 버전은 고객 요구의 포트·부호·시간, 계산한 증인, 잠정 선택, 필요한 시험과 당시 입력을 한 연구에 보존한다. 기술 회신과 내부 매출 시나리오는 독자가 다르므로 각각 내보낼 수 있다.

설계 근거를 찾고 다시 계산하는 시간은 이 환경에서 측정했다. 고객의 회신 수용 여부, 실제 RFQ 응답 리드타임, 수주율과 매출 증가의 인과 효과는 별도 사업 지표다. [실행·이전 안내](../ENGINEERING_STUDIES.md)

## 공급사가 바로 열어볼 자료

- **고객과 같은 문서로 기술 검토하기**. 1 kW 컨버터로 1.4 kW를 요청한 결과, 2.5 kW 대안의 결과, 6개 부품을 통합한 정차 충전 회신을 웹 브라우저에서 열 수 있다. 요구 원문·포트별 원장·지배 수치·요청할 자료가 들어 있다. [기준안](rfq/integrated-baseline.html) · [변경안](rfq/integrated.html) · [6품 정차 충전](rfq/six-in-one.html)
- **원가·매출 검토와 기술 판단 인계하기**. 내부 검토 HTML에는 공급안과 영업 가정이 포함된다. 연구 ZIP을 풀어 `twb gui --open supplier.twb-study.json`으로 열면 6개 실행의 입력과 당시 판단을 다시 확인할 수 있다. [내부 검토](rfq/internal.html) · [공급사 연구 인계본](rfq/handover.zip) · [실제 연구 화면](rfq/rfq-study.png)
- **PL·설계 담당자 간 연구 이어가기**. 요구 원문을 같은 조건의 후보 비교로 옮기고, 채택안을 기준으로 올리고, 이전 데이터 개정에서의 결론까지 다시 실행한 인계본이다. [설계·보호 연구](study/handover.zip) · [구동 설계 검토서](study/review.html)

동봉된 `inv_app-0.6.0-review.zip`은 위 두 연구를 JSON으로 풀어 두고 고객용 HTML 6종과 영업 가정을 포함하는 내부 HTML을 각각 담은 팀 검토용 묶음이다. Linux 배포 ZIP을 풀면 `TractionWorkbench/TractionWorkbench`로 앱을 시작할 수 있다. 명령줄은 같은 폴더의 `twb`에서 실행한다. Python 환경에는 `python -m pip install "traction_workbench-0.6.0-py3-none-any.whl[gui,report]"`로 데스크톱과 보고서 의존성을 함께 설치한다.

기존 파일은 그대로 열 수 있다. 프로젝트, 작업 공간, 시나리오, 반례는 각 전문 화면의 원래 열기 메뉴에서 읽는다. 새 연구 인계본은 **연구 열기**에서 읽는다. Windows 대상 자체 빌드는 Python이 설치된 Windows에서 제공한 배치 파일을 실행한 뒤 동결된 결과의 자체검사와 실제 배율·한글 글꼴·저장/재열기를 확인하는 경로다. [Windows 빌드 스크립트](../../packaging/build_windows.bat) · [이전 파일을 만든 버전과 보존 자료](../../verification/capture_legacy_desktop.py)

개발팀은 다음 명령으로 인계 시점의 코드·문서·Git 이력을 복원하고 기준 브랜치와 비교할 수 있다.

```sh
git clone -b local/engineering-study inv_app-0.6.0.bundle inv_app
git -C inv_app diff --stat 7556c79dae8100051b8a8e136107134107e3adbc..dfbc06527e2d7a6c6d5b8b2d91629de237bdf110
```

## 출발점과 실제 업무

조사일에 GitHub 기본 브랜치는 `claude/attachment-review-completion-qw3ngk`, HEAD는 `7556c79dae8100051b8a8e136107134107e3adbc`였다. `main`의 `a3b8d8d568262c7c1222a16d3d404bb49141d8e9`보다 4커밋 앞섰다. 이 기본 브랜치를 별도 worktree에 보존하고 새 로컬 브랜치에서 구현했다. 기존 문서의 1,059건은 0.5.0의 과거 환경 기록이다. 원본을 현 Python 환경에서 재실행하면 1,049개 통과, 당시 설치 전이었던 GNU Octave 관련 10개 건너뜀, 1,196.14초였다.

Blueprint의 dq 정의와 fixture·golden, section별 데이터 출처와 기존 19개 전문 화면을 유지했다. 원본에서도 미션 효율의 결측 구간, 드라이브라인 토크 창 미선언, 제어 미확립을 미결로 남기는 동작은 이미 구현되어 있었다. 이번에 재현한 오류와 원본의 실제 화면·출력은 아래 기록에서 확인할 수 있다. [기존 시스템 검토](../SYSTEM_REVIEW.md) · [기존 요구 화면](before/requirement.png) · [첨부 재현기의 원본 실행](before/false-pass.txt)

| 업무 | 0.5.0에서 실행한 동작 | 0.6.0에서 수행한 결정과 결과 |
|---|---|---|
| W1 요구 적합성 | 기존 판정 화면에서 합성 12,000 rpm, 단자 600 V, 축 150 N·m의 정적 증인과 +2.555059 N·m 여유를 계산 | 같은 지점의 d/q 전류 −367.675962/+146.476796 A와 단자 DC 전력 196,631.385 W를 보존한다. 요구 전체의 지속시간이 열려 있으면 미확정으로 남긴다. 회생 −86 N·m 예제에서는 전기적 존재 가능, 지정 정책은 충전 한계 100 kW보다 2.822 kW 초과로 구분해 해당 설계 경계를 제안한다. [실제 화면](study/requirement.png) |
| W2 설계·제어 대안 | 기존 후보 매트릭스가 충전 150 kW 후보의 개선 1건과 250 A 후보의 악화 4건을 찾았다. 새 설계 실험과 같은 12개 점은 원본 솔버에서 직접 열거해 대조했다. | 두 운전점과 두 공동 불확실성 표본에 기준안·두 변경안을 적용했다. 소스 저항 70→30 mΩ에서 최악 조건 손실 구간은 16.740–19.612→11.640–12.963 kW로 내려갔다. 전류 정격 600→650 A는 사용 여유를 50 A 늘렸다. 두 후보가 비지배로 남았고 소스 저항안을 채택해 새 기준으로 재계산했다. [화면](study/alternatives.png) · [점별 동등성 검산](design-parity.json) |
| W3 고장·보호 | 보호를 끈 원본 시나리오에서 프로젝트 정책과 6SO를 비교하면 둘 다 1,677.153 V로 계산됐다. 영구 단락 중에도 명령만으로 6SO 요구를 충족 처리했다. | 같은 회생 배터리 단선에서 정책 781.796 V, 6SO 887.389 V로 850 V 요구의 양쪽을 확인했다. HW 경로 상실을 추가하면 검출 10.7367 ms, HW 전달 차단, SW 검출 10.8000 ms, 작동 10.9000 ms 순으로 관측된다. 시나리오·축소 반례를 저장하고 다시 실행했다. [파형](study/protection.png) · [원본 대조·17회 탐색·독립 검산](fault/README.md) |
| W4 변경 후 재검증 | 실제 Qt 작업자가 계산한 구 프로젝트 결과가 큐에 남은 동안 전환하면 새 프로젝트 `AFTER`의 결과처럼 표시됐다. | 방전 한계 50 kW로 바꾸자 요구한 축 출력만 188.496 kW라서 W1은 FAIL이었다. 연결된 설계도 다시 검토해야 하고 별도 CSV 상관 결과는 현재로 남는다. 과거 프로젝트를 불러 재실행한 W1은 PASS다. 지연 콜백이 새 프로젝트에 배달된 건수는 0이다. [변경 화면](study/impact.png) · [이전](before/project-switch.json) · [수정 후](project-switch.json) |
| 다음 시험·상관 | 기존 프로젝트는 데이터 출처와 외부 모델 이식 결과를 기록할 수 있었다. | 4개 보정점에서 저항 40 mΩ와 차동 채널 편차 +0.20 V를 식별했다. 별도 run의 3점에서 RMSE 1.965045→0.008165 V, 오차 상한 0.037 V였다. 0.1 V 판별 기준과 장비 불확실성 아래에서 80 mΩ 가설을 반증했다. [그래프](study/correlation.png) · [시험 CSV](study/observations.csv) |

## 제1원칙과 인수 계약

| 원칙 | 사용자 업무와 시스템 행동 | 입력 → 결과, 경계 처리 | 검증 방법과 관찰 |
|---|---|---|---|
| P01 설계 결정 | PL이 질문을 작성하고 기준·후보·채택 이유를 기록 | 같은 운전점과 목적 → 선택과 다음 실험. 변경된 조건에서 채택 전 재계산 | W2에서 실제 후보를 복제·채택하고 새 기준안의 목적 구간이 이전 후보와 일치. [실행](study/workflow-results.json) |
| P02 물리 의미 | 기계/전기 속도, 축/전자기 토크, OCV/단자와 구동·회생 부호를 확인 | 전압·전류·온도·주파수·포트 → 동등 조건. 정의 충돌은 입력 보완 | 네 사분면의 부호, 유한 소스의 회생, 팩–축 손실 수지를 수식과 비교. [요구 시험](../../tests/test_requirement_study.py) · [결합 시험](../../tests/test_design_experiment.py) |
| P03 근거 있는 PASS | 판정자가 윈도·시한·실제 작동 신호를 요청 | 유효 시계열과 한계 → 증인. 빈 창 UNKNOWN, NaN 입력 오류, 0 ms는 즉시 | 원본의 세 false PASS와 같은 입력, 1 ms 지연은 0 ms 시한을 위반. [9개 대조 결과](after/fault-evaluator.json) · [회귀](../../tests/test_fault_evidence_contract.py) |
| P04 판정 가능성 | 명백한 위반, 충분한 증인, 미결을 각각 표시 | 유효 300/400/500 V, 400 V 상한 → PASS/PASS/FAIL. 토크 밴드 중심만으로 전체 실패 판정 방지 | 150±50 N·m·OCV 600 V·0.32 Ω에서 137.5 N·m·477.666 V의 실행 가능한 증인 확인. [요구 반례](../../tests/test_requirement_study.py) |
| P05 다음 시험 | 두 소스 가설을 구분할 자극·허용오차를 선택 | 장비 한계·관측 오차·후보 → 시험 카드. 비용 미제공 시 금전 순위 보류 | 보정과 분리한 충·방전 run으로 한 가설 반증. 동기 오차·중복 관측 대조. [측정 시험](../../tests/test_source_correlation.py) |
| P06 모델 적용 | 온도 되먹임과 제한된 데이터에서 무엇을 주장할지 결정 | 열 루프 이득·온도 범위·잔차 → 구간과 수렴 판정. 작은 잔차 단독으로 평형 미인정 | 이득 0.999999 반례, SPMSM 폐형식, 이상 냉각·이상 전원 극한을 대조. [결합 검산](../../tests/test_design_experiment.py) |
| P07 실행 가능한 개입 | 같은 하드웨어를 모든 조건에 적용하고 채택안 승계 | 변경 가능 변수·고정 조건·불확실성 → 개선/악화·우열 미결·선택. 후보 밖 범위 명시 | 정격 증가는 전류 여유, 저항 저감은 손실 개선으로 구분. [설계 화면](study/alternatives.png) |
| P08 시스템 결합 | 소스·모터·제어·열·보호의 연쇄 계산 | 단자 전압, 저항 온도계수, 열저항 → 수지·평형. 확인할 수 없는 모델 구간은 UNKNOWN | 폐형식 100 A, 권선 54.090909 °C 및 이상 냉각에서 3,000 W로 환원. [수식·대조군](../../tests/test_design_experiment.py) |
| P09 재현 | 팀원이 연구의 입력·프로젝트·환경·선택을 재열기 | 내용 해시·과거 스냅샷·구현 식별 → replay. 충돌하는 동시 저장 거절 | Git 원본·설치본의 EDR 식별 차이와 물리 비교를 분리. 변조·교차 저장·정밀값 대조. [시험](../../tests/test_engineering_study.py) · [휴대 연구](study/handover.zip) |
| P10 변경 영향 | 변경 필드에서 소비 실행으로, 결과에서 출처로 이동 | 입력·섹션과 출처 변경 → 재평가 목록. 이전 작업·취소 후 콜백 억제 | 50 kW 개정, 관련 없는 측정, 계보만 변경, 실제 worker의 전환·취소·즉시 재실행. [호환·경합](desktop-compatibility.json) |
| P11 사용성 | 첫 화면에서 판정·지배 수치·시험을 보고 상세 근거로 이동 | 원문·상태 → 한국어 근거와 다음 행동. 자료 누락·재입력·미저장 교체를 알림 | 실제 Qt에서 입력·선택·저장·재열기 및 표/그래프/보고서 조작. 사람의 작업 시간·선호는 미측정. [화면과 실행](study/workflow-results.json) |
| P12 속도·정확성 | 같은 기계와 입력에서 응답성과 해석값을 함께 비교 | 20 ms Qt 타이머, cold/warm, RSS, 동일 numerical settings → 지연·수치 차이 | 기존·신규 경로의 12점 상태 일치, 손실·단자전압·상전류 최대 차이 0. [대조](design-parity.json) · [원본 측정](before/metrics.json) |
| P13 검증 수준 | 회귀, 독립 수식, 외부 실행, 실물 승인 구분 | 원본 fixture·폐형식·별도 run·제품 장비 → 각각의 증거 등급. 합성 명시 | 독립 fixture 136개, golden 21개, 보호 플랜트 14개, GNU Octave 네이티브 80개. 실기 자료 미제공. [플랜트 검산](fault/study.json) |
| P14 설명과 결과 | 표·커서·보고서에서 같은 값과 근거를 조회 | 결과 객체 경로 → 수치·단위·각각의 판정. 누락 필드는 파일 오류 | 실제 Qt와 HTML 표시 반올림, CSV 원정밀 값과 경로, 공백 데이터와 파형을 검사. [근거 시험](../../tests/test_study_review.py) · [시각화](linked-studies.png) |

## 공급사 RFQ와 매출 검토

인버터 단품 예제에서는 선간전압과 상전류의 RMS/피크를 정의하고 AC 포트 수지를 검산했다. 기준점의 DC 입력은 53.723 kW다. 인버터·모터는 모터축 9,000 rpm·100 N·m에서 97.462 kW다. PE 예제는 감속기 **출력축** 1,000 rpm·900 N·m를 요구한다. 감속비 9와 선언된 손실을 반영한 모터축은 9,000 rpm·102.903 N·m, 대응 DC 입력은 100.262 kW다. 이 네 포트의 숫자는 서로 다른 요구에 대한 값이다. [준비할 자료와 예제](../../examples/rfq/README.md)

같은 PE에 14 V·100 A의 저전압 부하를 추가하면 효율 92%인 컨버터는 HV 단자에서 1.522 kW를 받는다. 공용 DC 입력은 101.784 kW다. 1 kW 컨버터 후보는 1.4 kW 출력 요구에서 FAIL이었다. 같은 고객 원문과 운전점에 2.5 kW 후보를 적용해 모델 PASS를 얻었다. 고객 기술 회신에는 정격을 보증하려면 어떤 시험과 합의가 추가로 필요한지 기록한다. 사내 가격·수주 가정은 내부 검토에서 확인한다.

명시한 6품의 다른 RFQ는 **정차 중 AC 충전과 LV 동시 공급**을 요구했다. 3상 선간 400 V RMS·역률 0.95에서 실전력 6,000 W와 선전류 9.1161 A를 계산했다. 배터리는 400 V·10 A인 4,000 W, LV는 14 V·100 A인 1,400 W를 받는다. 나머지 600 W는 OBC 390 W, PDU 10 W, DC/DC 200 W다. 같은 전력을 단상 230 V로 공급하면 27.4600 A가 필요해 16 A 계통은 FAIL이다. 이 결과로 OBC 절연 안전, 열 내구 또는 운전 중 충전까지 보증할 수 있는지는 각각의 시험 항목으로 남는다. [선언 구성·정격 입력](../../examples/rfq/six_in_one.json)

합성 영업 예제는 전년 매출 1억 원, 목표 기간 확정 납품 예정 1.6억 원이다. 3억 목표에 1.4억 원이 부족하다. A의 기간 인도 상한은 120대, 단가는 100만 원이라 A 단독으로 필요한 140대를 공급할 수 없다. A 120대와 B 40대(대당 50만 원)를 모두 수주·납품하면 3억 원이다. 영업 상태를 바꿀 때 같은 물량을 확정과 미수주로 중복 산입하지 않는다. [산술·오류·부분수주 검산](../../tests/test_business_case.py) · [실제 기업 자료 양식](../../examples/rfq/revenue_template.json)

별도 검토자는 충전 수지를 독립 계산하고 고객 HTML의 원장 33개 값을 저장된 결과와 대조했다. Chromium 156에서 화면 너비 1,280·800 px의 표, 390 px 모바일 폭과 A4 4쪽 인쇄를 확인했다. 첫 화면의 요구 행에 6.0·4.0·1.4·0.6 kW가 함께 보인다. [독립 물리 검산](rfq/independent.json) · [고객 화면 캡처](supplier/customer-response.png) · [브라우저·인쇄 검수](supplier/customer-render.json)

## 같은 계산의 속도와 화면 응답

0.5.0 기준과 0.6.0 릴리스 코드에서 새 프로세스와 빈 UI 설정으로 3회씩 실행했다. 폰트와 라이브러리의 시스템 캐시는 공유했다. 같은 REQ-TS-012 입력을 기존 전문 화면에서 실행한 중앙값이다. 화면을 여는 시간, 수치가 나오는 시간, 전체 표시가 끝나는 시간은 각각 측정했다. [3회 원자료·범위·물리 증인](release/performance.json)

| 측정 | 0.5.0 | 0.6.0 |
|---|---:|---:|
| 창 준비 | 4.787 s | 5.335 s |
| 실행 중 표시 | 2.20 ms | 2.55 ms |
| 첫 유효 수치 | 2.099 s | 2.252 s |
| 첫 계산과 전체 화면 완료 | 3.372 s | 3.634 s |
| 반복 계산과 전체 화면 완료 | 3.324 s | 3.641 s |
| 첫 계산 중 가장 긴 Qt 이벤트 간격 | 1.532 s | 0.092 s |
| 20 ms로 예약한 취소 입력의 전달 지연 | 4.049 s | 0.024 s |
| 전달된 취소 입력부터 실제 작업 종료 | 12.3 ms | 17.3 ms |
| 요구 계산까지의 프로세스 최대 메모리 | 449.3 MiB | 361.1 MiB |

원래 솔버와 새 설계 실험에서 동일한 12개 점을 별도로 7회씩 계산했다. 판정은 모두 일치했고 손실·단자전압·상전류 수치 차이는 0이었다. 12점의 warm 중앙값은 68.5→67.6 ms였다. 새 연구 화면에서 W1·W2·W3·W4 클릭 반환은 각각 2.3·3.1·2.9·4.2 ms, 작업과 표시 완료는 1.947·0.134·4.761·0.383 s, 최대 Qt 이벤트 간격은 58·98·426·344 ms였다. 각 연구 업무를 한 차례씩 단독 실행한 관찰이다. 고장 검토와 개정 재검증은 300 ms 목표를 넘었다. 직전 커밋의 별도 실행에서도 각각 350·343 ms였다. [12점 수치·CPU 비교](design-parity.json) · [릴리스 연구 타이머](release/final-study-timing.json) · [직전 커밋 연구 타이머](release/controlled-study-timing.json)

## 검증 환경과 재실행

Linux x86-64, glibc 2.41, cgroup 한도 4 CPU·16 GiB. CPython 3.12.14, NumPy 2.3.5, SciPy 1.17.0, PySide6/Qt 6.12.0, Matplotlib 3.10.8, GNU Octave 9.4.0을 사용했다. 수치 여유·합성 모델 판정과 실제 초 단위 성능은 측정 환경에 의존한다. 작업 기록의 `source_sha256`은 배포한 Python 소스를 식별하고 `source_revision`은 가능한 환경에서 Git 커밋을 기록한다. [Linux 환경 고정 파일](../../verification/constraints-linux-py312.txt)

릴리스 코드 커밋은 `dfbc06527e2d7a6c6d5b8b2d91629de237bdf110`이며 작업 브랜치는 `local/engineering-study`다. 보호·소스 상관·설계 탐색 등을 구현한 중간 커밋 `fedec80540811c4d171f35f264c4cea59289924d`에서는 저장소의 요구 기록을 설치본에서 열 때 식별자 차이를 관측값 변화로 보고하는 오류가 남아 있었다. 최종판은 근거 본문에서 검증한 식별 변화와 실제 물리값·판정 차이를 따로 기록한다. [중간 설치본에서 재현한 증거](release/intermediate-replay.json) · [재현 로직 회귀](../../tests/test_engineering_study.py)

아래 명령은 저장소 루트와 **새 출력 디렉터리**를 사용한다. Octave에는 실행 가능한 `octave-cli`, Chromium 검사에는 로컬 Chromium·Playwright가 필요하다. 읽기 전용 기준 worktree는 기존 커밋으로 준비한다.

```sh
git worktree add --detach /tmp/twb-0.5.0 7556c79dae8100051b8a8e136107134107e3adbc
python verification/independent_fixture_check.py
twb acceptance
OPENBLAS_NUM_THREADS=1 QT_QPA_PLATFORM=offscreen python -m pytest -q
QT_QPA_PLATFORM=offscreen twb selftest /tmp/twb-desktop
OPENBLAS_NUM_THREADS=1 QT_QPA_PLATFORM=offscreen python verification/study_workflows.py /tmp/twb-workflows
OPENBLAS_NUM_THREADS=1 QT_QPA_PLATFORM=offscreen python verification/rfq_workflow.py /tmp/twb-rfq
python verification/supplier_acceptance.py --output /tmp/twb-supplier-check.json
python verification/design_experiment_parity.py /tmp/twb-0.5.0
python verification/desktop_benchmark.py /tmp/twb-bench --workflows
python -m pip wheel --no-deps . -w /tmp/twb-wheels
```

작업별 실제 화면과 휴대 파일은 [내부 검토 HTML](study/review.html), [정밀값·결과 경로 CSV](study/evidence.csv), [연구·작업공간 ZIP](study/handover.zip)에 있다. ZIP을 풀고 `twb gui --open design-review.twb-study.json`을 실행하면 과거 데이터와 개정 B를 함께 확인할 수 있다. [구버전 네 파일](../../tests/fixtures/desktop_7556c79.zip) · [실제 0.5.0 요구 PDF](before/requirement.pdf) · [수정 PDF](after/requirement.pdf)

독립 시각 검토에서 PDF 8쪽의 손실 합계 상자가 −1.45, 195.18, −3.52 kW의 일부를 덮는 것을 확인했다. 합계 8.14 kW와 효율 95.86%를 축 바깥 제목 영역에 배치하고, 같은 PDF의 문자 경계와 4배 래스터를 대조했다. 가장 가까운 수치와의 수직 간격이 −3.910 pt에서 +18.285 pt로 바뀌었다. 구동·회생과 480 px·A4 조건에서도 각 수치가 드러나는지 회귀 검사한다. [수정 전](release/power-before.png) · [수정 후](after/power-after.png) · [좌표 검산](release/power-note.json)

## 최종 인수 결과

최종 코드의 전체 pytest는 **1,343개 통과**, 실패·오류·건너뜀 0건이었다. 소스 앱과 실제 Linux 동결 실행판의 자체검사는 각각 **107/107**, 독립 수식·fixture는 **136/136**, golden은 **21/21**이었다. GNU Octave 9.4의 실제 계산은 **80 PASS**, 외부 비교가 지원하지 않는 증인 1건이었다. [명령·의존성·전체 결과](release/README.md) · [구조화된 실행 원장](release/release.json)

빈 환경에 설치한 Python wheel과 배포 ZIP에서 압축을 푼 Linux ELF로 각각 공학 연구 7건과 RFQ 6건을 재계산했다. 총 26회 모두 원본 연구의 수치·판정과 일치했다. Linux X11에서 150% 배율로 인계 파일을 열어 최종 RFQ 번호를 실제 화면에서 읽었고, PDF 13쪽과 고객 회신 표를 렌더했다. [wheel 재실행](release/wheel-replay-study.json) · [동결 실행판 RFQ 재실행](release/frozen-replay-rfq.json) · [150% 실제 화면](after/frozen-x11.png)

## 입증 범위와 남은 업무

| 항목 | 이번에 확인한 범위 | 적용하려면 필요한 입력과 닫는 방법 |
|---|---|---|
| 부품 기술 승인 | 합성 모델·입력원장·구간·보호 궤적, 독립 식 및 별도 합성 run | 실제 모터/인버터/감속기/컨버터 자료의 개정·불확실성·온도·계측 포트를 등록하고, 보정에 쓰지 않은 조건에서 성능·보호·지속시간 요구를 재시험한다. |
| 안전 | 우선순위·지연·고장 발생·사건·실제 브리지/플랜트 신호 분리, 유한 궤적에서의 판정 | 차종별 안전 개념, 고장률·독립성, 경로 지연, 실물 단락과 접촉기·보호 장비 조건이 필요하다. 적절한 장비에서 승인된 시험 절차로 확인한다. |
| 모델 충실도 | 단일 기본파 모델과 선언된 모드. 조합·경계 검색은 시험한 집합에 한정 | 열망·과도 정격·실측 손실 맵·변속기 효율 맵·컨버터 동작 모드 및 오프라인으로 수집한 온도/속도/전류 범위를 공급하고 경계에서 재검증한다. |
| 플랫폼·도구 | Linux/Qt, 독립 fixture, GNU Octave. MATLAB, Simulink, System Composer, Windows 실기는 미실행 | 라이선스 있는 모델 환경에서 원래 패키지의 비교를 다시 수행한다. Windows 대상 기기에서 설치, 실제 DPI, 글꼴·입출력·실행 종료를 확인한다. |
| 고객 회신 발행 | 엔지니어가 모델 계산 직후 보증 승인 상태와 필요한 시험이 들어간 고객용 HTML을 저장할 수 있다. 파일을 저장하는 동작에는 사내 결재가 연결되지 않는다. | 실제 RFQ의 회신 양식과 서명 권한을 확인하고, 귀사 발행 절차에서 모델 근거와 승인된 보증 범위가 어떻게 표시되는지 검토한다. |
| 영업·업무 | 지정된 공급 경계와 RFQ의 기술적 대응, 입력 단가·물량의 시나리오 산술 | 동일 기간·통화 기준 결산과 수주·호출물량, 실제 제출/채택 이력을 받아 매출·수주율을 검증한다. 현업 사용자가 종전 방식과 같은 RFQ를 처리한 시간·재작업 횟수를 비교한다. |
