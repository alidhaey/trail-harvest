# TODO

> English translation of [TODO.md](TODO.md). The Spanish version is the
> reference: if they differ, it is the one that is up to date.

What is still pending: open features, ideas and bugs, **in order of
priority**, with their detail and decisions.

- What the application does and where it is going, at a glance:
  [ROADMAP-en.md](ROADMAP-en.md).
- What is already closed, with date, branch and commit:
  [docs/HISTORIAL-en.md](docs/HISTORIAL-en.md).
- The current design: [docs/DESARROLLO.md](docs/DESARROLLO.md) (in Spanish).

## How this file is used

**Identifiers.** `F-NNN` for features and ideas and `B-NNN` for bugs. They
are numbered in order of creation and never reused.

**Statuses**

| Status | Meaning |
|---|---|
| `idea` | Proposed, no detail. |
| `refined` | With enough design to implement it. |
| `on hold` | Refined, but deliberately parked. |
| `in progress` | Being implemented (state the branch). |
| `implemented` | Closed: done. State date, branch and commit. |
| `split` | Closed: refined into new, more specific entries (`→ F-…`). |
| `discarded` | Closed: it will not be done. State the reason. |

**Rules**
- An idea being refined **is not edited until it becomes something else**:
  it is closed as `split` and new entries are created, with `Origin: F-…`.
- Open entries are **in order of priority**: the first one is the next.
  The user decides the order.
- When an entry is closed it is completed with date, branch and commit and
  moved, as it is, to the end of its section in
  [docs/HISTORIAL-en.md](docs/HISTORIAL-en.md) (and
  [docs/HISTORIAL.md](docs/HISTORIAL.md)); its status is updated in the
  roadmap. Nothing is deleted.
- A new entry is also added to the roadmap.
- Bugs are concrete: symptom, how to reproduce it, cause (if known) and,
  when closed, the fix.
- Branches: `feature/F-NNN-short-description` and
  `fix/B-NNN-short-description`. (The first entries were done directly on
  `main`, before this log existed.)

Template:

```markdown
### F-NNN · Title
- Status: idea · Created: YYYY-MM-DD · Origin: (F-… / conversation / bug…)
- Closed: YYYY-MM-DD · Branch: … · Commit: …      ← only when closing

Description, decisions, tasks (- [ ]).
```

---

## Features and ideas

### F-048 · Daily health data from Garmin (steps, heart rate, sleep…)
- Status: in progress (`feature/F-048-garmin-health`) · Created: 2026-12-24 · Origin: conversation

Fetch with the Personal API the daily data that are not activities: steps,
stress, daily summary, heart rate, sleep, Body Battery, HRV, SpO2, VO2 max,
fitness age, weight, hydration, food and heart rate zones.

Decided (2026-12-24):
- [x] Location: `<data-dir>/garmin/health/YYYY/MM/YYYY-MM-DD.json`, one file
      per day with Garmin's response as is for each type. Another brand
      would go in its own folder (`<source>/health/`).
- [x] Independent of the watch: every type is always requested; what it does
      not measure is recorded as "no data", not as an error. Unknown fields
      are kept and an empty response never replaces stored data.

Checked against the API (2026-12-24, read-only):
- **Garmin archives old heart rate samples**: with the API key they arrive
  (~700 per day, every 2 min) from about August 2026; before that, only the
  summary. They are not deleted: the mobile app shows them because it asks
  for them to be restored (`POST …/wellness/epoch/request/{date}`), a
  request the Personal API does not offer (404).
- Nor does it offer (404) the stress, respiration, movement or floors series.
- Steps and stress by range: 28 days work; one year gives HTTP 400.
- "No data" comes in several forms: 204, an empty list or `null` fields.

Tasks:
- [x] Index table by day and type (new migration), without health values.
- [x] Collector `garmin_health`, also in `sync --all`: newest to oldest; request the last few days again (late watch sync).
- [x] User-only permissions on `health/` (0700) and its files (0600).
- [x] `verify`, `backup` and `status` know the new files.
- [x] Archived detail: reloading the chart in the mobile app brings it back
      for 7 days and then it reaches the API; `--recheck` fetches it. Whole
      years are left for F-049.
- [ ] Download the history available through the API.
- [x] README and DESARROLLO: document the collector and schema v4; correct that the Personal API only documents activities.

### F-042 · Continuous integration (GitHub Actions)
- Status: idea · Created: 2026-12-23 · Origin: external technical review

pytest on the Python matrix allowed by `pyproject.toml`, Ruff (lint and
format), building and installing the wheel and a basic CLI test. Minimal
permissions, no secrets and no network to the providers. First, measure
the starting coverage (no imposed threshold). GitHub is a mirror updated by
hand (`origin` is the own server).

### F-039 · Evidence and confidence of cross-source links
- Status: idea · Created: 2026-12-23 · Origin: external technical review (B-008, B-009)

Today `activity_links` only stores `method`. Record with each link the
evidence used (start difference, durations, distance, type, candidates in
the window), the confidence level, the algorithm version and the reason for
the decision, so links can be audited and re-evaluated.
- [ ] Decide the storage: new columns in `activity_links` (migration v4,
      `ADD COLUMN` only; the `CHECK` on `method` requires rebuilding the
      table if methods are added) or a separate table.
- [x] Read-only audit of existing links, without modifying them: `verify`
      (F-040) recomputes them with the current rules (`link.rule_changed`).
