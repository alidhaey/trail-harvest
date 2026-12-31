# Getting started guide

> English translation of [GUIA.md](GUIA.md). The Spanish version is the
> reference: if they differ, it is the one that is up to date.

For anyone new to trail-harvest: what it does, how to set it up the first
time and which cases it covers. The details of each command (every option,
exit codes, data format) are in the [README](../README-en.md); this guide
covers only what you need to get started.

---

## 1. What it does

Your workouts are on Garmin Connect or Strava, and your chess games on
Lichess, Chess.com or FICS. They are yours, but they live on someone else's
servers: if a platform shuts down, changes its terms or you lose the
account, they go with it.

**trail-harvest brings a copy of that data to your own machine and keeps it
up to date.** It is a personal, command-line application that runs on your
PC or on a server of yours (a cloud one too).

- **It keeps the originals exactly as each platform provides them** (for
  example, the FIT file from your Garmin watch), plus an index in an SQLite
  database so you know what you have.
- **It only downloads what is missing.** The first run fetches your whole
  history; later runs, only what is new.
- **It never deletes** anything it has downloaded.
- **It does not upload your data anywhere.** It only talks to the platforms
  to read your account, within their usage limits.

What it is **not**: it is not an app for charts or training analysis. It is
the store. What it keeps is in open formats (FIT, GPX, JSON, PGN, SQLite)
that you can open with other programs.

### Five ideas worth knowing from the start

1. **Everything goes into one data folder** (in this guide,
   `~/datos/trail-harvest`). Always use the same one for every source.
2. **It can be stopped and restarted.** If the network drops, you shut the
   machine down or press Ctrl+C, run the same command again: it carries on
   where it left off.
3. **`--dry-run` shows what it would do without writing anything.** Always
   use it the first time.
