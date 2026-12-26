# whisker-local

Keep your Litter-Robot 4 history in your own database, with health alerts on Discord and trend charts in Grafana.

Every 15 minutes it reads your robot's activity and each cat's weight and visits from Whisker's cloud (through [pylitterbot](https://github.com/natekspencer/pylitterbot)) and stores them in MariaDB on your own machine.

> **Unofficial.** This project is not affiliated with or endorsed by Whisker. It uses a private API that can change or be blocked at any time. Check Whisker's terms and decide for yourself whether to use it.
>
> **Not veterinary advice.** Alerts can be late, wrong or missing. A cat that is straining or not peeing needs a vet immediately, whatever the charts say.

## What you need

- A **Litter-Robot 4**. Other models are ignored.
- A **Whisker account** that signs in with an email and password, with a profile and weight for each cat in the app.
- A computer that stays on, with **Docker**.
- Optional: a **Discord** channel you can add a webhook to.

## Install with Docker Compose

```bash
git clone https://github.com/FineChAInesium/whisker-local.git
cd whisker-local
./setup.sh
```

`setup.sh` asks for your Whisker login, your time zone and an optional Discord webhook. It makes up the other passwords, saves everything in `.env` and starts the database, the collector and Grafana.

On the first start it also loads the robot's older history, which can take a few minutes. If you gave it a Discord webhook, a "whisker-local is set up" message appears in your channel when that's done.

Charts are at `http://<your server>:3000`. Log in as `admin`; the password is in `.env` (`grep GRAFANA_ADMIN_PASSWORD .env`).

**Already run MariaDB?** Use `./setup.sh --external-db`. It asks for the server's address and root password, and creates the `whisker` database and its logins for you. Add `-f docker-compose.external-db.yml` to the `docker compose` commands below. MySQL is not supported; the code uses MariaDB-only SQL.

## Install on Unraid

1. In **Apps**, install a **MariaDB** container if you don't have one, and note its root password.
2. In **Apps**, search for **whisker-local** and install it. Fill in:
   - your Whisker email and password
   - **Database address:** your server's IP
   - **Database password:** make one up
   - **MariaDB root password:** it's used to create the database and logins, so there's no SQL to run. Clear the field once the log says the database is ready.
   - optional: a Discord webhook URL
3. Check the container's log: you should see `Logged in to Whisker`, then a line for each cat and robot.

Not in Apps yet? On the Unraid terminal, run this, then pick **whisker-local** under **Docker → Add Container → Template**:

```bash
wget -O /boot/config/plugins/dockerMan/templates-user/my-whisker-local.xml https://raw.githubusercontent.com/FineChAInesium/whisker-local/main/templates/whisker-local.xml
```

**Charts on Unraid** (optional):

1. Fill in **Grafana database password** in the whisker-local template. That creates a read-only login called `grafana_ro`.
2. Install **Grafana** from Apps.
3. In Grafana, add a **MySQL** data source: host `<server IP>:3306`, database `whisker`, user `grafana_ro`, your password, and **Session timezone** `+00:00`.
4. Go to **Dashboards → New → Import**, upload [`grafana/whisker-import.json`](grafana/whisker-import.json) and pick that data source.

## Alerts

| Alert | When |
|---|---|
| 🚨 No visits (pings `URGENT_MENTION`) | A cat has no recorded visit for 24 h while the robot is online |
| ⚠️ Visits high/low | Yesterday's count was more than 2 standard deviations, and at least 2 visits, from that cat's 28-day normal |
| ⚠️ Weight change | The 7-day median is at least 5% off the 28 days before (readings more than 25% off are ignored) |
| ⚠️ Visits running long | Over 3 days, at least half the visits are longer than 90% of normal ones, and the typical length is up at least 30% and 30 s |
| ⚠️ Several very long visits | 2 or more in a day longer than both 4 min and the cat's 95th percentile |
| ⚠️ Overnight visits | More than usual between 00:00 and 06:00 (`NIGHT_HOURS`) |
| 🗑️ Drawer full | Once a day until it's emptied, optionally taking turns (see below) |
| 🔧 📡 | Robot fault, robot offline for over an hour, or online but with no activity for 24 h |
| 🚨 Data collection stopped (pings `URGENT_MENTION`) | No successful check for an hour (`COLLECT_FAIL_MINUTES`), e.g. Whisker's API or login changed. Repeats daily, with a ✅ when it recovers |
| 🐾 Daily recap | 9:00 local time (`DAILY_HOUR`) |
| 📊 Weekly report | Sunday (`WEEKLY_DAY`), including a 3-month weight trend check |

