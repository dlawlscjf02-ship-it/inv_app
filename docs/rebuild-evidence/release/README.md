# 설치본·수치·화면 인수 기록

0.6.0 제품 소스는 `dfbc06527e2d7a6c6d5b8b2d91629de237bdf110`이다. 비교 기준은 0.5.0 `7556c79dae8100051b8a8e136107134107e3adbc`이다. 컴퓨터 한 대의 합성 자료 결과이며 실제 구매자·차량·하드웨어 시험은 수행하지 않았다.

## 판정과 설치 경로

| 실행 | 관측 |
|---|---|
| 기준판 자동 시험 | 1,049개 통과, 10개 GNU Octave 설치 전 건너뜀. 해당 10개를 같은 기준 SHA에서 GNU Octave 설치 후 별도 실행해 모두 통과. Qt 전체 자체검사 107/107. [원래 전체 시험](../before/pytest.log) · [후속 10개](../before/native-octave-tests.log) |
| 0.6.0 자동 시험 | 1343 passed, 2 warnings in 410.88s (0:06:50) [개별 시험 JUnit](pytest.xml.gz) |
| 독립 물리 검산 | 구현 모듈을 임포트하지 않는 전류각 역산·KKT 상한·자속 미분·경계 검산 136/136. 구현의 합성 golden 21/21. [검산 관측](independent.json) · [구현 수치](acceptance.log) |
| 언어 간 계산 | GNU Octave 9.4.0 실제 프로세스에서 80 PASS, 1 NOT_SUPPORTED. 지원하지 않는 witness를 식별하고 0 FAIL/ERROR/MISSING을 확인했다. MATLAB·Simulink·System Composer는 이 환경에서 실행하지 않았다. [소스 실행](octave.log) · [wheel 실행](wheel-octave.log) · [ELF 실행](frozen-octave.log) |
| 소스·Linux ELF 전체 화면 검사 | 소스 107/107 (282.93 s), 동결 설치본 107/107 (256.01 s). 대기 모드의 자동 화면검사와 별도로 아래의 일반 비동기 작업자를 구동했다. [소스](source-selftest.json) · [ELF](frozen-selftest.json) |
| 설치 파일 | 2,275,322바이트 wheel, 210,207,409바이트 Linux x86-64 ZIP. 참조·예제 41개 파일이 소스와 바이트 단위로 일치했다. 커밋 시각 `SOURCE_DATE_EPOCH=1795969493`을 고정한 두 wheel 재빌드도 같은 바이트를 만들었다. 출고 파일 SHA-256은 [인수 기록](release.json)에 있다. |
| 같은 연구 다시 열기 | 일반 wheel과 압축을 푼 ELF 각각 연구 7건, RFQ 6건의 저장된 입력을 모두 다시 계산해 관측값이 일치했다. 출처가 다른 EDR의 식별자 변경과 공학 관측 차이를 구분했다. wheel에는 Git checkout 정보가 없고 ELF에는 동결 빌드라는 출처가 있어 기록 해시가 달라질 수 있다. 실제 13개 비교에선 두 설치본 모두 물리·판정 차이 0건을 확인했다. 중간 버전에서는 두 요구에서 세 식별자를 물리 차이로 보고했다. [중간 재현](intermediate-replay.json) · [최종 설치본 재생](release.json) |

합성 W1 600 V, 12,000 rpm에서 축 150 N·m의 증인은 d축 −367.675962 A, q축 +146.476796 A, 토크 여유 +2.555059 N·m다. 기존 요구 집합에서 충전 한도 상향은 REQ-B를 개선했고 전류 정격 250 A는 REQ-A/C/D/E를 악화시켰다. 리졸버 상실의 TSR-06 위반과 다시 열린 시나리오도 두 버전에서 같았다. [비동기 실행과 수치](performance.json)

## 화면과 응답 시간

