"""Fetch → store → score → render, once per country edition. One command: `python -m monetary_space build`."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from . import charts, config, indicators, nairu, news, releases, render, rstar_suite, stance, store
from .fetch import fed, fetch, forecasts, mpc, rba
from .fetch.http import get

log = logging.getLogger("monetary_space")


@dataclass
class FetchResult:
    data: dict[str, pd.Series]
    failed: set[str]
    log_rows: list[dict]


def fetch_all(cfg: config.Config, previous: dict[str, pd.Series], run_at: str) -> FetchResult:
    """Fetch every series. A failure keeps the last good value (marked stale) and is logged."""
    data, failed, rows = {}, set(), []
    for sid, spec in cfg.series.items():
        try:
            got = fetch(spec)
            parts = {f"{sid}:{k}": v for k, v in got.items()} if isinstance(got, dict) else {sid: got}
            data.update(parts)
            last = max(str(v.index[-1]) for v in parts.values())
            rows.append(dict(run_at=run_at, series_id=sid, status="ok", last_period=last, detail=""))
            log.info("fetched %-16s %s", sid, last)
        except Exception as e:  # noqa: BLE001 — any source failure must not stop the build
            failed.add(sid)
            detail = f"{type(e).__name__}: {e}"[:300]
            kept = {k: v for k, v in previous.items() if k == sid or k.startswith(f"{sid}:")}
            if kept:
                data.update(kept)
                last = max(str(v.index[-1]) for v in kept.values())
                rows.append(dict(run_at=run_at, series_id=sid, status="kept_last_good", last_period=last, detail=detail))
            else:
                rows.append(dict(run_at=run_at, series_id=sid, status="missing", last_period="", detail=detail))
            log.warning("FAILED %-16s %s", sid, detail)
    return FetchResult(data, failed, rows)


def estimate_all(cfg: config.Config, data: dict[str, pd.Series]) -> tuple[dict, list[str]]:
    """Model-based benchmarks. A failure disables only the indicators that use them."""
    estimates, problems = {}, []
    if cfg.nairu and cfg.nairu.get("enabled", True):
        try:
            est = nairu.from_config(data, cfg.nairu)
            estimates["nairu"] = est
            log.info("u* %s = %.2f (β=%.2f, a=%.2f, n=%d)", est.u_star.index[-1], est.u_star.iloc[-1], est.beta, est.a, est.nobs)
        except Exception as e:  # noqa: BLE001
            problems.append(f"u* estimate: {type(e).__name__}: {e}")
            log.warning("u* estimate failed: %s", e)
    suite = rstar_suite.load(cfg.analysis)
    if suite is None:
        problems.append(f"r* suite: no results in analysis/results/{cfg.country['id']}/rstar_suite.json")
    else:
        estimates["rstar"] = suite
        log.info("r* suite headline %.2f%% (range %.2f–%.2f)", suite.headline, *suite.range)
    return estimates, problems


def assess(cfg: config.Config, data: dict[str, pd.Series], blocks: dict, estimates: dict, as_of: pd.Timestamp,
           announced: pd.Series | None = None):
    """Stance and verdict. Either may be unavailable; the page says why."""
    problems, st, vd = [], None, None
    if "rstar" in estimates:
        try:
            st = stance.compute(cfg, data, estimates["rstar"], as_of, announced)
        except Exception as e:  # noqa: BLE001
            problems.append(f"stance: {type(e).__name__}: {e}")
    needed = set(cfg.weights["pressure"]["weights"])
    if st and needed <= set(blocks):
        cpi = data.get(cfg.country["headline_series"])
        cpi_yy = float(cpi.dropna().iloc[-1]) if cpi is not None else 2.0
        vd = stance.verdict(cfg, {k: blocks[k].score for k in needed}, st, cpi_yy)
    elif st:
        problems.append(f"verdict: needs blocks {sorted(needed - set(blocks))}")
    return st, vd, problems


def score_all(cfg: config.Config, data: dict[str, pd.Series], as_of: pd.Timestamp, failed: set[str],
              estimates: dict | None = None, seen: dict | None = None):
    inds, problems = [], []
    for spec in cfg.indicators:
        missing = [s for s in spec["series"] if s not in data]
        if missing:
            problems.append(f"{spec['id']}: no data for {', '.join(missing)}")
            continue
        try:
            ind = indicators.compute(spec, data, cfg, as_of, failed, estimates)
            ind.seen = releases.indicator_seen(ind.series, seen or {})
            inds.append(ind)
        except Exception as e:  # noqa: BLE001
            problems.append(f"{spec['id']}: {type(e).__name__}: {e}")
            log.warning("could not score %s: %s", spec["id"], e)
    blocks = indicators.blocks(inds, cfg.weights["direction_threshold"], cfg.weights.get("block_aggregation"))
    return inds, blocks, problems


CALENDARS = {"uk": mpc, "us": fed, "au": rba}   # country → scraper of meeting dates, decisions and projections


def refresh_calendar(cfg: config.Config, now: pd.Timestamp) -> None:
    """Meeting dates, decisions and projections from the central bank's website, over the CSVs."""
    if cfg.country["id"] not in CALENDARS:
        return
    try:
        cfg.manual["mpc_dates"], cfg.manual["mpr"] = CALENDARS[cfg.country["id"]].refresh(
            cfg.manual["mpc_dates"], cfg.manual["mpr"], now, log=lambda m: log.info("%s", m))
    except Exception as e:  # noqa: BLE001 — fall back to the hand-maintained files
        log.warning("MPC calendar refresh failed, using manual CSVs: %s", e)


