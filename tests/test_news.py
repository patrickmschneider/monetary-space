"""News since the last forecast: the three central banks' tables, the rules, and the page."""
import json
import re
from pathlib import Path

import pandas as pd
import pytest

from monetary_space import build, config, news
from monetary_space.fetch import forecasts
from monetary_space.releases import Seen

ROOT = Path(__file__).resolve().parents[1]


def tr(*cells):
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


UK = "<p>CPI inflation is projected to average 4.9% in 2027 Q2, before falling.</p><table>" + "".join([
    tr("", "2026 Q4", "2027 Q4", "2028 Q4", "2029 Q4"), tr("Central projection <sup>(a)</sup>"),
    tr("CPI inflation <sup>(b)</sup>", "3.8 (3.2)", "4.0 (2.1)", "2.0 (1.9)", "1.8"),
    tr("GDP <sup>(c)</sup>", "2.2 (1.2)", "1.0 (1.4)", "1.4 (1.7)", "1.6"),
    tr("Excess supply/Excess demand <sup>(d)</sup>", "-1.0 (-1.3)", "−1.2 (−0.9)", "-1.3 (-0.7)", "-1.1"),
    tr("Unemployment rate <sup>(e)</sup>", "4.8 (5.1)", "5.0 (5.3)", "5.1 (5.2)", "5.0"),
    tr("Private sector regular average weekly earnings <sup>(f)</sup>", "3.2 (3.0)", "3.5 (3.1)", "3.4 (3.1)", "3.1"),
    tr("Bank Rate <sup>(i)</sup>", "3.9 (3.9)", "4.9 (4.2)", "4.9 (4.1)", "4.7"),
    tr("Adverse inflation scenario"), tr("CPI inflation", "4.0", "5.5", "3.0", "2.2")]) + "</table>"

US = "<table>" + tr("Variable", "Median <sup>1</sup>", "Central Tendency <sup>2</sup>", "Range <sup>3</sup>") + tr(
    "2026", "2027", "2028", "2029", "Longer run", "2026", "2027", "2028", "2029", "Longer run") + "".join([
        tr("Change in real GDP", 2.9, 2.5, 2.2, 2.1, 2.2, "2.8-3.0"), tr("September projection", 2.3, 2.4, 2.1, 2.0, 2.0),
        tr("Unemployment rate", 4.1, 4.2, 4.2, 4.2, 4.2, "4.1"), tr("PCE inflation", 3.7, 2.4, 2.2, "2.0", "2.0", "3.6-3.8"),
        tr("Core PCE inflation <sup>4</sup>", 3.3, 2.7, 2.3, "2.0", "3.2-3.4"), tr("Memo: Projected appropriate policy path"),
        tr("Federal funds rate", 4.1, 4.6, 4.1, 3.6, 3.4, "4.1")]) + "</table>"

AU = "<table>" + tr("", *(f"{m} {y}" for y in (2026, 2027, 2028) for m in ("Jun", "Dec"))) + "".join([
    tr("Gross domestic product", 2.1, 1.6, 1.6, 1.3, 1.3, 1.5), tr("Unemployment rate (quarterly, %)", 4.4, 4.7, 4.8, 4.9, "5.0", 5.1),
    tr("Wage Price Index", 3.2, 3.4, 3.4, 3.2, 3.1, 2.9), tr("Trimmed mean inflation", 3.6, 3.6, 3.5, 2.9, 2.5, 2.4),
    tr("Consumer Price Index", 3.9, 4.5, 3.7, 2.7, 2.5, 2.4), tr("Cash rate (%) <sup>(a)</sup>", 4.3, 4.7, 4.9, 4.8, 4.8, 4.8),
    tr("Trade-weighted index (index) <sup>(b)</sup>", 66.1, 65.2, 65.3, 65.3, 65.3, 65.3)]) + "</table>"


@pytest.mark.parametrize("country,page", [("uk", UK), ("us", US), ("au", AU)])
def test_tables_read_as_stored(country, page):
    """Each bank's layout, as last published, gives every figure in manual/<country>/forecast.csv."""
    got = forecasts.parse(country, page)
    df = config.load(ROOT, country).manual["forecast"]
    df = df[(df["kind"] == "forecast") & (df["report_date"].isin(["2026-11-05", "2026-12-09", "2026-11-03"]))]
    assert len(df)
    for _, r in df.iterrows():
        assert got[r["variable"]][r["period"]] == r["value"], (r["variable"], r["period"])


def test_unreadable_page_keeps_stored_figures(monkeypatch):
    cfg = config.load(ROOT, "uk")
    was = cfg.manual["forecast"].copy()
    monkeypatch.setattr(build, "get", lambda url: type("R", (), {"content": b"<html>moved</html>"})())
    build.refresh_forecast(cfg)
    pd.testing.assert_frame_equal(cfg.manual["forecast"], was)
    monkeypatch.setattr(build, "get", lambda url: type("R", (), {"content": UK.replace("4.0 (2.1)", "4.1 (2.1)").encode()})())
    build.refresh_forecast(cfg)
    f = cfg.manual["forecast"]
    assert f[(f["variable"] == "cpi") & (f["period"] == "2027Q4")]["value"].tolist() == [4.1]
    assert (f["kind"] == "update").sum() == (was["kind"] == "update").sum()


