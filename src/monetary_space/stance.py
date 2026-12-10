"""Policy stance (spec Section 3, step 7) and the verdict (steps 6, 8, 9).

Stance is in percentage points, not z: real rate r = 2-year OIS − the MPR's year-ahead
CPI projection; gap = r − r* midpoint; tight above the r* band, loose below it.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from . import score, transform
from .config import Config


@dataclass
class Stance:
    rate: float                 # the policy rate (Bank Rate by default)
    rate_date: pd.Timestamp
    rate_name: str
    expected_inflation: float
    expectation_source: str
    real_rate: float
    r_star: float
    r_star_se: float
    r_star_quarter: pd.Period
    band: tuple[float, float]
    gap: float
    cls: str
    history: pd.Series            # monthly gap, pp
    nominal_neutral: float = float("nan")     # r* + expected inflation: the same gap in nominal terms
    rate_source: str = ""                     # the central bank that sets the rate
    rate_noun: str = ""                       # mid-sentence, after "a real …" ("fed funds rate"; "Bank Rate")


def add_announced_decision(cfg: Config, data: dict[str, pd.Series], as_of_day: pd.Timestamp) -> pd.Series | None:
    """A decision announced after the policy-rate series' last observation (the RBA's table F1, for
    one, catches up the next business day) is appended to the series in `data` on its announcement
    date. A decision on the series' last day also counts: a Fed change takes effect the day after the
    announcement, so FRED's target range still shows the old rate on the announcement day.
    Returns the decision's mpc_dates row, or None if the series is up to date."""
    name = cfg.weights["stance"].get("policy_rate_series")
    if name not in data:
        return None
    s = data[name].dropna()
    m = cfg.manual["mpc_dates"].dropna(subset=["bank_rate"]).copy()
    m["date"] = pd.to_datetime(m["date"])
    m = m[(m["date"] <= as_of_day) & (m["date"] >= s.index[-1].to_timestamp())]
    if m.empty or float(m.iloc[-1]["bank_rate"]) == float(s.iloc[-1]):
        return None
    row = m.iloc[-1]
    s = s.copy()
    s.loc[pd.Period(row["date"], "D")] = float(row["bank_rate"])
    data[name] = s.sort_index()
    return row


def mpr_path(cfg: Config, field: str) -> pd.Series:
    """Manual MPR values as a daily-effective step function, keyed by publication date."""
    m = cfg.manual["mpr"].dropna(subset=[field]).copy()
    m["mpr_date"] = pd.to_datetime(m["mpr_date"])
    return m.set_index("mpr_date")[field].astype(float).sort_index()


def expected_inflation_path(cfg: Config, fields: list[str]) -> pd.Series:
    """Mean of the listed MPR projection fields, by publication date (rows with all fields)."""
    m = cfg.manual["mpr"].dropna(subset=fields).copy()
    m["mpr_date"] = pd.to_datetime(m["mpr_date"])
    return m.set_index("mpr_date")[fields].astype(float).mean(axis=1).sort_index()


def as_of(path: pd.Series, when: pd.Timestamp) -> tuple[float, pd.Timestamp]:
    p = path[path.index <= when]
    if p.empty:
        raise ValueError(f"no MPR projection on or before {when.date()}")
    return float(p.iloc[-1]), p.index[-1]


def compute(cfg: Config, data: dict[str, pd.Series], rstar_est, as_of_day: pd.Timestamp,
            announced: pd.Series | None = None) -> Stance:
    st = cfg.weights["stance"]
    ois = data[st.get("policy_rate_series") or st["ois_series"]].dropna()
    ois = ois[ois.index.to_timestamp() <= as_of_day]
    fields = st.get("expected_inflation_fields") or [st["expected_inflation_field"]]
    proj = expected_inflation_path(cfg, fields)
    e, mpr_date = as_of(proj, as_of_day)
    if hasattr(rstar_est, "range"):                       # the r* suite: headline and range
        rs, se = float(rstar_est.headline), float(rstar_est.se.iloc[-1])
        band = score.rstar_band(*rstar_est.range, st["rstar_band_min_half_width"])
    else:                                                 # a single model with a standard error
        rs, se = float(rstar_est.r_star.iloc[-1]), float(rstar_est.se.iloc[-1])
        half = max(cfg.rstar.get("band_z", 1.0) * se, st["rstar_band_min_half_width"])
        band = score.rstar_band(rs - half, rs + half, st["rstar_band_min_half_width"])
    real = float(ois.iloc[-1]) - e
    doc, measure = cfg.country["forecast_short"], cfg.country["target"]["measure"]

    # Monthly history: monthly-average 2y OIS − projection in force − r* of that quarter.
    m = ois.groupby(ois.index.asfreq("M")).mean()
    exp_m = pd.Series([as_of(proj, p.end_time)[0] if (proj.index <= p.end_time).any() else float("nan")
                       for p in m.index], index=m.index)
    rstar_m = transform.carry_forward(rstar_est.r_star, m.index[-1]).reindex(m.index)
    hist = (m - exp_m - rstar_m).dropna()

    return Stance(
        rate=float(ois.iloc[-1]), rate_date=ois.index[-1].to_timestamp(), rate_name=st.get("policy_rate_name", "Policy rate"),
        expected_inflation=e,
        expectation_source=(f"{doc} {mpr_date:%B %Y} {measure} projection, mean of one and two years ahead"
                            if len(fields) == 2 else f"{doc} {mpr_date:%B %Y} year-ahead {measure} projection"),
        real_rate=real, r_star=rs, r_star_se=se, r_star_quarter=rstar_est.r_star.index[-1],
        band=band, gap=real - rs, cls=score.stance(real, band), history=hist, nominal_neutral=rs + e,
        rate_source=cfg.country["central_bank"] + (
            f": midpoint of the {rate_range(float(ois.iloc[-1]), st)} target range" if st.get("policy_rate_half_range") else "")
            + (f"; decided {pd.Timestamp(announced['date']):%-d %b %Y}, from the announcement ({announced['source_url']}), "
               "before the published series caught up" if announced is not None else ""),
        rate_noun=st.get("policy_rate_noun", st.get("policy_rate_name", "policy rate")),
    )