- Data as of 2026-12-23: 868 links (546 `external_id`, 322 `start_time`),
  all with the Garmin activity `done`; 6 rely on the ±15 min window (pool
  swimming, same type and distance).

### F-022 · Make use of the Strava account ZIP export
- Status: idea · Created: 2026-12-12 · Origin: conversation (F-013)

There is a recent export of the account (`export_<athlete_id>.zip`,
2026-12-12, ~81 MB), stored outside the repo. F-013 is still **API only**
for syncing; the ZIP will be used later as a complement.
- [ ] Decide the use: one-off import of the original files (what the API
      does not provide: FIT/GPX/TCX as uploaded, above all the Polar ones
      and those recorded in Strava)? Verification of the API listing?
- [ ] Review the content (`activities.csv`, `activities/` folder with `.gz`
      files…) before designing anything.
- The number in the file name is the athlete ID: it is useful to check that
  `strava auth` authorises the right account.

### F-033 · Track of Garmin activities from the FIT (GPX/GeoJSON)
- Status: idea · Created: 2026-12-14 · Origin: F-018 · Phase: 2 · Depends on: F-036

First piece of phase 2 (files derived from what has already been
downloaded). Checked that the FIT files contain the track (`record` messages
with `position_lat`/`position_long`). Generate the track locally, without
requesting anything from Garmin, so that all activities have one in the
same format: Strava already generates `activity.gpx` from the streams and in
Garmin only the imported ones have `original.gpx`.

Per F-036, the track is written to the consolidation directory (not to the
activity's folder) and **is not recorded in the database**.
- [ ] Decide the format (GPX like Strava's `activity.gpx`, GeoJSON or
      both).

### F-034 · Unified activities (Garmin + Strava): one file per activity
- Status: idea · Created: 2026-12-14 · Origin: F-018 · Phase: 2 · Depends on: F-033, F-036

**One consolidated file per real activity** (decided 2026-12-14; unlike
chess, F-035, which is a single file), without duplicates across sources: an
activity that is in both Garmin and Strava (the F-014/F-025 links already
identify them) gives a single file, with its data and its normalised track.

Per F-036: a **separate process** from syncing, which only reads the
downloaded data (files and database) and writes to the consolidation
directory, without modifying anything `sync` leaves. With one file per
activity, F-036's default regeneration (only what changed) is
straightforward: only new or changed activities are rewritten.
- [x] Source that wins (2026-12-14): **always the origin source**, for data
      and track; the other one only fills in what the origin source lacks.
      In practice, the one `activity_links` marks as the original
      (`linked_source`, today always `garmin`). Data as of 2026-12-14: 866
      linked, all Strava → Garmin (865 with `origin = garmin`, 1 with
      unknown origin); 334 Strava-exclusive (332 `polar`, 2 `runtastic`),
      where Strava is the only source.
- [ ] Decide the file format (e.g. GeoJSON with the track and the data as
      properties, or GPX + JSON).
- [ ] File naming and layout (by date, by ID…) and which ID to use when the
      activity is in both sources.
- [ ] Relationship with F-033: is F-033's track a separate file or part of
      this per-activity file?

### F-044 · `backup` performance on slow destinations
- Status: idea · Created: 2026-12-23 · Origin: first real backup (F-041)

First real backup (2026-12-23) to a test USB drive (exFAT; the normal one
will be ext4): 4,305 originals in 17 min 49 s (~1 file/s: one `fsync` per
file and per directory). Afterwards, incremental: 4 min 55 s with a cold
cache and 17 s with a warm one; almost all of it is re-reading the mirror on
the USB (335 MB) to recompute its sha256.
- [ ] Compare with the destination by size and by the sha256 in
      `files/SHA256SUMS` (written by the backup itself), without re-reading
      the mirror; full verification of the medium as an explicit option
      (`--verify-mirror`) or with `sha256sum -c`.
- [ ] Group the `fsync` calls (e.g. one `syncfs` before publishing the
      snapshot) without losing the guarantee of no half-written files.
- [ ] Estimate the space with the destination's block size (on exFAT, with
      128 KB clusters, 335 MB took ~560 MB).
- Measure again once the USB is ext4.

### F-047 · New base URL of the Strava API
- Status: on hold · Created: 2026-12-24 · Origin: email from the Strava API Team

**Blocked: it cannot be done until Strava announces** that the new URL is
available. It will be `https://v3.api.strava.com`, in early 2027, with no
confirmed date (no longer 2027-01-04). The one announced in June,
`https://api-v3.strava.com`, is cancelled: do not use it. Until the
announcement, the current one stays: `https://www.strava.com/api/v3`.
- [ ] Wait for Strava's email with the availability date.
- [ ] Confirm what the email does not clarify: the exact path (whether it
      keeps `/api/v3`), how long the current URL will work and whether the
      OAuth ones change (`www.strava.com/oauth/…`, in `auth.py`).
- [ ] Test a request against the new URL and change `BASE_URL` in
      `trail_harvest/collectors/strava/client.py`.

### F-049 · Old health detail from the Garmin account export
- Status: idea · Created: 2026-12-24 · Origin: F-048

The API does not give heart rate samples older than about 5 months, and
reloading them in the mobile app goes day by day and has a limit. The full
Garmin account export (ZIP) could bring them all.
- [ ] Request the export and check whether it has daily heart rate and in
      what format.
- [ ] Decide how to store it next to `garmin/health/` without mixing it with
      the API responses.

## Bugs

_(None open.)_
