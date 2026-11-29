# 고객이 구매할 제품을 기준으로 RFQ 준비하기

네 파일은 서로 다른 인수 포트의 합성 문의다. 회사 RFQ를 처리할 때에는 구매 사양의 개정·원문, 고객이 합의한 공급 경계, 프로젝트 데이터 출처를 먼저 등록한다. 모든 항목의 `scope: static`은 지정한 한 운전점의 정상상태 평가를 뜻한다.

| 공급 제품 | 입력 예시 | 고객과 확인할 값 |
|---|---|---|
| 인버터 단품 | [inverter.json](inverter.json) | DC 단자 전압, 기본파 선간 RMS 전압, 상 피크 전류, 부호 있는 역률, 전기 주파수와 접합 온도 |
| 인버터·모터 | [drive_unit.json](drive_unit.json) | 인버터 단자 전압, 모터축의 토크·기계 속도, 시간 범위 |
| PE/e-axle | [e_axle.json](e_axle.json) | 감속기 출력 포트, 출력 토크·기계 속도, 오일 온도, 프로젝트 감속비·양방향 효율·드래그 |
| 컨버터 통합 | [integrated.json](integrated.json) | 고객이 포함한 기능, 운전 모드, 같은 시점의 구동·저전압 부하, 컨버터 입력·출력 범위와 효율 |

[6품 정차 충전 예제](six_in_one.json)는 견인 인버터·모터·감속기·HV/LV DC-DC·OBC·PDU를 명시한다. 이 모드의 인수 대상은 AC 입력, PDU를 거친 배터리 충전과 동시에 사용하는 LV 출력이다. OBC 정격·효율, PDU 접속 위치·도통 방향·저항, 배터리 단자와 계통 전류 한도를 각각 입력한다. 다른 업체의 통합 구성이면 그 업체의 포트와 동작 모드에 맞게 검토한다.

모터 데이터 없이 정차 충전만 검토할 때에는 [DC 전원 전용 공급사 프로젝트](charging_supplier_project.json)를 사용한다. 아래 파일은 합성 자료다.

```sh
twb study new charger.twb-study.json --project examples/rfq/charging_supplier_project.json
twb study run charger.twb-study.json offer --input examples/rfq/six_in_one.json
twb study offer charger.twb-study.json charging-response.html
```

예를 들어 컨버터 통합 문의를 독립된 연구로 열고 고객용 기술 회신과 내부 검토서를 만든다.

```sh
twb study new enquiry.twb-study.json
twb study run enquiry.twb-study.json offer --input examples/rfq/integrated.json
twb study offer enquiry.twb-study.json customer-response.html
twb study report enquiry.twb-study.json engineering-review.html
```

실제 제품 프로젝트는 `study new`에 `--project 제품.twb-project.json`으로 지정한다. 판정의 근거가 되는 감속기·모듈·모터 데이터를 해당 프로젝트에 둔다. 제안 설계 정격을 바꿀 때는 같은 고객 원문과 운전점을 유지하고 다시 실행한다. 수행한 비교와 선택 이유를 내부 연구 파일에서 다시 열 수 있다.

영업 상황을 함께 검토하려면 선택 항목 `commercial`에 사업 자료를 넣는다. 고객용 기술 회신은 요구·수치·시험·식별자를 내보낸다. 내부 HTML·CSV와 연구 파일은 매출 검토와 사내 메모를 포함할 수 있다. [사업 입력 양식](revenue_guide_ko.md)
