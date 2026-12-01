"""Presentation terms for the system-comparison view. Stored evidence keeps its original keys and values."""
from .customer_response import check_name, check_action

LABELS = {
    "낮은 설정": "Lower setting", "높은 설정": "Higher setting", "감시 주기 (ms)": "Monitor period (ms)",
    "낮은 설정의 연속 표본 수": "Consecutive samples at lower setting", "높은 설정의 연속 표본 수": "Consecutive samples at higher setting",
    "고장 미시험 회생 운전점": "Regenerative points without a fault test", "디바운스 경계": "Debounce boundary",
    "검토 범위 종합": "Overall verdict in the evaluated scope", "고객 운전점 전체": "All customer operating points",
    "적용 인버터": "Evaluated inverter", "정격을 읽은 위치": "Source of the inverter rating",
    "인버터 전기사양 지문": "Inverter electrical specification SHA-256", "주파수 적용 근거": "Frequency applicability source",
    "제안 설계 변경 전류 상한 (A peak)": "Proposed phase-current limit (A peak)",
    "계산값": "Observed", "제약값": "Limit", "상대 여유": "Relative margin",
    "요구": "requirement", "요구 상 피크 전류 (A)": "Required phase current (A peak)",
    "적용 설계 한계 (A peak)": "Applicable design rating (A peak)", "회생 토크 보존": "regenerative torque delivery",
    "전체 지정 고장 운전점": "All selected fault points", "종합 판정을 제한한 고장 운전점": "Limiting fault point",
    "선택한 고장 요구 종합": "Selected fault requirements", "DC 링크 전압 판정": "DC-link voltage verdict",
    "DC 링크 피크 (V)": "Peak DC-link voltage (V)", "개방 시 에너지 여유 (J)": "Energy headroom at opening (J)",
    "피크까지 축적된 에너지 (J)": "Energy stored up to peak (J)", "독립 순전력 적분 (J)": "Independent net power integral (J)",
    "실제 브리지 변경 (ms)": "Observed bridge transition (ms)", "모델에서 관측한 전체 요구 위반": "Requirement violations observed in the model",
    "판정 근거": "Reason for the verdict",
}

CHECKS = {
    "regen_service": "Available regenerative motor-shaft torque", "frequency": "Fundamental frequency range",
    "no_regen.shared_dc": "No regeneration at the shared DC bus", "no_regen.dc_terminal": "No regeneration at inverter DC terminals",
    "no_regen.motor_shaft": "No regenerative motor-shaft torque (signed power)",
    "no_regen.output_shaft": "No regenerative output-shaft torque (signed power)",
    "discharge_power_max_W": "DC discharge power", "discharge_current_max_A": "DC discharge current",
    "charge_power_max_W": "DC charging power", "charge_current_max_A": "DC charging current",
    "catalog_current": "Catalogue inverter current rating", "standstill": "Phase currents at standstill",
    "switching_context": "Switching-frequency applicability", "module": "Power module and PWM model",
}
FIELDS = {"debounce_ms": ("Debounce", "ms"), "capacitance_uF": ("Effective capacitance", "µF"),
          "regen_limit_Nm": ("Regenerative torque limit", "N·m"), "inverter_current_peak_A": ("Phase-current limit", "A peak"),
          "gear_ratio": ("Gear ratio", ""), "gear_eta_forward": ("Motoring gear efficiency", ""),
          "gear_eta_reverse": ("Regenerative gear efficiency", "")}


def term(ko, lang):
    return LABELS.get(ko, ko) if lang == "en" else ko


def check_title(check, lang):
    if not check:
        return ""
    key = check.get("id")
    if lang != "en" or not isinstance(key, str) or not key.strip():
        return check.get("label", "")
    return CHECKS.get(key) or check_name(key)


def next_for_check(check, lang):
    if lang == "en":
        action = check_action(check) if isinstance(check.get("id"), str) else ""
        return action or "Review the physical limit at this operating point and choose a candidate to revise."
    return check.get("detail") or "이 운전점의 실제 제약값을 확인하고 변경할 후보를 지정하세요."
