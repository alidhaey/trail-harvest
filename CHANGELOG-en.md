# Changelog

What is new in each version. The detail of each change is in [docs/HISTORIAL-en.md](docs/HISTORIAL-en.md).
(Spanish version: [CHANGELOG.md](CHANGELOG.md).)

Versions are `0.x.y`: `x` goes up with a new feature or a change of the database
schema, and `y` when there are only fixes. Each one has a git tag (`v0.7.0`).

- **Going back** to a version with a lower schema needs a copy of the database
  from that time: the older code does not open a newer one.
- Tags `v0.1.0` to `v0.7.0` were added on 2026-12-31 to earlier commits, after
  passing each one's own tests. Their `pyproject.toml` still says `0.1.0`: the tag
  is what counts.

## 0.8.1 · 2027-01-01

- `backup` and `s3` do not copy a damaged chess file over the good one, and report it (B-024).

## 0.8.0 · 2026-12-31

Database schema: 4.

- It notifies if `consolidate` fails, if `config.toml` is not valid, if a saved game or activity does not match its website, or if someone changes a file in the bucket.
- The name and sport of an activity are updated if you change them on the website.
- `s3 --verify` downloads the copy and checks that it can be recovered.
- Notices remind you of `verify` (30 days) and `s3 --verify` (180 days).
- The data folder is created for its user only.
- `constraints.txt` pins the tested versions of the dependencies, and
  `scripts/check.sh` checks the code.
- Ten fixes from the audit (B-014 to B-023): activities uploaded late, more robust copies, links and chess.

## 0.7.0 · 2026-12-31

Database schema: 4.

- Notices when finished, by Telegram and email (`notify`), with an optional summary of what is new and the totals.
- Incremental replica of the data in an S3 bucket (`s3`), with a notice if it fails.
- An error in one type of health data does not stop the others.

## 0.6.0 · 2026-12-24

Database schema: 4.

- Garmin daily health data (`garmin-health`).
- The systemd timer also runs every day at 13:00.

## 0.5.0 · 2026-12-24

Database schema: 3.

- Backup (`backup`), data check (`verify`) and overall status (`status`).
- Getting-started guide for newcomers.
- Stricter Strava–Garmin links, and `consolidate` does not replace a PGN with one holding fewer games.

## 0.4.0 · 2026-12-14

Database schema: 3.

- FICS games, with GameBot as a fallback.
- `consolidate`: a single PGN with every game.
- GPL-3.0-or-later licence and documentation in English.

## 0.3.0 · 2026-12-13

Database schema: 3.

- Lichess and Chess.com games.
- Configuration file and `sync --all`.
- Garmin: the original GPX/TCX is extracted when there is no FIT. Strava: `relink`.

## 0.2.0 · 2026-12-12

Database schema: 2.

- Strava activities, linked to the Garmin ones to avoid duplicates.
- Automatic sync after boot with systemd.

## 0.1.0 · 2026-12-12

Database schema: 1.

- First version: Garmin Connect activities, with resumable downloads and adaptive pacing.