| 같은 W1 계산 | 0.5.0 중앙값 | 0.6.0 중앙값 |
|---|---:|---:|
| 앱 시작 (s) | 4.787 | 5.335 |
| 계산 시작 피드백 (ms) | 2.195 | 2.554 |
| 첫 판정 (s) | 2.099 | 2.252 |
| 첫 작업 완료·화면 갱신 (s) | 3.372 | 3.634 |
| 동일 조건 재실행 완료 (s) | 3.324 | 3.641 |
| 첫 작업 중 최대 Qt 정지 (ms) | 1,532.181 | 91.655 |
| 재실행 중 최대 Qt 정지 (ms) | 147.582 | 118.900 |
| 취소 예약시각 → 입력 처리 지연 (ms) | 4,049.116 | 23.973 |
| 취소 입력 처리 → 수락 피드백 (ms) | 0.012 | 1.427 |
| 취소 입력 처리 → 실제 종료 (ms) | 12.295 | 17.335 |
| 최고 RSS (MiB) | 449.309 | 361.090 |

최종 커밋으로 비교 측정했다. 이전 배치의 별도 실행도 보존했다. [중간판 시간](pre-caption-performance.json) 새 프로세스 3개씩 같은 Qt·수치 라이브러리, 같은 지정 조건으로 측정한 중앙값이다. 프로세스마다 새 사용자 설정을 사용하고 파일·서체 캐시는 공유했다. 시작은 임포트 전부터 첫 창이 준비될 때까지, 첫 결과는 버튼 클릭에서 새 판정이 관측된 때까지다. 최대 이벤트 지연은 20 ms Qt 타이머의 연속 호출 사이에서 가장 긴 간격이다. 취소는 20 ms에 예약한 입력이 처리된 지연과 작업자 종료까지를 따로 측정했다. RSS는 시작부터 두 번의 계산과 취소까지 해당 프로세스의 최고 메모리다. 설치 시간, 콜드 디스크 부팅, 파일 전달 속도와 실제 사용자의 업무시간은 별도 항목이다. [각 시행의 시간·수치·메모리](performance.json)

합성 REQ-TS-012 PDF 13쪽 전체에서 인쇄 경계를 1 pt 넘은 단어는 0개다. 같은 72 DPI 제목영역에서 기준판 한글의 실제 글자 픽셀은 0개, 새판은 488개다. 두 PDF 모두 텍스트 추출만으로 제목을 찾을 수 있었으므로 실제 래스터를 확인했다. Chromium 156.0.8078.79에서 팀 연구와 고객 기술 회신을 1280/800 px로 열고, 문서 전체의 가로 넘침과 외부 리소스 요청이 없음을 확인했다. 압축을 푼 실제 ELF의 X11 창에서도 전달된 RFQ 번호를 화면에서 읽었다. [기준 PDF](../before/requirement.pdf) · [새 PDF](../after/requirement.pdf) · [연구 HTML 화면](../after/review-html.png) · [고객 회신 화면](../after/customer-html.png) · [150% X11 설치본](../after/frozen-x11.png)

전력 흐름도 8쪽에서 총손실 설명이 −1.45, 195.18, −3.52 kW의 숫자를 가린 사례를 확인했다. 구판 설명상자와 레이블의 최소 수직 간격은 −3.910 pt였다. 설명을 차트 이름 아래에 배치한 최종 PDF는 +18.285 pt로 측정됐다. 동일 좌표를 4배 확대해 8.14 kW 총손실과 95.86% 효율, 세 개별 수치가 함께 보임을 확인했다. [상자 배치가 있는 PDF](pre-caption-requirement.pdf) · [이전 래스터](power-before.png) · [최종 래스터](../after/power-after.png) · [좌표](power-note.json)

공학 연구, 대안 채택·보류·복원 및 고객 RFQ 기술 회신은 실제 Qt 입력·작업자·저장·재열기 자료에서 확인할 수 있다. [연구의 화면 및 시계열](../study/) · [고객 기술 근거](../rfq/) · [X11 150% RFQ 편집 화면](../after/charge-editor-x11.png)