Pattern alerts need at least 10 days of history for a cat. Each alert is sent once.

The "collection stopped" alert comes from the collector itself, so it can't fire if the whole server, its internet connection or the container is down.

**Taking turns with the drawer:** set `DRAWER_ROTATION=Alex,Sam`. The turn moves to the next person each time the drawer fills up. To ping people, add their Discord user IDs (`Alex:1234...,Sam:5678...`): turn on Developer Mode in Discord's advanced settings, then right-click a person and choose **Copy User ID**.

All settings are listed in [`.env.example`](.env.example). After changing `.env`, run `./setup.sh` again.

To see how often the rules would have fired on your own data, without sending anything:

```bash
docker compose run --rm whisker python replay.py 90
```

## How visits are matched to cats

Whisker's own per-cat history is used first. It only covers about a week, so weight readings it hasn't tied to a cat after 6 hours (`FALLBACK_HOURS`), and all older history from the robot's log, are matched by weight:

- Each cat's usual weight comes from its latest visits, or from its app profile if it has none.
- A reading must be within 0.8 lb of one cat's usual weight, and at least 0.25 lb closer to that cat than to any other. Otherwise it's left unmatched.
- **Cats of similar weight will have many unmatched visits** whenever Whisker's own history isn't available.
- These rows have `source='inferred'`; Whisker's have `source='api'`. If you reassign a recent visit in the app, the next check corrects it.

This was developed with an active Whisker+ membership. Whether Whisker provides the same per-cat history without one is untested; if it doesn't, matching by weight takes over.

To reload the older history and match it again (stop the collector first, so two copies don't share one login):

```bash
docker compose stop whisker
docker compose run --rm whisker python backfill.py
docker compose start whisker
```

## Visit length

Visit length isn't in Whisker's API. It's the time from the robot's "Cat Detected" event to the weight reading, which is logged as the cat leaves. If a cat returns before the clean cycle runs, there's no new "Cat Detected" and the length is stored as unknown (`duration_s = -1`).

## Charts

With Docker Compose, Grafana reads the database with a read-only login and loads the dashboard from `grafana/dashboards/whisker.json`, so changes made in the browser aren't saved. To change it, edit `grafana/gen_dashboard.py` and run:

```bash
python grafana/gen_dashboard.py --title "Milo & Luna" --cats Milo,Luna
```

`--cats` gives up to two cats fixed colours. Without it, Grafana's own palette is used.

The dashboard's time zone is UTC on purpose, so daily values land on the right date. The time-of-day chart uses your `TZ`.

To let anyone on your network view the charts without logging in, set `GRAFANA_ANONYMOUS=true` in `.env` and run `./setup.sh`. Don't expose Grafana to the internet like this.

## Database tables

| Table | Contents |
|---|---|
| `pets` | Each cat |
| `visits` | One row per weighed visit: `ts` (UTC), `local_ts`, `local_date`, `weight_lb`, `duration_s`, `source` |
| `robot_events` | Raw robot log |
| `robot_status` | Drawer %, litter % and online status at every check |
| `daily_pet_stats` | View: visits, average weight and length per cat per day |
| `alerts_sent`, `kv` | Bookkeeping |

## Update, back up, remove

```bash
git pull && docker compose pull && docker compose up -d      # update
docker compose exec -T db sh -c 'mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" whisker' > backup.dump
docker compose down                                          # stop; add -v to also DELETE all data
```

If Whisker changes its API and no new image is out yet, try a newer `pylitterbot` version in `requirements.txt` and build your own image: `docker build -t ghcr.io/finechainesium/whisker-local .`

## Tests

`python test_analysis.py` checks the alert rules with simulated cats (on Windows, `pip install tzdata` first).
`python test_drawer.py` and `python test_health.py` check the drawer rotation, the "collection stopped" alert and the database setup (need `pip install -r requirements.txt`).
`grafana/check_panels.py` runs every chart's query against a running Grafana.

## Licence

[MIT](LICENSE)