def rate_range(mid: float, st: dict) -> str:
    """'3.75–4.00%' for a policy rate set as a range (stance.policy_rate_half_range)."""
    h = st["policy_rate_half_range"]
    return f"{mid - h:.2f}–{mid + h:.2f}%"


@dataclass
class Verdict:
    pressure: float                 # drives the verdict (method in weights.yaml)
    pressure_class: str
    stance_class: str
    verdict: str
    driver: str
    contributions: dict[str, float]
    method: str
    weights: dict[str, float]       # effective weights, cost-push multiplier applied
    alternative: dict               # the other weighting: method, pressure, class, verdict
    multiplier: float               # cost-push state multiplier
    multiplier_ratio: float


def estimated_weights(cfg: Config) -> dict[str, float] | None:
    pw = cfg.weights["pressure"]
    res = cfg.analysis.get(Path(pw["estimated_from"]).stem, {}).get("estimated_weights_policy_horizon")
    if not res:
        return None
    w = {k: float(res[v]) for k, v in pw["estimated_map"].items()}
    total = sum(w.values())
    return {k: v / total for k, v in w.items()}


def cost_push_multiplier(cfg: Config, cpi_yy: float) -> tuple[float, float]:
    """1 + (ratio − 1)·logistic((CPI − threshold)/width), capped. Ratio: estimated high/low-inflation
    pass-through (analysis/passthrough_lp.py), headline CPI at 12 months."""
    import math
    st = cfg.weights["pressure"]["cost_push_state"]
    ratio = st["ratio_default"]
    lp = cfg.analysis.get(Path(st["ratio_from"]).stem, {}).get("state_inflation", {}).get("cpi")
    if lp and lp["b_low"][12] > 0:
        ratio = lp["b_high"][12] / lp["b_low"][12]
    ratio = min(max(ratio, 1.0), st["cap"])
    s = 1 / (1 + math.exp(-(cpi_yy - st["cpi_threshold"]) / st["width"]))
    return min(1 + (ratio - 1) * s, st["cap"]), ratio


def verdict(cfg: Config, block_scores: dict[str, float], stance: Stance, cpi_yy: float) -> Verdict:
    pw = cfg.weights["pressure"]
    m, ratio = cost_push_multiplier(cfg, cpi_yy)
    options = {"config": dict(pw["weights"])}
    est = estimated_weights(cfg)
    if est:
        options["estimated"] = est
    results = {}
    for name, w in options.items():
        w = {k: v * (m if k == "C" else 1.0) for k, v in w.items()}
        p = score.pressure(block_scores, w)
        pc = score.direction(p, pw["threshold"])
        results[name] = {"weights": w, "pressure": p, "class": pc, "verdict": score.verdict(pc, stance.cls),
                         "driver": score.driver(block_scores, w)}
    method = pw.get("method", "config") if pw.get("method", "config") in results else "config"
    r = results[method]
    other = next((dict(v, method=k) for k, v in results.items() if k != method), {})
    return Verdict(
        pressure=r["pressure"], pressure_class=r["class"], stance_class=stance.cls, verdict=r["verdict"],
        driver=r["driver"], contributions={k: w * block_scores[k] for k, w in r["weights"].items()},
        method=method, weights=r["weights"], alternative=other, multiplier=m, multiplier_ratio=ratio,
    )
