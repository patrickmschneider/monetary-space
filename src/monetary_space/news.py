"""The overview: what has changed since the central bank's last forecast, and which way it pushes.

compute() is pure: the forecast table (manual/<country>/forecast.csv), the rules in
config/<country>/news.yaml, today's data, the data as they stood on forecast day, and release dates.
Every direction follows from a published threshold; no figure is a Monetary Space forecast.

An item counts only if its latest figure came out after the forecast. The overall reading needs two
more items on one side than the other, or one more if headline inflation itself is on that side.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from html import escape

import pandas as pd

from .config import Config
from .policy_path import _curve

GROUPS = ("Prices", "Expectations", "Pay and spare capacity", "Outside costs")
MONTHS = "January February March April May June July August September October November December".split()


@dataclass
class Item:
    id: str
    group: str
    name: str
    latest: float
    latest_label: str
    base: float | None
    base_label: str
    gap: float | None            # in units, or % where pct
    direction: str               # up | down (points to higher | lower inflation) | flat | old | none
    spec: dict


@dataclass
class News:
    report: pd.Timestamp
    items: list[Item]
    reading: str                 # up | down | mixed | flat
    forecast: dict[str, pd.Series]
    updates: pd.Series
    update_date: pd.Timestamp | None
    path_then: pd.Series         # policy rate in the forecast, by date
    path_now: pd.Series          # market path today, by date
    path_date: pd.Timestamp | None
    point: tuple | None          # (date, period, then, now)
    actual: pd.Series
    track: list[dict]
    rules: list[tuple[str, float, float]]
    r_star: float
    rate: float
    problems: list[str] = field(default_factory=list)

    def pushing(self, d: str) -> list[Item]:
        return [i for i in self.items if i.direction == d]


# ------------------------------------------------------------------ calculations
def table(cfg: Config) -> tuple[pd.Timestamp | None, dict[str, pd.Series], pd.Series, pd.Timestamp | None]:
    """The latest report's figures by variable, and any later inflation view the bank has given since."""
    df = cfg.manual.get("forecast")
    if df is None or df.empty:
        return None, {}, pd.Series(dtype=float), None
    df = df.assign(report_date=pd.to_datetime(df["report_date"]))
    main = df[df["kind"] == "forecast"]
    report = main["report_date"].max()
    out = {}
    for var, g in main[main["report_date"] == report].groupby("variable"):
        out[var] = pd.Series(g["value"].to_numpy(dtype=float), index=pd.PeriodIndex(g["period"], freq="Q")).sort_index()
    up = df[(df["kind"] == "update") & (df["report_date"] > report) & (df["variable"] == "cpi")]
    if up.empty:
        return report, out, pd.Series(dtype=float), None
    up = up[up["report_date"] == up["report_date"].max()]
    return (report, out, pd.Series(up["value"].to_numpy(dtype=float), index=pd.PeriodIndex(up["period"], freq="Q")).sort_index(),
            up["report_date"].iloc[0])


def forecast_for(points: pd.Series, q: pd.Period, interpolate: int) -> float | None:
    """The published figure for quarter q, or one on the line between two published points no more than
    `interpolate` quarters apart. Never extrapolated."""
    if q in points.index:
        return float(points[q])
    before, after = points[points.index < q], points[points.index > q]
    if before.empty or after.empty or (after.index[0] - before.index[-1]).n > interpolate:
        return None
    a, b = before.index[-1], after.index[0]
    return float(before.iloc[-1] + (q - a).n / (b - a).n * (after.iloc[0] - before.iloc[-1]))


def transformed(s: pd.Series, spec: dict) -> pd.Series:
    s = s.dropna()
    if spec.get("transform") == "yoy":
        k = {"Q": 4, "M": 12}[s.index.freqstr[0]]
        return (s / s.shift(k) - 1).mul(100).dropna()
    return s


def label(p: pd.Period) -> str:
    f = p.freqstr[0]
    return f"Q{p.quarter} {p.year}" if f == "Q" else f"{MONTHS[p.month - 1]}" if f == "M" else f"{p.day} {MONTHS[p.month - 1]}"


def direction(gap: float, spec: dict) -> str:
    if round(abs(gap), 2) < spec["threshold"]:
        return "flat"
    return "up" if gap * spec["sign"] > 0 else "down"


