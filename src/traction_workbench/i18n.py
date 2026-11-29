"""Minimal two-language support (Korean default, English) for the desktop app and reports."""

from __future__ import annotations

_STATE = {"lang": "ko"}


def set_language(lang: str) -> None:
    _STATE["lang"] = "en" if str(lang).lower().startswith("en") else "ko"


def language() -> str:
    return _STATE["lang"]


def tr(ko: str, en: str) -> str:
    return ko if _STATE["lang"] == "ko" else en


_CONSTRAINT = {
    "VOLTAGE": ("전압 한계 (명령 전압 예산)", "voltage limit (command budget)"),
    "CURRENT": ("인버터 전류 한계", "inverter current limit"),
    "DC_DISCHARGE_POWER": ("DC 방전 전력 한계", "DC discharge power limit"),
    "DC_CHARGE_POWER": ("DC 충전 전력 한계", "DC charge power limit"),
    "DC_DISCHARGE_CURRENT": ("DC 방전 전류 한계", "DC discharge current limit"),
    "DC_CHARGE_CURRENT": ("DC 충전 전류 한계", "DC charge current limit"),
    "ID_MIN": ("id 하한 (운전 영역)", "id lower bound (domain)"),
    "ID_MAX": ("id 상한 (운전 영역)", "id upper bound (domain)"),
    "IQ_MIN": ("iq 하한 (운전 영역)", "iq lower bound (domain)"),
    "IQ_MAX": ("iq 상한 (운전 영역)", "iq upper bound (domain)"),
    "SPEED_MIN": ("속도 하한", "speed lower bound"),
    "SPEED_MAX": ("속도 상한", "speed upper bound"),
    "DOMAIN": ("운전 영역", "operating domain"),
}


def constraint_label(name: str) -> str:
    pair = _CONSTRAINT.get(name)
    return tr(*pair) if pair else str(name)
