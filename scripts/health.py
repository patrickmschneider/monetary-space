"""Data-source health after a build, for an alert issue on GitHub.

Reads each edition's fetch log (store/<country>/fetch_log.csv) and scores (site/[<country>/]scores.json)
and lists what needs a person:
  - a series whose fetch has failed on every run for at least FAIL_HOURS (one-off server errors don't count);
  - an indicator whose next release is more than OVERDUE_DAYS late (a source that answers but stopped updating);
  - weekly estimates that have stopped being saved;
  - build problems (a decision or forecast not read, an indicator or estimate that could not be computed).

Usage: python scripts/health.py STORE SITE OUT.md
Writes OUT.md (empty if all is well) and `problems=true|false` and `keys=...` to $GITHUB_OUTPUT.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pandas as pd

FAIL_HOURS = 24
OVERDUE_DAYS = 3
ESTIMATE_DAYS = 9


def persistent_failures(log: pd.DataFrame, now: pd.Timestamp) -> list[dict]:
    out = []
    log = log.assign(t=pd.to_datetime(log["run_at"], utc=True)).sort_values("t")
    for sid, g in log.groupby("series_id"):
        ok = g["status"].eq("ok")
        streak = g[~ok] if not ok.any() else g[g["t"] > g.loc[ok, "t"].max()]
        if streak.empty or now - streak["t"].min() < pd.Timedelta(hours=FAIL_HOURS):
            continue
        last = streak.iloc[-1]
        out.append({"series": sid, "since": streak["t"].min(), "runs": len(streak),
                    "last_period": last["last_period"], "detail": str(last.get("detail") or "")[:300]})
    return out


def overdue(scores: dict, today: pd.Timestamp) -> list[dict]:
    return [i for i in scores.get("indicators", [])
            if i.get("stale") and i.get("next_due")
            and today - pd.Timestamp(i["next_due"]) > pd.Timedelta(days=OVERDUE_DAYS)]


def estimates_age(root: Path, now: pd.Timestamp) -> int | None:
    """Days since the weekly estimate job last saved its results (it writes the date), or None."""
    path = root / "analysis" / "results" / "updated.txt"
    return (now.tz_convert(None) - pd.Timestamp(path.read_text().strip())).days if path.exists() else None


def report(store: Path, site: Path, now: pd.Timestamp, root: Path = Path(".")) -> tuple[str, list[str]]:
    lines, keys = [], []
    if (age := estimates_age(root, now)) is not None and age > ESTIMATE_DAYS:
        keys.append("estimates")
        lines += [f"- **Weekly estimates**: last saved {age} days ago. The `estimate` workflow is failing.", ""]
    for log_path in sorted(store.glob("*/fetch_log.csv")):
        c = log_path.parent.name
        scores_path = site / "scores.json" if c == "uk" else site / c / "scores.json"
        scores = json.loads(scores_path.read_text()) if scores_path.exists() else {}
        section = []
        for f in persistent_failures(pd.read_csv(log_path, dtype=str), now):
            keys.append(f"{c}/{f['series']}")
            section.append(f"- **{f['series']}**: fetch failing since {f['since']:%d %b %Y %H:%M} UTC "
                           f"({f['runs']} runs); showing {f['last_period']}. Last error: `{f['detail']}`")
        for i in overdue(scores, now.tz_convert(None).normalize()):
            keys.append(f"{c}/{i['id']}")
            section.append(f"- **{i['id']}**: latest is {i['period']}; next release was due by {i['next_due']}. "
                           "The source may have moved or stopped updating.")
        for p in scores.get("problems", []):
            keys.append(f"{c}/problem:{p.split(':')[0]}")
            section.append(f"- Build problem: {p}")
        if section:
            lines += [f"### {c.upper()}", *section, ""]
    if not lines:
        return "", []
    head = ("The dashboard is still building and shows the last good values, marked stale. "
            "These need a fix at the source:\n\n")
    return head + "\n".join(lines) + f"\n<!-- keys: {','.join(sorted(keys))} -->\n", sorted(keys)


def main() -> None:
    store, site, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    text, keys = report(store, site, pd.Timestamp.now(tz="UTC"))
    out.write_text(text)
    print(text or "All sources healthy.")
    if gh := os.environ.get("GITHUB_OUTPUT"):
        with open(gh, "a") as f:
            f.write(f"problems={'true' if keys else 'false'}\nkeys={','.join(keys)}\n")


if __name__ == "__main__":
    main()