def item(spec: dict, data: dict, before: dict, seen: dict, fc: dict, report: pd.Timestamp, lag: int) -> Item | None:
    if spec["series"] not in data:
        return None
    s = transformed(data[spec["series"]], spec)
    p = s.index[-1]
    latest, lab, base, base_lab = float(s.iloc[-1]), label(p), None, "Before forecast"
    released = seen.get(spec["series"].split(":")[0])
    new = released is not None and released.period == str(data[spec["series"]].dropna().index[-1]) \
        and not released.at_log_start and released.first_seen.normalize() > report
    kind = spec["compare"]
    if kind == "forecast":
        q, base_lab = p if p.freqstr[0] == "Q" else p.asfreq("Q"), "Forecast"
        if spec.get("average") and p.freqstr[0] == "M":
            part = s[s.index.asfreq("Q") == q]
            latest = float(part.mean())
            lab = f"{MONTHS[part.index[0].month - 1]}–{MONTHS[p.month - 1]} average" if len(part) > 1 else label(p)
        base = forecast_for(fc.get(spec["variable"], pd.Series(dtype=float)), q, spec.get("interpolate", 1))
        base_lab = f"Forecast, Q{q.quarter}"
    elif kind == "window":
        t = s.index.to_timestamp()
        end = report - pd.tseries.offsets.BDay(lag)
        w = s[(t <= end) & (t > end - pd.tseries.offsets.BDay(15))]
        base, base_lab, new = (float(w.mean()) if len(w) else None), "Forecast window", bool(t[-1] > report)
    elif spec["series"] in before:
        b = transformed(before[spec["series"]], spec)
        base, base_lab = float(b.iloc[-1]), label(b.index[-1])
    if base is None:
        return Item(spec["id"], spec["group"], spec["name"], latest, lab, None, "", None, "none", spec)
    gap = (latest / base - 1) * 100 if spec.get("pct") else latest - base
    return Item(spec["id"], spec["group"], spec["name"], latest, lab, base, base_lab, gap,
                direction(gap, spec) if new else "old", spec)


def reading(items: list[Item], headline: str) -> str:
    up, down = (sum(i.direction == d for i in items) for d in ("up", "down"))
    lead = next((i.direction for i in items if i.spec.get("variable") == headline), "flat")
    if up == down:
        return "mixed" if up else "flat"
    side, margin = ("up", up - down) if up > down else ("down", down - up)
    if margin >= 2 or lead == side:
        return side
    return "mixed" if min(up, down) else "flat"              # one item alone, away from inflation itself, is little news


def rate_day(q: pd.Period, how: str) -> pd.Timestamp:
    return q.end_time.normalize() if how == "end" else q.start_time + pd.Timedelta(days=45)


def at(path: pd.Series, day: pd.Timestamp) -> float | None:
    if path.empty or not path.index[0] <= day <= path.index[-1]:
        return None
    x = path[~path.index.duplicated()]
    return float(x.reindex(x.index.union([day])).interpolate("time")[day])


def market_path(cfg: Config, data: dict) -> tuple[pd.Timestamp | None, pd.Series]:
    text = cfg.country["policy_path"]
    day, path = _curve(data, text["forward_series"])
    if text.get("forward_series_long"):
        _, long = _curve(data, text["forward_series_long"])
        path = pd.concat([path, long[long.index > path.index[-1]]]) if len(path) else long
    return day, path


def track_record(cfg: Config, actual: pd.Series) -> list[dict]:
    """Year-ahead inflation forecasts whose quarter is complete, with what inflation turned out to be."""
    q = actual.groupby(actual.index.asfreq("Q")).agg(["mean", "count"]) if actual.index.freqstr[0] == "M" else None
    out = []
    for _, r in cfg.manual["mpr"].dropna(subset=["cpi_1y"]).iterrows():
        p = pd.Period(r["cpi_1y_quarter"], "Q")
        if q is not None and p in q.index and q.loc[p, "count"] == 3:
            out.append({"quarter": p, "forecast": float(r["cpi_1y"]), "actual": float(q.loc[p, "mean"])})
    return out


def rule_inputs(cfg: Config, fc: dict, data: dict, estimates: dict) -> list[tuple[str, float, float]]:
    """(label, inflation, spare capacity in % of output) for the policy rule: latest headline and core
    inflation, then the forecast one and two years on. Spare capacity is the bank's own estimate where
    published, else twice the gap between the longer-run and forecast unemployment rates."""
    n = cfg.news
    cpi, head = fc["cpi"], transformed(data[cfg.country["headline_series"]], {})

    def slack(q: pd.Period) -> float | None:
        if n["slack"] == "gap":
            return forecast_for(fc.get("gap", pd.Series(dtype=float)), q, 4)
        u = forecast_for(fc.get("unemployment", pd.Series(dtype=float)), q, 4)
        if n.get("u_star_estimate"):
            star = float(estimates["nairu"].u_star.iloc[-1]) if "nairu" in estimates else None
        else:
            star = float(cfg.manual["mpr"]["u_star"].dropna().iloc[-1])
        return None if u is None or star is None else 2 * (star - u)

    now = head.index[-1].asfreq("Q")
    here = slack(now)
    if here is None:                                                   # before the first published quarter
        here = slack(cpi.index[cpi.index >= now][0])
    rows = [(f"Latest inflation, {head.iloc[-1]:.1f}%", float(head.iloc[-1]), here)]
    if n["core"]["series"] in data:
        c = float(data[n["core"]["series"]].dropna().iloc[-1])
        rows.append((f"Latest {n['core']['name']}, {c:.1f}%", c, here))
    ahead = [q for q in cpi.index if q.quarter == 4 and (q - now).n >= 3][:2]
    rows += [(f"Forecast for late {q.year}, {cpi[q]:.1f}%", float(cpi[q]), slack(q)) for q in ahead]
    return [r for r in rows if r[2] is not None]


