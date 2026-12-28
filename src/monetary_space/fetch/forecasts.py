"""The central bank's full forecast table, by variable and quarter: MPR Table 3.B (UK), SEP Table 1
medians (US), the SMP detailed forecast table (AU). mpc.py, fed.py and rba.py read only the inflation
rows that the stance needs; the news page compares every row here with the data released since.

parse(country, page) returns {variable: {quarter: value}}. Annual (Q4/Q4) SEP medians are stored on Q4.
"""
from __future__ import annotations

import re

from .mpc import _text

NUM = r"-?\d+(?:\.\d+)?"

UK_ROWS = {"cpi": r"CPI inflation", "gdp": r"GDP(?: growth)?", "gap": r"Excess supply\s*/\s*[Ee]xcess demand",
           "unemployment": r"(?:LFS u|U)nemployment rate", "pay": r"Private sector regular average weekly earnings",
           "rate": r"Bank Rate"}
US_ROWS = {"gdp": r"Change in real GDP", "unemployment": r"Unemployment rate", "cpi": r"(?<!Core )PCE inflation",
           "core": r"Core PCE inflation", "rate": r"Federal funds rate"}
AU_ROWS = {"gdp": r"Gross domestic product|GDP", "unemployment": r"Unemployment rate", "pay": r"Wage [Pp]rice [Ii]ndex",
           "core": r"Trimmed mean(?: inflation)?", "cpi": r"Consumer [Pp]rice [Ii]ndex|Headline inflation|CPI inflation",
           "rate": r"Cash rate(?: assumption)?", "twi": r"Trade[- ][Ww]eighted [Ii]ndex"}


def _clean(s: str) -> str:
    s = re.sub(r"[−–](?=\s*\d)", "-", s)
    return re.sub(r"\(\s*-?\s*\d+(?:\.\d+)?\s*\)", " ", s)          # the previous report's figure, in brackets


def _row(t: str, label: str, n: int, least: int) -> list[float] | None:
    """The first run of at least `least` and at most `n` numbers after the label; the label may carry
    footnote letters, units or a superscript digit."""
    m = re.search(rf"(?:{label})(?:[^\d-]|-(?!\d)|\b\d(?=\s+{NUM}\s+{NUM})(?!\.)){{0,70}}?\s((?:{NUM}\s+){{{least - 1},{n - 1}}}{NUM})(?!\S)", t)
    return [float(v) for v in m[1].split()] if m else None


def parse_uk(page: str) -> dict:
    out: dict = {}
    for table in re.findall(r"<table.*?</table>", page, flags=re.S):
        t = _clean(_text(table))
        if "Central projection" not in t or "CPI inflation" not in t:
            continue
        quarters = list(dict.fromkeys(f"{y}Q{q}" for y, q in re.findall(r"(\d{4}) Q([1-4])", t)))
        t = t[t.index("Central projection"):]
        for var, label in UK_ROWS.items():
            if vals := _row(t, label, len(quarters), 3):
                out[var] = dict(zip(quarters, vals))
        break
    # The table gives fourth quarters only; the text gives the peak ("projected to average 4.9% in 2027 Q2").
    if "cpi" in out and (m := re.search(r"CPI inflation is projected to (?:average|be|peak at)(?: around| about)? (\d+(?:\.\d+)?)% in (\d{4}) Q([1-4])", _text(page))):
        out["cpi"].setdefault(f"{m[2]}Q{m[3]}", float(m[1]))
    return out


def parse_us(page: str) -> dict:
    t = _clean(_text(page))
    head = re.search(r"Variable Median \S+ Central Tendency.*? ((?:\d{4} )+)Longer run", t)
    if not head:
        return {}
    years, t = head[1].split(), t[head.end():]
    out = {}
    for var, label in US_ROWS.items():
        extra = 0 if var == "core" else 1                            # no longer-run median for core inflation
        m = re.search(rf"{label}\s+(?:\d\s+)?((?:-?\d+\.\d+\s+){{{len(years) + extra - 1}}}-?\d+\.\d+)", t)
        if m:
            out[var] = {f"{y}Q4": float(v) for y, v in zip(years, m[1].split())}
    return out


def parse_au(page: str) -> dict:
    t = _clean(_text(page))
    head = re.search(r"((?:(?:Jun|Dec)(?:e|ember)? \d{4} ){3,})", t)
    if not head:
        return {}
    quarters = [f"{y}Q{2 if m == 'Jun' else 4}" for m, y in re.findall(r"(Jun|Dec)\w* (\d{4})", head[1])]
    t, out = t[head.end():] + " ", {}
    for var, label in AU_ROWS.items():
        if vals := _row(t, label, len(quarters), len(quarters)):
            out[var] = dict(zip(quarters, vals))
    return out


PARSERS = {"uk": parse_uk, "us": parse_us, "au": parse_au}


def parse(country: str, page: str) -> dict:
    return PARSERS[country](page)
