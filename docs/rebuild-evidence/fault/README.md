# 회생 중 배터리 단선과 보호 경로 상실

합성 구동계를 12,000 rpm, −80 N·m, 개방전압 600 V에서 운전했다. 배터리가 10 ms에 끊어질 때 DC 링크의 850 V 한계(TSR-06)를 지킬 수 있는지 계산했다. 프로젝트 보호 정책의 최대값은 **781.796 V로 PASS**, 6개 스위치 차단(6SO)을 강제한 경우는 **887.389 V로 FAIL**이었다. 같은 운전점에서 6SO를 채택하면 역기전력에 의한 정류를 계속 허용한다. [계산 기록](study.json)

| 검토 작업 | 0.5.0 기준 커밋 7556c79 | 0.6.0 계산 커밋 dfbc0652 |
|---|---|---|
| 보호를 끄고 6SO를 강제한 시나리오에서 정책과 6SO를 비교 | 두 후보 모두 1677.153 V, FAIL | 후보마다 지정한 보호 방식으로 계산. 정책 781.796 V, 6SO 887.389 V |
| A상 상단 스위치 영구 단락 후 4 ms 내 6SO 요구 | 단락을 기록하면서 명령 채널을 읽어 PASS | 주입 후 0.005 ms에 명령 코드 3·실제 코드 −1(부분 고장) 동시 관측. 4 ms 안에 실제 6SO 미도달로 FAIL |

기준 커밋에서 다시 실행한 원래 입력과 결과가 아래 기록에 있다. [0.5.0 대조](before_7556c79.json) · [0.6.0 결과](study.json)

**백업 경로.** 별도 시험에서 HW 반응 경로를 0 ms에 상실시킨 뒤 같은 배터리 단선을 주입했다. 10.7367 ms에 SM-OV가 과전압을 검출했으나 HW 경로가 차단되었다. 10.8000 ms에 SM-OVSW가 측정 전압으로 검출했고, 10.9000 ms에 SW 경로가 ASC-low를 작동시켰다. 저장한 시나리오를 열어 이 순서, 파형, 판정을 재현할 수 있다. [시나리오](compound-scenario.json) · [비동기 데스크톱 화면](fault-waveforms.png) · [안전 보고서](safety-case.html) · [보고서 렌더](fault-report.png)

**경계와 반례.** 백업 검출을 비활성화하고 SM-OV 문턱을 800 V와 880 V에서 시작해 세 차례 더 계산했다. 문턱 840 V에서 TSR-06 PASS, 850 V에서 FAIL이었다. 조건을 하나씩 제거하는 대조군까지 총 17회 실행했다. 무관한 SM-SUM 비활성화를 제거해도 같은 요구 위반이 재현되었다. 남은 두 항목은 백업 SM-OVSW 비활성화와 배터리 단선이다. 이 조건에서 하나씩 제거하면 같은 위반이 사라진다. 전체 연속 영역의 경계와 다른 조합의 최솟값은 미확인이다. 저장 반례 `24c3c82c573b` 재실행에서 판정과 모든 기록 지표가 일치했다. [캠페인과 삭제 대조군](study.json) · [재실행 가능한 반례](counterexamples.json)

**재현.** 계산 커밋은 `dfbc06527e2d7a6c6d5b8b2d91629de237bdf110`이다. 데스크톱 의존성을 설치한 환경에서는 다음 명령으로 별도 디렉터리에 새 기록을 생성한다. `--chromium`은 로컬 Chromium과 Python Playwright가 있을 때 저장 HTML의 화면도 캡처한다.

```sh
QT_QPA_PLATFORM=offscreen OPENBLAS_NUM_THREADS=1 python verification/fault_study.py /tmp/twb-fault-evidence --desktop --chromium /usr/bin/chromium
python -m pytest -q tests/test_fault_evidence_contract.py tests/test_faultsim.py tests/test_fusa_design.py tests/test_fault_page.py tests/test_architecture.py
```

이 시험의 최대 적분 간격은 10 µs이고, HW 경로 상실 시나리오의 상대 에너지 잔차는 2.66×10⁻⁷이다. 폐형식·독립 abc 계산·수렴성 검산 14개가 통과했다. 평균 PWM과 선형 모터, 이상 스위치를 사용했다. 스위칭 리플, 소자 단락 내량, 접촉기 아크와 실차 측정 상관은 별도의 시험 근거가 필요하다.
