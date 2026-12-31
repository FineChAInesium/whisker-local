# Changelog

## 1.4.0

- `/vomit` in the Discord bot logs vomiting, with hairballs kept apart. The log, and any photos, go in the `/vet` report. Photos aren't shown in the channel.
- `/vet` now asks about appetite and thirst, and has optional fields for when the problem started, medicine and food.
- New alert on the same day when a cat uses the box 3 times within 2 hours (`FREQUENT_VISITS`, `FREQUENT_HOURS`).

## 1.3.1

- On the weekly report's day, the recap is part of the report instead of a second message, and the report is shorter.

## 1.3.0

- `/vet` in the Discord bot makes a PDF report about one cat, to show or send to a vet.

## 1.2.0

- New alert when a cat uses the box less than usual two days in a row. The one-day rule can't notice this for a cat that goes about twice a day.
- The weekly report points out what's clearly outside a cat's range for the past 12 weeks, and weight or visit length slowly going up or down over 8 weeks.
- The daily recap says when a weight reading couldn't be matched to a cat.

## 1.1.0

- Emptying the waste drawer before the "full" alert now counts as a turn in `DRAWER_ROTATION`, for whoever was next.
- New alert when the litter is low, with the same turn-taking (`LITTER_ROTATION`, `LITTER_LOW_PCT`).
- Optional Discord bot that asks who did each chore, a `chores` table with the history, and a count in the weekly report (`DISCORD_BOT_TOKEN`, see `docs/discord-bot.md`).
- Extra turns are banked: the next one goes to whoever has done that chore the fewest times, up to 3 behind. A cat sitter can be picked without counting (`CHORE_HELPERS`).

## 1.0.0

First public release.

- **Collector:** reads Litter-Robot 4 activity and each cat's weight and visits from Whisker's cloud every 15 minutes and stores them in your own MariaDB.
- **Alerts on Discord:** no visits for 24 h, weight change, more or longer visits than usual, overnight visits, full drawer (optionally taking turns), robot offline, and data collection stopped. Daily recap and weekly report.
- **Charts:** a Grafana dashboard, provisioned with Docker Compose or importable into a Grafana you already run.
- **Install:** `./setup.sh` for Docker Compose, or the Unraid template. Older history is loaded on the first start, and the database and logins are created for you.
- **Image:** `ghcr.io/finechainesium/whisker-local:1.0.0` (amd64 and arm64).

Unofficial: not affiliated with or endorsed by Whisker. Not veterinary advice.
