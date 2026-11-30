# R2026b 회사 모델과 Python 고장 선별 연결

설계 담당자는 Python에서 여러 고장·운전점·보호안을 빠르게 선별한다. 모델 담당자는 회사 System Composer를 아키텍처 원본으로 유지하고, Simulink·Simscape·Fault Analyzer로 선별 결과를 확인한다. 두 결과를 연결하는 단위는 **같은 모델 개정에서, 같은 운전 조건으로, 같은 위치에 주입한 한 고장**이다.

## 회사 코딩 에이전트에 붙여 넣을 요청

> 이 회사 PC의 열려 있는 MATLAB R2026b 프로젝트에서 Traction Workbench 고장 연동 파일럿을 실행해 줘. 먼저 MATLAB MCP 연결과 제품 버전을 확인해. 최상위 System Composer 모델, 실제 결함 정의가 있는 참조·동작 모델, 활성 variant, 데이터 사전과 fault 정보·behavior 파일을 조사하고 어떤 모델을 읽었는지 기록해. 회사 원본은 저장하거나 수정하지 말고 별도 작업 폴더와 기존 시험 하니스를 사용해. 아래 가이드의 twb.exportFaultInventory를 실행해. 담당자와 함께 물리적으로 대응되는 Timed 고장 하나, 기준 운전점과 측정 포트를 선택해. 보호 설계와 부호·단위·시각 원점·동작이 확인된 Python 프로젝트 및 시나리오만 연결해. 정상 대조군, 대표 고장, 경계 운전점을 상세 모델에서 실행해. 각 실행의 ID·개정·설정값·관측한 주입 신호를 기록하고, 절차에 따라 물리 파형을 앱으로 돌려줘. 실행하지 못한 단계와 필요한 신호는 그대로 표시해. 결과물은 회사 작업 폴더에 두고 소스 모델이나 로그를 외부 서비스로 전송하지 마.