## 실행 환경과 재확인

Linux x86-64, glibc 2.41, AMD EPYC 9V74, CPU 쿼터 4개, 메모리 한도 16 GiB. CPython 3.12.14, NumPy 2.3.5, SciPy 1.17.0, PySide6/Qt 6.12.0, Matplotlib 3.10.8, PyInstaller 6.22.3. 기준 시간측정은 Qt offscreen, 논리 1440×900, 96 DPI, 배율 100%에서 수행했다. 별도로 Xvfb(X11 2400×1600, 96 DPI)에 xcb Qt 창을 150%로 실행했다. Windows 네이티브 설치·실물 디스플레이 DPI, 실제 사업 RFQ·계측·수주율·매출은 후속 입력이 필요하다. [검증 의존성](../../../verification/constraints-linux-py312.txt)

다음 명령은 검증한 커밋의 저장소 루트에서 실행한다. GNU Octave의 `octave-cli`를 PATH에 둔 뒤 Python 3.12 가상환경과 실행 결과용 새 디렉터리를 사용한다. `python -m pip install -c verification/constraints-linux-py312.txt '.[gui,report,test,build]' pytest-xdist`로 시험·패키징 환경을 만든다.

```bash
export PYTHONPATH="$PWD/src"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 QT_QPA_PLATFORM=offscreen
mkdir -p out/rebuild
python -m pytest -q -n 3 --dist=loadfile --durations=15 --junitxml=out/rebuild/pytest.xml
python verification/independent_fixture_check.py --json out/rebuild/independent.json
python -m traction_workbench.cli acceptance
python -m traction_workbench.cli mathworks export out/rebuild/mathworks
python -m traction_workbench.cli mathworks run out/rebuild/mathworks --runtime octave
python -m traction_workbench.cli selftest out/rebuild/selftest
python verification/desktop_benchmark.py out/rebuild/desktop --workflows
python verification/study_workflows.py out/rebuild/study
python verification/rfq_workflow.py out/rebuild/rfq
python verification/supplier_acceptance.py --output out/rebuild/supplier-acceptance.json
python -m traction_workbench.cli report examples/cases/req_ts_012_600V.json --lang ko --pdf out/rebuild/requirement.pdf
SOURCE_DATE_EPOCH=1795969493 python -m pip wheel --no-deps --no-build-isolation -w out/rebuild/wheel .
python packaging/build.py
```

개발 저장소와 별개의 빈 가상환경에서 wheel을 검증할 때는 `PYTHONPATH`와 `TWB_SPEC_DIR`를 해제한다. `pip install '경로/traction_workbench-0.6.0-py3-none-any.whl[gui,report]'` 후 `twb acceptance`와 `twb gui`를 실행한다. Python이 없는 Linux 대상에서는 ZIP을 해제한 뒤 `TractionWorkbench/TractionWorkbench` 또는 `TractionWorkbench/twb`를 실행한다. 독립적인 고객 기록 재생과 렌더링은 다음과 같다.

```bash
python verification/installed_study_replay.py /path/to/twb docs/rebuild-evidence/study/handover.zip out/rebuild/replay.json
python verification/rendered_reports.py out/rebuild/requirement.pdf out/rebuild/pdf.png out/rebuild/pdf.json
python verification/rendered_reports.py out/rebuild/rfq/integrated.html out/rebuild/quotation.png out/rebuild/quotation.json
```

PDF 렌더는 검토 환경의 PyMuPDF와 Pillow를 사용한다. HTML은 Playwright와 로컬 Chromium을 사용해 외부 리소스 요청을 차단한 상태에서 실제 화면을 캡처한다. Linux 배포물은 검증한 ABI 및 시스템 Qt 플러그인 의존성을 충족하는 환경에서 실행한다. 실험 재생의 물리값과 열린 기록의 입력·환경·코드 표식은 별도 필드로 제공한다.