4. **If Garmin Connect sends your activities to Strava, Garmin goes
   first.** In that case almost all your Strava activities are copies of
   the Garmin ones. trail-harvest recognises them and does not download them
   twice, but only if Garmin is already synced. If you do not use the two
   platforms that way, that is fine: each case is
   [further down](#how-garmin-and-strava-relate).
5. **Keys and passwords are not stored in the data folder**, but in
   `~/.config/` with permissions for you only, and they are never written
   to the logs.

---

## 2. First use, step by step

### What you need

- Linux (or macOS) with **Python 3.12 or later**.
- An account on at least one of the platforms: Garmin Connect, Strava,
  Lichess, Chess.com or FICS.
- Disk space: a few hundred megabytes for several years of workouts.

### Step 1. Install

```bash
git clone https://github.com/alidhaey/trail-harvest.git
cd trail-harvest
python3 -m venv .venv
.venv/bin/pip install -c constraints.txt -e .
```

(If `.venv/bin/pip` does not exist, the README explains the alternative
under *Installation*.)

The examples in this guide use two variables to keep the commands short.
Define them in each new terminal, from the `trail-harvest` folder:

```bash
PY=.venv/bin/python
DATA=~/datos/trail-harvest      # your data folder (created automatically)
```

### Step 2. Connect your accounts (only the ones you use)

Each platform is connected once. None of these commands takes the password
as an argument: they ask for it without showing it.

| Platform | What you need | Command |
|---|---|---|
| Garmin Connect | A *Personal API* key, created in your Garmin account | `$PY -m trail_harvest.collectors.garmin api-key` |
| Strava | Your own "app", created at strava.com/settings/api (free, two minutes) | `$PY -m trail_harvest.collectors.strava auth --client-id YOUR_CLIENT_ID` |
| Lichess | A token with no permissions, created in your Lichess account (it tells it your username; without it you must give `--user` on every sync and `sync --all` cannot run it) | `$PY -m trail_harvest.collectors.lichess token` |
| Chess.com | Just your username | `$PY -m trail_harvest.collectors.chesscom user YOUR_USERNAME` |
| FICS | Just your username | `$PY -m trail_harvest.collectors.fics user YOUR_USERNAME` |

The README walks through each case: where to create the Garmin key, which
box to tick on Strava to include your private activities, and so on.

### Step 3. Look before downloading

```bash
$PY -m trail_harvest.collectors.garmin sync --data-dir $DATA --since 2026-12-01 --dry-run
```

It shows which activities it would download since that date. **It writes
nothing**: no files, no database, no log.

### Step 4. A small first download

```bash
$PY -m trail_harvest.collectors.garmin sync --data-dir $DATA --since 2026-12-01 --limit 2 -v
ls -R $DATA/garmin | head -20
```

It downloads just two activities and shows where they went. If the command
ends without errors (`echo $?` prints `0`), everything is connected.

### Step 5. Fetch the whole history

```bash
$PY -m trail_harvest.collectors.garmin sync --data-dir $DATA --full
$PY -m trail_harvest sync --all --data-dir $DATA
```

The first command goes through **all** your Garmin history (`--full`;
without it, Garmin only looks for what is new since the last known
activity). The second runs the other sources, one after another, and from
then on it is the only command you need to catch up.

The first time can take hours if you have years of activities: it goes
slowly on purpose so as not to overload the platforms. If it stops, run the
same command again.

If you do not use Garmin, skip the first command. If you only use some
sources, name them: `sync strava lichess --data-dir $DATA`.

### Step 6. See how it went

```bash
$PY -m trail_harvest status --data-dir $DATA
```

A summary in under a second: how many activities and games you have, when
the last sync was and whether anything needs your attention.

---

## 3. Cases it covers

### Keep all your Garmin activities

```bash
$PY -m trail_harvest.collectors.garmin sync --data-dir $DATA --full
```

It goes through your whole Garmin Connect history and keeps, for each
activity, the **original file from your watch** (FIT) and its summary. It
manages about 350–400 activities an hour; a thousand activities take about
3 hours. If Garmin asks it to slow down, it slows down by itself.

Result: one folder per activity, organised by year and month.

```
~/datos/trail-harvest/garmin/activities/2026/12/<id>/
├── original.fit      # what your watch recorded
└── summary.json      # distance, time, sport type…
```

### Keep your Strava activities

```bash
$PY -m trail_harvest.collectors.strava sync --data-dir $DATA
```

It lists your whole Strava history and downloads, for each activity, the
detail, the GPS track (as GPX), the laps and the heart rate, cadence, etc.
series. If an activity is a copy of a Garmin one you already have, it
**links** it instead of downloading it again (see the next section).

Strava does not provide the original file recorded by the device, only
that data: the GPX is generated from it.

Strava allows about 330 downloaded activities a day. If you have more, the
command stops by itself and finishes over the following days.

### How Garmin and Strava relate

trail-harvest is designed for one particular case: **a Garmin watch, with
Garmin Connect allowed to send each activity to Strava**. That way the
same activity is on both platforms, and the good copy is the Garmin one,
because it keeps the watch's original file. That is why Garmin is synced
first and the Strava copies are only linked.

But that relationship does not have to exist. Every combination works:

| Your case | What trail-harvest does |
|---|---|
| Garmin sends your activities to Strava | It keeps the Garmin original and links the Strava copy without downloading it. Whatever reached Strava another way (another watch, the phone app) is downloaded. Sync Garmin first. |
| You only use Strava (no Garmin, or another watch) | Do not connect Garmin. Everything is downloaded from Strava and the order does not matter. |
| You only use Garmin | Do not connect Strava. |
| You use both, but they are not connected | Each platform keeps its activities separately: there are no copies to link. |

**One case to bear in mind:** if you record the same session with two
devices at once (a Garmin and another watch that uploads to Strava) and
they start in the same second, or almost together and with the same
duration, trail-harvest takes them as the same activity and does not
download the Strava one. The README explains the exact rules (*Strava*
section, "Garmin duplicates").

### Keep your chess games and gather them in a single PGN

```bash
$PY -m trail_harvest sync lichess chesscom fics --data-dir $DATA
$PY -m trail_harvest consolidate --data-dir $DATA
```

The first command fetches all your games from each platform. The second
creates `consolidate/chess.pgn`: **all your games together in a single
file**, sorted by date, ready to open in any chess program. Each game says
which platform it comes from.

`consolidate` only reads what was downloaded: if you delete the PGN, it is
generated again without asking the platforms for anything.

### Keep everything up to date without thinking about it

With systemd (Linux's service manager), trail-harvest runs by itself **5
minutes after the machine starts** and, if it stays on, **every day at
13:00**: it syncs every source and regenerates the PGN. It is installed once:

```bash
mkdir -p ~/.config/systemd/user
cp -i deploy/systemd/trail-harvest* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable trail-harvest.timer
loginctl enable-linger "$USER"
```

The files in the repository are examples; the ones in use are your copies, in
`~/.config/systemd/user/`. If the repository or your data are not in
`~/repositorios/trail-harvest` and `~/datos/trail-harvest`, fix the paths in
the copies. It starts working at the next boot.

The time can be changed (see [below](#4-on-a-pc-or-on-a-server)).

### Get a message when there is something new or a failure

When each `sync` ends, including the automatic one, trail-harvest can send
you a summary on Telegram (its text is in Spanish). It is set up once:

**1. Create a bot.** In Telegram, open **@BotFather** (the one with the
verification mark), send `/newbot` and answer its two questions:

| It asks for | Requirements | Example |
|---|---|---|
| Name: the one shown in the chat | Free text; it can be changed later | `Trail Harvest` |
| Username: the bot's, not yours | Unique in Telegram, 5 to 32 unaccented letters, digits or `_`; ends in `bot`; no `@` | `my_trail_harvest_bot` |

It gives you a **token**. Treat it as a password: whoever has it controls
the bot. If it leaks, `/revoke` in @BotFather cancels it and creates another.

**2. Connect it.** Paste the token (nothing is shown while pasting), send any
message to your bot when asked, and confirm the chat:

```bash
$PY -m trail_harvest notify telegram
```

You get a test message, and only then is the configuration saved.

**Would you rather use a group or channel you already have?**

- **Group:** add the bot as a member. When the command asks you to write to
  it, send `/start` in the group and confirm that chat.
- **Channel:** add the bot as an administrator allowed to post, and name the
  channel yourself: `notify telegram --chat-id=@your_channel`, or its
  identifier if it is private (a number starting with `-100`).

**3. How to read the messages.** They only arrive if something was
downloaded or a source failed; if there is nothing to tell, nothing is sent.
For example:

```
trail-harvest: 4 descargadas, fallos en garmin-health

✓ garmin: ok · 1 nuevas, 1 descargadas
✗ garmin-health: con fallos (se reintentarán) · 3 días nuevos, 8 días incompletos (falta: food)
```

That is: 4 items downloaded and a failure in `garmin-health`, with 3 new days
and 8 incomplete ones. An **incomplete** day is saved except for what is in
brackets (here, food), which is requested again on the next run.

To also see what the new items add up to (kilometres, wins and losses…) and
your resulting totals, put this in `~/.config/trail-harvest/config.toml`:

```toml
[notify]
summary = true
```

It can also send email (`notify email`). That, and how to choose when it
notifies, is in the [README](../README-en.md#notifications-notify).

### Make a backup on another disk

```bash
$PY -m trail_harvest backup --data-dir $DATA --output /media/usb/trail-harvest-backup
```

It copies the database and all the originals to another disk (a USB drive,
a NAS). The first time it copies everything; after that, only what is new.
It never deletes anything from the destination, and it warns you if the
destination is on the same physical disk as the data (that does not
protect against a disk failure).

### Check that everything is fine

```bash
$PY -m trail_harvest status --data-dir $DATA   # quick summary
$PY -m trail_harvest verify --data-dir $DATA   # thorough check
```

`verify` checks that every file is still there and unchanged (with its
sha256 fingerprint), that the database is healthy and that it matches what
is on disk. It takes a few seconds. Both commands only read: they change
nothing.

### Recover the data after a disaster

If you lose the disk, the backup is restored into a new folder and checked
with `verify`. The exact steps are in the README (*Backup* section). The
platform keys are not in the backup: you connect the accounts again as in
[step 2](#step-2-connect-your-accounts-only-the-ones-you-use).

---

## 4. On a PC or on a server

trail-harvest works the same on both. What changes:

| | PC | Server (cloud too) |
|---|---|---|
| When it runs | At start-up and every day at 13:00 (the included timer) | The same; almost always the daily run |
| Connecting Strava | `auth` opens the browser | `auth --manual`: it gives you an address to open on another machine |
| Connecting Garmin | `api-key` asks for it at the keyboard | The same (or via standard input, from a password manager) |
| Backup | To a USB drive or a NAS | To another volume, or to another machine mounted as a folder |

**Changing the time of the daily run.** In your copy,
`~/.config/systemd/user/trail-harvest.timer`, change the time in `OnCalendar`:

```ini
OnCalendar=*-*-* 04:00
```

and apply the change:

```bash
systemctl --user daemon-reload
```

**Privacy in the cloud.** On someone else's server, the provider has
physical access to the disk. If that worries you, use an encrypted volume
for the data folder.

---

## 5. Where your data ends up

```
~/datos/trail-harvest/
├── trail-harvest.db     # the index: what there is, where it came from, what is missing
├── garmin/              # Garmin originals, one folder per activity
├── strava/              # only the activities that were not on Garmin
├── chess/               # raw games, one file per month and platform
├── consolidate/         # derived files, such as chess.pgn (regenerated)
└── logs/                # what happened in each run
```

Keys and tokens are kept separately, in `~/.config/` (permissions for you
only).

---

## 6. If something goes wrong

Each command ends with a code that says what happened (`echo $?` right
after). The most common ones:

| Code | What it means | What to do |
|---|---|---|
| 0 | All good | Nothing |
| 1 | It finished, but something failed | Run it again: what failed is retried |
| 3 | The session or the key is no longer valid | Connect that account again (step 2) |
| 4 | Another run is already in progress | Wait for it to finish |
| 75 | The platform asks to wait (usage limit) | Run it again later: progress is saved |
| 130 | Interrupted (Ctrl+C) | Run it again whenever you like |

The log of each run, with every detail and no passwords, is in
`~/datos/trail-harvest/logs/`.

---

## 7. Where to go next

- [README](../README-en.md): every command with its scenarios and options,
  the configuration file and the data format.
- [ROADMAP](../ROADMAP-en.md): what the application does today and what it
  will do.
