"""The page as a monitor (weights.yaml verdict.show: false), and forecasts that could go stale unnoticed."""
from pathlib import Path

import pandas as pd
import pytest

from monetary_space import build, config, render
from monetary_space.fetch import mpc

ROOT = Path(__file__).resolve().parents[1]
NOW = pd.Timestamp("2026-12-27 12:00", tz="Europe/London")

BRACKETED = """<table><tr><th></th><th>2026 Q4</th><th>2027 Q4</th><th>2028 Q4</th><th>2029 Q4</th></tr>
<tr><td>Central projection (a)</td></tr><tr><td>CPI inflation <sup>(b)</sup></td><td>3.8 (3.2)</td><td>4.0 (2.1)</td>
<td>2.0 (1.9)</td><td>1.8</td></tr><tr><td>Unemployment rate</td><td>4.8 (5.1)</td></tr></table>"""


def test_previous_forecast_in_brackets_is_ignored():
    assert mpc.parse_projection(BRACKETED) == {
        "cpi_1y_quarter": "2027Q4", "cpi_1y": 4.0, "cpi_2y_quarter": "2028Q4", "cpi_2y": 2.0}


def test_meetings_that_left_the_calendar_page_are_still_read():
    cal = pd.DataFrame({"date": [pd.Timestamp("2027-02-04")], "summary_url": ["x"], "mpr_url": ["y"]})
    dates = pd.DataFrame({"date": pd.to_datetime(["2026-09-17", "2026-11-05", "2026-12-17", "2027-02-04"]),
                          "vote": ["6-3", None, None, None], "mpr": ["N", "Y", "N", "Y"]})
    mpr = pd.DataFrame({"mpr_date": ["2026-07-30"], "cpi_1y": [2.6]})
    past = mpc.past_meetings(cal, dates, mpr, pd.Timestamp("2026-12-27"))
    assert list(past["summary_url"]) == [f"{mpc.BOE}/monetary-policy-summary-and-minutes/2026/{m}-2026" for m in ("november", "december")]
    assert past["mpr_url"].iloc[0].endswith("/monetary-policy-report/2026/november-2026") and pd.isna(past["mpr_url"].iloc[1])


def test_refresh_does_not_invent_a_report(monkeypatch):
    page = """<h2>2027 confirmed dates</h2><table><tbody>
<tr><td>Thursday 4 February</td><td><a href="/monetary-policy-summary-and-minutes/2027/february-2027">a</a> <a href="/monetary-policy-report/2027/february-2027">b</a></td></tr>
<tr><td>Thursday 18 March</td><td><a href="/monetary-policy-summary-and-minutes/2027/march-2027">a</a></td></tr></tbody></table>"""
    vote = "<p>The MPC voted by a majority of 5–4 to maintain Bank Rate at 4%. Four members voted to increase Bank Rate by 0.25 percentage points, to 4.25%.</p>"
    seen = []
    def get(url):
        seen.append(url)
        return type("R", (), {"url": url, "text": page if url == mpc.CALENDAR else BRACKETED if "report" in url else vote})()
    monkeypatch.setattr(mpc, "get", get)
    dates = pd.DataFrame({"date": ["2026-11-05", "2026-12-17"], "bank_rate": [None, None], "vote": [None, None], "mpr": ["Y", "N"], "source_url": [None, None]})
    mpr = pd.DataFrame({"mpr_date": ["2026-07-30"], "cpi_1y_quarter": ["2027Q3"], "cpi_1y": [2.6], "cpi_2y_quarter": ["2028Q3"], "cpi_2y": [1.8], "source_url": ["y"], "notes": [""]})
    d, m = mpc.refresh(dates.astype(object), mpr, pd.Timestamp("2026-12-27"))
    assert list(d["mpr"]) == ["Y", "N", "Y", "N"]
    assert d["vote"].iloc[1].startswith("5–4") and m["cpi_1y"].iloc[-1] == 4.0
    assert all(isinstance(u, str) for u in seen) and not any("report/2026/december" in u for u in seen)


def test_unread_decision_or_forecast_is_a_problem():
    cfg = config.load(ROOT, "uk")
    day = pd.Timestamp("2026-12-27")
    assert build.calendar_problems(cfg, day) == []
    cfg.manual["mpr"] = cfg.manual["mpr"][cfg.manual["mpr"]["mpr_date"] < "2026-11-05"]
    cfg.manual["mpc_dates"].loc[cfg.manual["mpc_dates"]["date"] == "2026-12-17", "vote"] = None
    found = build.calendar_problems(cfg, day)
    assert any("17 December 2026" in p for p in found) and any("5 November 2026" in p for p in found)
    notice = render.failure_notice([], [], found)
    assert "Not scored" not in notice and "out of date" in notice


def test_calendar_survives_a_build_without_fetching(tmp_path):
    fetched, offline = config.load(ROOT, "uk"), config.load(ROOT, "uk")
    build.save_calendar(fetched, tmp_path)
    offline.manual["mpr"] = offline.manual["mpr"][offline.manual["mpr"]["mpr_date"] < "2026-11-05"]
    offline.manual["mpc_dates"].loc[offline.manual["mpc_dates"]["date"] == "2026-12-17", ["bank_rate", "vote"]] = None
    build.load_calendar(offline, tmp_path)
    assert offline.manual["mpr"].set_index("mpr_date").loc["2026-11-05", "cpi_1y"] == 4.0
    assert offline.manual["mpc_dates"].set_index("date").loc["2026-12-17", "vote"].startswith("5-4")
    assert build.calendar_problems(offline, pd.Timestamp("2026-12-27")) == []


@pytest.mark.parametrize("country", ["uk", "us", "au"])
def test_monitor_shows_facts_but_no_verdict(country):
    cfg = config.load(ROOT, country)
    assert not render.show_verdict(cfg)
    series = cfg.weights["stance"]["policy_rate_series"]
    data = {series: pd.Series([4.0], index=pd.PeriodIndex(["2026-12-23"], freq="D")),
            cfg.country["headline_series"]: pd.Series([3.6], index=pd.PeriodIndex(["2026-11"], freq="M"))}
    html = render.verdict_strip(cfg, {}, None, None, data, NOW)
    assert "3.6%" in html and "Next" in html
    for word in ("Verdict", "Hawkish", "On track", "Room to ease", "Tight", "Loose"):
        assert word not in html


def test_productivity_wording_follows_its_direction():
    for country in ("uk", "us", "au"):
        spec = config.load(ROOT, country).indicators
        text = str(spec)
        assert "strong productivity" in text and "weak productivity" in text
    i = type("I", (), {"phrase": {"up": "weak productivity", "down": "strong productivity"}, "direction": "down", "name": "Productivity"})()
    assert render.phrase_of(i) == "strong productivity"