CALENDAR_KEYS = {"mpc_dates": "date", "mpr": "mpr_date"}
FORECAST_KEY = ["report_date", "variable", "period", "kind"]


def refresh_forecast(cfg: config.Config) -> None:
    """The latest report's whole forecast table, for the news page. Read again on every fetching build,
    so a correction by the bank, or a hand-entered figure that was wrong, is replaced."""
    if "forecast" not in cfg.manual:
        return
    last = cfg.manual["mpr"].dropna(subset=["cpi_1y"]).sort_values("mpr_date").iloc[-1]
    day, url = str(pd.Timestamp(last["mpr_date"]).date()), str(last["source_url"])
    try:
        got = forecasts.parse(cfg.country["id"], get(url).content.decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        got = {}
        log.warning("forecast table %s: %s", day, e)
    if not {"cpi", "rate", "unemployment"} <= set(got):
        log.warning("forecast table %s: found only %s; keeping the stored figures", day, sorted(got) or "nothing")
        return
    new = pd.DataFrame([dict(report_date=day, variable=v, period=p, value=x, kind="forecast", source_url=url)
                        for v, points in got.items() for p, x in points.items()])
    old = cfg.manual["forecast"]
    key = FORECAST_KEY[:3]
    was = old[old["kind"] == "forecast"].set_index(key)["value"]
    now = new.set_index(key)["value"]
    differ = [f"{v} {p}: {was[(r, v, p)]} -> {x}" for (r, v, p), x in now.items() if (r, v, p) in was.index and abs(was[(r, v, p)] - x) > 1e-9]
    log.info("forecast table %s: %d figures for %s; %s", day, len(new), ", ".join(got), "; ".join(differ) or "none differ from those stored")
    keep = old[(old["kind"] == "update") | ~old["variable"].isin(got) | (old["report_date"] != day)]
    cfg.manual["forecast"] = pd.concat([keep, new], ignore_index=True).drop_duplicates(FORECAST_KEY, keep="last")


def load_calendar(cfg: config.Config, store_dir: Path) -> None:
    """Fill gaps in the manual CSVs from the calendar saved by the last build that read the central
    bank's website, so an edition rebuilt without fetching doesn't fall back to older decisions."""
    for name, key in CALENDAR_KEYS.items():
        path = store_dir / "calendar" / f"{name}.csv"
        if name not in cfg.manual or not path.exists():
            continue
        manual, saved = (d.assign(**{key: pd.to_datetime(d[key]).dt.strftime("%Y-%m-%d")}).set_index(key)
                         for d in (cfg.manual[name], pd.read_csv(path)))
        cfg.manual[name] = manual.astype(object).combine_first(saved.astype(object)).sort_index().reset_index()[
            list(cfg.manual[name].columns)].infer_objects()


    path = store_dir / "calendar" / "forecast.csv"
    if "forecast" in cfg.manual and path.exists():                     # the bank's page, read later, wins
        cfg.manual["forecast"] = pd.concat([cfg.manual["forecast"], pd.read_csv(path)], ignore_index=True).drop_duplicates(
            FORECAST_KEY, keep="last")


def save_calendar(cfg: config.Config, store_dir: Path) -> None:
    for name in (*CALENDAR_KEYS, "forecast"):
        if name in cfg.manual:
            path = store_dir / "calendar" / f"{name}.csv"
            path.parent.mkdir(parents=True, exist_ok=True)
            cfg.manual[name].to_csv(path, index=False)


def calendar_problems(cfg: config.Config, as_of: pd.Timestamp) -> list[str]:
    """A meeting or forecast that has been published but not read: the page would otherwise go on
    showing the previous one as if it were current."""
    c, dates, mpr = cfg.country, cfg.manual.get("mpc_dates"), cfg.manual.get("mpr")
    if dates is None or mpr is None:
        return []
    out, day = [], pd.to_datetime(dates["date"])
    past = dates[(day < as_of) & (day > as_of - pd.DateOffset(years=1))]
    if len(missing := past[past["vote"].isna()]):
        out.append(f"calendar: the {c['committee_short']} decision of {pd.Timestamp(missing['date'].iloc[-1]):%-d %B %Y} has not been read")
    have = pd.to_datetime(mpr.dropna(subset=["cpi_1y"])["mpr_date"])
    due = pd.to_datetime(past.loc[past["mpr"] == "Y", "date"])
    if len(due) and (have.empty or have.max() < due.max()):
        out.append(f"forecast: the {c['forecast_short']} of {due.max():%-d %B %Y} has not been read, so expected inflation is out of date")
    elif "forecast" in cfg.manual and len(have):
        table = cfg.manual["forecast"]
        if not (pd.to_datetime(table.loc[table["kind"] == "forecast", "report_date"]) == have.max()).any():
            out.append(f"forecast: the full {c['forecast_short']} table of {have.max():%-d %B %Y} has not been read, so this page compares with the one before")
    return out


def write_csv_keeping_header(path: Path, df: pd.DataFrame) -> None:
    header = "".join(line for line in path.read_text().splitlines(keepends=True) if line.startswith("#"))
    path.write_text(header + df.to_csv(index=False))


def changed_series(previous: dict[str, pd.Series], data: dict[str, pd.Series]) -> list[str]:
    """Series that are new, gone, or differ in any period or value since the previous vintage.
    Values are compared as floats: some sources return integers, which the store keeps as floats."""
    out = []
    for sid in sorted(set(previous) | set(data)):
        a, b = previous.get(sid), data.get(sid)
        if a is None or b is None or not a.index.equals(b.index) or not np.array_equal(
                a.to_numpy(dtype=float), b.to_numpy(dtype=float), equal_nan=True):
            out.append(sid)
    return out


def run(root: Path, store_root: Path, out_root: Path, fetch_data: bool = True,
        country: str = config.DEFAULT_COUNTRY) -> dict:
    """Build one edition: data in <store_root>/<country>/, pages in <out_root>/<path>/ (the UK at the root)."""
    t0 = time.monotonic()
    cfg = config.load(root, country)
    store.migrate_to_country(store_root, config.DEFAULT_COUNTRY)
    store_dir, out_dir = store_root / country, out_root / cfg.country["path"]
    editions = [c for c in config.countries(root) if c["published"]]
    now = pd.Timestamp.now(tz=cfg.country["time_zone"])
    load_calendar(cfg, store_dir)
    if fetch_data:
        refresh_calendar(cfg, now)
        refresh_forecast(cfg)
        save_calendar(cfg, store_dir)
    as_of = now.tz_localize(None).normalize()

    prev_day, previous = store.load_vintage(store_dir)
    changed: list[str] = []
    if fetch_data:
        res = fetch_all(cfg, previous, now.isoformat(timespec="seconds"))
        changed = changed_series(previous, res.data)
        # A release poll that finds nothing new leaves the store untouched, so nothing is committed.
        if changed or prev_day != as_of or res.failed:
            store.save_vintage(store_dir, as_of, res.data)
            store.append_log(store_dir, res.log_rows)
        log.info("%s changed since the last vintage: %s", country, ", ".join(changed) or "nothing")
    else:
        if not previous:
            raise SystemExit("no stored vintage to build from; run with fetching enabled")
        res = FetchResult(previous, set(), [])

    # The stored vintage keeps the source data; the page shows a decision announced since.
    res.data = dict(res.data)
    announced = stance.add_announced_decision(cfg, res.data, as_of)
    seen = releases.first_seen(releases.read_log(store_dir), cfg.country["time_zone"])
    estimates, est_problems = estimate_all(cfg, res.data)
    inds, blocks, problems = score_all(cfg, res.data, as_of, res.failed, estimates, seen)
    st, vd, v_problems = assess(cfg, res.data, blocks, estimates, as_of, announced)
    problems = calendar_problems(cfg, as_of) + est_problems + problems + v_problems
    try:
        context = charts.prepare(cfg, res.data, as_of, estimates)
    except Exception as e:  # noqa: BLE001 — context charts must never stop the build
        context = []
        problems.append(f"context charts: {type(e).__name__}: {e}")
    item = None
    try:
        report = news.table(cfg)[0]
        before = store.load_vintage(store_dir, report)[1] if report is not None else {}
        item = news.compute(cfg, res.data, before, seen, estimates, as_of)
    except Exception as e:  # noqa: BLE001 — the indicators page still builds, and becomes the front page
        problems.append(f"news: {type(e).__name__}: {e}")
        log.exception("news page")
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = render.summary(cfg, inds, blocks, problems, now, st, vd)
    summary["changed"] = changed
    summary["news"] = news.summary(item, cfg)
    (out_dir / "scores.json").write_text(json.dumps(summary, indent=2, default=str))
    for name, html in render.pages(cfg, inds, blocks, problems, now, sorted(res.failed), context, st, vd,
                                   estimates, res.data, editions, item).items():
        (out_dir / name).write_text(html)
    log.info("built %s in %.1fs: %d indicators, %d blocks, %d problems",
             country, time.monotonic() - t0, len(inds), len(blocks), len(problems))
    return summary


def run_all(root: Path, store_root: Path, out_root: Path, fetch_data: bool = True,
            countries: list[str] | None = None, fetch_only: list[str] | None = None) -> dict[str, dict]:
    """Build every edition. An edition whose build raises is rebuilt from its last stored vintage;
    if that fails too, the other editions still build, then this raises so nothing is deployed and
    the live site keeps its last good pages."""
    ids = countries or [c["id"] for c in config.countries(root)]
    done, failed = {}, {}
    for c in ids:
        fetch_c = fetch_data and (fetch_only is None or c in fetch_only)   # others rebuild from their vintage
        try:
            done[c] = run(root, store_root, out_root, fetch_c, c)
        except Exception as e:  # noqa: BLE001 — one edition must not stop the others
            log.exception("build %s failed", c)
            failed[c] = f"{type(e).__name__}: {e}"
            if fetch_c:
                try:
                    done[c] = run(root, store_root, out_root, False, c)
                    log.warning("built %s from its last stored vintage instead", c)
                    del failed[c]
                except Exception as e2:  # noqa: BLE001
                    failed[c] = f"{failed[c]}; from stored vintage: {type(e2).__name__}: {e2}"
    if failed:
        raise SystemExit("editions failed: " + "; ".join(f"{c}: {m}" for c, m in failed.items()))
    return done
