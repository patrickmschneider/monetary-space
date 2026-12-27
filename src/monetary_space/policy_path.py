"""Policy path chart: the policy rate for the past two years, the market path implied by a
forward curve (OIS for the UK, government bonds where there is no free OIS curve), the nominal
neutral zone (the r* zone plus year-ahead expected inflation, as in the Stance block) and
decision dates as ticks. Wording per edition: country.yaml policy_path. Greyscale: stance is
never coloured.
"""
from __future__ import annotations

from dataclasses import dataclass
from html import escape

import pandas as pd

from . import transform
from .charts import fig_note
from .config import Config

W, H = 1080, 330
ML, MR, MT, MB = 34, 150, 14, 28


@dataclass
class PathData:
    bank_rate: pd.Series          # daily, past window
    ois_path: pd.Series           # indexed by date (today + maturity)
    ois_date: pd.Timestamp
    band: tuple[float, float] | None     # nominal neutral band, %; None = not shown
    mpc_dates: list[pd.Timestamp]
    start: pd.Timestamp
    end: pd.Timestamp
    rate_name: str = "Bank Rate"
    text: dict | None = None      # country.yaml policy_path
    committee: str = "MPC"
    rate_phrase: str = "Bank Rate"   # mid-sentence with its article: "the fed funds rate"
    join: pd.Timestamp | None = None    # where a second, longer curve takes over (policy_path.forward_series_long)
    long_date: pd.Timestamp | None = None


def prepare(cfg: Config, data: dict, estimates: dict, stance, as_of: pd.Timestamp) -> PathData | None:
    rate_series = cfg.weights["stance"]["policy_rate_series"]
    text = cfg.country["policy_path"]
    if stance is None or rate_series not in data:
        return None
    start = as_of - pd.DateOffset(years=2)
    br = data[rate_series]
    br = br[(br.index.to_timestamp() >= start)]
    path, priced = pd.Series(dtype=float), as_of
    join = long_date = None
    priced_short, short = _curve(data, text["forward_series"])
    if len(short):
        priced = priced_short
        path = pd.concat([pd.Series({priced: float(data[rate_series].dropna().iloc[-1])}), short])
        if text.get("forward_series_long"):
            long_date, long = _curve(data, text["forward_series_long"])
            long = long[long.index > path.index[-1]]
            if len(long):
                join, path = path.index[-1], pd.concat([path, long])
    mpc = pd.to_datetime(cfg.manual["mpc_dates"]["date"])
    end = as_of + pd.DateOffset(years=3)
    return PathData(
        bank_rate=br, ois_path=path, ois_date=priced,
        band=(stance.band[0] + stance.expected_inflation, stance.band[1] + stance.expected_inflation)
        if cfg.weights.get("verdict", {}).get("show", True) else None,
        mpc_dates=[d for d in mpc if start <= d <= end], start=start, end=end,
        rate_name=cfg.weights["stance"]["policy_rate_name"], text=text, committee=cfg.country["committee_short"],
        rate_phrase=cfg.weights["stance"].get("policy_rate_phrase", cfg.weights["stance"]["policy_rate_name"]),
        join=join, long_date=long_date,
    )


def _curve(data: dict, prefix: str) -> tuple[pd.Timestamp | None, pd.Series]:
    """A forward curve stored as <prefix>:<maturity in years>, read on its latest common day and
    dated by maturity from that day."""
    fwd = {float(k.split(":")[1]): v for k, v in data.items() if k.startswith(f"{prefix}:")}
    if not fwd:
        return None, pd.Series(dtype=float)
    day = min(v.index[-1] for v in fwd.values())
    priced = day.to_timestamp()
    return priced, pd.Series({priced + pd.Timedelta(days=round(m * 365.25)): float(v[day])
                              for m, v in sorted(fwd.items()) if day in v.index})


