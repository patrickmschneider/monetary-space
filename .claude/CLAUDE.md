# monetary-space — UK Monetary Policy Dashboard

Static, single-screen dashboard answering: is UK policy tight enough for the inflation pressure?
Full spec: `docs/SPEC.md` (authoritative; `original_prompt.md` is the untouched original).

## Architecture
Python build script: fetch → store (dated Parquet vintages on `data` branch) → score (pure functions) → render (one self-contained HTML, Observable Plot inline). GitHub Actions builds on a schedule; GitHub Pages hosts. No server.

- `config/<country>/` (indicators, weights, nairu, rstar, charts, country.yaml) — every parameter and every country-specific word lives here, never in code
- `manual/<country>/` — hand-maintained CSVs (r* table, MPR projections, u*, MPC dates/votes, fiscal events); `analysis/results/<country>/` — estimates
- Country editions (Fiscal Space pattern): UK at the site root, others at `au/`, `us/`; one build per edition; store on the `data` branch under `<country>/`
- `src/monetary_space/` — `fetch/` (one module per source), `store`, `score`, `render`
- `tests/` — unit tests on fixtures; golden test for all nine verdict cells

## Conventions
- Hard cap of 15 scored indicators (raised from 14 by the owner, 2026-11-25, for UK fiscal stance). Positive z always means inflationary.
- Every on-screen number must be reproducible by hand from its tooltip (x, b, σ, s, z, date, source).
- A failed source keeps its last good value, marked stale; the build still completes.
- Colour = inflationary (orange) / disinflationary (blue) / neutral (grey) only. Never colour Stance. No red/green.
- Manual values pre-filled by Claude are marked `# confirm` with a cited source until the team reviews them.
- Secrets: `FRED_API_KEY` as a repo secret and in local `.env` (gitignored). Never commit or echo it.