def test_new_report_without_its_table_is_flagged():
    cfg = config.load(ROOT, "uk")
    day = pd.Timestamp(cfg.manual["mpr"]["mpr_date"].max()) + pd.Timedelta(days=2)
    cfg.manual["forecast"] = cfg.manual["forecast"].assign(report_date="2026-07-30")
    assert any("full MPR table" in p for p in build.calendar_problems(cfg, day))


def q(d):
    return pd.Series(list(d.values()), index=pd.PeriodIndex(list(d), freq="Q"), dtype=float)


def test_no_figure_is_extrapolated_or_stretched():
    pts = q({"2026Q4": 3.8, "2027Q2": 4.9, "2028Q4": 2.0})
    at = lambda p, n: news.forecast_for(pts, pd.Period(p, "Q"), n)
    assert at("2027Q2", 1) == 4.9 and at("2027Q1", 2) == pytest.approx(4.35)
    assert at("2027Q4", 4) is None and at("2026Q3", 4) is None and at("2029Q1", 4) is None


SPEC = dict(id="x", group="Prices", name="X", series="S", compare="forecast", variable="cpi", average=True, unit="%", dp=1,
            threshold=0.2, sign=1, up="u", down="d", source="s")
REPORT = pd.Timestamp("2026-11-05")


def one(values, released="2026-12-16", **kw):
    s = pd.Series(values, index=pd.period_range(end="2026-11", periods=len(values), freq="M"))
    seen = {"S": Seen("2026-11", pd.Timestamp(released), False)}
    return news.item({**SPEC, **kw}, {"S": s}, {"S": s.iloc[:-1]}, seen, {"cpi": q({"2026Q4": 3.8})}, REPORT, 7)


def test_quarter_to_date_against_the_quarters_forecast():
    i = one([9.0, 3.6, 3.6])
    assert i.latest == pytest.approx(3.6) and i.latest_label == "October–November average" and i.direction == "down"
    assert one([9.0, 3.7, 3.7]).direction == "flat"
    assert one([9.0, 3.6, 3.6], sign=-1).direction == "up"


def test_data_the_bank_already_had_do_not_count():
    assert one([9.0, 3.0, 3.0], released="2026-11-05").direction == "old"
    assert one([9.0, 3.0, 3.0], released="2026-11-06").direction == "down"


def reading(*dirs, lead="flat"):
    mk = lambda d, var: news.Item("i", "Prices", "n", 1, "", 1, "", 0, d, {"variable": var})
    return news.reading([mk(lead, "cpi"), *(mk(d, "pay") for d in dirs)], "cpi")


def test_overall_reading():
    assert reading() == "flat" and reading("down") == "flat" and reading("up", "down") == "mixed"
    assert reading("down", "down") == "down" and reading("down", "down", "up") == "mixed"
    assert reading("down", "up", lead="down") == "down" and reading("up", lead="down") == "mixed"
    assert reading(lead="up") == "up" and reading("old", "none") == "flat"


def test_every_combination_has_words():
    assert set(news.SO_WHAT) == {(a, b) for a in ("up", "down", "mixed", "flat") for b in ("up", "down", "flat")}


def sample(country):
    """Synthetic series for every input the page uses, ending in November or Q3 2026."""
    cfg = config.load(ROOT, country)
    data = {}
    for i in cfg.news["items"]:
        daily, quarterly = i["compare"] == "window", i.get("transform") == "yoy"
        idx = pd.period_range("2023-01-02", "2026-12-23", freq="D") if daily else pd.period_range("2023Q1", "2026Q3", freq="Q") if quarterly \
            else pd.period_range("2023-01", "2026-11", freq="M")
        data[i["series"]] = pd.Series([3.0 + 0.001 * k for k in range(len(idx))], index=idx)
    data[cfg.news["core"]["series"]] = data[cfg.country["headline_series"]]
    data[cfg.weights["stance"]["policy_rate_series"]] = pd.Series([4.0], index=pd.PeriodIndex(["2026-12-23"], freq="D"))
    for key in ("forward_series", "forward_series_long"):
        if p := cfg.country["policy_path"].get(key):
            for m in (0.25, 1.0, 2.0, 3.0):
                data[f"{p}:{m}"] = pd.Series([4.5], index=pd.PeriodIndex(["2026-12-17"], freq="D"))
    return cfg, data


@pytest.mark.parametrize("country", ["uk", "us", "au"])
def test_page_builds_for_every_country(country):
    cfg, data = sample(country)
    seen = {k: Seen(str(v.index[-1]), pd.Timestamp("2026-12-20"), False) for k, v in data.items()}
    n = news.compute(cfg, data, data, seen, {}, pd.Timestamp("2026-12-27"))
    html = news.page(n, cfg, "<p>facts</p>", "")
    assert n.point is not None and "nan" not in re.sub(r"<[^>]+>", " ", html).lower() and "None" not in html
    json.loads(re.search(r"const D=(\{.*?\}),\$=", html, re.S)[1])
    for word in ("Hawkish", "On track", "Room to ease", "Verdict"):
        assert word not in html


def test_no_forecast_means_no_news_page():
    cfg, data = sample("uk")
    cfg.manual.pop("forecast")
    assert news.compute(cfg, data, data, {}, {}, pd.Timestamp("2026-12-27")) is None


def test_wider_gap_further_out_is_said():
    cfg, data = sample("us")                                      # flat 4.5% path against 4.6% then 4.1%
    n = news.compute(cfg, data, data, {}, {}, pd.Timestamp("2026-12-27"))
    assert news.path_move(n, cfg) == "flat" and "4.5% for late 2028, against 4.1%" in news.further_out(n, cfg)
