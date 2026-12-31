# whisker-local

Your Litter-Robot 4 history in your own database, with long-term trends and health alerts for each cat.

## What it does

- **Tracks trends:** each cat's weight, visits and visit length over weeks, months and years, in Grafana charts.
- **Warns you on Discord:** no visits, frequent trips, weight changes, longer or overnight visits, a full drawer, low litter, or a robot that's offline.
- **Sums it up:** a daily recap, and a weekly report that points out unusual weeks and slow changes.
- **Helps at the vet:** `/vet` makes a PDF about one cat, and `/vomit` logs vomiting and hairballs for it.
- **Shares the chores:** takes turns on the drawer and litter, and can ask who did it.

`/vet`, `/vomit` and the "who did it?" buttons need the optional [Discord bot](docs/discord-bot.md).

## Why keep your own copy?

- **You control it.** The history sits in a MariaDB database on your own computer. Query it, back it up, or use it in other tools.
- **It lasts.** Nothing is deleted after a set time, and what's been collected stays yours if you cancel a plan or Whisker changes its app.
- **It's free.** In Whisker's own app, longer history and pattern tracking are part of the paid [Whisker+](https://www.litter-robot.com/whisker-plus) plan (checked December 2026). This was built on an account with Whisker+ and [hasn't been tested without it](#good-to-know).

New data still comes from Whisker's cloud: every 15 minutes it reads your robot's activity and each cat's weight and visits, using your own Whisker login.

> **Unofficial.** Not affiliated with or endorsed by Whisker. It uses a private API that can change or be blocked at any time. Check Whisker's terms and decide for yourself whether to use it.
>
> **Not veterinary advice.** Alerts can be late, wrong or missing. A cat that is straining or not peeing needs a vet immediately.

## What you need

- A **Litter-Robot 4** and a Whisker account that signs in with email and password, with a profile and weight for each cat.
- A computer that stays on, with **Docker**.
- Optional: a **Discord** webhook for alerts.

## Install

### Docker Compose

```bash
git clone https://github.com/FineChAInesium/whisker-local.git
cd whisker-local
./setup.sh
```

`setup.sh` asks for your Whisker login, time zone and an optional Discord webhook, then starts the database, the collector and Grafana. The first start also loads the robot's older history, which takes a few minutes.

Charts are at `http://<your server>:3000`. Log in as `admin` with the password from `grep GRAFANA_ADMIN_PASSWORD .env`.

Already run MariaDB? Use `./setup.sh --external-db`; it creates the database and logins for you. MySQL is not supported.

### Unraid

1. Install a **MariaDB** container from **Apps** if you don't have one.
2. Install **whisker-local** from **Apps**. Fill in your Whisker login, the server's IP as the database address, a made-up database password, and your MariaDB root password (used once to create the database).
3. The container log should show `Logged in to Whisker`, then a line per cat.

For charts, also fill in **Grafana database password**, install **Grafana** from Apps, add a MySQL data source (database `whisker`, user `grafana_ro`, session timezone `+00:00`) and import [`grafana/whisker-import.json`](grafana/whisker-import.json).

## Alerts

| Alert | When |
|---|---|
| 🚨 No visits | A cat has no visit for 24 h while the robot is online |
| ⚠️ Frequent trips | 3 visits within 2 hours, told the same day (`FREQUENT_VISITS`, `FREQUENT_HOURS`) |
| ⚠️ Visits high/low | Yesterday's count is far from that cat's 28-day normal |
| ⚠️ Low days in a row | At 60% or less of normal two days running; sent once per stretch |
| ⚠️ Weight change | The 7-day median is 5% or more off the 28 days before |
| ⚠️ Long visits | Visits run clearly longer than normal over 3 days, or several very long ones in a day |
| ⚠️ Overnight visits | More than usual between 00:00 and 06:00 |
| 🗑️ Drawer full | Once a day until emptied; `DRAWER_ROTATION=Alex,Sam` takes turns, and emptying it early counts as one |
| 🪣 Litter low | Once a day at 70% or below, taking turns the same way (`LITTER_ROTATION`, `LITTER_LOW_PCT`) |
| 🔧 📡 | Robot fault or offline |
| 🚨 Collection stopped | No successful check for an hour, e.g. Whisker's API changed |
| 🐾 📊 | Daily recap, and a weekly report that points out unusual weeks and slow changes (one message when both are due) |

Pattern alerts need 10 days of history for a cat. Each alert is sent once. Thresholds and all other settings are in [`.env.example`](.env.example); after changing `.env`, run `./setup.sh` again.

## Good to know

- **Matching visits to cats:** Whisker's own per-cat history is used first. It only covers about a week, so older visits are matched by weight and left unmatched when two cats are too close to tell apart. Cats of similar weight will have many unmatched visits.
- **Whisker+:** this was developed with an active Whisker+ membership. Whether Whisker provides the same per-cat history without one is untested; if not, matching by weight takes over.
- **Visit length** is the time from "Cat Detected" to the weight reading. When that can't be worked out it's stored as `-1`.
- **Data** is in the `visits`, `pets`, `robot_events`, `robot_status`, `chores` and `vomits` tables, with a `daily_pet_stats` view. Times are UTC, plus a local copy.
- **Charts** are generated by `grafana/gen_dashboard.py` (`--title`, `--cats`), so edits made in the browser aren't saved.

## Update, back up, remove

```bash
git pull && docker compose pull && docker compose up -d      # update
docker compose exec -T db sh -c 'mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" whisker' > backup.dump
docker compose down                                          # stop; add -v to also DELETE all data
```

Tests: `python test_analysis.py`, `test_drawer.py`, `test_litter.py`, `test_chores.py`, `test_vet.py`, `test_vomit.py`, `test_report.py` and `test_health.py` (after `pip install -r requirements.txt`).

## Acknowledgements

whisker-local is built on [pylitterbot](https://github.com/natekspencer/pylitterbot) by Nathan Spencer, the library that talks to Whisker's cloud. The request that loads older robot history is modelled on pylitterbot's own. Thank you to its author and contributors.

## Licence

[MIT](LICENSE)
