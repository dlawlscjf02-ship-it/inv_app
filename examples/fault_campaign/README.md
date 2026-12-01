# 배터리 분리 시 DC 링크 전압과 출력축 제동 토크

이 합성 사례는 배터리가 열렸을 때 e-axle의 커패시터 전압 상한 700 V와 감속기 출력축의 음의 제동 토크 하한 −60 N·m를 함께 검토한다. 시험 전 선호 후보 A는 500 µF, 600 rpm 기준 제동전류 32 A다. 후보 B는 1000 µF, 16 A다. 정속 동력계, 600 V 초기 전압, 2 ms의 제동전류 시정수, 축 토크 계수 2.5 N·m/A, 기계→DC 회생 효율 90%를 가정했다. 차량·제조사 자료나 실제 계측으로 확인한 값은 없다.

저장소 루트에서 실행한다. GNU Octave의 `octave-cli`와 설치한 `twb`가 PATH에 있어야 한다.

```sh
mkdir -p axle-records
twb study new axle-records/axle.twb-study.json
twb study run axle-records/axle.twb-study.json decision_campaign --input examples/fault_campaign/voltage-and-shaft.json
twb study plan axle-records/axle.twb-study.json axle-records/plan.json
twb study run-cards axle-records/axle.twb-study.json examples/fault_campaign/syntheticAxleBrake.m axle-records --runtime octave
twb study report axle-records/axle.twb-study.json axle-records/review.html
```

각 후보와 측정 경로에 대해 전류가 없는 600 rpm 정상 대조, 600 rpm 분리 시험, 별도 700 rpm 분리 검증을 편성한다. 전압은 커패시터 양단에서, 토크는 감속기 출력축에서 각각 기록한다. 이 사례는 1회에 1개 응답 채널을 취득하는 절차다. 예산 36분에 두 후보의 12개 관측을 편성한다. 20분으로 바꾸면 토크 6개 카드에 16분을 편성하고 전압 검증을 다음 개정에 남긴다. 하니스는 검토된 36분 계획의 SHA만 실행한다.

정상 전압은 595–605 V, 정상 토크는 −2–2 N·m 범위에 10 ms 동안 유지되어야 한다. 분리 시험은 명령 시각이 아니라 실제 접점 상태의 닫힘→열림 천이를 계측해 정렬한다. 지속 분리를 검증하려면 마지막 시점까지 모든 상태 천이를 기록했음을 뒷받침하는 위치 로그가 필요하다. 응답 기록이 일찍 끝나도 열린 상태에서 시각과 불확실도가 확인된 위반은 제외 근거로 남는다. 완전한 허용 판정에는 해당 시험 전체의 관측 경계가 필요하다.

| 설계 | 운전점 | 계산 전압 최고 V | 계산 토크 최저 N·m |
|---|---:|---:|---:|
| A | 600 rpm | 710.6395 | −79.4610 |
| A | 700 rpm | 746.5739 | −92.7045 |
| B | 600 rpm | 629.4856 | −39.7305 |
| B | 700 rpm | 639.7993 | −46.3522 |

위 값은 10 ms의 해석해다. `I(t) = I목표 × (1 − exp(−t/τ))`, `T = −2.5 I`이고 `ΔE = ∫−0.9 Tω dt`, `V² = 600² + 2ΔE/C`로 독립 계산한다. 동봉한 .m 하니스는 20 µs 간격의 중점 적분으로 파형을 생성한다. 계획 예측에는 ±0.05의 수치 폭을 두었다. 관측 불확실도와 샘플 사이의 변화율은 별도로 적용한다. A는 두 경로에서 제외되고 B는 등록된 두 운전점에서 지지된다. 보고서에서 개별 관측 판정, 그 관측을 뒷받침한 정상 대조와 시험품 단위 결정을 함께 확인할 수 있다.

사내 하니스 연계에는 시험품 식별자, 실제 포트·센서와 하니스 개정, 시험 비용, 허용 기준, 계측 불확실도와 평상 시 정상 범위가 필요하다. 한 파일의 같은 채널을 여러 카드에 재사용하면 독립 시험으로 인정되지 않는다. 독립적으로 반복한 정적 신호가 우연히 같다면 관측의 `acquisition_ref`에 각 원본 파일과 트리거·레코드 위치를 제공한다. MATLAB/Simulink 및 실제 시험설비 결과는 이 사례에 포함되어 있지 않다.