def svg(p: PathData) -> str:
    span = (p.end - p.start).total_seconds()

    def px(t: pd.Timestamp) -> float:
        return ML + (t - p.start).total_seconds() / span * (W - ML - MR)

    vals = list(p.bank_rate) + list(p.ois_path) + list(p.band or ())
    lo, hi = min(0.0, min(vals)), max(vals) + 0.5
    lo, hi = float(int(lo)), float(int(hi) + 1)

    def py(v: float) -> float:
        return MT + (hi - v) / (hi - lo) * (H - MT - MB)

    out = []
    for t in range(int(lo), int(hi) + 1):
        out.append(f'<line x1="{ML}" x2="{W - MR}" y1="{py(t):.1f}" y2="{py(t):.1f}" class="grid"/>'
                   f'<text x="{ML - 6}" y="{py(t) + 3:.1f}" class="ytick">{t}</text>')
    if p.band:
        b0, b1 = p.band
        out.append(f'<rect x="{ML}" y="{py(b1):.1f}" width="{W - ML - MR}" height="{py(b0) - py(b1):.1f}" class="band"/>')
    today = p.ois_date
    out.append(f'<line x1="{px(today):.1f}" x2="{px(today):.1f}" y1="{MT}" y2="{H - MB}" class="today"/>'
               f'<text x="{px(today) + 4:.1f}" y="{MT + 9}" class="note">{today:%-d %b %Y}</text>')
    for y in range(p.start.year + 1, p.end.year + 1):
        x = px(pd.Timestamp(f"{y}-01-01"))
        out.append(f'<text x="{x:.1f}" y="{H - 8}" class="xtick">{y}</text>')
    for d in p.mpc_dates:
        out.append(f'<line x1="{px(d):.1f}" x2="{px(d):.1f}" y1="{H - MB}" y2="{H - MB + 5}" class="mpc"/>')
    br = p.bank_rate
    pts = [(px(t.to_timestamp()), py(v)) for t, v in br.items()]
    if pts:
        d = f"M{pts[0][0]:.1f},{pts[0][1]:.1f}" + "".join(f"H{b[0]:.1f}V{b[1]:.1f}" for a, b in zip(pts, pts[1:]))
        d += f"H{px(today):.1f}"
        out.append(f'<path d="{d}" class="bank-rate"/>')
    if len(p.ois_path):
        op = "M" + "L".join(f"{px(t):.1f},{py(v):.1f}" for t, v in p.ois_path.items())
        out.append(f'<path d="{op}" class="ois"/>')
    if p.join is not None:                       # where the longer curve takes over
        jx, jy = px(p.join), py(float(p.ois_path[p.join]))
        out.append(f'<line x1="{jx:.1f}" x2="{jx:.1f}" y1="{jy - 7:.1f}" y2="{jy + 7:.1f}" class="join"/>'
                   f'<text x="{jx + 4:.1f}" y="{jy - 9:.1f}" class="note">{escape(p.text.get("join_label", "bond forwards"))} →</text>')
    # direct labels at the right edge
    labels = []
    if len(p.ois_path):
        labels.append((py(p.ois_path.iloc[-1]), f"Market path {p.ois_path.iloc[-1]:.2f}%"))
    if pts:
        labels.append((pts[-1][1], f"{p.rate_name} {br.iloc[-1]:.2f}%"))
    if p.band:
        labels.append(((py(b0) + py(b1)) / 2, f"Neutral {b0:.1f}–{b1:.1f}%"))
    labels.sort()
    last = -99.0
    for y, text in labels:                      # nudge apart so labels never overlap
        y = max(y, last + 12)
        last = y
        out.append(f'<text x="{W - MR + 6}" y="{y + 3:.1f}" class="label">{escape(text)}</text>')
    desc = (f"{p.rate_name} {br.iloc[-1]:.2f}%; market path reaches {p.ois_path.max():.2f}% "
            f"and ends at {p.ois_path.iloc[-1]:.2f}% in three years"
            + (f"; nominal neutral band {b0:.1f}–{b1:.1f}%." if p.band else ".")
            if len(p.ois_path) and len(br) else "Policy path")
    return (f'<svg viewBox="0 0 {W} {H}" class="path-chart" role="img" aria-label="{escape(desc)}">'
            + "".join(out) + "</svg>")


def section(p: PathData | None, number: int, stance) -> str:
    if p is None:
        return ""
    band = (f", against the nominal neutral zone: the r* zone plus year-ahead expected inflation ({stance.expected_inflation:.1f}%), "
            "as in the stance above") if p.band else ""
    return f"""
<section class="story-section" id="policy-path" aria-labelledby="h-path">
  <div class="story-heading">
    <span class="section-number">{number:02d}</span>
    <div>
      <p class="eyebrow">POLICY PATH</p>
      <h2 id="h-path">Where markets expect {escape(p.rate_phrase)} to go</h2>
      <p class="takeaway">{escape(p.rate_name)} over the past two years and the path {escape(p.text["priced_in"])} on {p.ois_date:%-d %B %Y}{f" ({escape(p.text.get('long_in', 'beyond'))} {p.long_date:%-d %B %Y})" if p.long_date is not None and p.join is not None else ""}{band}. Ticks mark {escape(p.committee)} decisions.</p>
    </div>
  </div>
  <figure class="path-frame">{svg(p)}</figure>
  {fig_note(p.text["note"], p.text["sources"])}
</section>"""


CSS = """
.path-frame{margin:0}
.path-chart{width:100%;height:auto;display:block;font-family:inherit}
.path-chart .grid{stroke:var(--rule-soft)}
.path-chart .ytick,.path-chart .xtick{font-size:10px;fill:var(--muted)}
.path-chart .ytick{text-anchor:end}.path-chart .xtick{text-anchor:middle}
.path-chart .band{fill:var(--band);opacity:.8}
.path-chart .today{stroke:var(--border);stroke-dasharray:2 3}
.path-chart .note{font-size:10px;fill:var(--muted)}
.path-chart .mpc{stroke:var(--muted)}
.path-chart .bank-rate{fill:none;stroke:var(--ink);stroke-width:2}
.path-chart .ois{fill:none;stroke:var(--ink);stroke-width:1.4}
.path-chart .join{stroke:var(--muted);stroke-width:1}
.path-chart .label{font-size:10.5px;fill:var(--fg)}
"""