def compute(cfg: Config, data: dict, before: dict, seen: dict, estimates: dict, as_of: pd.Timestamp) -> News | None:
    report, fc, updates, update_date = table(cfg)
    if not cfg.news or report is None or "cpi" not in fc:
        return None
    n = cfg.news
    items = [i for spec in n["items"] if (i := item(spec, data, before, seen, fc, report, n["window_lag"]))]
    day, now = market_path(cfg, data)
    then = pd.Series({rate_day(q, n["rate_date"]): v for q, v in fc.get("rate", pd.Series(dtype=float)).items()}, dtype=float)
    point = None
    for q in fc.get("rate", pd.Series(dtype=float)).index:
        d = rate_day(q, n["rate_date"])
        if (d - as_of).days >= 270 and (v := at(now, d)) is not None:
            point = (d, q, float(fc["rate"][q]), v)
            break
    actual = data[cfg.country["headline_series"]].dropna()
    rate = float(data[cfg.weights["stance"]["policy_rate_series"]].dropna().iloc[-1])
    r_star = estimates["rstar"].headline if "rstar" in estimates else 1.0
    return News(report, items, reading(items, n["headline"]["variable"]), fc, updates, update_date, then, now, day, point,
                actual, track_record(cfg, actual), rule_inputs(cfg, fc, data, estimates), r_star, rate)


