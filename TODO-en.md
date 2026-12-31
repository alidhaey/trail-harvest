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

### F-050 · Sync notifications (Telegram and email)
- Status: in progress · Created: 2026-12-26 · Origin: conversation · Branch: `feature/F-050-notificaciones`

Report the result when `sync` finishes. Decided (2026-12-26): only if there
is something new or a failure (configurable).
- [x] `notify telegram`, `notify email`, `notify test` and `[notify]` section.
- [x] Try it with a real bot: Telegram, 2026-12-29 (test message and `sync` notifications).
- [ ] Try it with a real email account.

### F-054 · Also notify the failures that go unnoticed today
- Status: idea · Created: 2026-12-31 · Origin: audit (R-08)

Today only `sync` and `s3` notify. If `consolidate` fails or refuses, or if
`config.toml` is not valid, it only stays in the log. Nor is it noticed if
trail-harvest stops running.
- [ ] Notify if `consolidate` fails.
- [ ] Notify if the configuration is not valid: it cannot depend on
      `config.toml`.
- [ ] Decide how to report that it has not run for days, and whether `verify`
      should run by itself now and then.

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

### F-055 · Data folder readable only by its user
- Status: idea · Created: 2026-12-31 · Origin: audit (R-11)

Health already uses `0600`, but tracks, the DB and logs depend on the `umask`:
with the usual one (022), other users of the computer can read them.
- [ ] Create the data folder with `0700`.
- [ ] Have `verify` check it, and decide what to do with existing folders.

### F-056 · Check the content of the S3 replica
- Status: idea · Created: 2026-12-31 · Origin: audit (R-14)

The replica trusts `index.json` and the size: it does not see an object
changed from outside with the same size.
- [ ] An optional `s3 --verify` that compares the sha256 stored by S3.

### F-057 · Reproducible installation and published versions
- Status: idea · Created: 2026-12-31 · Origin: audit (R-15)

Dependencies only have a minimum version and there are no tags or releases.
The CI part is in F-042.
- [ ] A file with the tested versions of the dependencies.
- [ ] One tag per version.
- [ ] A local script with tests, linter and types, whether or not F-042 uses
      it later.

## Bugs

### B-014 · The incremental listing misses old activities uploaded late
- Status: in progress · Created: 2026-12-31 · Origin: audit (R-04) · Branch: `fix/B-014-actividades-subidas-tarde`

- Symptom: an activity older than the last known one is not downloaded, and
  nothing says so.
- How to reproduce it: sync; then upload an older activity to Garmin or Strava
  (a watch that syncs late, an import) → `sync` finds 0 new ones. `sync
  --full` does bring it.
- Cause: without `--full`, both the Garmin and the Strava listing stop at the
  first known activity.
- [x] Always list again the 30 days before the last known activity (decided
      2026-12-31).
- [ ] Decide whether a periodic `--full` is also worthwhile, for older ones.
- [x] Explain it in the README.
- [ ] Merge into `main`.

### B-015 · The copied DB may refer to files that are not in the copy
- Status: refined · Created: 2026-12-31 · Origin: audit (R-02)

- Symptom: `backup` and `s3` exit with code 0, but their DB records a file
  that was not copied. The next copy fixes it.
- How to reproduce it: have `sync` record a file between the plan and the DB
  snapshot.
- Cause: the file plan is made before the snapshot, and `sync` shares no lock
  with the copies.
- [ ] Take the snapshot first, read the sha256 from it and then make the plan.

### B-016 · `backup` and `s3` do not report a missing recorded original
- Status: refined · Created: 2026-12-31 · Origin: audit (R-03)

- Symptom: a file the DB considers downloaded is missing on disk and the copy
  exits with code 0. `verify` does detect it, but does not run by itself.
- How to reproduce it: delete a recorded original → `backup` or `s3`.
- Cause: the plan walks the disk and does not compare it with the list of
  recorded files.
- [ ] Name the missing ones and exit with code 1, saying whether the copy
      already has them.

### B-017 · A bad Chess.com response replaces the good monthly file
- Status: refined · Created: 2026-12-31 · Origin: audit (R-06)

- Symptom: the raw file of the month ends up unreadable or empty. The games
  are still in the DB. If the month comes back empty, the code is 0.
- How to reproduce it: an already downloaded month that answers HTTP 200 with
  HTML, or with `{"games":[]}`.
- Cause: `_store` writes the response without checking that it can be read and
  loses no games.
- [ ] Do not replace the file if the response is unreadable or lacks games it
      already had; code 1.

### B-018 · Strava is taken as a Garmin duplicate without comparing the sport
- Status: refined · Created: 2026-12-31 · Origin: audit (R-05)

- Symptom: two different activities that start at the same time are linked,
  and the Strava one is not downloaded. No real case is known.
- How to reproduce it: a run in Garmin and a ride in Strava, with starts less
  than 2 s apart, or 60 s if the duration is similar or unknown.
- Cause: only the ±15 min window requires the same sport (B-008).
- [ ] Do not link by time if both sports are known and belong to different
      families.
- [ ] First review the 322 existing links by time. Related to F-039.

### B-019 · `s3` uploads the DB even if a local file could not be read
- Status: refined · Created: 2026-12-31 · Origin: audit (R-09)

- Symptom: the DB in the bucket refers to a file that is not there. The code
  is 1 and it is notified.
- How to reproduce it: a read error on an original that is not yet in the
  bucket.
- Cause: a local `OSError` does not stop the replica, unlike an S3 error; it
  contradicts the guarantee written in `s3.py`.
- [ ] Do not upload the DB if it refers to something missing from the bucket.

### B-020 · A full disk can leave the `backup` mirror without a file
- Status: refined · Created: 2026-12-31 · Origin: audit (R-07)

- Symptom: a file is missing from `files/` and `sha256sum -c` fails. The
  previous version is in `versions/` and the next copy fixes it.
- How to reproduce it: have the disk fill up while replacing a file that has
  changed.
- Cause: the previous version is moved before the new one is written; the
  README says a full disk leaves nothing half done.
- [ ] Write the new file first, or put the previous one back if it fails.

### B-021 · An old health day with no answer is never requested again
- Status: refined · Created: 2026-12-31 · Origin: audit (R-10)

- Symptom: a value stays as `no_data` or `unavailable` even if Garmin has it.
  `--recheck` solves it; what is already stored is protected.
- How to reproduce it: have Garmin answer empty or 403 for an old day, and
  answer correctly later.
- Cause: settled days are not reviewed, whatever the reason the value is
  missing.
- [ ] Request the `unavailable` ones again; decide how often to review the
      `no_data` ones.

### B-022 · FICS: the file and the DB may have different moves
- Status: refined · Created: 2026-12-31 · Origin: audit (R-12)

- Symptom: the monthly PGN has the new version of a game and the DB, the
  previous one. `verify` does not see it.
- How to reproduce it: have ficsgames.org return the same game with other
  moves.
- Cause: `merge_pgn` replaces by identifier and the DB ignores known games;
  `verify` only compares identifiers.
- [ ] Decide which version prevails.
- [ ] Have `verify` compare the content too.

### B-023 · Two collectors at once cannot create or migrate the DB
- Status: refined · Created: 2026-12-31 · Origin: audit (R-13)

- Symptom: one fails with "table activities already exists". No data is
  damaged, and `sync --all` is not affected because it runs in order.
- How to reproduce it: launch two collectors by hand on a new DB or one with
  an earlier schema.
- Cause: each collector has its own lock, and `migrate` reads the version
  before opening the transaction.
- [ ] Open with `BEGIN IMMEDIATE` and read the version again inside.
