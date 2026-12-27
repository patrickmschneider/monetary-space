import sys
from pathlib import Path

import pandas as pd

from monetary_space.fetch import fed

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import health  # noqa: E402


def _log(rows):
    return pd.DataFrame(rows, columns=["run_at", "series_id", "status", "last_period", "detail"])


def test_one_off_failure_is_not_an_alert_but_a_day_long_one_is():
    log = _log([
        ["2026-12-09T00:00Z", "A", "ok", "2026Q3", ""],
        ["2026-12-10T00:00Z", "A", "kept_last_good", "2026Q3", "500"],      # blip, then fine
        ["2026-12-10T06:00Z", "A", "ok", "2026Q3", ""],
        ["2026-11-04T00:00Z", "B", "ok", "2026-10", ""],
        ["2026-11-04T20:00Z", "B", "kept_last_good", "2026-10", "404"],
        ["2026-11-05T21:00Z", "B", "kept_last_good", "2026-10", "404"],
        ["2026-12-10T05:00Z", "C", "kept_last_good", "2026-11", "500"],     # failing, but only for an hour
    ])
    out = health.persistent_failures(log, pd.Timestamp("2026-12-10T06:00Z"))
    assert [f["series"] for f in out] == ["B"] and out[0]["runs"] == 2


def test_overdue_needs_a_grace_period():
    scores = {"indicators": [
        {"id": "late", "stale": True, "next_due": "2026-11-20", "period": "2026-10"},
        {"id": "just_due", "stale": True, "next_due": "2026-12-09", "period": "2026-10"},
        {"id": "fresh", "stale": False, "next_due": "2026-11-20", "period": "2026-11"},
    ]}
    assert [i["id"] for i in health.overdue(scores, pd.Timestamp("2026-12-10"))] == ["late"]


def test_bie_link_found_on_survey_page():
    page = '<a href="/-/media/x/business-inflation-expectations/bie-data.xlsx?la=en">Download</a>'
    assert fed.bie_link(page) == "https://www.atlantafed.org/-/media/x/business-inflation-expectations/bie-data.xlsx"
    assert fed.bie_link("<p>no link</p>") is None


def test_weekly_estimates_that_stop_being_saved(tmp_path):
    (tmp_path / "analysis" / "results").mkdir(parents=True)
    now = pd.Timestamp("2026-12-27", tz="UTC")
    assert health.estimates_age(tmp_path, now) is None
    (tmp_path / "analysis" / "results" / "updated.txt").write_text("2026-12-07\n")
    assert health.report(tmp_path, tmp_path, now, tmp_path)[1] == ["estimates"]