## Automation
MPC calendar, decisions (vote, Bank Rate) and MPR central-projection CPI (1y/2y ahead) are scraped from bankofengland.co.uk (src/monetary_space/fetch/mpc.py) on every build and written to manual/*.csv by the weekly estimate job. Manual only: Känzig shock vintage, manual/rstar.csv.
A decision announced before the policy-rate series catches up is applied on the announcement day (stance.add_announced_decision; the Fed's change takes effect the next day).
Alerts (2026-12-10, owner: "this needs to happen automatically"): every build runs scripts/health.py and keeps one GitHub issue "Data sources need attention" open while a series has failed for ≥24h, a release is >3 days overdue, or the build reports a problem; closed automatically when healthy. Prefer fetchers that find a download link on the source's landing page over hard-coded file URLs (BIE does).

## Look and feel
Match the Fiscal Space dashboard (../fiscal-space, editorial layer at the end of src/styles.css): #faf9f5 background, teal ink #153f46, Georgia serif wordmark only, uppercase teal eyebrows, sans lead sentence, headline strip between a 2px ink rule and 1px rules (no card boxes), numbered story sections, collapsible source lines. Teal is chrome only; data colour is copper (inflationary) / blue (disinflationary) / grey. Light and dark themes (fiscal-space has light only).

## Status
- Repo: github.com/patrickmschneider/monetary-space (public). Push over SSH (no gh CLI in use).
- Phase 1 (repo, workflow, Pages; config, fetchers, store, scoring for blocks A & B; plain score page) — built 2026-09-24
- Run locally: `pip install -e ".[test]"`, `pytest -q`, `python -m monetary_space build [--no-fetch]`
- ONS: old api.ons.gov.uk is retired; use www.ons.gov.uk{uri}/data. LFS/vacancy series are labelled by middle month; the parser re-stamps them on the end month.
- Latest MPR is July 2026 (BoE now publishes Feb/Apr/Jul/Nov). Apr 2026 MPR had scenarios only (Scenario B used). u* not stated since Feb 2026 (4.75).
- u* is estimated with a multivariate filter (u = u* + AR(2) gap; wage Phillips curve on the gap; config/nairu.yaml), not taken from the MPR; u* ≈ 4.9% in 2026Q2, ±0.5pp. A Phillips-curve-only version put u* above u for all of 2016–26, which the user rejected as unbelievable. Sensitivity table in README.
- Open for team: σ from full pre-2020 samples is large for services CPI (from 1989); config σ for payrolls, DMP, Agents marked confirm; IAS provider switched Ipsos→Savanta in 2026.
- Phase 2 (blocks C and D, verdict, policy path chart) — built 2026-09-24. r* (user wants it modelled, not team-set) is now a suite (analysis/rstar_suite.py, 2026-09-29, after a literature review): trend-cycle (DGGT-style) 0.40 + MaPS 0.35 + repaired HLW 0.25 (auto-excluded: IS slope at bound for the UK). Headline 1.0% real. The old single HLW gave −0.8% (artefact).
- Stance definition (owner, 2026-09-29): neutral = the rate at which policy neither stimulates nor restrains. Stance = Bank Rate (not the spec's 2y OIS) minus year-ahead expected inflation (MPR cpi_1y) vs r*; nominal neutral estimates converted with the same deflator (real gap = nominal gap). Owner's prior: policy is not strongly contractionary. Don't tune methods toward priors; present definitional choices instead. Gas = ONS SAP from 2018 (config σ); OECD euro-area CLI discontinued, DEU/FRA/ITA/ESP + USA weighted.
- Restructured 2026-09-29 (user request) around the Phillips curve: blocks E (expectations), D (demand), S (supply), C (cost-push) + P (policy stance). Two pressure weightings (config from literature review; estimated from UK Bernanke–Blanchard at the 2–3y horizon), cost-push state multiplier from state-dependent LPs. Analysis scripts in analysis/, re-estimated weekly (estimate.yml); results committed in analysis/results/. User wants to compare the two weightings and the two demand/supply splits before choosing.
- Data freshness (2026-10-26, user request): release date = first build that fetched the period, from fetch_log.csv (releases.py). User wants it called "released", not "first seen", and no New badges taking space: releases in the last 7 days (config) get a bold teal date instead. Release log drawer on the Overview (first Phase 3 item; MPR projection and consensus columns not yet). Daily market series never highlighted.
- Block scores (owner, 2026-10-27, after Australia read "room to ease" with large positive and small negative z): E, D, S = mean of z; C = sum of z ÷ pre-2020 SD of the sum (block_aggregation in weights.yaml), with fuel-free import prices everywhere. Verdict strip flags borderline verdicts (within 0.1 of ±0.5 pressure, 0.1pp of a neutral-zone edge) and names the alternative.
- Phases 3–4 — see `docs/SPEC.md` §8
- Freshness (owner, 2026-11-25: releases should reach the page as close to instantly as possible): release poll every 15 min in each edition's weekday release window, deploying only on change (scripts/gate.py RELEASE_WINDOWS; build --fetch). AU series that the RBA republishes from the ABS read the ABS Data API first (`abs:` key; RBA tables lag a day). AU monthly CPI is ABS flow CPI (v2) 3.10001.10.50.M — the old CPI_M flow stopped at Sep 2025. Quarterly CPI/trimmed mean have no ABS v2 equivalent, still RBA G1. UK ABMI from pn2 (qna lags a quarter). First-seen keeps the run time (tooltip).
- Fiscal (owner, 2026-11-25): Demand includes fiscal stance; the deficit chart (headline solid, primary dashed) is a headline chart in every edition. First built on the OBR CAPD (UK) and IMF CAPB (AU/US); the user then asked for raw deficits, primary where possible but never at the cost of timeliness, and the most up-to-date figures in every edition. UK = primary deficit, 12-month sum of ONS public sector finances (PSNB ex J5II, sign flipped, less CG net interest NMFX from 1997-04) over nominal GDP YBHA/pn2; mean 1998–2019. AU = general government primary deficit, 4-quarter sum, ABS 5206.0 tables 17+3 (xlsx from the latest-release page; capital transfers missing). US = federal headline deficit, 12-month sum, MTS via FRED MTSDS133FMS; primary only charted (MTS net interest starts 2015; CBO blocks scripts). All in fetch/fiscal.py. Headline/primary deficits have the wrong sign in downturns (rise automatically) — known and accepted.
- Australia + US editions (user request 2026-10-26): plan in `docs/PLAN_countries.md` (decisions in §7: score against what each central bank targets — Fed 2% PCE, RBA 2.5% CPI midpoint; stance deflator = central bank's own year-ahead forecast; AU r* survey = market economists; policy path from government-bond forwards; indicators may differ by country, energy chosen per country). Phase 0 (country layer, UK unchanged) built 2026-10-26. US edition built and published 2026-10-26 (UK · US pill switch): FRED (keyless CSV fallback), fetch/fed.py (FOMC calendar/statements/SEP, GSW curves, NY Fed SME, Atlanta BIE), US r* suite 0.75% (analysis/rstar_suite.py --country us). US u* filter not identified (flat wage PC) — disabled; owner chose the FOMC longer-run median (SEP) as the US u* unless a better-identified estimate is found. Still to do for US: BB weights, cost-push LPs, decompositions. Australian edition built 2026-10-26, published 2026-10-27 (switch UK · AUS · US): fetch/rba.py (tables, Board decisions/votes, SMP forecasts, F17 forwards), fetch/abs.py, fetch/aemo.py (NEM history in analysis/results/au/nem_monthly.csv via analysis/nem_history.py); u* filter identified (4.5%); r* suite 1.25% with the RBA survey of market economists (table J1 star variables) as the survey estimator.
