# trail-harvest

> English translation of [README.md](README.md). The Spanish version is the
> reference: if they differ, it is the one that is up to date.

A collection of Python collectors that bring **my own** activity data to
local storage from platforms such as Garmin Connect and Strava, together with
my chess games (Lichess, Chess.com and FICS).

The data is stored in a folder (`--data-dir`) with a SQLite index. The format
of that folder and of the database is **stable and documented** below,
because another app (in a separate repo) reads it.

> **First time?** Start with the [getting started guide](docs/GUIA-en.md):
> what trail-harvest does, how to set it up and which cases it covers,
> without going through every option.

Available collectors:

| Collector | Command |
|---|---|
| Garmin Connect: activities | `python -m trail_harvest.collectors.garmin` (and `extract-originals`, [local maintenance](#scenario-4-extract-the-original-from-already-downloaded-zips-extract-originals)) |
| Strava: activities (API v3) | `python -m trail_harvest.collectors.strava` (and `relink`, [local maintenance](#scenario-4-link-already-downloaded-exclusive-activities-relink)) |
| Lichess: chess games | `python -m trail_harvest.collectors.lichess` |
| Chess.com: chess games | `python -m trail_harvest.collectors.chesscom` |
| FICS: chess games (ficsgames.org) | `python -m trail_harvest.collectors.fics` |
| All of them in a row, with a configuration file | `python -m trail_harvest sync --all` ([see](#all-at-once-sync---all)) |
| Consolidated files (single chess PGN), without touching the downloaded data | `python -m trail_harvest consolidate` ([see](#consolidation-consolidate)) |
| Backup: database and originals | `python -m trail_harvest backup` ([see](#backup-backup)) |
| Replica of the data in an S3 bucket | `python -m trail_harvest s3` ([see](#s3-replica-s3)) |
| Set up and test Telegram or email notifications | `python -m trail_harvest notify` ([see](#notifications-notify)) |
| Check the integrity of the database and the downloads (read-only) | `python -m trail_harvest verify` ([see](#verification-verify)) |
| Global status: sources, last runs, backup, space (read-only) | `python -m trail_harvest status` ([see](#status-status)) |

What the application does and will do: [ROADMAP-en.md](ROADMAP-en.md).
What is pending, in order of priority: [TODO-en.md](TODO-en.md); what is
already closed, with date, branch and commit:
[docs/HISTORIAL-en.md](docs/HISTORIAL-en.md). (Spanish versions:
[ROADMAP.md](ROADMAP.md), [TODO.md](TODO.md),
[docs/HISTORIAL.md](docs/HISTORIAL.md).) What is new in each version:
[CHANGELOG-en.md](CHANGELOG-en.md).

---

## Installation

Requirements: Python 3.12 or later, Linux or macOS (the lock uses `fcntl`).

```bash
git clone <repo> trail-harvest && cd trail-harvest
python3 -m venv .venv
.venv/bin/pip install -c constraints.txt -e '.[dev]'
```

> On Debian/Ubuntu without `python3-venv`, you can create the venv without pip and use the system pip:
> `python3 -m venv --without-pip .venv && pip --python .venv/bin/python install -c constraints.txt -e '.[dev]'`

Dependencies: `garminconnect` (0.3.x series, ≥ 0.3.22), `curl_cffi` and
`requests` (already installed by `garminconnect`). Nothing else, except `boto3`
if you use the [S3 replica](#s3-replica-s3) (`pip install -c constraints.txt -e '.[s3]'`).

Tests (no network: the Garmin, Strava, Lichess, Chess.com and FICS clients are replaced with fakes):

```bash
.venv/bin/python -m pytest
```

---

## Garmin Connect

### 1. Authentication

There are two ways. If you have an API key, that is the recommended one.

#### Option A: Garmin Connect Personal API key (recommended)

Garmin lets each user generate a key to read **their own data**
([documentation](https://developer.garmin.com/gc-developer-program/personal/personal-api/)).

1. Create it at <https://connect.garmin.com/app/settings/personalApiToken>.
   Choose when it expires (30 days, 90, 180 or 1 year). It is shown only once.
2. Save it:

   ```bash
   .venv/bin/python -m trail_harvest.collectors.garmin api-key
   ```

   It asks for the key without echoing it, checks that Garmin accepts it and
   saves it to `~/.config/garmin/connect-personal-api-key` with `0600`
   permissions. It is the same file used by Garmin's official CLI
   (`gc-personal`), so it is shared. Without a terminal, it reads it from
   standard input: `pass show garmin-api | ... api-key`.

   You can also use the `GARMIN_PERSONAL_API_KEY` variable, which takes
   precedence over the file, or another file with `--api-key-file`. The key
   is **never** passed as an argument.

How it works: the key is exchanged for a token that lasts 24 h. That token is
stored in `<tokens-dir>/personal_api_token.json` (`0600`); the cache only
stores a hash of the key, never the key itself. Each run reuses the token and
requests a new one when less than 1 h is left. If Garmin rejects the key
(because it has expired or you deleted it), `sync` exits with code 3.

Personal API limitations:
- For activities it only documents downloading the **original file**
  (zip/FIT), the list and the detail (it also gives the
  [daily health data](#daily-health-data-garmin_health)). **`gpx` and `tcx` are not available**: the Garmin
  Connect export routes return 404 even for activities with GPS (verified on
  2026-12-13, F-016). If requested, they are recorded as `unavailable` and
  the activity does not fail, but it costs one request per activity and
  format. The full track is in the FIT (and in `original.gpx` for imported
  activities). `json` (detail) does work.
- Garmin does not publish usage limits: the same adaptive pace as with login
  is applied.

#### Option B: login with email and password

```bash
.venv/bin/python -m trail_harvest.collectors.garmin login
```

- It asks for email, password and, if the account has MFA, the code. It also
  reads `GARMIN_EMAIL` and `GARMIN_PASSWORD` from the environment if they
  exist. They are **never** passed as arguments.
- Tokens are stored in `~/.garminconnect/garmin_tokens.json`, with `0600`
  permissions inside a `0700` directory. This can be changed with
  `--tokens-dir`.
- It is the **only** command that logs in with credentials. `sync` only uses
  the stored tokens, which refresh themselves and are saved back to disk.
  This way an automatic run never makes repeated logins that could get the
  account blocked by Garmin.
- If there is already a valid session, it does nothing. To redo it:
  `login --force`.
- Old `garth` tokens (`oauth1_token.json`/`oauth2_token.json`) no longer work
  with garminconnect ≥ 0.3: you need to log in again.

#### Which method `sync` uses

`--auth auto` (the default) uses the API key if it finds one (in the
environment variable or in the file) and, otherwise, the `login` tokens. It
can be forced with `--auth api-key` or `--auth login`. The method used is
shown on the console and saved in `sync_runs.args_json`.

### 2. Usage guide by scenario

The examples use two shell variables to shorten the commands:

```bash
cd ~/repositorios/trail-harvest
TH=".venv/bin/python -m trail_harvest.collectors.garmin"
DATA=~/datos/trail-harvest          # your --data-dir (created if it does not exist)
```

All scenarios use the same command, `sync`; only the options change. The
order in which you run them does not matter, because the state is stored in
the database: nothing is downloaded twice and any run can be interrupted and
restarted.

#### Scenario 1: first use (check that it works)

Goal: check authentication, see what is there and download a couple of
activities without starting the full load yet.

```bash
# 1. Save the key (first time only; or `$TH login` if you use email/password)
$TH api-key

# 2. See what it would do, without writing anything. --since narrows it down so it is fast
$TH sync --data-dir $DATA --since 2026-12-01 --dry-run

# 3. Real download of 2 activities, with detailed log
$TH sync --data-dir $DATA --since 2026-12-01 --limit 2 -v

# 4. Check the result
ls -R $DATA/garmin/activities | head -30
```

What you should see:
- In step 2, `Autenticación: clave de la Personal API` and the list of
  activities (id, date, type, name). The dry-run **does not download or
  write anything**: no files, no database, no log. It only makes the listing
  calls.
- In step 3, for each activity, `✓ original_zip, original_fit`
  (`summary.json` is always written and is not shown in the list). With the
  Personal API key do not request `--formats gpx` or `tcx`: they always come
  out as `no disponible` (see *Personal API limitations*).
- Exit code 0 (`echo $?`). If it is 3, check the key. If it is 75, Garmin is
  rate-limiting you: wait a while.

#### Scenario 2: full sync (fetch the whole history)

There are two ways. Pick one depending on whether you prefer to finish as
soon as possible or not to notice anything.

**a) All at once**: one long run that lists the history and downloads all of
it:

```bash
nohup $TH sync --data-dir $DATA --full > ~/trail-harvest-sync.out 2>&1 &
tail -f $DATA/logs/garmin-$(date +%F).log      # follow progress
```

- With the default pace (2–6 s between activities and 1–3 min every 50) you
  get **about 350–400 activities per hour**: 1,000 activities take about
  3 h. If Garmin starts blocking, the script slows down by itself (see
  *Adaptive pace*) and it will take longer. The final summary gives an
  estimate of what is left.
- `nohup` (or running it inside `tmux`/`screen`) keeps it from being cut off
  when you close the terminal.
- If Garmin blocks, you do not need to do anything: it takes cooldown pauses
  and continues more slowly. It only stops (code 75) if the block persists
  after 3 cooldowns in a row.
- If it is interrupted (Ctrl+C, a shutdown, `kill`, code 75), **run the same
  command again**. The listing continues from the saved position, the
  download continues with what is pending and the pace starts where it left
  off.

**b) Gradual**: list first and download little by little, by hand or with the systemd timer:

```bash
# List the whole history and queue it, without downloading (a few minutes)
$TH sync --data-dir $DATA --full --limit 0

# Download in batches; repeat (or leave it to the systemd timer)
$TH sync --data-dir $DATA --limit 10
```

In both cases, when the listing finishes you will see `Histórico listado por
completo.` From then on `--full` is no longer needed.

#### Scenario 3: later runs (see what is left and fetch it)

**See what is pending** (writes nothing):

```bash
$TH sync --data-dir $DATA --dry-run
```

It shows the new activities in Garmin since last time and those pending from
previous runs (`pending`, or `error` with attempts left, marked as
`[error xN]`), and how many would be synced.

For the details, query the database:

```bash
# Count by status
sqlite3 $DATA/trail-harvest.db "SELECT status, COUNT(*) FROM activities WHERE source = 'garmin' GROUP BY status;"

# Activities with errors and why
sqlite3 $DATA/trail-harvest.db "SELECT activity_id, start_time_local, attempts, error_msg
  FROM activities WHERE source = 'garmin' AND status = 'error' ORDER BY start_time_utc DESC;"

# Latest runs
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, downloaded, failed,
  pending_remaining, stopped_reason FROM sync_runs WHERE source = 'garmin' ORDER BY id DESC LIMIT 5;"
```

**Fetch everything pending**: `sync` without `--limit` fetches what is new
and empties the whole queue:

```bash
$TH sync --data-dir $DATA
```

In incremental mode (without `--full`), the listing goes back to 30 days
before the last known activity, so it is fast and also finds the ones that
were uploaded late. An upload with a longer delay, such as an old import,
needs `--full`. If there is a half-finished backfill, it tells you so that you
continue it with `--full`.

**Make it automatic**: a systemd timer launches it 5 minutes after the PC
boots: first Garmin, then Strava and then Lichess. See
[Automatic runs (systemd)](#automatic-runs-systemd).

Each day's log is in `$DATA/logs/`. If a run starts while another is still
going, it exits immediately with code 4 without touching anything.

**Errors that are no longer retried.** An activity that fails 5 times is no
longer retried. Once you have fixed the cause, you can put it back in the
queue (with no `sync` running):

```bash
sqlite3 $DATA/trail-harvest.db "UPDATE activities SET status = 'pending', attempts = 0
  WHERE source = 'garmin' AND status = 'error';"
```

**Expired key.** The Personal API key lasts at most one year, and Garmin
sends an email a week before. When it expires, `sync` exits with code 3:
create another key and run `$TH api-key` again.

#### Scenario 4: extract the original from already-downloaded zips (`extract-originals`)

The `original.zip` of an activity imported into Garmin (e.g. a Runtastic
recording) does not contain a FIT but a single `<id>_ACTIVITY.gpx` (or
`.tcx`). Since F-020, `sync` extracts it as `original.gpx` / `original.tcx`,
just like `original.fit`. For activities downloaded **before** that, which
only have the zip, there is a maintenance step that works **locally**,
without requesting anything from Garmin and without needing authentication:

```bash
# 1. See what it would do (writes nothing: no files, no database, no log)
$TH extract-originals --data-dir $DATA --dry-run

# 2. Back up the database just in case, and do the real extraction
cp $DATA/trail-harvest.db $DATA/trail-harvest.db.bak-$(date +%F)
$TH extract-originals --data-dir $DATA
```

- It goes through the `done` Garmin activities that have `original.zip` and
  no extracted original (`original_fit`, `original_gpx` or `original_tcx`).
  If the zip contains a single `.fit`, `.gpx` or `.tcx`, it saves it next to
  the zip and records it in `files`; if it contains several files, it leaves
  it as a zip only.
- Before using each zip it checks that its hash matches the one in `files`.
  A zip that is missing or does not match counts as failed (code 1) and it
  moves on to the others.
- **It can be repeated with no side effects**: the second time it finds
  nothing to extract. It does not change the status, the attempts or the
  other rows in `files`.
- It uses the same lock as the Garmin `sync`: if a `sync` is running, it
  exits with code 4. Without a database in `--data-dir`, code 2.
- The summary says how many it extracted, how many zips do not have a single
  original and how many failed. The log goes to that day's Garmin log.

### `sync` options

| Option | Default | Description |
|---|---|---|
| `--data-dir PATH` | *(required)* | Root folder for files, database and logs. Created if it does not exist. |
| `--dry-run` | | Report only (see above). |
| `--limit N` | no limit | Maximum number of activities to download. `0` = list only. |
| `--since YYYY-MM-DD` | | From this local date, inclusive. |
| `--until YYYY-MM-DD` | | Up to this local date, inclusive. |
| `--full` | | Go through the whole history, not just up to 30 days before the last known activity. |
| `--min-delay` / `--max-delay` | 2 / 6 s | Random pause between activities (base pace). |
| `--batch-size N` | 50 | Activities per batch. |
| `--batch-pause-min` / `--batch-pause-max` | 60 / 180 s | Long random pause after each batch (base pace). |
| `--max-cooldowns N` | 3 | If Garmin keeps blocking: cooldowns in a row (30–60 min) before stopping with code 75. `0` = stop immediately (what the systemd timer uses). |
| `--formats` | `original` | `original`, `gpx`, `tcx`, `json`. Can be combined: `--formats original json` or `--formats original,json`. With the Personal API, `gpx` and `tcx` are not available (404). |
| `--auth` | `auto` | `auto`, `api-key` or `login` (see *Authentication*). |
| `--api-key-file PATH` | `$GARMIN_PERSONAL_API_KEY` or `~/.config/garmin/connect-personal-api-key` | File with the Personal API key. |
| `--tokens-dir PATH` | `~/.garminconnect` | Where the tokens are: the `login` ones and the Personal API token cache. |
| `-v`, `--verbose` | | Detailed log on the console. |

### Behaviour with the API

- **Jitter on every request**: 1–3 s before each call (listing, download,
  detail), in addition to the pause between activities and the one after
  each batch.
- **429 (rate limit)**: exponential backoff with jitter (60 s, 120 s,
  240 s…, up to 15 min), at most 4 retries. `Retry-After` is respected.
- **5xx or network errors**: backoff from 10 s (up to 5 min), 4 retries.
- If the error persists, **progress is saved and it exits cleanly** with
  code 75 (for 429, after the cooldowns). The activity in progress stays
  `pending` and does not count as an attempt.

#### Adaptive pace

The script starts fast and only slows down if Garmin blocks:

1. **On the first 429** it doubles all pauses (between requests, between
   activities and between batches) for the rest of the run, up to ×16.
2. **If the block persists** after the 4 retries, it does a **cooldown**: a
   30–60 min pause (or whatever `Retry-After` asks for, if it is less than
   1 h). Then it doubles the pauses again and continues. After
   `--max-cooldowns` cooldowns in a row without any good response, it stops
   with code 75.
3. **It remembers the pace.** The factor is saved in the database
   (`sync_state`) as soon as it changes, so the next run already starts
   slowly.
4. **It recovers speed.** Every 50 downloads in a row without blocks, even
   if spread over several runs, the factor is halved, until it is back to
   ×1.

The factor appears in the log and in the final summary (`Bloqueos de
Garmin: … ritmo actual: pausas ×N`). `--min-delay`, `--batch-size`, etc. are
the base pace the factor is applied to. To go back to the base pace by hand
(with no `sync` running):

```bash
sqlite3 $DATA/trail-harvest.db "DELETE FROM sync_state WHERE source = 'garmin' AND key LIKE 'pace_%';"
```
- Failures specific to one activity (corrupt zip, 4xx…) are recorded
  (`status=error`, `error_msg`), **do not stop the run** and are retried in
  later runs, at most 5 attempts.
- Formats that do not exist for an activity (e.g. FIT or GPX of a manual
  activity, 404) are recorded as `unavailable`, not as an error.
- The library is used with `retry_attempts=0`: all retries are ours.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Finished without errors. |
| 1 | Finished, but some activity failed (it will be retried) or there was an unexpected error. |
| 2 | Invalid arguments, or the database is from a newer schema version. |
| 3 | No valid session or Garmin rejected the key: run `api-key` or `login`. |
| 4 | Another run is already in progress on that `--data-dir`. |
| 75 | Rate limit or Garmin unavailable: progress saved, try again later. |
| 130 | Interrupted (Ctrl+C or SIGTERM): progress saved. |

### Output

Per-activity progress on the console and a final summary: new ones found,
pending, downloaded, failed, total time and an estimate of what is left
(with `--limit`, also how many more runs would be needed). The full log, at
DEBUG level and without passwords or tokens, is saved in
`<data-dir>/logs/garmin-YYYY-MM-DD.log`.

### Daily health data (`garmin_health`)

Steps, heart rate, sleep, stress, daily summary, weight, VO2 max, fitness
age, heart rate zones, Body Battery, HRV, SpO2, hydration, food… (F-048).
It uses the same Personal API key:

```bash
.venv/bin/python -m trail_harvest.collectors.garmin_health sync --data-dir ~/datos/trail-harvest --dry-run
.venv/bin/python -m trail_harvest.collectors.garmin_health sync --data-dir ~/datos/trail-harvest --limit 150
```

- **It goes from yesterday backwards**, down to the day of your first Garmin
  activity (or `--since`), with at most `--limit` days per run (30). The next
  run continues where it stopped. Today is not requested: it is incomplete.
- **It does not depend on the watch.** Every type is always requested; those
  it does not measure are recorded as `no_data`. If a new watch measures
  them, they simply appear.
- **Empty is not the same as denied.** An old day that came back empty is final
  (e.g. from before you had the watch) and is only requested again with
  `--recheck`. If Garmin denies a type (403), it is recorded as `unavailable`
  and, once access is back, its old days are requested automatically.
- **The last days are repeated** until `--refresh-days` (5) have passed, in
  case the watch syncs late. A poorer response never replaces stored data.
- **If one type fails, the rest is saved** (B-011). The failing one stays
  pending and is requested again on the next run (code 1). The `sync`
  summary says so: «8 días incompletos (falta: food)». It only stops (code 75) if Garmin rate-limits the requests or if
  3 types in a row go down.
- **It is health data:** `garmin/health/` is created with `0700` permissions
  and its files with `0600`. The database only holds the index, no values.

**Old heart rate.** Garmin archives the detail (one sample every 2 min)
after about 5 months; for earlier days the API only gives the summary. In
the mobile app, reloading the chart brings it back for 7 days, with a daily
limit, and then it also reaches the API (checked on 2026-12-24). To fetch a
reloaded day:

```bash
.venv/bin/python -m trail_harvest.collectors.garmin_health sync --data-dir ~/datos/trail-harvest \
  --since 2026-07-27 --until 2026-07-27 --recheck
```

Using the `login` session instead of the key has not been tested.

---

## Strava

Collects the Strava history **through its API v3**. The interest lies in
what is **not** in Garmin: Polar activities that reached Strava through a
third-party app and those recorded directly with the Strava app. Those that
come from Garmin are detected and **only linked** (table `activity_links`),
without downloading them again.

API limitations (with or without a subscription):
- **It does not provide the original file** (FIT/GPX/TCX as uploaded). It
  provides the detail, the *streams* (per-point series: GPS, altitude, heart
  rate, cadence…) and the laps. An `activity.gpx` is generated from the
  streams.
- **Request budget**: 100 reads every 15 min and 1,000 per day. Each
  exclusive activity costs 3 reads, so **about 30 fit every 15 min and about
  330 per day**. The listing is cheap: 200 activities per request.

### 1. Authorization (only once)

1. Create your app at **https://www.strava.com/settings/api**:
   - *Authorization Callback Domain*: **`localhost`**.
   - Icon: [assets/icon.png](assets/icon.png).
   - Note down the **Client ID** (it is not secret) and keep the **Client
     Secret** at hand.
   - The *access token* and *refresh token* shown on that page **are of no
     use**: they only have `read` permission and do not give access to the
     activities.
2. Run `auth`:

   ```bash
   .venv/bin/python -m trail_harvest.collectors.strava auth --client-id 106604
   ```

   - It asks for the **Client Secret** without echoing it (or reads it from
     `STRAVA_CLIENT_SECRET`). It is never accepted as an argument.
   - It opens the browser on Strava's authorization page. Accept and **tick
     "View data about your private activities"** (permission
     `activity:read_all`; without it only public ones are collected).
   - Strava redirects to `http://localhost:<port>/callback`, where `auth`
     listens for 5 min, and saves the tokens.
   - On a machine without a browser: `auth --manual` shows the URL; open it
     on another computer and paste the URL from the address bar (it will
     show a connection error, that is normal).

Everything is stored in **`~/.config/strava/trail-harvest.json`** (permissions
600, directory 700): Client ID, Client Secret, refresh token, access token and
its expiry, granted permissions and athlete id. `--tokens-dir` changes the
directory.

**Renewal.** The access token lasts 6 h. On each `sync`, if it has less than
1 h left, a new one is requested with the refresh token. Strava may return a
new refresh token; it is saved immediately because the previous one stops
working. You only need to repeat `auth` if you revoke access
(strava.com/settings/apps), change the Client Secret or lose the file. In
those cases `sync` exits with code 3.

### 2. Usage guide by scenario

```bash
cd ~/repositorios/trail-harvest
TS=".venv/bin/python -m trail_harvest.collectors.strava"
DATA=~/datos/trail-harvest          # the SAME --data-dir as Garmin
```

> **Use the same `--data-dir` as Garmin and sync Garmin first.** Duplicates
> are detected against the Garmin activities already in the database: if
> Garmin is not there, everything will look exclusive and will be downloaded.

As with Garmin, everything is `sync` with different options, the state lives
in the database and any run can be interrupted and restarted.

#### Scenario 1: first use (check that it works)

```bash
# 1. Authorize (first time only)
$TS auth --client-id 106604

# 2. See what is there, without writing anything: lists the WHOLE Strava history
#    (few requests: 200 activities each) and compares it with Garmin
$TS sync --data-dir $DATA --dry-run

# 3. Real download of 2 exclusive activities, with detailed log
$TS sync --data-dir $DATA --limit 2 -v

# 4. Check the result
ls -R $DATA/strava/activities | head -30
```

What you should see:
- In step 2, `Autenticación: Strava OAuth2 (atleta …)` and `Actividades
  nuevas en Strava: N (exclusivas: X, ya en Garmin: Y)`, with the list of
  exclusive ones. With `-v` the duplicates are also listed, together with the
  Garmin activity they are paired with.
- In step 3, for each activity, `✓ detail, streams, laps, gpx · origen:
  polar` (or `strava`, `garmin`…). For a manual activity you will see `no
  disponible: streams, gpx`.
- Step 3 also records in the database **all** listed activities: exclusive
  ones are queued (`pending`) and duplicates end up `done` and linked.

#### Scenario 2: full sync (fetch the whole history)

The first `sync` already lists the whole history, because it does not know
any activity. The limiting factor is downloading the exclusive ones: about
330 per day.

```bash
nohup $TS sync --data-dir $DATA > ~/trail-harvest-strava.out 2>&1 &
tail -f $DATA/logs/strava-$(date +%F).log      # follow progress
```

- When the 100 reads of the 15-min window run out, it simply waits for the
  next quarter of an hour (`Presupuesto de 15 min de Strava agotado…`).
- When the **daily** budget runs out, it stops with code 75
  (`stopped_reason = daily_limit`) with progress saved. Run the same command
  again the next day, from 01:00 Spanish mainland time (the counter resets at
  midnight UTC), or let the [systemd timer](#automatic-runs-systemd) do it on
  the next boot.
- `--full` is needed if the initial listing was cut off halfway: it resumes
  from the saved cursor (`Continuando el histórico desde antes de …`). Also
  to find activities uploaded more than 30 days late.

#### Scenario 3: later runs (see what is left and fetch it)

**See what is left** (writes nothing):

```bash
$TS sync --data-dir $DATA --dry-run
```

**Useful queries:**

```bash
# Strava activities by status and origin
sqlite3 $DATA/trail-harvest.db "SELECT status, origin, COUNT(*) FROM activities
  WHERE source = 'strava' GROUP BY status, origin;"

# Duplicates linked to Garmin, by method
sqlite3 $DATA/trail-harvest.db "SELECT method, COUNT(*) FROM activity_links
  WHERE source = 'strava' GROUP BY method;"

# Downloaded exclusive activities (what was not in Garmin)
sqlite3 $DATA/trail-harvest.db "SELECT start_time_local, activity_type, origin, name
  FROM activities a WHERE source = 'strava' AND local_path IS NOT NULL
  ORDER BY start_time_utc;"

# Latest runs
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, downloaded, failed,
  pending_remaining, stopped_reason FROM sync_runs WHERE source = 'strava'
  ORDER BY id DESC LIMIT 5;"
```

**Fetch what is pending:** `$TS sync --data-dir $DATA`. It fetches what is
new (looks back to 30 days before the last known one) and downloads the exclusive ones
until the queue or the daily budget runs out.

**Automatic**: the same [systemd timer](#automatic-runs-systemd) as Garmin
launches it right after Garmin, so that it finds in the database what Garmin
has just fetched and links it instead of downloading it. If the daily budget
is used up, it stops with code 75 and continues on the next boot.

Garmin and Strava use different locks (`.lock` and `.lock-strava`), so they
can run at the same time without problems. Before downloading an activity
from the queue, Strava looks for it in Garmin again: if Garmin fetched it in
the meantime, it is linked instead of downloaded.

**Errors that are no longer retried** (5 attempts):

```bash
sqlite3 $DATA/trail-harvest.db "UPDATE activities SET status = 'pending', attempts = 0
  WHERE source = 'strava' AND status = 'error';"
```

#### Scenario 4: link already-downloaded exclusive activities (`relink`)

Garmin duplicates are looked for when listing and right before downloading.
If an activity was downloaded as exclusive and Garmin **later** fetches the
same one or its original (or the duplicate rules improve), it stays unlinked. `relink` goes
over them **locally**, without requesting anything from Strava or needing
authorization:

```bash
# 1. See what it would link (writes nothing: no database, no log)
$TS relink --data-dir $DATA --dry-run

# 2. Back up the database just in case, and do the real linking
cp $DATA/trail-harvest.db $DATA/trail-harvest.db.bak-$(date +%F)
$TS relink --data-dir $DATA
```

- It checks the downloaded (with a folder) and unlinked Strava activities,
  with **the same rules as `sync`** (see *Behaviour with the API*) against
  the Garmin activities in the database. It also uses the saved detail
  (`activity.json`), which says which device it was recorded with.
- When linking it only adds the `activity_links` row: it **keeps** the
  files, the folder (`local_path`) and the status.
- **It can be repeated with no side effects**: what is already linked is not
  looked at again.
- It uses the Strava lock: if a Strava `sync` is running, it exits with
  code 4 (a Garmin one does not get in the way). Without a database in
  `--data-dir`, code 2.
- It is best run after a Garmin `sync` that fetched old activities. The log
  goes to that day's Strava log.

### `sync` options (Strava)

| Option | Default | Description |
|---|---|---|
| `--data-dir PATH` | *(required)* | Root folder. The same as Garmin. |
| `--dry-run` | | Report only: downloads and writes nothing. |
| `--limit N` | no limit | Maximum number of exclusive activities to download. `0` = list only. |
| `--since` / `--until YYYY-MM-DD` | | Range of local dates, inclusive. |
| `--full` | | Go through the whole history (to resume an interrupted listing or find uploads more than 30 days late). |
| `--min-delay` / `--max-delay` | 1 / 3 s | Random pause between activities. |
| `--batch-size N` | 50 | Activities per batch. |
| `--batch-pause-min` / `--batch-pause-max` | 30 / 90 s | Pause after each batch. |
| `--max-cooldowns N` | 1 | If Strava returns 429 after the retries: cooldowns (15–30 min) before stopping. `0` = stop immediately (what the systemd timer uses). |
| `--formats` | all | `detail`, `streams`, `laps`, `gpx` (can be combined). `gpx` needs the streams, even if they are not saved. |
| `--tokens-dir PATH` | `~/.config/strava` | Where `trail-harvest.json` is. |
| `-v`, `--verbose` | | Detailed log on the console. |

`auth` accepts `--client-id`, `--manual`, `--no-browser` and `--port`; `relink`, `--data-dir`, `--dry-run` and `-v`.

### Behaviour with the API (Strava)

- **Budget**: each response carries `X-ReadRateLimit-Limit` and
  `X-ReadRateLimit-Usage` (15 min and day). It is checked before each
  request. If the 15-min window has 3 reads or fewer left, it waits for the
  next quarter of an hour. If the day has 3 or fewer left, it stops with
  code 75 (`daily_limit`). That margin leaves room for the Strava website or
  app.
- **429**: retried when the next window starts. It slows down the pace as in
  Garmin (adaptive pace, saved in `sync_state` with `source='strava'`). The
  daily limit does **not** slow down the pace, because it is not a block.
- **401**: the token is renewed once and the request is repeated.
  **403**: the `activity:read_all` permission is missing; repeat `auth`.
- **404 on streams or laps** (manual activities): recorded as `unavailable`,
  not as an error.
- **Garmin duplicates** (against the Garmin activities in the database):
  1. by `external_id` (`garmin_push_<id>`, what Garmin sets when uploading
     to Strava; multisport ones carry several ids and any of them is valid,
     e.g. the parent activity);
  2. otherwise, by start time: **same second** (±2 s), even if the duration
     does not match (activities trimmed on one of the two platforms); or
     **±15 min** if Strava says it comes from Garmin (`external_id garmin_*`
     or a Garmin device), because in pool swimming the start differs by a
     few minutes, but only if it is the same sport and the only Garmin
     activity in that window (B-008: a strength session is not mistaken for
     the ride that came after it); or ±60 s with the same duration (±5 %, or
     ±60 s for short ones). By time, **two different sports are never
     linked**, even if they start together (B-018): if you changed the sport on
     only one of the two sites, the Strava one is downloaded too.

  Only a Garmin activity **already downloaded with its original**
  (`original.zip`, `.fit`, `.gpx` or `.tcx`) counts as a duplicate. If the
  Garmin one is pending, failed or was downloaded without its original, the
  Strava one is downloaded anyway: it may be the only copy, and a temporary
  duplicate is better than losing data (B-009). Once the Garmin original
  arrives, `relink` links it and keeps its files.

  In your data (2026-12-12): 1200 activities, 864 linked (544 by
  `external_id`, 320 by time) and 336 exclusive, all from 2017–2019 (Polar).
- **Origin** (`activities.origin`): `garmin`, `polar`, `runtastic`, `strava`
  (Strava app) or `manual`, based on `external_id` and `device_name`. `NULL`
  if it cannot be determined. It is recalculated from the detail when
  downloading.

The exit codes are the same as Garmin's (see above). 3 means "run `auth`"
and 75 includes the daily budget being used up. The log goes to
`<data-dir>/logs/strava-YYYY-MM-DD.log`.

---

## Lichess

Collects **all your Lichess chess games** through its API: one row per game
in `chess_games` and the original NDJSON, one file per month, in
`chess/lichess/<account>/`. There is no download queue: the export already
contains the whole game (players, result, opening, PGN, clocks).

- **Optional token.** Without a token it works the same, but more slowly:
  about 25 games/s versus 60/s with a token when downloading your own.
- **Games in progress** (including correspondence ones): they are not saved
  until they finish, but they are not lost. The cursor does not move past
  the oldest one still open.
- **No analysis or accuracy**: they are not requested (decision from
  F-009/F-010).

### 1. Token (optional, once)

1. Create it at <https://lichess.org/account/oauth/token> **without ticking
   any permission** (*scope*). None is needed to export your games, and a
   token without permissions is useless for anything else if it leaked.
2. Save it:

   ```bash
   .venv/bin/python -m trail_harvest.collectors.lichess token
   ```

   It asks for it without echoing it, checks with Lichess that it is valid
   (and which account it belongs to) and saves it to
   `~/.config/trail-harvest/lichess-token` with `0600` permissions. The
   `LICHESS_API_TOKEN` variable also works, and takes precedence over the
   file, as does another file with `--token-file`. It is **never** passed as
   an argument. In the log it appears as `lip_[REDACTED]`.

With a token, `sync` knows your username without you telling it. Without a
token, you have to give it with `--user`.

### 2. Usage guide by scenario

```bash
cd ~/repositorios/trail-harvest
TL=".venv/bin/python -m trail_harvest.collectors.lichess"
DATA=~/datos/trail-harvest          # the SAME --data-dir as Garmin and Strava
```

#### Scenario 1: first use (check that it works)

```bash
# 1. Save the token (optional; without it, add --user YOUR_USERNAME to each sync)
$TL token

# 2. See what is there, without writing anything: lists your WHOLE Lichess history
$TL sync --data-dir $DATA --dry-run

# 3. Save only 5 games, with detailed log
$TL sync --data-dir $DATA --limit 5 -v

# 4. Check the result
ls -R $DATA/chess/lichess | head
sqlite3 $DATA/trail-harvest.db "SELECT played_at_utc, speed, white, black, result, my_result
  FROM chess_games WHERE source = 'lichess' ORDER BY played_at_utc;"
```

What you should see:
- In step 2, `Autenticación: token personal` (or `anónima`), `Exportando
  partidas de <cuenta>…`, one line per batch (`hasta AAAA-MM-DD: N
  recibidas, +N nuevas`) and `Partidas nuevas de <cuenta> en Lichess: N`
  with the 20 most recent. At the end, the **count**: what Lichess says
  versus what would be in the database.
- In step 3, `--limit 5 alcanzado.` and 5 rows in `chess_games`.

#### Scenario 2: fetch the whole history

```bash
$TL sync --data-dir $DATA
```

It requests games 300 at a time (`--batch-size`), from oldest to newest, and
saves each batch (files and database) before requesting the next one. If it
is interrupted (Ctrl+C, no network, 429), **run the same command again**: it
continues from the last saved batch. With thousands of games it takes a few
minutes.

#### Scenario 3: later runs

**Fetch what is new:** the same `$TL sync --data-dir $DATA`. It only
requests what came after last time. If there is nothing new, it writes
nothing.

**Useful queries:**

```bash
# Games by time control and result
sqlite3 $DATA/trail-harvest.db "SELECT speed, my_result, COUNT(*) FROM chess_games
  WHERE source = 'lichess' GROUP BY speed, my_result;"

# Latest runs
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, failed, stopped_reason, exit_code
  FROM sync_runs WHERE source = 'lichess' ORDER BY id DESC LIMIT 5;"
```

**If the count does not match** (`Lichess cuenta N partidas …; en la BD hay
M`): go over the whole history with `--full`. It does not duplicate
anything: it only adds what is missing. Lichess does not document exactly
what its number includes (for example, imported games), so a small, stable
difference may be normal.

**Automatic**: the [systemd timer](#automatic-runs-systemd) launches it on
each boot, after Garmin and Strava. With no new games it takes ~1 s.

**Expired or revoked token:** `sync` exits with code 3. Create another one
and repeat `$TL token`.

### `sync` options (Lichess)

| Option | Default | Description |
|---|---|---|
| `--data-dir PATH` | *(required)* | Root folder. The same as Garmin and Strava. |
| `--user NAME` | the token's owner | Lichess account. Required without a token. |
| `--dry-run` | | Report only: writes no files, database or log. |
| `--limit N` | no limit | Maximum number of new games to save. The next run continues where it left off. |
| `--full` | | Ignore the cursor and go over the whole history (without duplicating). |
| `--batch-size N` | 300 | Games per request (1–1000). |
| `--max-cooldowns N` | 1 | If Lichess keeps rate-limiting (429): cooldowns (10–20 min) before stopping with code 75. |
| `--token-file PATH` | `$LICHESS_API_TOKEN` or `~/.config/trail-harvest/lichess-token` | Token file. |
| `-v`, `--verbose` | | Detailed log on the console. |

### Behaviour with the API (Lichess)

- **One request at a time**, with a 1–3 s pause between batches.
- **429**: waits 1 minute (what Lichess asks for) and retries, with the same
  adaptive pace as Garmin and Strava (`sync_state` with `source='lichess'`).
- **5xx or network**: retries with backoff; if it persists, code 75 with
  what has already been saved left intact.
- **401/403** (token rejected): code 3. **404**: the user does not exist.
- **Unreadable game** in the export: counted as failed (code 1) and it moves
  on to the rest.
- **Cursor** (`sync_state`, key `cursor_ms:<account>`): the start instant
  to request from next time. If there are games in progress, it stays at the
  oldest of them: while a correspondence game lasts, each sync requests again
  from its start (what is already saved is ignored).

The exit codes are the same as Garmin's (see above). 3 means "create another
token and run `token`". The log goes to
`<data-dir>/logs/lichess-YYYY-MM-DD.log`.

---

## Chess.com

Collects **all your Chess.com chess games** through its public API
(*Published-Data*): one row per game in `chess_games` and the original
response for each month in `chess/chesscom/<account>/`. As with Lichess,
there is no download queue: the monthly archive already contains the whole
game.

- **No token or password.** The API is public; you only need your username,
  which is saved once with `user` (it is not a secret, but it does not go in
  the repo either).
- **By month.** Chess.com publishes each game in the archive of the month in
  which it **ended** (UTC). Closed months are not requested again; the
  current month is, on every sync.
- **Correspondence (*daily*)**: the archive only contains finished games, so
  a long game simply appears in the month it ends, with nothing to keep an
  eye on.
- **No analysis or accuracy**: they are not requested (decision from F-009).

### 1. Username (once)

```bash
.venv/bin/python -m trail_harvest.collectors.chesscom user YOUR_USERNAME
```

It checks with Chess.com that the user exists and saves it (in lowercase) to
`~/.config/trail-harvest/chesscom-user` with `0600` permissions. The
`CHESSCOM_USERNAME` variable also works, and takes precedence over the file,
as do another file with `--user-file` or `--user` on each `sync`, which
overrides everything. The systemd service uses the saved one.

### 2. Usage guide by scenario

```bash
cd ~/repositorios/trail-harvest
TC=".venv/bin/python -m trail_harvest.collectors.chesscom"
DATA=~/datos/trail-harvest          # the SAME --data-dir as Garmin and Strava
```

#### Scenario 1: first use (check that it works)

```bash
# 1. Save the username (first time only)
$TC user YOUR_USERNAME

# 2. See what is there, without writing anything: requests ALL months with games
$TC sync --data-dir $DATA --dry-run

# 3. Fetch everything, with detailed log
$TC sync --data-dir $DATA -v

# 4. Check the result
ls -R $DATA/chess/chesscom | head
sqlite3 $DATA/trail-harvest.db "SELECT played_at_utc, speed, white, black, result, my_result
  FROM chess_games WHERE source = 'chesscom' ORDER BY played_at_utc;"
```

What you should see:
- In step 2, `Chess.com: N meses con partidas de <cuenta>; se piden N`, one
  line per month (`AAAA/MM: N partidas, +N nuevas`, with `· mes abierto` for
  the current one) and `Partidas nuevas de <cuenta> en Chess.com: N` with the
  20 most recent. At the end, the **count**: rated games according to the
  Chess.com stats versus those in the database.
- In step 3, the same with `· fichero actualizado` for each month, and the
  rows in `chess_games`.

There is no `--limit`: each request is a whole month and it is saved before
requesting the next one. With a few years of games that is a few dozen
requests. If it is interrupted (Ctrl+C, no network, 429), **run the same
command again**: it continues with the first month that was not saved.

#### Scenario 2: later runs

**Fetch what is new:** the same `$TC sync --data-dir $DATA`. It only
requests the current month (and the previous one, during the first two days
of the month; see *Behaviour*). The month's file is only rewritten if the
response has changed.

**Useful queries:**

```bash
# Games by time control and result
sqlite3 $DATA/trail-harvest.db "SELECT speed, my_result, COUNT(*) FROM chess_games
  WHERE source = 'chesscom' GROUP BY speed, my_result;"

# Latest runs
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, failed, stopped_reason, exit_code
  FROM sync_runs WHERE source = 'chesscom' ORDER BY id DESC LIMIT 5;"
```

**If the count does not match** (`Chess.com cuenta N partidas en sus
estadísticas; en la BD hay M puntuables`): request all months again with
`--full`. It does not duplicate anything. The stats are updated with a delay
(12–24 h), so right after playing it is normal for it not to match.

**Automatic**: the [systemd timer](#automatic-runs-systemd) launches it on
each boot, last. With no new games it takes ~3 s (it only requests the
current month).

**Switching accounts:** `$TC user OTHER_USERNAME`. Each account has its own
folder and cursor.

### `sync` options (Chess.com)

| Option | Default | Description |
|---|---|---|
| `--data-dir PATH` | *(required)* | Root folder. The same as Garmin and Strava. |
| `--user NAME` | the one saved with `user` | Chess.com account. |
| `--dry-run` | | Report only: writes no files, database or log. |
| `--full` | | Ignore the cursor and request all months again (without duplicating). |
| `--max-cooldowns N` | 1 | If Chess.com keeps rate-limiting (429): cooldowns (10–20 min) before stopping with code 75. |
| `--user-file PATH` | `$CHESSCOM_USERNAME` or `~/.config/trail-harvest/chesscom-user` | Username file (also for `user`). |
| `-v`, `--verbose` | | Detailed log on the console. |

### Behaviour with the API (Chess.com)

- **One request at a time**, with a 1–3 s pause between months: Chess.com
  does not limit serial requests, but answers 429 to parallel ones.
- **429**: waits 1 minute and retries, with the common adaptive pace
  (`sync_state` with `source='chesscom'`). **5xx or network**: retries with
  backoff; if it persists, code 75 with what has already been saved left
  intact.
- **404/410** (the user does not exist or is closed): code 3, "save the
  right one with `user`".
- **Cursor** (`sync_state`, key `month_cursor:<account>`): the first month
  that can still change. Chess.com refreshes its data every 12–24 h, so a
  month is considered **closed 2 days after it ends**: until then it keeps
  being requested, so that games from the last hours of the month get in.
- **Unreadable month** (broken JSON): counted as a failure (code 1), not
  saved, and the cursor stays on that month to retry it next time. An
  unreadable **game** also counts as a failure, but stays in the raw file.
- **Incomplete month**: if the response lacks a game that the month's file
  already had, the file is kept, it counts as a failure and it is retried in
  the same way. Any new games it brings do go into the database. If Chess.com
  has really removed a game, move the file to another folder and the next sync
  will save the new response.
- **Count**: adds up wins, losses and draws for each time control in
  `/stats` and compares it with the rated games in the database (`/stats`
  does not count unrated games; checked with real data, 2026-12-13). It only
  warns; if `/stats` fails, it is skipped.

The exit codes are the same as Garmin's (see above). The log goes to
`<data-dir>/logs/chesscom-YYYY-MM-DD.log`.

---

## FICS

Collects **all your FICS chess games** (Free Internet Chess Server) from the
[FICS Games Database](https://www.ficsgames.org), with the **time spent on
each move**: one row per game in `chess_games` and the games in PGN, by
month, in `chess/fics/<account>/`. As with Lichess and Chess.com, there is
no download queue.

- **No token or password.** The website is public; you only need your
  username, which is saved once with `user` (it is checked with `finger` on
  the game server, over telnet and as a guest).
- **By year.** The website gives a player's games by full year, in a zip
  with a PGN. Closed years are not requested again; the current year, at
  most every 12 h.
- **A volunteer-run website** (maintained by seberg and Ludens) that already
  suffers from crawlers: the collector goes slowly (45–90 s between years),
  with its own User-Agent, and only requests your account. Its use was
  discussed with Ludens (F-030).
- **Time per move**: the PGN has `{[%emt H:MM:SS]}` after each move (time
  spent, not remaining clock); they are also in `raw_json`.

### 1. Username (once)

```bash
.venv/bin/python -m trail_harvest.collectors.fics user YOUR_USERNAME
```

It checks with `finger` that the user exists on FICS (with the full name:
FICS completes prefixes, and that is not good enough) and saves it, as FICS
writes it, to `~/.config/trail-harvest/fics-user` with `0600` permissions.
The `FICS_USERNAME` variable also works, and takes precedence over the file,
as do another file with `--user-file` or `--user` on each `sync`, which
overrides everything. The systemd service uses the saved one.

### 2. Usage guide by scenario

```bash
cd ~/repositorios/trail-harvest
TF=".venv/bin/python -m trail_harvest.collectors.fics"
DATA=~/datos/trail-harvest          # the SAME --data-dir as the others
```

#### Scenario 1: first use (fetch the whole history)

```bash
# 1. Save the username (first time only)
$TF user YOUR_USERNAME

# 2. Fetch everything, with detailed log (about 15 minutes: long pauses)
$TF sync --data-dir $DATA -v

# 3. Check the result
ls -R $DATA/chess/fics | head
sqlite3 $DATA/trail-harvest.db "SELECT played_at_utc, speed, white, black, result, my_result
  FROM chess_games WHERE source = 'fics' ORDER BY played_at_utc;"
```

Here it is not a good idea to start with `--dry-run`: it would make the same
downloads as the real sync, and the website rate-limits (429).

What you should see: one line per year, from the current one backwards
(`AAAA: N partidas, +N nuevas · M ficheros de mes actualizados`, with
`· año abierto` for the current one), and at the end the **count**: rated
games according to `finger` versus those in the database. Going backwards
stops by itself when the database already has all the rated games from
`finger` (without bughouse, which the website does not keep), so the years
before your account was created are not requested.

If it is interrupted (Ctrl+C, no network, 429), **run the same command
again**: each year is saved when it is received and the next run continues
with the first one missing. In the real test (2026-12-14) the website
answered 429 after 11 years requested in 5 minutes with shorter pauses; the
collector waits 5 minutes (or whatever `Retry-After` says), slows down and
retries.

#### Scenario 2: later runs

**Fetch what is new:** the same `$TF sync --data-dir $DATA`. It only
requests the current year, and no more than once every 12 h: if you have
just synced, it requests nothing. During the first two days of January it
also requests the previous year.

**Useful queries:**

```bash
# Games by time control and result
sqlite3 $DATA/trail-harvest.db "SELECT speed, my_result, COUNT(*) FROM chess_games
  WHERE source = 'fics' GROUP BY speed, my_result;"

# Seconds spent on each move of the latest game
sqlite3 $DATA/trail-harvest.db "SELECT json_extract(raw_json, '$.move_times_s')
  FROM chess_games WHERE source = 'fics' ORDER BY played_at_utc DESC LIMIT 1;"

# Latest runs
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, failed, stopped_reason, exit_code
  FROM sync_runs WHERE source = 'fics' ORDER BY id DESC LIMIT 5;"
```

**If the count does not match** (`finger cuenta N puntuables (…); en la BD
hay M`): request all years again with `--full` (about 28 years since 1999,
with pauses: a good half hour). It does not duplicate anything.

**Automatic**: the [systemd timer](#automatic-runs-systemd) launches it on
each boot, last. Normally it requests nothing (12 h) or one year (2 requests
to the website and one `finger`).

**If the website does not respond** (5xx or no network after the retries):
the **new** games are fetched through **GameBot**, on the game server
(telnet, as a guest), one by one and without move times. The sync still ends
with code 75 and the next run tries the website again: when it returns those
games, they **replace** the GameBot ones (in the database and in the file),
now with times. If the outage lasts, let Ludens know
(<fics.ludens@gmail.com>): he asked for it.

```bash
# Games still without times (fetched through GameBot)
sqlite3 $DATA/trail-harvest.db "SELECT game_id, played_at_utc, white, black FROM chess_games
  WHERE source = 'fics' AND json_extract(raw_json, '$.via') = 'gamebot';"
```

### `sync` options (FICS)

| Option | Default | Description |
|---|---|---|
| `--data-dir PATH` | *(required)* | Root folder. The same as the others. |
| `--user NAME` | the one saved with `user` | FICS account. |
| `--dry-run` | | Report only: writes no files, database or log. It makes the same downloads. |
| `--full` | | Request all years since 1999, even if they are already there (without duplicating). |
| `--max-cooldowns N` | 1 | If the website keeps rate-limiting (429): cooldowns (20–40 min) before stopping with code 75. |
| `--user-file PATH` | `$FICS_USERNAME` or `~/.config/trail-harvest/fics-user` | Username file (also for `user`). |
| `-v`, `--verbose` | | Detailed log on the console. |

### Behaviour with the website (FICS)

- **One request at a time**, with 45–90 s between years (× the adaptive pace
  factor, in `sync_state` with `source='fics'`).
- **Visitor cookie**: the website only serves the download with the `fv`
  cookie, which its home page sets. The home page is requested once per run
  (and again if the cookie expires halfway).
- **429**: waits for `Retry-After` or 5 minutes and retries. **5xx or
  network**: retries with backoff; if it persists, code 75 with what has
  already been saved left intact.
- **User that does not exist** (in `finger` or on the website): code 3.
- **Years** (`sync_state`): `years_done:<account>`, closed years already
  requested (a year closes 2 days after it ends, in UTC);
  `year_fetched_at:<account>:<year>`, last request for the open year;
  `oldest:<account>`, the oldest year that counts, set when the first pass
  backwards finishes (later ones do not go below it or query `finger` for
  that).
- **Date**: the PGN's `Date`/`Time` is the start in **server time**:
  Eastern since 2014-12-05 and Pacific before that (the website's *About*
  page; checked with the server's `history`). It is stored in UTC.
- **Adjourned games**: the website archives them by the year in which they
  end, but they keep the start date. They go to the file of the month they
  started.
- **Unreadable game** (no `FICSGamesDBGameNo`): failure (code 1); the year
  is not considered done and is requested again next time.
- **GameBot fallback** (only if the website does not respond, not on a 429,
  not in `--dry-run`, and not if there are no games of yours in the database
  yet): `history -bot` and `next -bot` from the most recent backwards until
  the first one already saved; for each one, `examine`, `forward 999` and
  `moves`, with 3–8 s between games and at most 100 per run. It checks that
  the players and the number of moves match the listing. The start comes from
  GameBot's message, which includes the time zone (the epoch in its listing
  is shifted and is not used). If GameBot warns or fails, the fallback stops
  and what has been fetched stays saved.

The exit codes are the same as Garmin's (see above). The log goes to
`<data-dir>/logs/fics-YYYY-MM-DD.log`.

---

## All at once (`sync --all`)

```bash
.venv/bin/python -m trail_harvest sync --all --data-dir ~/datos/trail-harvest
```

Runs the `sync` of each collector, one after the other: Garmin,
Garmin health data (`garmin-health`), Strava,
Lichess, Chess.com and FICS. It is what the [systemd service](#automatic-runs-systemd)
runs. Each one works exactly as it does on its own: its pace, its lock, its
log and its summary. You need to have done each one's authentication first
(`api-key`, `auth`, `token`, `user`).

- **One failing does not stop the others.** At the end, a summary with each
  source's exit code and what it brought, read from the row each collector
  leaves in `sync_runs`:

  ```text
  garmin   :   0  ok · 2 nuevas, 2 descargadas
  strava   :   0  ok · 2 nuevas, 0 descargadas
  ```

  The number is the **exit code** (0 = ok), not the new items. In Strava,
  new activities already in Garmin are linked, not downloaded (hence
  "0 descargadas"). If a collector stops before recording its run (lock,
  authentication), only the code is shown. `sync --all` exits with 0 if all of them went well
  and, otherwise, with the first non-zero code (same codes as the
  collectors). Ctrl+C stops the current source and does not launch the next
  ones (code 130).
- **Before launching anything**, it checks that the options of all sources
  are valid: an error in the file exits with code 2 without touching
  anything.
- **Only some of them:** `sync lichess chesscom --data-dir …`, in the given
  order.
- `--dry-run`, `-v` and `--max-cooldowns N` are passed to all sources
  (`--max-cooldowns` overrides the file).
- Its own log (headers and summary) goes to
  `<data-dir>/logs/all-YYYY-MM-DD.log`; each source's, to its usual one.

### Configuration file (optional)

Without a file, `sync --all` launches every source with their default
values and `--data-dir` is required. To change that, create
`~/.config/trail-harvest/config.toml` (or another one, with `--config`):

```toml
# Data folder (--data-dir overrides it)
data_dir = "~/datos/trail-harvest"

# Which sources --all launches and in what order (Garmin before Strava)
sources = ["garmin", "garmin-health", "strava", "lichess", "chesscom", "fics"]

# consolidate directory (default «consolidate»; relative to data_dir)
consolidate_dir = "consolidate"

# backup destination (absolute path; better on another disk). --output wins
backup_dir = "/media/usb/trail-harvest-backup"

# One optional section per source, with options of its `sync`:
# the option name with «_» instead of «-»
[garmin]
formats = ["original", "json"]  # --formats original json
max_delay = 8                   # --max-delay 8

[lichess]
batch_size = 500                # --batch-size 500

# Notifications when it finishes (see "Notifications")
[notify]
when = "changes"                # changes | always | failures
summary = true                  # what is new and the totals per source

# Replica in a bucket (see "S3 replica")
[s3]
bucket = "my-bucket"
prefix = "trail-harvest"
profile = "default"
```

- `true` is equivalent to passing the option (`full = true` → `--full`);
  `false`, to not passing it. A list gives several values.
- **No accounts or secrets.** Each collector uses the account of its saved
  token or username, and the secrets stay in their `0600` files. `user`,
  `data_dir`, `consolidate_dir`, `dry_run` and `verbose` are not accepted
  inside a section.
- An unknown key, a source that does not exist or an option the collector
  does not accept give code 2 with a message saying where the error is.

---

## Notifications (`notify`)

When it finishes, `sync` can send a summary by **Telegram**, by **email** or
both. It is set up once, in a terminal:

```bash
.venv/bin/python -m trail_harvest notify telegram   # bot token (from @BotFather) and chat
.venv/bin/python -m trail_harvest notify email      # SMTP server, user and password
.venv/bin/python -m trail_harvest notify test       # test through the configured channels
```

- Each one **sends a test and only saves the data if it goes through**, in
  `~/.config/trail-harvest/telegram.json` and `email.json` (`0600`). To stop
  using a channel, delete its file or remove it from `channels`.
- **Telegram:** create the bot with @BotFather (`/newbot`) and send it a
  message when asked; that is how the chat is found (or give `--chat-id`).
- **Email:** always encrypted (port 465 SSL, any other STARTTLS). Gmail needs
  an [app password](https://support.google.com/accounts/answer/185833), not
  the account's.
- A failed notification is logged and does not change `sync`'s exit code.
  Nothing is sent with `--dry-run` or after Ctrl+C.
- The [S3 replica](#s3-replica-s3) uses the same channels, only when it fails.
- **Data that does not match what is stored.** If Chess.com, Lichess or FICS
  give another version of a game you already have (moves, result, date, time
  control, rated or not, variant or ratings), yours is kept and the
  notification says so, whatever `when` is and without counting as a failure:

  ```
  ⚠ No coincide con lo guardado (se conserva lo tuyo):
    partida live/123 (2026-12-20) · cambios: el resultado
  ```

  The same goes for the date, distance and duration of Garmin and Strava
  activities. You correct the **name and the sport** on the website: they are
  updated in the database without a notice (it stays in the log), and the
  downloaded files are not touched. **Each source is only compared with itself**: it is normal for the
  Strava copy not to be the same as the Garmin original, and that is not
  reported; linking them changes neither. Those of the last 30 days are compared;
  with `--full`, all of them.

  It is reported once per difference, and again if the website changes it
  again. Only the games requested again are compared: in Chess.com, the open
  month; in FICS, the open year; in Lichess, hardly any. To review them all, the
  collector's `sync --full`; the notification comes with the next `sync` of that
  source through `python -m trail_harvest`. Names (they change if someone
  renames or closes the account) and openings are not compared.

The `[notify]` section of the [configuration file](#configuration-file-optional)
is optional:

| Key | Values |
|---|---|
| `when` | `changes` (default): if something was downloaded or a source failed. `always`: always. `failures`: only failures. |
| `channels` | `["telegram", "email"]`; by default, the ones that are set up. |
| `ignore_new` | Sources whose new items are not enough to notify (their failures are). `garmin-health` brings new data almost every day: with `["garmin-health"]` only activities and games notify. |
| `summary` | `true`: adds to each source with something new what is new and its totals. By default, `false`. |
| `verify_days` | `30` by default: if a complete `verify` has not been run for more days than that, the notice says so. It is only added to a notice that was going to be sent anyway. `0`: never. |
| `s3_verify_days` | `180` by default: the same with `s3 --verify`, if there is an `[s3]` section. `0`: never. |

**Other failures that send a notice**, whatever the value of `when`: the S3
replica, `consolidate` (it refuses or fails) and, in `sync --all`, a
`config.toml` with errors. In this last case `[notify]` cannot be read, so every
channel with credentials is used. Checking that trail-harvest runs, and that
notices themselves work, is up to whoever manages the computer.

**Summary (`summary = true`)**, with the text in Spanish, like the rest of the message:

```
✓ garmin: ok
   +2 actividades · 31,3 km · 1 h 40 min
   Total: 870 actividades · 13.333 km · 898 h
✓ chesscom: ok
   +3 partidas · 1 victoria, 2 derrotas, 0 tablas · blitz 1499 → 1491 (−8)
   Total: 776 partidas · 430 victorias (+1), 321 derrotas (+2), 25 tablas
✓ fics: ok · 0 nuevas, 0 descargadas
```

That is: new activities (distance and time) and games (wins, losses, draws and
rating change), each followed by the source's totals.

- **Only activities and games.** No health data is sent: it keeps its usual
  line.
- **Strava** counts the activities that are not already in Garmin.
- **Rating**, per speed and variant: from the one you had before the new games
  to the one after them. It is left out for FICS (it does not say what you end
  up with), correspondence games and unrated ones.
- If something failed or was not downloaded, the count is kept too
  ("2 nuevas, 1 descargadas, 1 fallidas").

---

## Consolidation (`consolidate`)

```bash
.venv/bin/python -m trail_harvest consolidate --data-dir ~/datos/trail-harvest
```

`sync` downloads the data and leaves it **exactly as the providers give
it**. `consolidate` is a separate step that **only reads** the downloaded
data (the database, in read-only mode) and generates derived files in its
own directory, `<data-dir>/consolidate/`. It never modifies the downloaded
data or the database, and `sync` never reads or writes the consolidated
data: it can be deleted entirely and regenerated without requesting anything
from the providers (F-036).

For now it generates:

| File | Content |
|---|---|
| `chess.pgn` | All chess games (Lichess, Chess.com and FICS) in a single PGN, sorted by UTC start time (F-035). |

**`chess.pgn`.** Each game is the PGN that `sync` saved, with its tags and
moves intact (`[%clk]` clocks from Lichess and Chess.com, `[%emt]` times
from FICS). Only the missing tags are **added**; a tag the game already has
is never overwritten:

- `[Platform "lichess|chesscom|fics"]` and `[PlatformGameId "…"]`: the game
  in `chess_games` (`source`, `game_id`). They let you filter by platform in
  the chess program and link back to the database.
- `[UTCDate]` and `[UTCTime]`, from `played_at_utc`, if the game does not
  have them: in FICS, `Date`/`Time` are server time (they are left as they
  are).

Chess960 games (Chess.com) are included as they arrive, with `Variant`,
`SetUp` and `FEN` (Shredder-FEN style castling, `GAga`). python-chess and
Lichess read them fine; some old program or a simple PGN viewer might not
understand them. Games without a PGN in the database are not included (the
summary counts them).

- **By default, it only rewrites what changes:** it generates the content
  and compares it with the file; if it is the same, it leaves it alone. With
  `--full` it rewrites everything anyway.
- **It never replaces a file with one that has fewer games** (or an empty
  one) unless asked to (B-010). `sync` does not delete games, so if the
  database gives fewer than `chess.pgn` already has, something is wrong: an
  empty database, one restored from an old copy, from an older schema or
  the wrong one. It leaves the file as it was, explains why (`3 → 2`) and
  exits with code 1, also with `--full` and in `--dry-run`. If the drop is
  legitimate (e.g. games were deleted by hand), `--allow-shrink` allows it.
- `--dry-run`: says what it would write, without writing anything (not even
  the log).
- The directory is changed with `consolidate_dir` in the
  [configuration file](#configuration-file-optional) (relative to
  `data_dir` if it is not absolute). It cannot be the data folder or be
  inside `garmin/`, `strava/`, `chess/` or `logs/`: that is where `sync`
  writes (code 2).
- Without a database (no `sync` has been run), code 2. If it cannot write,
  if the database cannot be read (corrupt, or not SQLite) or if it refuses
  to replace a file, code 1 without touching anything consolidated.
- Its log goes to `<data-dir>/logs/consolidate-YYYY-MM-DD.log`.
- The [systemd service](#automatic-runs-systemd) launches it after
  `sync --all`.

---

## Backup (`backup`)

```bash
.venv/bin/python -m trail_harvest backup --data-dir ~/datos/trail-harvest --output /media/usb/trail-harvest-backup
```

trail-harvest exists to keep a copy of what is in the original sources;
`backup` protects that copy. It always does both things (F-041):

- a **database snapshot** with the SQLite Backup API, consistent even if a
  sync is running, and **validated** (`integrity_check`,
  `foreign_key_check`, schema version and counts) before it is accepted;
- a **mirror of the originals** (`garmin/`, `strava/`, `chess/` and
  `logs/`), incremental: it only copies what is new or has changed (with
  your data, about 350 MB the first time; seconds afterwards).

```
<destination>/
├── snapshots/YYYY-MM-DDTHHMMSSZ/   # one per run
│   ├── trail-harvest.db            # the database, self-contained (no -wal)
│   ├── manifest.json               # versions, counts, what was copied and what not
│   └── SHA256SUMS
├── files/                          # mirror of the originals, with its SHA256SUMS
└── versions/YYYY-MM-DDTHHMMSSZ/    # what the mirror had before replacing it
```

- **The destination is mandatory:** `--output` or `backup_dir` (absolute
  path) in the [configuration file](#configuration-file-optional). Without a
  destination, or if it is inside the data folder, code 2.
- **It warns if the destination is on the same physical disk** as the data
  (it sees through LVM and encryption): it protects against deletions and
  corruption, but not against a disk failure. For that, another device
  (USB, NAS, another computer). If it cannot tell (e.g. a network drive), it
  says so too.
- **It never deletes anything from the destination.** A file that
  disappears from the data is kept in the mirror; one that changes (e.g.
  the current chess month) is first saved to `versions/` (logs, which only
  grow, are replaced).
- **It does not copy a damaged original over the good copy:** if a file's
  sha256 no longer matches the one recorded in the database, it leaves the
  mirror as it was, records it in the manifest and exits with code 1. The same
  goes for a chess file that lacks games present in the database.
- **It reports a missing file** that the database considers saved, **or one it
  cannot read** (e.g. a bad sector): it names
  it, says whether the copy has it (to recover it from `files/`) and exits
  with code 1. Everything else is still copied.
- **It can run during a sync:** the database is copied before looking at the
  files, so it refers to nothing that is not in the copy.
- **It never writes in the data folder** (except its log,
  `logs/backup-YYYY-MM-DD.log`) or in the database, and it does not touch
  `~/.config` (tokens and keys are not backed up: they are created again
  with each source's subcommands). Nor `consolidate/` (it is regenerated),
  the `.bak` files or the locks.
- **No half-written snapshots:** it writes to a temporary folder and renames
  it at the end; a Ctrl+C (code 130), a full disk or a failed validation
  (code 1) leave none half-written, nor remove files from the mirror. After an
  interruption, the `SHA256SUMS` in `files/` may not match what was already
  replaced until the next copy. It checks the free space before starting.
- Files and folders it creates get `0600`/`0700` permissions.
- `--dry-run`: says what it would copy, how much space it needs and whether
  any original is damaged or missing, without writing anything (no log, no
  destination).
- Another backup to the same destination at the same time: code 4.
- Checking a copy without trail-harvest: `sha256sum -c SHA256SUMS` inside the
  snapshot and inside `files/`.

**Restoring** (always into a new folder first, never over the data):

```bash
R=~/datos/trail-harvest-restored
B=/media/usb/trail-harvest-backup
cp -a "$B/files/." "$R/" && rm "$R/SHA256SUMS"
cp "$B/snapshots/<the latest>/trail-harvest.db" "$R/"
.venv/bin/python -m trail_harvest consolidate --data-dir "$R"   # regenerates derived files
.venv/bin/python -m trail_harvest verify --data-dir "$R"        # checks what was restored
```

**What can be recovered without a backup**, if the database is lost but not
the files:

| Data | Without the database |
|---|---|
| Chess games | Can be rebuilt from the raw monthly files. |
| Garmin activities and Strava exclusives | From `summary.json`, `activity.json` and their files. |
| Strava duplicates linked to Garmin (they have no files) | Strava has to be listed again and the links recomputed (they may come out different). |
| Run history, first-seen dates, attempts and errors, cursors | Lost. |

---

## S3 replica (`s3`)

```bash
.venv/bin/pip install -c constraints.txt -e '.[s3]'   # boto3, first time only
.venv/bin/python -m trail_harvest s3 --dry-run        # what it would upload
.venv/bin/python -m trail_harvest s3
.venv/bin/python -m trail_harvest s3 --verify         # checks the copy (downloads all of it)
```

> If the venv has no pip: `pip --python .venv/bin/python install -c constraints.txt -e '.[s3]'`

Uploads the originals, the logs, the consolidated files and a validated
database snapshot to a bucket (F-051). It is incremental: only what is new or
changed is uploaded.

```
s3://<bucket>/<prefix>/
├── files/              # garmin/, strava/, chess/, logs/ and consolidate/
├── trail-harvest.db
└── index.json          # size, sha256 and ETag of what was uploaded, and DB counts
```

`[s3]` section of the [configuration file](#configuration-file-optional):

| Key | What it is |
|---|---|
| `bucket` | Required. Just the name; the bucket must already exist. |
| `prefix` | Folder inside the bucket (default: the root). |
| `profile` | Profile in `~/.aws`. Without it, the usual AWS chain (environment, `default`…). |
| `region` | Only if the profile does not have it. |

**Credentials:** the AWS ones; trail-harvest stores none. With an access key,
`aws configure --profile trail-harvest`. With a role, a profile in
`~/.aws/config` (temporary credentials renew themselves):

```ini
[profile trail-harvest]
role_arn = arn:aws:iam::123456789012:role/trail-harvest
source_profile = default
region = eu-west-1
```

Permissions needed: `s3:ListBucket` on the bucket, and `s3:GetObject` and
`s3:PutObject` on `<prefix>/*`. `s3:GetBucketVersioning`, on the bucket, is
optional: it is only used to warn when versioning is off.

- **It never deletes anything from the bucket**, and does not upload a damaged
  original (sha256 different from the recorded one, or a chess file that lacks
  games present in the database) over the good copy: it
  reports it and exits with code 1.
- **It reports a file missing on your computer** that the database considers
  saved, **or one it cannot read**, and says whether the bucket has it: it exits with code 1 on every run
  until you recover it. Everything else is still uploaded.
- **It does not replace the database with one holding less data** (empty,
  wrong or from an old copy). If any source has fewer activities, links, games
  or health data than in the bucket, it only uploads new files, without
  replacing any, says what is missing and exits with code 1. If the reduction
  is legitimate, `--allow-shrink` allows it.
- **It reports a file changed in the bucket by someone else** (F-056): on every
  run it compares the size and the ETag of the listing, with no extra requests,
  with what it noted when uploading. It says so **once per change**, with exit
  code 1, and uploads the good one again; with versioning, the changed one is
  kept. What changes on your computer is uploaded without a notice, and logs
  never cause one.
- **Enable versioning on the bucket**: what changes (the database, the current
  chess month) is replaced. Without versioning, it warns on every run
  (if it is allowed to know).
- Keep the bucket **private**: it includes your tracks and health data.
- If it is cut short, the next run goes on with what is missing.
- **Automatic:** `trail-harvest.service` launches it when it finishes; see
  [systemd](#automatic-runs-systemd). Its log: `<data-dir>/logs/s3-YYYY-MM-DD.log`.
- If it fails, **it notifies through the `[notify]` channels** with the reason
  (F-053), whatever `when` says; if all goes well, nothing is sent. Nor with
  `--dry-run` or Ctrl+C.

**Check the copy (`s3 --verify`):** it downloads all of it (in memory, nothing is
saved) and checks that nothing is missing, that each sha256 is the one of what
was uploaded, and that the database is valid and has everything it cites. It
uploads nothing, sends no notices and does not need the data folder. Exit code 0
if all is well. AWS charges for the requests and, beyond the free 100 GB a
month, for the download: with ~8,500 files and ~420 MB, about $0.04 at most.
trail-harvest does not run it by itself: the `sync` notice reminds you if it has
not been run for more than `s3_verify_days` (180).

**Restore**, into a new folder:

```bash
R=~/restored
umask 077      # S3 does not keep permissions: this way only you can read them
aws s3 cp --recursive s3://my-bucket/trail-harvest/files/ "$R/"
aws s3 cp s3://my-bucket/trail-harvest/trail-harvest.db "$R/"
.venv/bin/python -m trail_harvest verify --data-dir "$R"
```

If your credentials are in a profile, add `--profile <profile>` to both `aws` commands.

---

## Verification (`verify`)

```bash
.venv/bin/python -m trail_harvest verify --data-dir ~/datos/trail-harvest
```

Checks that the database and the downloads are complete and consistent
(F-040). **Read-only:** it writes nothing in the data folder (no log, no
lock, no `-wal`/`-shm`), repairs nothing, does not use the network and does
not touch `~/.config`. A complete check (without `--quick` or `--source`) notes
its date in `~/.local/state/trail-harvest/verify.json`, for the reminder in the
notices (`verify_days`). With the author's data it takes a few seconds (it has
to read ~330 MB for the sha256).

| What | Check |
|---|---|
| Database | Schema version, `quick_check` (`integrity_check` with `--full`) and `foreign_key_check`. |
| Permissions | Only your user can enter the data folder. |
| Files (`files`) | They exist and their size and sha256 match what was recorded (no sha256 with `--quick`). |
| Activities | Folder of the downloaded ones; Garmin original; detail (`activity.json`) of Strava exclusives; errors `sync` no longer retries (5 attempts); pending ones. |
| Strava → Garmin links | The Garmin activity has its original, each Strava activity has a single link and the current rules would still create it (`manual` links are not recomputed). |
| Orphans | Files in `garmin/` and `strava/` that are not in the database, temporary files left by an interruption, empty folders. |
| Chess | Each game is in its raw monthly file, and each game of those files is in the database; games without PGN. |
| Consolidation | `chess.pgn` matches the database (if not, run `consolidate`). |

Each finding has a level:

- **error**: something is missing or does not match (a damaged or deleted
  file, a game missing from its file, a damaged database…). Exit code 1.
- **warning**: something worth reviewing (a file the database does not know,
  a link that would not be created today, a sync in progress…). Exit code 0,
  or 1 with `--strict`.
- **info** and **expected**: normal situations that are counted, such as a
  format the provider does not offer or a Strava activity that is not
  downloaded because it is the same as a Garmin one.

With no errors and no warnings it ends with `Todo correcto.` and exit
code 0. Without a database (or with invalid options), exit code 2.

| Option | Effect |
|---|---|
| `--source SOURCE…` | Only those sources (`garmin`, `strava`, `lichess`, `chesscom`, `fics`). |
| `--quick` | Skips the sha256 (existence and size only): for a fast check. |
| `--full` | Full `integrity_check` of the database instead of `quick_check`. |
| `--strict` | Exit code 1 also when there are warnings. |
| `--json` | The full report as JSON on standard output. |
| `--report FILE` | Also saves the JSON report to `FILE` (it cannot be in the data folder). |
| `-v` | Shows every finding, not just three examples of each kind. |

The JSON has `format` (1), `checked_at`, `data_dir`, `options`, `checked`
(how much was checked), `totals` (per level) and `findings`, each with
`level`, `check` (e.g. `file.sha256`), `source`, `id`, `path` and `message`.

- **If a sync is running** it warns (whatever it is writing may show up as a
  failure): better run it again when it finishes. Locks are detected without
  touching them (`/proc/locks`).
- **It does not repair:** it reports. A damaged original is recovered from
  the [backup](#backup-backup); a missing file, often, with another sync (or
  `extract-originals` / `relink`).

---

## Status (`status`)

```bash
.venv/bin/python -m trail_harvest status --data-dir ~/datos/trail-harvest
```

A quick summary of how everything is (F-043), in less than a second.
**Read-only**, like `verify`: it writes nothing in the data folder, does not
use the network and does not compute sha256 (integrity is `verify`'s job).

- **Database:** schema version (current, will be migrated, or newer) and
  size; whether a sync is running.
- **Per source:** activities (total, downloaded, linked to Garmin, pending,
  with errors) or games (total, provisional from GameBot, without PGN, the
  most recent).
- **Last runs** (from `sync_runs`): date, duration, result and news; the
  last successful one if it is not the same; those left unfinished. It also
  says when the pace is not ×1 or the Garmin history is complete. With `-v`,
  the last 10.
- **Consolidation:** whether `chess.pgn` is up to date.
- **Backup:** date, files and errors of the latest snapshot in `backup_dir`
  (read from its `manifest.json`); "destination not reachable" if the disk
  is not mounted, "not configured" if there is no `backup_dir`.
- **Space** of each folder, the database and the `.bak` copies.
- **Needs attention:** last run failed or unfinished, no successful sync in
  more than 7 days, errors that are no longer retried, games without PGN,
  stale `chess.pgn`, backup not configured, older than 30 days or with
  errors.

`--json` gives the same as JSON (`format` 1, stable keys) for scripts or the
reading app; `--source SOURCE…` limits the sources. **The exit code is 0
whenever it can report**, even if something needs attention (`status`
reports; to check, `verify --strict`); 2 without a database.

---

## Automatic runs (systemd)

The PC is not on at fixed times, so instead of cron a **systemd user
timer** is used: one sync 5 minutes after booting and another every day at
13:00, in case it stays on. [deploy/systemd/](deploy/systemd/) has **example**
units, to be copied and adapted to your machine:

| Unit | What it does |
|---|---|
| `trail-harvest.timer` | `OnStartupSec=5min` and `OnCalendar=*-*-* 13:00`: launches the service after each boot and every day at 13:00. If the PC is suspended then, when it wakes up; if it is off, after the next boot. |
| `trail-harvest.service` | `oneshot`: a single [`sync --all`](#all-at-once-sync---all) (Garmin, Strava, Lichess, Chess.com and FICS) with `--max-cooldowns 0` and, afterwards, [`consolidate`](#consolidation-consolidate). |
| `trail-harvest-s3.service` | `oneshot`: the [S3 replica](#s3-replica-s3). Launched by the previous one when it finishes, successfully or not. Without an `[s3]` section it does nothing. |

- **Garmin goes first** so that Strava finds in the database what it has
  just fetched and links it instead of downloading it. Lichess, Chess.com and
  FICS do not depend on any of them and go at the end. FICS goes last: if its
  website rate-limits (429), it waits up to 4 × 5 minutes before giving up.
- If a source fails (no network, block, expired session), the next ones run
  anyway, but **the service ends up `failed`** with the code of the first one
  that failed: you can see it in `systemctl --user --failed` and in `status`
  without looking at the journal. The summary in the journal says which
  source and why. A one-off network outage also leaves it `failed` until the
  next run.
- No terminal (`StandardInput=null`): if the Garmin session, the Strava
  authorization or the Lichess token is missing, it exits with code 3
  instead of waiting. It is fixed by hand with `$TH api-key` / `$TS auth` /
  `$TL token`. Lichess uses the saved token to know the account; without a
  token, its step ends with code 2 (`--user` missing) and the others go on.
  Chess.com and FICS use the username saved with `$TC user` / `$TF user`;
  without it, the same: code 2.
- **`consolidate` goes afterwards** (`ExecStopPost`), and it also runs if
  `sync --all` failed: what is already in the database is still valid. With
  no changes it rewrites nothing.
- It runs with `Nice=10` and I/O in the `idle` class so that it goes
  unnoticed.
- The paths use `%h` (your `$HOME`): repository in
  `~/repositorios/trail-harvest` and data in `~/datos/trail-harvest`. If you
  have them elsewhere, edit `WorkingDirectory`, `DATA_DIR`, the `ExecStart`
  and the `ExecStopPost` in your copy of the `.service` files.
- The sources, their order and their options come from the
  [configuration file](#configuration-file-optional). The service's `--data-dir` overrides its
  `data_dir`; if you have set it there, you can remove `DATA_DIR` and
  `--data-dir` from your copy, so the folder is defined in a single place.
  From then on, the service fails without that file.

> **`--user` is not a sync user.** It means "my user's units" (whoever runs
> the command): the sync runs as your own user and uses your tokens and your
> data folder. systemd has two scopes: the system one
> (`/etc/systemd/system/`, without `--user`) and each user's
> (`~/.config/systemd/user/`, with `--user`). Without `--user`, `systemctl`
> and `journalctl` look in the system one and find nothing.

**Installation** (once). Copy the examples, adapt the copies if needed and
enable the timer:

```bash
cd ~/repositorios/trail-harvest
mkdir -p ~/.config/systemd/user
cp -i deploy/systemd/trail-harvest* ~/.config/systemd/user/
# Edit the copies now if your paths or your schedule are different
systemctl --user daemon-reload
systemctl --user enable trail-harvest.timer
# Make the user manager start with the PC (without this, the 5 minutes
# count from when you log in, not from boot)
loginctl enable-linger "$USER"
```

The timer starts counting at the next boot. To start it right away, add
`--now` to `enable`: if more than 5 minutes have passed since booting, it
launches a sync immediately.

What runs is **your copies**: neither a `git pull` nor switching branches
changes them. After editing them, run `systemctl --user daemon-reload`. To see
whether the examples have changed since you copied them:

```bash
diff deploy/systemd/trail-harvest.service ~/.config/systemd/user/trail-harvest.service
```

**If you installed it with links to the repository** (as the instructions said
until December 2026), remove them first and follow the steps above:

```bash
systemctl --user disable trail-harvest.timer trail-harvest.service trail-harvest-s3.service
```

**Check that it is installed:**

```bash
systemctl --user list-unit-files 'trail-harvest*'  # timer «enabled», services «static»
systemctl --user list-timers --all                 # all your timers: next and last run
systemctl --user status trail-harvest.service      # last run and its code
ls -l ~/.config/systemd/user/                      # your copies
loginctl show-user "$USER" -p Linger               # Linger=yes
```

The service is `oneshot`: it only shows as `active` while it is syncing; the
rest of the time it is `inactive (dead)`, and that is normal. What keeps it
scheduled is the timer. After it has run, `list-timers` shows the next
13:00 run under `NEXT`.

**See all your user's services** (the trail-harvest ones and those started by
the desktop):

```bash
systemctl --user list-units --type=service   # loaded (active, failed…)
systemctl --user list-unit-files             # installed and whether they are enabled
systemctl --user --failed                    # only the ones that failed
```

**Usage:**

```bash
systemctl --user start trail-harvest.service  # run now (waits until it finishes)
journalctl --user -u trail-harvest -b         # output for this boot
journalctl --user -u trail-harvest -b -1      # the one for the previous boot
journalctl --user -u trail-harvest -f         # follow it live
```

If any source fails, `systemctl --user start` ends with "Job for
trail-harvest.service failed": the details are in the summary in the
journal.

In `journalctl`, `-u` filters by unit and `-b` by boot (without `-b`, all of
them). From another user or as root, the equivalent is
`sudo journalctl _SYSTEMD_USER_UNIT=trail-harvest.service -b`.

**Uninstall:**

```bash
systemctl --user disable --now trail-harvest.timer  # stops and disables it
rm ~/.config/systemd/user/trail-harvest{.timer,.service,-s3.service}  # deletes your copies
systemctl --user daemon-reload
loginctl disable-linger "$USER"   # only if nothing else needs it
```

The examples in `deploy/systemd/` and the data are not touched.

---

## Data contract (for the reader app)

- **Permissions:** the data folder is created with `0700`, so only your user
  can read it. If it already existed it is not changed: `verify` warns if others
  can enter, and `chmod 700 <folder>` closes it. If the reader app runs as
  another user, give it access yourself (for example, with a group and `0750`);
  `verify` will keep warning, without counting it as an error.

### File layout

```
<data-dir>/
├── trail-harvest.db
├── logs/garmin-YYYY-MM-DD.log
├── logs/strava-YYYY-MM-DD.log
├── logs/lichess-YYYY-MM-DD.log
├── logs/chesscom-YYYY-MM-DD.log
├── logs/fics-YYYY-MM-DD.log
├── logs/all-YYYY-MM-DD.log         # sync --all: headers and summary
├── logs/consolidate-YYYY-MM-DD.log # consolidate
├── garmin/activities/YYYY/MM/<activity_id>/
│   ├── original.zip     # original file exactly as Garmin delivers it
│   ├── original.fit     # extracted FIT (if the zip contains a single .fit)
│   ├── original.gpx     # extracted GPX (if the zip contains a single .gpx: imported activities)
│   ├── original.tcx     # extracted TCX (if the zip contains a single .tcx: imported activities)
│   ├── activity.gpx     # if gpx was requested and exists
│   ├── activity.tcx     # if tcx was requested and exists
│   ├── activity.json    # if json was requested: full activity detail
│   └── summary.json     # always: activity summary exactly as it comes from the listing
├── garmin/health/YYYY/MM/YYYY-MM-DD.json        # (v4) health data of the day: {"metrics": {"sleep": {"fetched_at", "response"}, …}}
├── strava/activities/YYYY/MM/<activity_id>/     # only Strava-exclusive activities
│   ├── activity.json    # detail: full detail (GET /activities/{id})
│   ├── streams.json     # streams: per-point series, keyed by type
│   ├── laps.json        # laps
│   ├── activity.gpx     # gpx: generated from the streams (if there is GPS)
│   └── summary.json     # always: listing summary
├── chess/<platform>/<account>/YYYY/MM.<ext>     # (v3) raw games, one file per month
└── consolidate/                                 # generated by consolidate, not sync (F-036)
    └── chess.pgn        # all games in a single PGN (F-035)
```

- `YYYY/MM` comes from the activity's **local** date (`startTimeLocal` in
  Garmin, `start_date_local` in Strava).
- Strava activities that are Garmin duplicates have no folder: they are in
  `activities` with `status='done'`, `local_path` `NULL` and a row in
  `activity_links`. Exception: those downloaded as exclusive and linked
  later (`relink`, F-025) **keep** their folder and files. To know whether
  an activity is a duplicate, look at `activity_links`, not `local_path`.
- `streams.json` is what Strava returns with `key_by_type=true`: an object
  `{"time": {"data": [...]}, "latlng": {"data": [[lat, lon], ...]}, ...}`.
  `activity.gpx` is generated by trail-harvest (`creator="trail-harvest …"`).
- If the zip contains a single `.fit`, `.gpx` or `.tcx`, it is also saved
  extracted (`original.fit`, `original.gpx` or `original.tcx`); there is at
  most one of the three. If it contains several files, only `original.zip`
  is saved. If Garmin returns the original uncompressed (a loose FIT, GPX or
  TCX), only `original.fit`, `original.gpx` or `original.tcx`, with no zip.
- `original.gpx` (the file that was uploaded to Garmin, e.g. from Runtastic,
  with its original `creator`) is **not** the same as `activity.gpx` (an
  export generated by Garmin if `--formats gpx` is requested). Both may
  exist.
- All files are written atomically (temporary file + `rename`). An activity
  only shows as `done` when all its files are on disk.
- The exact list of each activity's files is in the `files` table: it is
  better to query it than to assume what exists.
- **Chess** *(v3)*: `<platform>` is `lichess`, `chesscom` or `fics`;
  `<account>`, your own username in lowercase; `YYYY/MM`, a **UTC** month:
  the month of the game's **start** in Lichess and FICS, and of its **end**
  in Chess.com (that of the archive in which it publishes it; a
  correspondence game may have started months earlier). For the game's date,
  use `chess_games.played_at_utc`, not the path. The content is what the
  platform provides, untouched: `ndjson` (Lichess, one game per line), `json`
  (Chess.com, the month's archive) or `pgn` (FICS: the month's games as
  ficsgames.org provides them, with `{[%emt …]}`, sorted by start, a blank
  line between games and `\n` line endings). In `ndjson` new games are
  appended at the end and existing ones do not change; a Chess.com `json` is
  replaced entirely by the month's most recent response (which includes the
  earlier ones); in `pgn`, a stored game does not change (if the website
  gives another version, it warns and keeps the stored one, as in the
  database), unless it came from GameBot: then the website one replaces it. Each game points to its file in
  `chess_games.raw_path`.
- `consolidate/` is **derived**: it is generated by `consolidate` from the
  database and the downloaded data, and can be deleted and regenerated. Its
  content is described in [Consolidation](#consolidation-consolidate). The
  path is configurable with `consolidate_dir`. The games in `chess.pgn` are
  linked to the database through `Platform` + `PlatformGameId`
  (= `chess_games.source` + `game_id`).

### SQLite schema

Versioned with `PRAGMA user_version` (current version: **4**). The app must
check it before reading and warn if it is higher than the one it knows. The
database is in WAL mode, so it can be read while the collector writes.

Versions (each one only **adds**; what came before does not change):

| Version | Changes |
|---|---|
| 1 | `activities`, `files`, `sync_runs`, `sync_state`. |
| 2 | `activities.origin` and `activity_links` (Strava). |
| 3 | `chess_games` (chess). An app that understands v2 can read the activities of a v3 database without changes. |
| 4 | `health_files` and `health_metrics` (daily health data). |

The database migrates itself the first time a `sync` (of any collector) runs
with the new code.

Conventions:
- UTC instants in ISO 8601 with `Z`: `2026-05-01T07:00:00Z`.
- Activity local time in ISO 8601 without a zone: `2026-05-01T09:00:00`.
- Paths relative to `--data-dir`, with `/`.
- `activity_id` is `TEXT`, so that it works for any platform.

#### `activities`: one row per known activity

| Column | Type | Description |
|---|---|---|
| `source` | TEXT | `'garmin'` or `'strava'`. |
| `activity_id` | TEXT | Id on the platform. PK: `(source, activity_id)`. |
| `start_time_utc` | TEXT | Start in UTC. |
| `start_time_local` | TEXT | Start in the activity's local time. |
| `activity_type` | TEXT | Type as the platform gives it: Garmin `running`, `trail_running`…; Strava `Run`, `TrailRun`, `Ride`… |
| `name` | TEXT | Activity name. |
| `distance_m` | REAL | Distance in metres. |
| `duration_s` | REAL | Duration in seconds (Strava: `elapsed_time`). |
| `summary_json` | TEXT | Full summary from the listing (JSON). |
| `local_path` | TEXT | Activity folder (relative). `NULL` until it is downloaded, and for duplicates linked when listing or before downloading. A duplicate linked after being downloaded (`relink`) keeps its own. |
| `status` | TEXT | `pending` · `done` · `error`. |
| `error_msg` | TEXT | Last error, if `status='error'`. |
| `attempts` | INTEGER | Finished download attempts (successful or with an error). |
| `first_seen_at` | TEXT | When it first appeared in a listing (UTC). |
| `last_attempt_at` | TEXT | Last download attempt (UTC). |
| `downloaded_at` | TEXT | When it became `done` (UTC). |
| `origin` | TEXT | *(v2)* Who recorded the activity, if known: `garmin`, `polar`, `runtastic`, `strava`, `manual`. Today only Strava fills it in; `NULL` if unknown. |

#### `files`: each activity's files

| Column | Type | Description |
|---|---|---|
| `source`, `activity_id` | TEXT | FK to `activities`. |
| `format` | TEXT | Garmin: `original_zip`, `original_fit`, `original_gpx`, `original_tcx`, `gpx`, `tcx`, `json`, `summary`. Strava: `detail`, `streams`, `laps`, `gpx`, `summary`. `original_gpx`/`original_tcx` (F-020) are the original extracted from the zip; `gpx`/`tcx`, Garmin's exports. An app that does not know them can ignore them: the other formats do not change. |
| `rel_path` | TEXT | Relative path of the file (`NULL` if not available). |
| `size_bytes` | INTEGER | Size. |
| `sha256` | TEXT | Hash of the content. |
| `status` | TEXT | `done` · `unavailable` (does not exist on the platform). |
| `created_at` | TEXT | When it was recorded (UTC). |

PK: `(source, activity_id, format)`.

#### `sync_runs`: run history

`id`, `source`, `started_at`, `finished_at`, `mode` (`sync`), `found` (new
ones discovered), `downloaded`, `failed`, `pending_remaining`,
`stopped_reason` (`NULL` if it ended normally; `interrupted`,
`rate_limited`, `daily_limit` (Strava), `server_error`, `auth_required`,
`source_error`, `crash: …`), `exit_code`, `args_json` (options used).

> `--dry-run` does not write to the database, so it does not appear here
> (the `dry-run` value of `mode` is reserved).

#### `sync_state`: internal key/value state per `source`

Garmin uses `backfill_next_start` (position the `--full` listing has reached);
Strava, `backfill_before` (cursor: start epoch). Both use `backfill_complete`
(`'1'` when the whole history has been listed) and
`pace_factor`/`pace_success_streak` (adaptive pace). The app does not need to
read it.

#### `activity_links`: the same activity in two sources *(v2)*

| Column | Type | Description |
|---|---|---|
| `source`, `activity_id` | TEXT | The duplicate activity (today: `strava`). FK to `activities`. |
| `linked_source`, `linked_activity_id` | TEXT | The one considered the original (today: `garmin`). FK to `activities`. |
| `method` | TEXT | `external_id` (Strava stores the Garmin id), `start_time` (time ±60 s and duration ±5 %) or `manual` (reserved). |
| `created_at` | TEXT | When it was linked (UTC). |

PK: `(source, activity_id, linked_source, linked_activity_id)`. For a
"timeline" without duplicates, just leave out the activities that appear as
`(source, activity_id)` in this table. Links are created when listing,
before downloading or with `relink` (F-025), always with the same methods; a
duplicate may have its own files if it was downloaded before being linked.

#### `chess_games`: one row per chess game *(v3)*

The table exists since v3. It is filled by Lichess, Chess.com and FICS.
Games do not go through `activities` or `files`: the listing already
contains the whole game, so there is no download queue.

| Column | Type | Description |
|---|---|---|
| `source` | TEXT | `'lichess'`, `'chesscom'` or `'fics'`. |
| `game_id` | TEXT | Id on the platform. PK: `(source, game_id)`. In FICS, `FICSGamesDBGameNo` (the same one GameBot uses). |
| `account` | TEXT | Your own account it was downloaded with (as the platform writes it). |
| `played_at_utc` | TEXT | Game start in UTC. In Chess.com, from `start_time` or the PGN; if missing, the end. In FICS, from the PGN's `Date`/`Time` (server time). |
| `white`, `black` | TEXT | Users playing white and black. |
| `my_color` | TEXT | `white` · `black` (`NULL` if unknown). |
| `result` | TEXT | In PGN notation: `1-0`, `0-1`, `1/2-1/2` or `*` (unfinished). |
| `my_result` | TEXT | `win` · `draw` · `loss` from `account`'s point of view; `NULL` if it did not finish. |
| `speed` | TEXT | Time control category according to the platform: `bullet`, `blitz`, `rapid`, `classical`, `correspondence`… (FICS: `lightning`, `blitz`, `standard`, `untimed`). |
| `time_control` | TEXT | Time control as is: `300+3` (s + increment), `1/86400` (per move)… |
| `rated` | INTEGER | `1` rated, `0` unrated, `NULL` if unknown. |
| `variant` | TEXT | `standard`, `chess960`… |
| `eco`, `opening` | TEXT | ECO code and opening name, if the platform provides them. |
| `my_rating`, `opp_rating` | INTEGER | Your rating and your opponent's at the start. |
| `url` | TEXT | Link to the game (`NULL` in FICS). |
| `pgn` | TEXT | Full PGN, if the platform provides it. |
| `raw_json` | TEXT | The game exactly as it arrived (JSON). In FICS, `{"tags": {…PGN header…}, "move_times_s": [seconds for each half-move], "via": "web"}`; with `"via": "gamebot"` and `"move_times_s": null` if it was fetched through GameBot while the website was not responding (it is replaced when the website provides it). |
| `raw_path` | TEXT | Raw file containing it (relative, see *Layout*). |
| `fetched_at` | TEXT | When it was recorded (UTC). |

A finished game does not change: if it arrives again, it is ignored.
Exception: in FICS, a game fetched through GameBot (`raw_json.via =
'gamebot'`, without times) is replaced by the website one as soon as the
website provides it.

#### `health_files` and `health_metrics`: daily health data *(v4)*

Only the index: the values are in the files.

| Table | Columns |
|---|---|
| `health_files` | `source` (`garmin`), `day` (`YYYY-MM-DD`, local), `rel_path`, `size_bytes`, `sha256`, `updated_at`. PK: `(source, day)`. |
| `health_metrics` | `source`, `day`, `metric` (`steps`, `sleep`, `heart_rate`…), `status` (`data` · `no_data` · `unavailable`: the key gives no access), `checked_at` (last time it was requested, UTC). PK: `(source, day, metric)`. |

### Example queries

```sql
-- Downloaded activities with their FIT
SELECT a.start_time_local, a.activity_type, a.name, f.rel_path
FROM activities a
JOIN files f ON f.source = a.source AND f.activity_id = a.activity_id
WHERE a.status = 'done' AND f.format = 'original_fit' AND f.status = 'done'
ORDER BY a.start_time_utc DESC;

-- Original of each Garmin activity: the FIT or, if there is none, the imported GPX/TCX
SELECT a.start_time_local, a.name, f.format, f.rel_path
FROM activities a
JOIN files f ON f.source = a.source AND f.activity_id = a.activity_id
WHERE a.source = 'garmin' AND f.status = 'done'
  AND f.format IN ('original_fit', 'original_gpx', 'original_tcx')
ORDER BY a.start_time_utc;

-- How much is left, by source?
SELECT source, status, COUNT(*) FROM activities GROUP BY source, status;

-- Chess (v3): record by platform and time control
SELECT source, speed, my_result, COUNT(*) FROM chess_games
WHERE rated = 1 GROUP BY source, speed, my_result;

-- Timeline: all activities, without the linked duplicates
SELECT a.source, a.start_time_local, a.activity_type, a.name, a.origin
FROM activities a
WHERE NOT EXISTS (SELECT 1 FROM activity_links l
                  WHERE l.source = a.source AND l.activity_id = a.activity_id)
ORDER BY a.start_time_utc;
```

---

## Code structure

> The design, the decisions taken, the tests and how to add a new collector
> (e.g. Strava) are in [docs/DESARROLLO.md](docs/DESARROLLO.md) (in Spanish).

```
trail_harvest/
├── cli.py            # sync --all / sync SOURCE… / consolidate
├── config.py         # config.toml: data_dir, sources, consolidate_dir, backup_dir, notify, s3 and per-source options
├── notify.py         # notify: Telegram and email, credentials (0600), when to notify after sync
├── summary.py        # what is new and the totals per source, for the notifications
├── s3.py             # s3: incremental replica in a bucket (optional boto3)
├── backup.py         # backup: validated database snapshot and incremental mirror of the originals
├── verify.py         # verify: integrity of the database, files, links, orphans and chess (read-only)
├── status.py         # status: global status per source, runs, consolidation, backup and space (read-only)
├── consolidate/
│   ├── run.py        # consolidate: directory, read-only database, write only if changed
│   └── chess.py      # chess.pgn: all games in a single PGN, added tags
├── collectors/garmin/
│   ├── cli.py        # argparse: api-key / login / sync / extract-originals
│   ├── personal_api.py # Personal API: key, token cache, HTTP client
│   ├── auth.py       # login: credentials, MFA, token-only session
│   ├── client.py     # GarminSource protocol, garminconnect adapter, errors
│   ├── listing.py    # pagination, incremental stop, date filter
│   ├── download.py   # download of one activity, layout, atomic writes
│   ├── extract.py    # extract-originals: extract locally the original of already-downloaded zips
│   ├── sync.py       # GarminCollector: listing and download (on top of common/runner.py)
│   └── models.py     # dataclasses and enums
├── collectors/garmin_health/
│   ├── cli.py        # argparse: sync
│   ├── metrics.py    # what is requested, whether it has data, split by day
│   ├── store.py      # one file per day (0600) and index reading
│   └── sync.py       # HealthCollector: pending days, ranges, repeating recent ones
├── collectors/lichess/
│   ├── cli.py        # argparse: token / sync
│   ├── client.py     # token (0600), HTTP client, NDJSON export, errors
│   ├── models.py     # options, result, Lichess game → chess_games
│   └── sync.py       # LichessCollector: batches, cursor with games in progress, count
├── collectors/chesscom/
│   ├── cli.py        # argparse: user / sync
│   ├── client.py     # username (0600), public API HTTP client, errors
│   ├── models.py     # options, result, Chess.com game → chess_games
│   └── sync.py       # ChesscomCollector: months, cursor with margin, count
├── collectors/fics/
│   ├── cli.py        # argparse: user / sync
│   ├── client.py     # username (0600), ficsgames.org website (cookie, zip), telnet: finger and GameBot
│   ├── models.py     # options, result, PGN game → chess_games (server time, %emt)
│   └── sync.py       # FicsCollector: years backwards, stop by finger, count
├── collectors/strava/
│   ├── cli.py        # argparse: auth / sync / relink
│   ├── auth.py       # OAuth2: local callback server, tokens, renewal
│   ├── client.py     # StravaSource protocol, HTTP client, budget, errors
│   ├── listing.py    # listing with `before` cursor, duplicate detection
│   ├── download.py   # download, layout, GPX from streams
│   ├── sync.py       # StravaCollector: duplicates, re-check, budget
│   ├── relink.py     # relink: link already-downloaded exclusive activities to Garmin
│   └── models.py     # dataclasses, enums, probable origin
└── common/
    ├── runner.py     # common base of a sync: lock, sync_runs, pace, stop, summary
    ├── chess.py      # chess: own colour and result, raw layout, NDJSON, PGN
    ├── db.py         # schema, migrations, queries (generic by source)
    ├── pacing.py     # pauses with jitter, backoff and retries
    ├── fsutil.py     # atomic writes, run lock
    └── logging_setup.py
deploy/systemd/       # timer + services: sync after boot, consolidate and S3 replica
```

Only `client.py` and `auth.py` import `garminconnect`. If the library
changes (it does often), they are the only modules that need touching. The
Personal API lives in `personal_api.py` with `requests`. Both sources follow
the same `GarminSource` protocol, so the listing, the queue, the pauses and
the layout are identical.

Strava only uses `requests`. It shares `common/` with Garmin (orchestration,
database, pauses and retries, atomic writes, logging) and the same database.

---

## License

Copyright (C) 2026 alidhaey

This program is free software: you can redistribute it and/or modify it
under the terms of the **GNU General Public License** as published by the
Free Software Foundation, either version 3 of the License, or (at your
option) any later version (`GPL-3.0-or-later`).

This program is distributed in the hope that it will be useful, but
**without any warranty**; without even the implied warranty of
merchantability or fitness for a particular purpose. The full text is in
[LICENSE](LICENSE).