# ------------------------------------------------------------------ words
def joined(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def count(n: int) -> str:
    return "zero one two three four five six seven eight nine".split()[n] if n < 10 else str(n)


def sentence(s: str) -> str:
    return s[:1].upper() + s[1:]


def headline(n: News, cfg: Config) -> str:
    m, what = MONTHS[n.report.month - 1], cfg.news["forecast_name"]
    return {"down": f"Inflation news has been softer since {m}’s {what}",
            "up": f"Inflation news has been firmer since {m}’s {what}",
            "mixed": f"Inflation news has been mixed since {m}’s {what}",
            "flat": f"Little inflation news since {m}’s {what}"}[n.reading]


def lead(n: News) -> str:
    up, down = ([i.spec[d] for i in n.pushing(d)] for d in ("up", "down"))
    first, second = (up, down) if n.reading == "up" or (n.reading == "mixed" and len(up) >= len(down)) else (down, up)
    out = []
    if first:
        out.append(sentence(joined(first)) + ".")
    if second:
        out.append(("Against that, " if first else "") + (joined(second) if first else sentence(joined(second))) + ".")
    fresh = [i for i in n.items if i.direction in ("up", "down", "flat")]
    quiet = [g.lower() for g in GROUPS if any(i.group == g for i in fresh)
             and all(i.direction == "flat" for i in fresh if i.group == g)]
    if quiet:
        out.append(f"There is little news in {joined(quiet)}.")
    return " ".join(out) or "Nothing released since then has moved far enough to count as news."


def path_move(n: News, cfg: Config) -> str:
    if n.point is None:
        return "none"
    d = round(n.point[3] - n.point[2], 2)
    return "flat" if abs(d) < cfg.news["path_threshold"] else "up" if d > 0 else "down"


def path_words(n: News, cfg: Config) -> str:
    c, move = cfg.news, path_move(n, cfg)
    if move == "none":
        return ""
    d, q, then, now = n.point
    when = f"late {q.year}" if q.quarter == 4 else f"mid-{q.year}"
    owner = "that forecast assumed" if c["path_verb"] == "assumed" else "Fed officials projected"
    if move == "flat":
        return f"Markets expect about <b>{now:.1f}%</b> in {when}, close to what {owner}."
    return f"Markets now expect about <b>{now:.1f}%</b> in {when}, <b>{abs(now - then):.1f} points {'higher' if move == 'up' else 'lower'}</b> than {owner}."


def further_out(n: News, cfg: Config) -> str:
    """Said only where the gap a year beyond the comparison point is wider by 0.3 points or more."""
    if n.point is None:
        return ""
    q, how = n.point[1] + 4, cfg.news["rate_date"]
    v = at(n.path_now, rate_day(q, how))
    if v is None or q not in n.forecast["rate"].index:
        return ""
    then = float(n.forecast["rate"][q])
    if round(abs(v - then) - abs(n.point[3] - n.point[2]), 2) < 0.3:
        return ""
    return (f"<p>Further out the gap is wider: markets are at {v:.1f}% for late {q.year}, against {then:.1f}% in the "
            f"{escape(cfg.news['forecast_name'])}. {escape(cfg.news.get('far_note', ''))}</p>")


SO_WHAT = {
    ("down", "down"): "Markets and the news point the same way. The question is whether softer inflation news justifies rates that much lower.",
    ("up", "up"): "Markets and the news point the same way. The question is whether rates that much higher are enough for the firmer inflation news.",
    ("up", "down"): "Markets and the news point in different directions: inflation news has been firmer, but markets expect lower rates. If the news lasts, the return to target looks harder than the forecast implied.",
    ("down", "up"): "Markets and the news point in different directions: inflation news has been softer, but markets expect higher rates. If the news lasts, that is more tightening than the forecast needed.",
    ("down", "flat"): "Inflation news has been softer, but expected rates for the year ahead have barely moved. If the news lasts, there may be room for lower rates than expected.",
    ("up", "flat"): "Inflation news has been firmer, but expected rates for the year ahead have barely moved. If the news lasts, rates may need to be higher than expected.",
    ("mixed", "down"): "The inflation news is mixed, so it does not clearly explain why markets expect lower rates.",
    ("mixed", "up"): "The inflation news is mixed, so it does not clearly explain why markets expect higher rates.",
    ("mixed", "flat"): "The inflation news is mixed and expected rates for the year ahead have barely moved, so the forecast still looks a fair guide.",
    ("flat", "down"): "There has been little inflation news to explain why markets expect lower rates.",
    ("flat", "up"): "There has been little inflation news to explain why markets expect higher rates.",
    ("flat", "flat"): "Neither the news nor expected rates for the year ahead have moved much, so the forecast still looks a fair guide that far.",
}


def value(v: float, spec: dict) -> str:
    dp, u = spec["dp"], spec["unit"]
    s = f"{abs(v):,.{dp}f}"
    s = f"${s}" if u == "$" else s + u
    return ("−" if v < 0 and float(f"{abs(v):.{dp}f}") else "") + s


def threshold_words(spec: dict) -> str:
    return f"{spec['threshold']:g}%" if spec.get("pct") else f"{spec['threshold']:g} points"


TAGS = {"up": "↑ Higher inflation", "down": "↓ Lower inflation", "flat": "Little changed", "old": "No new data"}


def row(i: Item) -> str:
    tag = "In line" if i.direction == "flat" and i.spec["compare"] == "forecast" else TAGS[i.direction]
    move = f"{'Up' if i.gap > 0 else 'Down'} {abs(i.gap):.0f}%" if i.spec.get("pct") and round(abs(i.gap)) >= 1 else ""
    small = ". ".join(x for x in (move, i.spec.get("note", "")) if x)
    cls = i.direction if i.direction in ("up", "down") else ""
    return (f'<div class="nr"><span><b>{escape(i.name)}</b><small>{escape(i.latest_label)}</small></span>'
            f'<span class="nv"><small>{escape(i.base_label)}</small>{value(i.base, i.spec)}</span>'
            f'<span class="nv"><small>Latest</small>{value(i.latest, i.spec)}</span>'
            f'<span><span class="nt {cls}">{tag}</span>{f"<small>{escape(small)}</small>" if small else ""}</span></div>')


def news_section(n: News, cfg: Config) -> str:
    shown = [i for i in n.items if i.direction != "none"]
    waiting = [i.name for i in n.items if i.direction == "none"]
    body = "".join(f"<h3>{escape(g)}</h3>" + "".join(row(i) for i in shown if i.group == g)
                   for g in GROUPS if any(i.group == g for i in shown))
    wait = (f'<p class="ns">Not comparable yet, because the {escape(cfg.news["forecast_name"])} has no figure for the quarter: '
            f'{escape(joined([w[0] + w[1:] for w in waiting]))}.</p>') if waiting else ""
    rules = "".join(f"<tr><td>{escape(i.name)}</td><td>{threshold_words(i.spec)}</td><td>{escape(i.spec['source'])}</td></tr>" for i in n.items)
    return f"""<section id="news"><h2>What has changed since {MONTHS[n.report.month - 1]}</h2>
<p>New figures against what {escape(cfg.news["bank_short"])} published on {n.report:%-d %B}. Copper points to higher inflation, blue to lower.</p>
{body}{wait}
<details><summary>What counts as news</summary>
<p>A gap counts only if it reaches the size below, and only if the figure came out after the {escape(cfg.news["forecast_name"])}. The sizes are judgements. Where there is no published forecast, the comparison is with the last figure known at the time. Prices set in markets are compared with their average in the 15 working days before the {escape(cfg.news["forecast_name"])} closed. The headline needs two more items on one side than the other, or one more if headline inflation is on that side. A single item, other than headline inflation, counts as little news.</p>
<div class="scroll"><table><thead><tr><th>Series</th><th>Smallest gap</th><th>Source</th></tr></thead><tbody>{rules}</tbody></table></div></details></section>"""


def policy_section(n: News, cfg: Config) -> str:
    c = cfg.news
    if n.point is None:
        return ""
    ahead = [q for q in n.forecast["cpi"].index if q.quarter == 4 and q.start_time > n.report]
    end = ahead[min(1, len(ahead) - 1)]                             # about two years out, where policy has most effect
    intro = c["path_sentence"].format(month=MONTHS[n.report.month - 1], rate=f"{n.point[2]:.1f}", year=n.point[1].year)
    result = c["path_result"].format(cpi=f"{n.forecast['cpi'][end]:.1f}", cpi_year=end.year)
    lists = "".join(f'<p><b>Points to {w} rates:</b> {joined([i.spec[d] for i in n.pushing(d)])}.</p>'
                    for d, w in (("down", "lower"), ("up", "higher")) if n.pushing(d))
    note = (f"<p>By {n.update_date:%-d %B}, {escape(c['bank_short'])} itself expected inflation of about {n.updates.iloc[-1]:g}% in "
            f"Q{n.updates.index[-1].quarter} {n.updates.index[-1].year}"
            + (f", against {n.forecast['cpi'][n.updates.index[-1]]:.1f}% in the forecast" if n.updates.index[-1] in n.forecast["cpi"].index else "")
            + ".</p>") if len(n.updates) else ""
    return f"""<section id="rates"><div class="n2"><div><h2>So what for interest rates?</h2>
<p>{escape(intro)} {escape(result)}</p><p>{path_words(n, cfg)}</p>{further_out(n, cfg)}<p>{SO_WHAT[(n.reading, path_move(n, cfg))]}</p>{note}{lists}</div>
<figure><figcaption>{escape(sentence(c["rate_word"].removeprefix("The ")))} expected by markets, %</figcaption><svg id="c2" height="320" role="img" aria-label="{escape(c['path_label'])}: {n.point[2]:.1f}% in {n.point[1]}. Markets on {n.path_date:%-d %B}: {n.point[3]:.2f}%."></svg></figure></div></section>"""


def track_section(n: News, cfg: Config) -> str:
    t = n.track
    if len(t) < 5:
        return ""
    gaps = [round(x["actual"] - x["forecast"], 1) for x in t]
    mean, high, low = sum(x["actual"] - x["forecast"] for x in t) / len(t), sum(g < 0 for g in gaps), sum(g > 0 for g in gaps)
    side = (f"Inflation came in above {count(low)} of them and below {count(high)}." if high else f"Inflation came in above {count(low)} of them and never below.") \
        if low else (f"Inflation came in below {count(high)} of them and never above." if high else "Inflation matched them all.")
    size = f'<b class="{"up" if mean > 0 else "down"}">{abs(mean):.1f} points</b>'
    if abs(mean) < 0.15:
        so = "On average the gaps have roughly cancelled out, though single years have missed by more."
    else:
        so = (f"On average it was {size} {'higher' if mean > 0 else 'lower'}, so the starting point has tended to be too "
              f"{'low' if mean > 0 else 'high'}.")
    hi = max(max(x["forecast"], x["actual"]) for x in t) * 1.12
    rows = "".join(
        f'<div class="tr"><span>{x["quarter"].year} Q{x["quarter"].quarter}</span><div class="tk">'
        f'<i class="{"u" if x["actual"] >= x["forecast"] else "d"}" style="left:{min(x["actual"], x["forecast"]) / hi * 100:.1f}%;width:{abs(x["actual"] - x["forecast"]) / hi * 100:.1f}%"></i>'
        f'<u style="left:{x["forecast"] / hi * 100:.1f}%"></u></div><b>{x["actual"]:.1f}%</b></div>' for x in t)
    return f"""<section id="track"><div class="n2"><div><h2>How far to trust the {escape(cfg.news["forecast_name"])}</h2>
<p>{sentence(escape(cfg.news["bank_short"]))} has published {count(len(t))} year-ahead inflation {escape(cfg.news["forecast_name"].rstrip("s"))}s since 2024 that can now be checked. {side}</p><p>{so}</p>
<p class="ns">These come from one short period with repeated shocks. Treat this as a caution, not proof of bias.</p></div>
<div><p class="ns">Dark line: forecast a year earlier. Bar: the gap to what happened, copper if inflation was higher.</p>{rows}</div></div></section>"""


def rules_section(n: News, cfg: Config) -> str:
    if not n.rules:
        return ""
    target = cfg.country["target"]["point"]
    slack = f"{cfg.news['bank_short']}’s own estimates of spare capacity" if cfg.news["slack"] == "gap" else \
        "spare capacity taken as twice the gap between forecast unemployment and " + \
        ("our estimate of its sustainable rate" if cfg.news.get("u_star_estimate") else "its longer-run rate")
    rate = f"{n.rate:.2f}" if abs(n.rate * 100 - round(n.rate * 100)) < 1e-6 else f"{n.rate:.3f}"
    start = min(max(round(n.r_star * 4) / 4, 0), 2.5)
    return f"""<section id="rules"><h2>Where people disagree</h2>
<p>One standard policy rule gives very different answers depending on which inflation measure you feed it. These are reference points, not recommendations. The dark line is the policy rate today, {rate}%.</p>
<div class="ctl"><label for="rs">If the neutral real rate is <b id="rv">{start:g}%</b></label><input type="range" id="rs" min="0" max="2.5" step="0.25" value="{start:g}">
<small>Our central estimate is {n.r_star:.2f}%, and it is uncertain. <a href="stance.html">See the estimates</a></small></div>
<div id="rl"></div>
<p class="ns">Rule: neutral real rate + inflation + ½ × (inflation − {target:g}) + ½ × spare capacity, using {escape(slack)}.</p></section>"""


def payload(n: News, cfg: Config) -> str:
    y = lambda d: round(d.year + (d.dayofyear - 1) / 365.25, 3)
    mid = lambda p: y(p.start_time + (p.end_time - p.start_time) / 2)
    ends = [q for q in n.forecast["cpi"].index if q.start_time > n.report - pd.Timedelta(days=100)]
    since = n.actual[n.actual.index.to_timestamp() >= n.report - pd.DateOffset(years=3)]
    now = n.path_now[n.path_now.index <= n.report + pd.DateOffset(years=3, months=2)]
    then = n.path_then[(n.path_then.index >= n.report - pd.Timedelta(days=60)) & (n.path_then.index <= n.report + pd.DateOffset(years=3, months=2))]
    d = dict(cpi=[[mid(p), round(float(v), 2)] for p, v in since.items()],
             fc=[[mid(q), float(n.forecast["cpi"][q])] for q in ends][:5],
             up=[[mid(q), float(v)] for q, v in n.updates.items()],
             upl=f"{MONTHS[n.update_date.month - 1][:3]} view" if n.update_date is not None else "",
             fcl=f"{MONTHS[n.report.month - 1]} {cfg.news['forecast_name'].rstrip('s')}",
             target=cfg.country["target"]["point"], now=[[y(k), round(v, 3)] for k, v in now.items()],
             then=[[y(k), v] for k, v in then.items()], thenl=cfg.news["path_label"],
             nowl=f"Markets, {n.path_date:%-d %b}" if n.path_date is not None else "",
             rate=n.rate, rules=[[a, round(b, 2), round(c, 2)] for a, b, c in n.rules])
    return json.dumps(d, ensure_ascii=False).replace("<", "\\u003c")


def page(n: News, cfg: Config, facts: str, notice: str) -> str:
    c = cfg.news
    last = n.actual.index[-1]
    return f"""<div class="nw">
<div class="nh"><div><h1>{escape(headline(n, cfg))}</h1><p>{escape(lead(n))}</p><p>{path_words(n, cfg)}</p>{facts}</div>
<figure><figcaption>{escape(c["headline"]["name"])} and {escape(c["bank_short"])}’s outlook, %</figcaption><svg id="c1" height="330" role="img" aria-label="{escape(c['headline']['name'])} was {n.actual.iloc[-1]:.1f}% in {label(last)}. The {escape(c['forecast_name'])} had {escape(', '.join(f'{v:.1f}% in {q}' for q, v in n.forecast['cpi'].items() if q.start_time > n.report - pd.Timedelta(days=100)))}."></svg></figure></div>
{notice}
{news_section(n, cfg)}{policy_section(n, cfg)}{track_section(n, cfg)}{rules_section(n, cfg)}
<section id="notes"><h2>Notes</h2><p class="ns">{escape(c["notes"])} Forecast figures: <a href="{escape(source_url(cfg))}">{escape(cfg.country["central_bank"])}, {n.report:%-d %B %Y}</a>. Every indicator, with its history, is on the <a href="indicators.html">Indicators</a> page.</p></section>
</div><script>{SCRIPT.replace("/*DATA*/", payload(n, cfg))}</script>"""


def source_url(cfg: Config) -> str:
    df = cfg.manual["forecast"]
    df = df[df["kind"] == "forecast"]
    return str(df.loc[df["report_date"] == df["report_date"].max(), "source_url"].iloc[0])


def summary(n: News | None, cfg: Config) -> dict | None:
    if n is None:
        return None
    return {"report": n.report.date(), "reading": n.reading, "headline": headline(n, cfg), "market_path": path_move(n, cfg),
            "point": None if n.point is None else {"quarter": str(n.point[1]), "forecast": n.point[2], "market": round(n.point[3], 3)},
            "items": [{"id": i.id, "latest": round(i.latest, 3), "baseline": i.base, "gap": None if i.gap is None else round(i.gap, 3),
                       "direction": i.direction} for i in n.items]}


CSS = """
.nw{font-size:16px;line-height:1.55}.nw h1{font-size:clamp(32px,4.6vw,48px);line-height:1.07;letter-spacing:-.025em;margin:0 0 16px;color:var(--ink);font-weight:650;max-width:19ch;font-family:inherit}
.nw h2{font-size:clamp(24px,3vw,32px);line-height:1.15;letter-spacing:-.02em;margin:0 0 8px;color:var(--ink);font-weight:650;max-width:26ch}.nw h3{font-size:18px;margin:26px 0 6px;color:var(--ink);font-weight:650}
.nw p{margin:0 0 14px;max-width:66ch;font-size:16px;line-height:1.55;color:var(--fg)}.nw p.ns,.nw p.verdict-facts{font-size:14px;color:var(--muted);line-height:1.5}.nw p.verdict-facts.facts-only{margin:0!important}
.nw small{display:block;font-size:13.5px;color:var(--muted);font-weight:400;line-height:1.45}.nw a{color:inherit;text-underline-offset:3px;text-decoration:underline}.nw .up{color:var(--up)}.nw .down{color:var(--down)}
.nw>section{padding:clamp(34px,5vw,58px) 0;border-top:1px solid var(--border);margin:0}.nw figure{margin:0}.nw figcaption{font-weight:600;color:var(--ink);margin-bottom:8px;font-size:15px}
.nw svg{display:block;width:100%;overflow:visible}.nw svg text{font:13px Inter,system-ui,sans-serif;fill:var(--muted)}
.nh{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,7fr);gap:clamp(24px,4vw,56px);padding:clamp(4px,2vw,20px) 0 clamp(30px,4vw,52px);align-items:center}.nh p:not(.verdict-facts){font-size:17.5px}
.n2{display:grid;grid-template-columns:minmax(0,4fr) minmax(0,6fr);gap:clamp(22px,4vw,52px);align-items:center}
.nr{display:grid;grid-template-columns:minmax(0,2.3fr) minmax(0,1.1fr) minmax(0,1fr) minmax(0,1.9fr);gap:4px 18px;padding:12px 0;border-top:1px solid var(--border);align-items:start}.nr>span{min-width:0}
.nv{font-variant-numeric:tabular-nums;font-size:18px;color:var(--ink);font-weight:600}.nt{font-weight:600}
.nw details{margin-top:18px}.nw summary{cursor:pointer;font-weight:600;color:var(--ink);padding:10px 0}.nw .scroll{overflow-x:auto}.nw table{border-collapse:collapse;font-size:14px;width:100%}.nw td,.nw th{text-align:left;padding:7px 14px 7px 0;border-top:1px solid var(--border)}
.nw .tr{display:grid;grid-template-columns:5.5em minmax(0,1fr) 3.4em;gap:12px;align-items:center;padding:8px 0;border-top:1px solid var(--border)}.nw .tr b{font-variant-numeric:tabular-nums;text-align:right}
.tk{position:relative;height:18px;background:var(--track)}.tk i{position:absolute;top:0;bottom:0}.tk .u{background:var(--up)}.tk .d{background:var(--down)}.tk u,.rb u{position:absolute;top:-4px;bottom:-4px;width:3px;background:var(--ink)}
.ctl{max-width:440px;margin:18px 0 20px}.ctl input{width:100%;height:44px;margin:0;accent-color:var(--ink)}
.rl{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 12px;padding:12px 0;border-top:1px solid var(--border)}.rl b{font-variant-numeric:tabular-nums;color:var(--ink);font-size:18px}.rb{grid-column:1/-1;position:relative;height:16px;background:var(--track)}.rb i{position:absolute;inset:0 auto 0 0;background:var(--neutral)}
@media(max-width:820px){.nh,.n2{grid-template-columns:minmax(0,1fr)}}
@media(max-width:640px){.nr{grid-template-columns:1fr 1fr}.nr>:first-child,.nr>:last-child{grid-column:1/-1}}
"""

SCRIPT = r"""{
const D=/*DATA*/,$=i=>document.getElementById(i),E=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;');
const chart=(el,x0,x1,y0,y1,yt,draw)=>{const W=el.clientWidth,H=+el.getAttribute('height'),l=28,b=24,t=16,X=x=>l+(x-x0)/(x1-x0)*(W-l-8),Y=y=>t+(y1-y)/(y1-y0)*(H-t-b),xt=[];
 for(let x=Math.ceil(x0);x<=x1-.1;x++)xt.push(x);
 el.innerHTML=yt.map(y=>`<path d="M${l} ${Y(y)}H${W}" stroke="var(--border)"/><text x="0" y="${Y(y)+4}">${y}</text>`).join('')+xt.map(x=>`<text x="${X(x)}" y="${H-4}" text-anchor="middle">${x}</text>`).join('')+draw(X,Y,W)};
const ln=(p,X,Y,c,e='')=>p.length<2?'':`<path d="M${p.map(q=>X(q[0]).toFixed(1)+' '+Y(q[1]).toFixed(1)).join('L')}" fill="none" stroke="${c}" stroke-width="2.6" stroke-linejoin="round" ${e}/>`;
const dots=(p,X,Y,c,r=4)=>p.map(q=>`<circle cx="${X(q[0])}" cy="${Y(q[1])}" r="${r}" fill="${c}"/>`).join('');
const tx=(x,y,t,c,a='start')=>`<text x="${x}" y="${y}" text-anchor="${a}" style="fill:${c};font-weight:600">${E(t)}</text>`;
const top=p=>p.reduce((a,q)=>q[1]>a[1]?q:a),ys=(...a)=>a.flat().map(q=>q[1]),dash='stroke-dasharray="6 5"';
const range=(v,step)=>{const lo=Math.floor((Math.min(...v)-.05)/step)*step,hi=Math.ceil((Math.max(...v)+step*.35)/step)*step,t=[];for(let y=lo;y<=hi+1e-9;y+=step)t.push(+y.toFixed(2));return[lo,hi,t]};
const draw=()=>{if($('c1')){const last=D.cpi.at(-1),all=ys(D.cpi,D.fc,D.up),hi=Math.ceil((Math.max(...all)+.6)/2)*2,lo=Math.min(0,Math.floor(Math.min(...all)/2)*2),t=[];for(let y=lo;y<=hi;y+=2)t.push(y);
 chart($('c1'),D.cpi[0][0],D.fc.at(-1)[0]+.15,lo,hi,t,(X,Y,W)=>{const pk=top(D.fc),u=D.up.length?[last,...D.up]:[],mx=Math.min(X(pk[0]),W-60);
 return `<path d="M${X(D.cpi[0][0])} ${Y(D.target)}H${W}" stroke="var(--ink)" stroke-dasharray="3 4"/>`+tx(X(D.cpi[0][0])+4,Y(D.target)+(Y(0)-Y(D.target))*.62,D.target+'% target','var(--muted)')
 +ln(D.fc,X,Y,'var(--neutral)',dash)+dots(D.fc,X,Y,'var(--neutral)')+ln(u,X,Y,'var(--accent)')+dots(D.up,X,Y,'var(--accent)',5)+ln(D.cpi,X,Y,'var(--ink)')+dots([last],X,Y,'var(--ink)',5)
 +(last[1]>pk[1]-.4&&D.fc[1]?(X(D.fc[1][0])+150>W?tx(W,Y(D.fc[1][1])-24,D.fcl,'var(--neutral)','end'):tx(X(D.fc[1][0])+10,Y(D.fc[1][1])-8,D.fcl,'var(--neutral)')):tx(mx,Y(pk[1])-13,D.fcl,'var(--neutral)','middle'))+(u.length?tx(X(u[1][0])-4,Y(Math.min(...ys(u)))+34,D.upl,'var(--accent)'):'')+tx(X(last[0])-10,Y(last[1])-(last[1]>=pk[1]?14:16),'Now '+last[1].toFixed(1)+'%','var(--ink)','end')})}
 if($('c2')){const [lo,hi,t]=range(ys(D.now,D.then),.5),x0=Math.min(D.now[0][0],D.then[0]?.[0]??9e9)-.03,x1=Math.max(D.now.at(-1)[0],D.then.at(-1)?.[0]??0)+.05;
 chart($('c2'),x0,x1,lo,hi,t,(X,Y,W)=>{const mid=(x0+x1)/2,near=p=>p.reduce((a,q)=>Math.abs(q[0]-mid)<Math.abs(a[0]-mid)?q:a),a=near(D.then),b=near(D.now),up=a[1]>=b[1];
 return ln(D.then,X,Y,'var(--neutral)',dash)+dots(D.then,X,Y,'var(--neutral)')+ln(D.now,X,Y,'var(--ink)')+tx(X(mid),up?Y(Math.max(...ys(D.then)))-13:Y(Math.min(...ys(D.then.filter(q=>Math.abs(q[0]-mid)<1)))) +26,D.thenl,'var(--neutral)','middle')+tx(X(mid),up?Y(Math.min(...ys(D.now.filter(q=>Math.abs(q[0]-mid)<.8))))+28:Y(Math.max(...ys(D.now)))-13,D.nowl,'var(--ink)','middle')})}};
const rules=()=>{const s=$('rs');if(!s)return;const r=+s.value,v=D.rules.map(([n,p,g])=>[n,r+p+.5*(p-D.target)+.5*g]),m=Math.max(8,...v.map(x=>x[1]))*1.02;$('rv').textContent=r+'%';
 $('rl').innerHTML=v.map(([n,x])=>`<div class="rl"><span>${E(n)}</span><b>${x.toFixed(1)}%</b><div class="rb"><i style="width:${Math.max(0,x)/m*100}%"></i><u style="left:${D.rate/m*100}%"></u></div></div>`).join('')};
if($('rs'))$('rs').addEventListener('input',rules);rules();const ro=new ResizeObserver(draw);if($('c1'))ro.observe($('c1'));draw();
}"""