Simulink Agentic Toolkit은 MATLAB MCP Server를 통해 Codex 등 지원 에이전트가 모델을 조사하고 MATLAB 명령을 실행하도록 연결한다. 승인된 도구를 회사 PC에 설치한 뒤 열려 있는 MATLAB 세션과 작업공간을 쓰려면 그 세션에서 `shareMATLABSession`을 실행한다. 추가 제품은 사용하는 스킬의 `requires-products`에서 확인한다. [공식 설치·요구 제품·기존 세션 연결](https://github.com/matlab/simulink-agentic-toolkit)

## 첫 연결

1. Windows 실행판 압축을 푼다. 앱의 **프로젝트 → MathWorks 이식 패키지… → 패키지 만들기**로 작업 폴더에 MATLAB 도구를 준비한다. GitHub Actions의 **mathworks-transfer-package**에서도 같은 도구를 받을 수 있다. MATLAB에서는 승인된 회사 프로젝트와 조사할 모델을 열고, 버전 관리되는 저장 개정에서 작업한다.
2. 아래 이름은 예시다. `pkg`는 내보낸 패키지 폴더이며 `revision`은 회사에서 실행할 설계 기준선이다. 위치별 모델 참조, 활성 variant, SLDD와 fault 데이터 변경까지 구분할 수 있는 개정 ID를 사용한다. 한 개의 SLX 해시는 그 의존성까지 식별하지 않는다.
3. 열린 아키텍처와 **명시한 고장 소유 모델**을 읽는다. `systemcomposer.exportModel`의 구성요소·포트·연결·인터페이스·요구 링크 등 테이블을 보존하고, 각 소유 모델에서 `Simulink.fault.findFaults`로 등록 고장, 요소 경로, 유형, 트리거, 예정 시각, behavior 유무를 수집한다. 참조 모델, variant와 외부 하니스의 포함 여부는 담당자가 확인한다. 읽을 수 없는 모델은 `NOT_READ`, 내보내기 오류는 `PARTIAL`로 남는다. [System Composer 내보내기](https://www.mathworks.com/help/systemcomposer/ref/systemcomposer.exportmodel.html) · [Fault Analyzer 고장 검색](https://www.mathworks.com/help/fault-analyzer/ref/simulink.fault.findfaults.html)

```matlab
ver
which systemcomposer.exportModel
which Simulink.fault.findFaults
addpath(fullfile(pkg, 'matlab'))
twb.exportFaultInventory("PE_Arch", ["InverterPlant","PE_Control"], "PE.inventory.json", revision)
```

4. 앱의 **고장 시뮬레이션 → 회사 모델 고장 연결…**에서 인벤토리를 연다. 회사 프로젝트를 활성화하고, 왼쪽 입력에 대응되는 단일 고장·초기 속도·부호 있는 축 토크 또는 요청 프로파일·관측 종료 시각을 지정한다. 인벤토리 행을 선택하고 **선택 고장 연결…**을 눌러 어떤 물리 효과, 운전점, 시간 원점이 같은지 기록한다. 모델명·요소 경로·고장명이 모두 일치해야 한다. 자동 선별은 behavior가 있는 단일 Timed 고장을 지원하며 초와 밀리초를 대조한다. 조건부·수동·복합 고장은 인벤토리에 표시되며 상세 모델의 이벤트 분석 대상으로 남긴다.
5. **Python 선별 실행·저장**을 누른다. 바인딩 옆에 고유한 이름의 `.twb-study.json`이 생긴다. **연구 결과 열기**에서 검출·실제 브리지 반응·전력·토크와 요구 판정을 본다. 같은 프로젝트에서는 다음에 인벤토리와 연결 경로를 복원한다. 입력 파일은 매 실행 다시 확인한다. 인벤토리나 Python 설계 개정이 달라지면 담당자가 다시 연결한다.

## 상세 모델 결과를 앱으로 회수하기

- 회사 시험 하니스에서 정상 대조군을 먼저 실행한다. 고장 시험에서는 해당 요소가 enabled인지, 지정한 고장이 active인지와 **실제로 주입된 상태 신호의 상승**을 각각 확인한다. 설정된 `StartTime`은 검출·안전상태 도달 시각과 다른 값이다. 실행한 모델·variant·solver·샘플링, 원래 run ID, 초기 상태와 부호 기준을 보존한다. [고장 실행과 주입 상태 관측](https://www.mathworks.com/help/fault-analyzer/gs/run-fault-simulations.html)
- `logsout`을 쓴다면 선택한 `SimulationOutput`에서 포트 경로·단위가 확인된 단일 신호의 `Values`를 꺼낸다. SDI에서는 저장한 **그 run ID**로 `Simulink.sdi.getRun(runID)`을 열고 신호의 이름·경로를 확인한 다음 해당 신호의 `Values`를 쓴다. 이름이 같은 신호는 블록·포트로 구분한다. SDI와 하니스 양쪽의 Boolean 주입 신호를 사용할 수 있다. [SimulationOutput](https://www.mathworks.com/help/simulink/slref/simulink.simulationoutput.html) · [SDI run](https://www.mathworks.com/help/simulink/slref/simulink.sdi.getrun.html) · [SDI 신호](https://www.mathworks.com/help/simulink/slref/simulink.sdi.signal.html)
- 아래 예에서 `vdc`와 `injected`는 **같은 실행에서 얻은 스칼라 timeseries 두 개**다. 시간 단위는 초, 원점은 같은 모델 시각이다. `vdc.DataInfo.Units`는 V여야 한다. 신호 값·단위·부호를 명시적으로 변환한 경우 변환 근거를 남긴다. 지원 물리 포트는 DC 링크 양단 전압 `dc_link_voltage` [V] 및 모터 축의 진실 토크 `motor_shaft_torque` [N*m]다. 배터리 단자 전압, 필터링된 전압 센서, 추정 토크, 감속기 출력 토크는 별도로 매핑한다. 현재 파형 대조는 일정한 축 토크 설정점에서 실행한다.

```matlab
% 아래 변수는 선택한 상세 실행과 시험 하니스에서 읽은 값이다.
runInfo.id = string(recordedRunID);
runInfo.revision = executedRevision;
runInfo.fault = struct('model', ownerModel, 'element', char(executedFault.ModelElement), ...
                       'name', char(executedFault.Name));
runInfo.conditions = struct('speed_rpm', initialMotorRPM, 'torque_Nm', requestedShaftTorqueNm);
twb.exportFaultTrace("reviewed.binding.json", runInfo, "dc_link_voltage", ...
                     voltageSignalPath, vdc, activitySignalPath, injected, "run17.trace.json")
```

- 앱에서 **상세 모델 파형 대조…**를 누르고 상세 파형 파일을 선택한다. 이전 연구도 다시 열어 비교할 수 있다. 저장한 JSON에는 두 원본의 식별자, 상세 모델의 주입 시각 구간, Python의 관측 주입 시각, 공통 구간의 원래 샘플 최솟값·최댓값·최댓값 시각·최대 샘플 간격이 남는다. 비교 결과의 차이는 **상세 모델 − Python**이다. 주입이 관측되지 않았거나 시간창이 부족하면 `INSUFFICIENT_EVIDENCE`다. 가장 빨리 변하는 피크에는 해상도 수렴 시험이 필요하다.

## 회사 자동화 명령

다음 세 명령은 앱 버튼과 같은 코드를 사용한다. `twb.exe`는 Windows 실행판 폴더에 있다. `bind`는 최초 연결 또는 개정 후 검토 때, `screen`은 일상적인 한 번 실행에 사용한다.

```powershell
.\twb.exe fault-link inspect PE.inventory.json
.\twb.exe fault-link bind PE.inventory.json --model InverterPlant --element "검토한 정확한 경로" --name "고장명" --scenario company.scenario.json --project company.project.json --rationale "확인한 물리 효과·운전 조건·시간 원점" --out reviewed.binding.json
.\twb.exe fault-link screen PE.inventory.json --binding reviewed.binding.json --project company.project.json --out case17.twb-study.json
.\twb.exe fault-link compare PE.inventory.json --binding reviewed.binding.json --study case17.twb-study.json --trace run17.trace.json --out case17.comparison.json
```

`screen`의 성공 종료 코드는 **계산과 저장이 완료됨**을 뜻한다. 개별 안전 요구의 PASS/FAIL/UNKNOWN은 연구 파일에 있다. `compare`의 종료 코드 0은 표본 비교 완료, 2는 근거 부족, 4는 다른 개정·단위·포트 등 입력 오류를 뜻한다. 기존 결과와 다른 출력 이름을 사용한다.

## 속도와 모델 충실도를 합의하는 파일럿

| 담당 | 처음 확인할 것 | 수용 근거 |
|---|---|---|
| 시스템 PL | 정상, 대표 고장, 허용 한계 부근 및 반례를 선정한다. 비교 전에 물리 포트, 운전 구간, 허용 오차와 출처를 정한다. | 상세 모델·벤치에서 재확인할 조건과 담당자를 정한 검증표 |
| 부품·제어 담당 | 같은 초기 상태·파라미터·샘플링·보호 임계값으로 Python 후보를 선별한다. | 전압 피크, 부호 있는 축 토크, 보호 동작 순서, 위험 종료까지 남은 시간 |
| 모델 담당 | R2026b 상세 하니스에서 실제 주입→검출→명령→실제 안전 상태를 각각 기록하고 별도 조건에서 재현한다. | 개정과 run ID가 있는 원시 로그, 스텝/샘플 해상도 수렴, 미사용 검증 조건 |
| 안전 담당 | 결과를 시나리오·모델 근거·시험 근거로 구분하고 요구의 허용 여유와 모델 간 차이 및 계측 오차를 대조한다. | 운전 영역 밖, 판정 불일치 또는 불확실성이 여유보다 큰 조건은 상세 시험으로 승격 |

Python의 파형 일치만으로 진단 커버리지, ASIL, 차량 안전 목표 달성이나 실물 충실도를 주장할 수 없다. 이 연결에서 상세 모델의 FDTI/FRTI/FHTI 자동 대조를 확장하려면 할당된 메커니즘의 검출 로그와 물리적으로 달성·유지한 안전 상태 로그가 더 필요하다. 회생 과전압, 실제 브리지 상태, 스위칭 리플, Simscape 부품 고장과 감속기·컨버터 상호작용은 각 모델의 유효 범위를 별도로 검증한다.

속도는 동일 사례의 최초 실행과 반복 실행을 나누어 잰다. Python은 모델 계산·파일 저장 시간을, Simulink는 `out.SimulationMetadata.TimingInfo`로 초기화·실행·종료 시간을 각각 기록한다. 병렬 실행은 `parsim`과 Parallel Computing Toolbox가 필요하며 병렬 풀이 없으면 직렬로 실행될 수 있다. R2026b Fault Analyzer 문서는 Fast Restart 및 Accelerator/Rapid Accelerator 사용을 Simscape 블록에 고장이 있는 모델로 제한한다. Simulink 포트나 System Composer 고장에 일괄 적용하지 말고 선정한 하니스에서 호환성을 확인한다. [Fault Analyzer 제약](https://www.mathworks.com/help/fault-analyzer/ug/fault-modeling-best-practices.html) · [parsim](https://www.mathworks.com/help/simulink/slref/parsim.html) · [실행 시간 분석](https://www.mathworks.com/help/simulink/ug/troubleshoot-and-speed-up-simulation-performance.html)
