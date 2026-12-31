# Roadmap

> English translation of [ROADMAP.md](ROADMAP.md). The Spanish version is
> the reference: if they differ, it is the one that is up to date.

What trail-harvest does and will do, at a glance. The detail of each entry
is in [TODO-en.md](TODO-en.md) (what is pending, in order of priority) and
in [docs/HISTORIAL-en.md](docs/HISTORIAL-en.md) (what is closed, with date,
branch and commit). How to use each command: [README-en.md](README-en.md).

**Goal:** keep locally, and for good, a copy of what is in the original
sources (sports activities and chess games), with an SQLite database that
another application can read, and generate consolidated files from it
without ever touching the downloaded data.

Statuses: **done** · **pending** (with its position in the TODO) ·
**discarded**.

## Next steps

Order of [TODO-en.md](TODO-en.md); the user decides it.

First, the open bugs, in the order of the TODO: B-023. Then:

1. F-054 · Also notify the failures that go unnoticed today.
2. F-042 · Continuous integration (GitHub Actions).
3. F-039 · Evidence and confidence of cross-source links (needs a decision
   on a v4 migration).
4. F-022 · Make use of the Strava account ZIP export.
5. F-033 · Track of Garmin activities from the FIT.
6. F-034 · Unified activities (Garmin + Strava).
7. F-044 · `backup` performance on slow destinations.
8. F-047 · New base URL of the Strava API (on hold: it cannot be done until
   Strava announces that it is available).
9. F-049 · Old health detail from the Garmin account export.
10. F-055 · Data folder readable only by its user.
11. F-056 · Check the content of the S3 replica.
12. F-057 · Reproducible installation and published versions.

## Collection (phase 1)

| Capability | Status | Entries |
|---|---|---|
| Garmin Connect: activities with their original (FIT, or GPX/TCX if imported that way) and summary | done | F-001, F-020 |
| Garmin: authentication with the Personal API key; GPX/TCX check | done | F-002, F-016 |
| Garmin: daily health data (steps, heart rate, sleep…) | done | F-048, B-011, B-012 |
| Garmin: old health detail from the account export | pending (9) | F-049 |
| Strava (API v3): only what is not already in Garmin is downloaded | done | F-013 |
| Lichess, Chess.com | done | F-009, F-010, F-011 |
| FICS: ficsgames.org with move times, and GameBot if the website does not respond | done | F-031, F-032 |
| Strava: new API base URL | pending (8), waiting for Strava's announcement | F-047 |
| Adaptive pacing, respecting each provider's limits | done | F-004 |
| Strava ZIP export: originals the API does not provide | pending (4) | F-022 |
| Polar, Runtastic (adidas Running) | discarded: no account any more / service shut down | F-015, F-021 |
| Tune the pacing with real data | discarded: there were no blocks | F-017 |
| Several accounts per platform | discarded: personal system (the layout would already allow it) | F-027 |
| The incremental listing misses old activities uploaded late | done | B-014 |
| A bad Chess.com response replaces the good monthly file | done | B-017 |
| An old health day with no answer is never requested again | done | B-021 |
| FICS: the file and the DB may have different moves | done | B-022 |

## Links and duplicates

| Capability | Status | Entries |
|---|---|---|
| Strava → Garmin links (`activity_links`): an activity is not downloaded twice | done | F-014, F-024, B-008, B-009 |
| `relink`: link already downloaded exclusives when their Garmin original arrives | done | F-025 |
| Evidence and confidence of each link, to audit and re-evaluate them | pending (3) | F-039 |
| Duplicates within a single source | discarded: none in the real data | F-028 |
| Strava is taken as a Garmin duplicate without comparing the sport | done | B-018 |

## Consolidation (phase 2: derived files, without touching the downloads)

| Capability | Status | Entries |
|---|---|---|
| Common base: a separate process that only reads the database and the downloads | done | F-036 |
| `chess.pgn`: every game in a single PGN, protected against an empty database | done | F-035, B-010 |
| GPX/GeoJSON track of Garmin activities from the FIT | pending (5) | F-033 |
| Unified activities (Garmin + Strava): one file per real activity | pending (6) | F-034 |

## Data protection

| Capability | Status | Entries |
|---|---|---|
| `backup`: validated database snapshot and incremental mirror of the originals | done | F-041 |
| `verify`: integrity of the database, files, links, orphans and chess (read-only) | done | F-040 |
| `s3`: incremental replica in an S3 bucket | done | F-051 |
| `s3` does not replace the replica's DB with one holding less data | done | B-013 |
| Faster `backup` on slow destinations (USB, network) | pending (7) | F-044 |
| The copied DB may refer to files that are not in the copy | done | B-015 |
| `backup` and `s3` do not report a missing recorded original | done | B-016 |
| `s3` uploads the DB even if a local file could not be read | done | B-019 |
| A full disk can leave the `backup` mirror without a file | done | B-020 |
| Data folder readable only by its user | pending (10) | F-055 |
| Check the content of the S3 replica | pending (11) | F-056 |

## Operation

| Capability | Status | Entries |
|---|---|---|
| Common base of the collectors (lock, `sync_runs`, dry-run, exit codes) | done | F-006 |
| Configuration file and `sync --all`, with the news per source | done | F-007, F-026, F-038 |
| Automatic run at boot (systemd user timer) | done | F-023 |
| `status`: global status, fast and read-only | done | F-043 |
| `sync` notifications by Telegram and email | in progress | F-050 |
| Summary of what is new and of the totals in the notifications | done | F-052 |
| Notification when the S3 replica fails | done | F-053 |
| Notification when stored data does not match what the website says | in progress | F-058 |
| Continuous integration (tests and lint on every push) | pending (2) | F-042 |
| Portable lock (Windows) | discarded: Linux (and macOS) is the target | F-019 |
| Also notify the failures that go unnoticed today | pending (1) | F-054 |
| Two collectors at once cannot create or migrate the DB | pending (bug) | B-023 |

## Project

| Capability | Status | Entries |
|---|---|---|
| Documentation by scenario (README) and for development (DESARROLLO) | done | F-003 |
| GPLv3 licence | done | F-037 |
| Separate roadmap, TODO and history | done | F-045 |
| Getting started guide for anyone new to the application | done | F-046 |
| Rename the project | discarded: the name is part of the data contract | F-008 |
| Reproducible installation and published versions | pending (12) | F-057 |

The `split` entries (F-005, F-007, F-012, F-014, F-018, F-024, F-029,
F-030) were refined into others: their successors appear above and the
breakdown is in the history.
