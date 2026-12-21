"""肺葉與左右側的辨識（只用規則）。報告檢查（app/report_checks.py）與 LLM 句子的逐句比對（app/sentences.py）共用。

醫師的寫法：縮寫（RUL、RML/RLL）、全名（right upper lobe、Right lower lung）、
多側或多葉並列（Right,Left lower Lobe、right and left upper lobe、left upper.lower lobe）、lingula。
"""

from __future__ import annotations

import re

import yaml

from app.keywords import CHECKS_PATH

LOBE_NAMES: dict[str, str] = yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8"))["lobes"]

_ABBR = re.compile(r"\b(RUL|RML|RLL|LUL|LLL)\b", re.IGNORECASE)
_SIDE = r"(?:right|left)"
_LEVEL = r"(?:upper|middle|lower)"
# 並列的分隔：/、&、and；逗號（側別、葉別）與句點（只限葉別，如 upper.lower）後面不可有空白，
# 否則「effusion, right. Left upper lobe」會被誤連成 RUL
_SIDE_SEP = r"(?:\s*(?:/|&|\band\b)\s*|\s*,(?=\S))"
_LEVEL_SEP = r"(?:\s*(?:/|&|\band\b)\s*|\s*[,.](?=\S))"
_NAME = re.compile(
    rf"\b({_SIDE}(?:{_SIDE_SEP}{_SIDE})*)\s+({_LEVEL}(?:{_LEVEL_SEP}{_LEVEL})*)"
    r"(?:\s+(?:lobes?|lob|lungs?|zones?))?\b",
    re.IGNORECASE)
_LINGULA = re.compile(r"\blingul(?:a|ar)\b", re.IGNORECASE)
# 形似肺葉縮寫但不存在的寫法（例如 MLL、LML）：只認大寫，避免誤抓一般英文字
_LOBE_LIKE = re.compile(r"\b[RLM][UML]L\b")

_SIDE_WORD = re.compile(r"\b(right|rt|left|lt|bilateral(?:ly)?|both)\b", re.IGNORECASE)
_SIDE_LETTER = re.compile(r"(?<![A-Za-z/])([RL])(?![A-Za-z/])")   # 關鍵字中的 L clavicle；R/O 不算


def find_lobes(text: str) -> set[str]:
    """文字中提到的肺葉（checks.yaml 的縮寫，例如 RUL、Lingula）。"""
    lobes = {m.group(1).upper() for m in _ABBR.finditer(text)}
    for m in _NAME.finditer(text):
        sides = re.findall(_SIDE, m.group(1), re.IGNORECASE)
        levels = re.findall(_LEVEL, m.group(2), re.IGNORECASE)
        lobes |= {f"{s[0].upper()}{lv[0].upper()}L" for s in sides for lv in levels}
    if _LINGULA.search(text):
        lobes.add("Lingula")
    return lobes


def invalid_lobe_abbreviations(text: str) -> list[str]:
    return [m.group() for m in _LOBE_LIKE.finditer(text) if m.group() not in LOBE_NAMES]


def find_sides(text: str, letters: bool = False) -> set[str]:
    """right、left、bilateral（both 也算 bilateral）。letters=True 時也認單一大寫字母 R／L（關鍵字用）。"""
    sides = set()
    for m in _SIDE_WORD.finditer(text):
        word = m.group(1).lower()
        sides.add("right" if word in ("right", "rt") else "left" if word in ("left", "lt") else "bilateral")
    if letters:
        sides |= {"right" if m.group(1) == "R" else "left" for m in _SIDE_LETTER.finditer(text)}
    return sides


def side_of(lobe: str) -> str:
    return "right" if lobe.startswith("R") else "left"


def allowed_sides(sides: set[str], lobes: set[str], bilateral_means_both: bool = True) -> set[str]:
    """一段文字可以提到的左右側：明寫的、肺葉所在的；左右都有時 bilateral 也可以。

    bilateral_means_both：bilateral 時也可以只寫 right 或 left（報告檢查用）。
    LLM 句子的比對不用：關鍵字寫 bilateral，句子只寫一側就是改了側別。"""
    allowed = sides | {side_of(lobe) for lobe in lobes}
    if {"right", "left"} <= allowed:
        allowed.add("bilateral")
    if bilateral_means_both and "bilateral" in allowed:
        allowed |= {"right", "left"}
    return allowed
