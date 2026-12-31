"""Pull Litter-Robot 4 + pet data from Whisker's cloud into MariaDB and alert on Discord."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import signal
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
import pymysql
from pylitterbot import Account
from pylitterbot.enums import LitterBoxStatus
from pylitterbot.exceptions import LitterRobotException, LitterRobotLoginException
from pylitterbot.robot.litterrobot4 import LitterRobot4
from pylitterbot.utils import to_timestamp

import analysis
import chores
import vet
import vomit

log = logging.getLogger("whisker-local")

ENV = os.environ.get
TZ = ZoneInfo(ENV("TZ", "UTC"))
POLL_MINUTES = int(ENV("POLL_MINUTES", "15"))
DAILY_HOUR = int(ENV("DAILY_HOUR", "9"))          # local hour to judge yesterday
DAILY_SUMMARY = ENV("DAILY_SUMMARY", "1") == "1"
WEEKLY_DAY = int(ENV("WEEKLY_DAY", "6"))          # 0=Mon .. 6=Sun: gap fill + 3-month trends
LONG_WEIGHT_PCT = float(ENV("LONG_WEIGHT_PCT", "5"))
NIGHT = tuple(int(x) for x in ENV("NIGHT_HOURS", "0-6").split("-"))  # local, start-end
DISCORD_WEBHOOK = ENV("DISCORD_WEBHOOK_URL", "")
URGENT_MENTION = ENV("URGENT_MENTION", "@here")   # "" to never ping
# Robot weight readings Whisker hasn't tied to a cat after this long are matched by weight instead.
FALLBACK_HOURS = float(ENV("FALLBACK_HOURS", "6"))


def parse_rotation(text):
    """Who does a chore, in turn: "Name,Name" or "Name:discord_user_id,..." to ping them."""
    return [(name.strip(), uid.strip()) for name, _, uid in
            (p.partition(":") for p in text.split(",")) if name.strip()]


DRAWER_ROTATION = parse_rotation(ENV("DRAWER_ROTATION", ""))
LITTER_ROTATION = parse_rotation(ENV("LITTER_ROTATION") or ENV("DRAWER_ROTATION", ""))
VET_SUMMARY_FOR = {x.strip() for x in ENV("VET_SUMMARY_FOR", "").split(",") if x.strip()}
CHORE_HELPERS = parse_rotation(ENV("CHORE_HELPERS", ""))  # can be picked in the bot, but take no turns
LITTER_LOW_PCT = float(ENV("LITTER_LOW_PCT", "70"))  # 0 = no litter alerts
LITTER_REFILL_RISE = 10  # a rise of this many points counts as a refill (readings wobble by about 4)
DRAWER_EMPTIED_PCT = 50  # below this (and not flagged full) the drawer counts as emptied
DRAWER_USED_PCT = 60  # emptying it before it's flagged full counts as a turn from this level up
OFFLINE_MINUTES = int(ENV("OFFLINE_MINUTES", "60"))
COLLECT_FAIL_MINUTES = float(ENV("COLLECT_FAIL_MINUTES", "60"))  # then alert that collection stopped
CYCLE_TIMEOUT_S = 15 * 60
DATA_DIR = Path(ENV("DATA_DIR", "/data"))
TOKEN_FILE = DATA_DIR / "token.json"
CFG = analysis.Config(
    weight_pct=float(ENV("WEIGHT_PCT", "5")),
    no_visit_hours=float(ENV("NO_VISIT_HOURS", "24")),
    frequent_visits=int(ENV("FREQUENT_VISITS", "3")),
    frequent_hours=float(ENV("FREQUENT_HOURS", "2")),
)

FAULTS = {
    LitterBoxStatus.CAT_SENSOR_FAULT, LitterBoxStatus.DUMP_HOME_POSITION_FAULT,
    LitterBoxStatus.DUMP_POSITION_FAULT, LitterBoxStatus.HOME_POSITION_FAULT,
    LitterBoxStatus.OVER_TORQUE_FAULT, LitterBoxStatus.PINCH_DETECT,
    LitterBoxStatus.STARTUP_CAT_SENSOR_FAULT, LitterBoxStatus.STARTUP_PINCH_DETECT,
    LitterBoxStatus.BONNET_REMOVED,
}
DRAWER_FULL = {LitterBoxStatus.DRAWER_FULL, LitterBoxStatus.STARTUP_DRAWER_FULL}

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS pets (
        pet_id VARCHAR(64) PRIMARY KEY,
        name VARCHAR(100) NOT NULL,
        updated_at DATETIME NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS visits (
        pet_id VARCHAR(64) NOT NULL,
        ts DATETIME NOT NULL COMMENT 'UTC',
        local_date DATE NOT NULL,
        weight_lb DECIMAL(6,2) NULL,
        PRIMARY KEY (pet_id, ts),
        KEY (local_date))""",
    """CREATE TABLE IF NOT EXISTS robot_events (
        serial VARCHAR(64) NOT NULL,
        ts DATETIME NOT NULL COMMENT 'UTC',
        action VARCHAR(120) NOT NULL,
        PRIMARY KEY (serial, ts, action))""",
    """CREATE TABLE IF NOT EXISTS robot_status (
        serial VARCHAR(64) NOT NULL,
        ts DATETIME NOT NULL COMMENT 'UTC',
        status VARCHAR(60) NOT NULL,
        is_online TINYINT(1) NOT NULL,
        waste_drawer_pct DECIMAL(5,1) NULL,
        litter_level_pct DECIMAL(5,1) NULL,
        last_pet_weight_lb DECIMAL(6,2) NULL,
        PRIMARY KEY (serial, ts))""",
    """CREATE TABLE IF NOT EXISTS alerts_sent (
        alert_key VARCHAR(190) PRIMARY KEY,
        severity VARCHAR(10) NOT NULL,
        text TEXT NOT NULL,
        sent_at DATETIME NOT NULL)""",
    """ALTER TABLE visits ADD COLUMN IF NOT EXISTS source VARCHAR(10) NOT NULL DEFAULT 'api'
        COMMENT 'api = Whisker pet history, inferred = robot weight event matched by weight'""",
    """ALTER TABLE visits ADD COLUMN IF NOT EXISTS duration_s SMALLINT NULL
        COMMENT 'Cat Detected -> weight reading (cat leaving); -1 = could not tell'""",
    """ALTER TABLE visits ADD COLUMN IF NOT EXISTS local_ts DATETIME NULL
        COMMENT 'ts in the TZ setting (for hour-of-day charts)'""",
    """ALTER TABLE pets ADD COLUMN IF NOT EXISTS profile_weight_lb DECIMAL(6,2) NULL
        COMMENT 'From the app; starting point for weight matching when there is no history'""",
    """CREATE TABLE IF NOT EXISTS kv (
        k VARCHAR(64) PRIMARY KEY,
        v VARCHAR(255) NOT NULL)""",
    chores.SCHEMA,
    """ALTER TABLE chores ADD COLUMN IF NOT EXISTS answered_at DATETIME NULL COMMENT 'UTC'""",
    """ALTER TABLE chores ADD COLUMN IF NOT EXISTS closed TINYINT(1) NOT NULL DEFAULT 0
        COMMENT '1 = the buttons are gone'""",
    *vomit.SCHEMA,
]
# Run after the ALTERs above (the view uses duration_s). Handy for Grafana / ad-hoc queries.
SCHEMA.append("""CREATE OR REPLACE VIEW daily_pet_stats AS
        SELECT p.name, v.local_date, COUNT(*) AS visits,
               ROUND(AVG(v.weight_lb), 2) AS avg_weight_lb,
               ROUND(AVG(IF(v.duration_s > 0, v.duration_s, NULL))) AS avg_duration_s
        FROM visits v JOIN pets p USING (pet_id)
        GROUP BY p.name, v.local_date""")


class DiscordError(Exception):
    """A message could not be delivered."""


class NoRobotData(Exception):
    """Whisker answered, but without any Litter-Robot 4."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def naive_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts
    return ts.astimezone(timezone.utc).replace(tzinfo=None)


def db():
    return pymysql.connect(
        host=ENV("DB_HOST", "127.0.0.1"), port=int(ENV("DB_PORT", "3306")),
        user=ENV("DB_USER", "whisker"), password=ENV("DB_PASSWORD", ""),
        database=ENV("DB_NAME", "whisker"), autocommit=True, charset="utf8mb4")


def kv_get(cur, k):
    cur.execute("SELECT v FROM kv WHERE k=%s", (k,))
    row = cur.fetchone()
    return row[0] if row else None


def kv_set(cur, k, v):
    cur.execute("REPLACE INTO kv (k, v) VALUES (%s, %s)", (k, str(v)))


# ---------------------------------------------------------------- Discord
async def discord(http: aiohttp.ClientSession, text: str, ping: bool = False):
    if not DISCORD_WEBHOOK:
        log.warning("No DISCORD_WEBHOOK_URL set; would have sent: %s", text)
        return
    content = (f"{URGENT_MENTION} " if ping and URGENT_MENTION else "") + text
    users = [uid for _, uid in {*DRAWER_ROTATION, *LITTER_ROTATION} if uid and f"<@{uid}>" in text]
    payload = {"content": content[:1990],
               "allowed_mentions": {"parse": ["everyone"] if ping else [], "users": users}}
    try:
        async with http.post(DISCORD_WEBHOOK, json=payload) as r:
            status = r.status
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:  # not e itself: it contains the webhook URL
        raise DiscordError(f"Discord message not sent ({type(e).__name__})") from None
    if status >= 300:
        raise DiscordError(f"Discord message not sent (HTTP {status})")


async def send_alerts(cur, http, alerts: list[analysis.Alert]):
    icon = {"urgent": "🚨", "warn": "⚠️", "info": "ℹ️"}
    for a in alerts:
        cur.execute("SELECT 1 FROM alerts_sent WHERE alert_key=%s", (a.key[:190],))
        if cur.fetchone():
            continue
        await discord(http, f"{icon.get(a.severity, '')} {a.text}", ping=a.severity == "urgent")
        cur.execute("INSERT INTO alerts_sent VALUES (%s,%s,%s,%s)",
                    (a.key[:190], a.severity, a.text, naive_utc(utcnow())))
        log.info("Alert sent: %s", a.key)


# ---------------------------------------------------------------- Whisker
def load_token():
    try:
        return json.loads(TOKEN_FILE.read_text())
    except (FileNotFoundError, ValueError):
        return None


def save_token(token):
    if token:
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(json.dumps(token))
        TOKEN_FILE.chmod(0o600)


ACTIVITY_QUERY = """
query GetLR4Activity($serial: String!, $startTimestamp: String, $endTimestamp: String,
                     $limit: Int, $consumer: String) {
  getLitterRobot4Activity(serial: $serial, startTimestamp: $startTimestamp,
                          endTimestamp: $endTimestamp, limit: $limit, consumer: $consumer) {
    timestamp value actionValue
  }
}"""
ACTIVITY_FMT = "%Y-%m-%d %H:%M:%S"


async def fetch_old_events(robot, cur) -> int:
    """Page backwards through the robot's activity log, a week at a time, from the oldest event
    already stored. Stops after 6 empty weeks or BACKFILL_MAX_DAYS. Safe to run again."""
    cur.execute("SELECT MIN(ts) FROM robot_events WHERE serial=%s", (robot.serial,))
    end = (cur.fetchone()[0] or naive_utc(utcnow())).replace(tzinfo=timezone.utc)
    floor = utcnow() - timedelta(days=int(ENV("BACKFILL_MAX_DAYS", "730")))
    empty = total = 0
    while end > floor and empty < 6:
        start = max(end - timedelta(days=7), floor)
        data = await robot._post(json={"query": ACTIVITY_QUERY, "variables": {
            "serial": robot.serial, "limit": 5000, "consumer": "app",
            "startTimestamp": start.strftime(ACTIVITY_FMT), "endTimestamp": end.strftime(ACTIVITY_FMT)}})
        rows = []
        for a in (data or {}).get("data", {}).get("getLitterRobot4Activity") or []:
            ts = to_timestamp(a["timestamp"])
            if ts is None:
                continue
            act = robot._parse_activity(a)
            rows.append((robot.serial, naive_utc(ts),
                         (act.text if isinstance(act, LitterBoxStatus) else str(act))[:120]))
        if rows:
            cur.executemany("INSERT IGNORE INTO robot_events VALUES (%s,%s,%s)", rows)
        empty = 0 if rows else empty + 1
        total += len(rows)
        if len(rows) >= 5000:
            log.warning("%s: the week from %s may be incomplete (5000 events)", robot.name, start.date())
        end = start
    log.info("%s: %d older events loaded", robot.name, total)
    return total


async def collect(account: Account, cur) -> list:
    """Pull new data into the DB. Returns the robots (for status alerts)."""
    # load_robots() hides failed requests and keeps the old readings, so ask directly first:
    # this raises if Whisker can't be reached.
    if not await LitterRobot4.fetch_for_account(account):
        raise NoRobotData
    await account.load_robots(robot_types=[LitterRobot4])
    await account.load_pets()
    now = naive_utc(utcnow())

    first_run = kv_get(cur, "backfilled") is None
    limit = int(ENV("BACKFILL_LIMIT", "3000")) if first_run else 200
    for pet in account.pets:
        cur.execute("REPLACE INTO pets (pet_id, name, updated_at, profile_weight_lb) VALUES (%s,%s,%s,%s)",
                    (pet.id, pet.name, now, None if pet.is_deceased else (pet.weight or None)))
        try:
            history = await pet.fetch_weight_history(limit=limit)
        except Exception as e:  # noqa: BLE001  (the robot log below still works without it)
            log.warning("%s: could not fetch per-cat history (%s)", pet.name, type(e).__name__)
            history = []
        if not history:
            log.warning("%s: no per-cat history from Whisker; matching visits by weight", pet.name)
        rows = [(pet.id, naive_utc(m.timestamp), analysis.local_day(m.timestamp, TZ),
                 m.weight) for m in history]
        if rows:
            # A visit reassigned to the other cat in the app keeps its timestamp: drop the old owner.
            cur.executemany("DELETE FROM visits WHERE ts=%s AND pet_id<>%s",
                            [(r[1], r[0]) for r in rows])
            cur.executemany("INSERT INTO visits (pet_id, ts, local_date, weight_lb) "
                            "VALUES (%s,%s,%s,%s) ON DUPLICATE KEY UPDATE source='api'", rows)
        log.info("%s: %d weight/visit records fetched", pet.name, len(rows))

    robots = [r for r in account.robots if isinstance(r, LitterRobot4)]
    for robot in robots:
        cur.execute("SELECT MAX(ts) FROM robot_events WHERE serial=%s", (robot.serial,))
        last = cur.fetchone()[0]
        start = (last.replace(tzinfo=timezone.utc) if last
                 else utcnow() - timedelta(days=int(ENV("BACKFILL_DAYS", "60"))))
        acts = await robot.get_activity_history(limit=2000, start=start)
        rows = [(robot.serial, naive_utc(a.timestamp),
                 (a.action.text if isinstance(a.action, LitterBoxStatus) else str(a.action))[:120])
                for a in acts if isinstance(a.timestamp, datetime)]
        if rows:
            cur.executemany("INSERT IGNORE INTO robot_events VALUES (%s,%s,%s)", rows)
        cur.execute("INSERT IGNORE INTO robot_status VALUES (%s,%s,%s,%s,%s,%s,%s)", (
            robot.serial, now, robot.status.text or robot.status.name, int(robot.is_online),
            robot.waste_drawer_level, robot.litter_level, robot.pet_weight or None))
        log.info("%s: %d events, status %s", robot.name, len(rows), robot.status.name)

    if first_run:
        if ENV("BACKFILL_ON_FIRST_RUN", "1") == "1":
            for robot in robots:
                log.info("%s: loading older history (this can take a few minutes)", robot.name)
                try:
                    await fetch_old_events(robot, cur)
                except Exception as e:  # noqa: BLE001  (recent data still works; backfill.py can retry)
                    log.warning("%s: older history not loaded (%s)", robot.name, type(e).__name__)
        infer_old_visits(cur)
        kv_set(cur, "backfilled", now.isoformat())
        kv_set(cur, "hello", "pending")
    infer_old_visits(cur, older_than=timedelta(hours=FALLBACK_HOURS), since=timedelta(days=14))
    compute_durations(cur)
    fill_local_ts(cur)
    return robots


def fill_local_ts(cur):
    cur.execute("SELECT pet_id, ts FROM visits WHERE local_ts IS NULL")
    rows = [(ts.replace(tzinfo=timezone.utc).astimezone(TZ).replace(tzinfo=None), pid, ts)
            for pid, ts in cur.fetchall()]
    if rows:
        cur.executemany("UPDATE visits SET local_ts=%s WHERE pet_id=%s AND ts=%s", rows)


WEIGHT_EVENT = "Pet Weight Recorded: "
MAX_VISIT_S = 15 * 60


def compute_durations(cur):
    """Visit length = last 'Cat Detected' before the weight reading (the robot records weight as
    the cat leaves; the clean cycle follows after the wait timer). If the cat re-entered before
    the cycle ran there is no new 'Cat Detected', so the length is unknown (-1)."""
    cur.execute("SELECT MIN(ts) FROM visits WHERE duration_s IS NULL")
    first = cur.fetchone()[0]
    if first is None:
        return
    cur.execute("""SELECT ts, action FROM robot_events
                   WHERE ts >= %s - INTERVAL 20 MINUTE
                     AND (action = 'Cat Detected' OR action LIKE %s) ORDER BY ts""",
                (first, WEIGHT_EVENT + "%"))
    events = cur.fetchall()
    if not events:
        return
    latest_event = events[-1][0]
    cur.execute("SELECT pet_id, ts FROM visits WHERE duration_s IS NULL AND ts <= %s ORDER BY ts",
                (latest_event,))
    pending = cur.fetchall()
    updates, i, last_detect, last_weight = [], 0, None, None
    for pid, ts in pending:
        while i < len(events) and events[i][0] < ts:
            if events[i][1] == "Cat Detected":
                last_detect = events[i][0]
            else:
                last_weight = events[i][0]
            i += 1
        dur = -1
        if last_detect and (last_weight is None or last_detect > last_weight):
            secs = (ts - last_detect).total_seconds()
            if 0 < secs <= MAX_VISIT_S:
                dur = int(secs)
        updates.append((dur, pid, ts))
    cur.executemany("UPDATE visits SET duration_s=%s WHERE pet_id=%s AND ts=%s", updates)
    known = sum(1 for d, _, _ in updates if d > 0)
    log.info("Visit lengths: %d computed, %d unknown", known, len(updates) - known)


def pet_habits(cur, days: int = 40):
    """{pet_name: [(ts_utc, duration_s or None), ...]}"""
    cur.execute("""SELECT p.name, v.ts, v.duration_s FROM visits v JOIN pets p USING (pet_id)
                   WHERE v.ts >= UTC_TIMESTAMP() - INTERVAL %s DAY ORDER BY v.ts""", (days,))
    out: dict[str, list] = {}
    for name, ts, d in cur.fetchall():
        out.setdefault(name, []).append((ts.replace(tzinfo=timezone.utc), d))
    return out


MAX_FROM_CENTER = float(ENV("INFER_MAX_FROM_CENTER_LB", "0.8"))  # farther = partial/odd reading
MIN_MARGIN = float(ENV("INFER_MIN_MARGIN_LB", "0.25"))          # must be this much closer to one cat


def fit_centers(start: dict[str, float], weights: list[float], rounds: int = 10) -> dict[str, float]:
    """Each cat's typical weight for one month: k-means seeded with their current weights,
    so slow weight changes over the year are followed."""
    centers = dict(start)
    for _ in range(rounds):
        groups: dict[str, list[float]] = {pid: [] for pid in centers}
        for w in weights:
            pid = assign(centers, w)
            if pid:
                groups[pid].append(w)
        new = {pid: (statistics.median(g) if len(g) >= 5 else centers[pid]) for pid, g in groups.items()}
        if new == centers:
            break
        centers = new
    return centers


def assign(centers: dict[str, float], w: float) -> str | None:
    dist = sorted((abs(w - m), pid) for pid, m in centers.items())
    if dist[0][0] > MAX_FROM_CENTER:
        return None
    if len(dist) > 1 and dist[1][0] - dist[0][0] < MIN_MARGIN:
        return None
    return dist[0][1]


def usual_weights(cur) -> dict[str, float]:
    """{pet_id: usual weight now}: median of the latest 30 visits, or the app profile's weight
    for a cat with fewer than 3 visits."""
    cur.execute("SELECT pet_id, profile_weight_lb FROM pets WHERE profile_weight_lb > 0")
    usual = {pid: float(w) for pid, w in cur.fetchall()}
    cur.execute("SELECT pet_id FROM pets")
    for (pid,) in cur.fetchall():
        cur.execute("""SELECT weight_lb FROM visits WHERE pet_id=%s AND weight_lb IS NOT NULL
                       ORDER BY ts DESC LIMIT 30""", (pid,))
        ws = [float(w) for (w,) in cur.fetchall()]
        if len(ws) >= 3:
            usual[pid] = statistics.median(ws)
    return usual


def infer_old_visits(cur, older_than: timedelta = timedelta(days=7), since: timedelta | None = None):
    """Whisker's per-cat history only reaches back ~6 days (and may be missing altogether), but
    the robot's activity log has every weight reading for months. Assign each reading that still
    has no visit to the cat whose usual weight it clearly matches.

    Both sources use the exact same timestamps, so a reading without a visit row was never
    attributed. If Whisker attributes it later, collect() corrects the row."""
    medians = usual_weights(cur)
    if not medians:
        return
    cutoff = naive_utc(utcnow() - older_than)
    oldest = naive_utc(utcnow() - since) if since else datetime(2000, 1, 1)
    cur.execute("""SELECT e.ts, e.action FROM robot_events e
                   WHERE e.action LIKE %s AND e.ts < %s AND e.ts >= %s
                     AND NOT EXISTS (SELECT 1 FROM visits v
                                     WHERE v.ts BETWEEN e.ts - INTERVAL 2 MINUTE AND e.ts + INTERVAL 2 MINUTE)""",
                (WEIGHT_EVENT + "%", cutoff, oldest))
    by_month: dict[str, list] = {}
    for ts, action in cur.fetchall():
        try:
            w = float(action[len(WEIGHT_EVENT):].split()[0])
        except (ValueError, IndexError):
            continue
        by_month.setdefault(ts.strftime("%Y-%m"), []).append((ts, w))

    rows, skipped = [], 0
    for month, readings in by_month.items():
        centers = fit_centers(medians, [w for _, w in readings])
        for ts, w in readings:
            pid = assign(centers, w)
            if pid is None:
                skipped += 1
                continue
            utc = ts.replace(tzinfo=timezone.utc)
            rows.append((pid, ts, analysis.local_day(utc, TZ), w, "inferred"))
    if rows:
        cur.executemany("INSERT IGNORE INTO visits (pet_id, ts, local_date, weight_lb, source) "
                        "VALUES (%s,%s,%s,%s,%s)", rows)
    if rows:
        log.info("Inferred %d visits from robot weight events (%d unmatched)", len(rows), skipped)


def unmatched_readings(cur, start: datetime, end: datetime) -> int:
    """Weight readings from `start` up to `end` that aren't tied to any cat."""
    cur.execute("""SELECT COUNT(*) FROM robot_events e
                   WHERE e.action LIKE %s AND e.ts >= %s AND e.ts < %s
                     AND NOT EXISTS (SELECT 1 FROM visits v
                                     WHERE v.ts BETWEEN e.ts - INTERVAL 2 MINUTE AND e.ts + INTERVAL 2 MINUTE)""",
                (WEIGHT_EVENT + "%", naive_utc(start), naive_utc(end)))
    return cur.fetchone()[0]


def pet_names(cur) -> list:
    cur.execute("SELECT name FROM pets ORDER BY name")
    return [r[0] for r in cur.fetchall()]


def vet_facts(cur, name: str) -> dict | None:
    if name not in pet_names(cur):
        return None
    now = utcnow()
    return vet.facts(cur, name, now, TZ, NIGHT, CFG, unmatched=unmatched_readings(cur, now - timedelta(days=30), now))


def midnight(day) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=TZ)


def frequent_alerts(cur, now: datetime) -> list[analysis.Alert]:
    """Frequent trips today, at most once per cat in CFG.frequent_quiet_hours."""
    alerts = []
    for name, recs in pet_habits(cur, days=2).items():
        a = analysis.check_frequent(name, recs, now, TZ, CFG)
        if a:
            cur.execute("SELECT 1 FROM alerts_sent WHERE LEFT(alert_key, %s)=%s AND sent_at > %s LIMIT 1",
                        (len(f"frequent:{name}:"), f"frequent:{name}:",
                         naive_utc(now - timedelta(hours=CFG.frequent_quiet_hours))))
            if not cur.fetchone():
                alerts.append(a)
    return alerts


def readings(n: int) -> str:
    return f"{n} weight reading{'s' if n > 1 else ''}"


def pet_visits(cur, days: int = 130):
    """{pet_name: [(ts_utc, weight), ...]} for the last `days`."""
    cur.execute("""SELECT p.name, v.ts, v.weight_lb FROM visits v JOIN pets p USING (pet_id)
                   WHERE v.ts >= UTC_TIMESTAMP() - INTERVAL %s DAY ORDER BY v.ts""", (days,))
    out: dict[str, list] = {}
    for name, ts, w in cur.fetchall():
        out.setdefault(name, []).append(
            (ts.replace(tzinfo=timezone.utc), float(w) if w is not None else None))
    return out


NOBODY = "-"  # an alert is out, but there is no rotation


def assignee(cur, chore, rotation, current=None) -> str:
    """Whose turn it is. Once someone has been asked, it stays theirs until it's done."""
    names = [n for n, _ in rotation]
    if current in names:
        return current
    return chores.next_up(names, chores.history(cur, chore)) or NOBODY


def turn_text(cur, chore, rotation, person) -> tuple[str, str]:
    """("**Name** <@id>", " (Next time: Name)")"""
    uid = dict(rotation)[person]
    who = f"**{person}**" + (f" <@{uid}>" if uid else "")
    if len(rotation) < 2:
        return who, ""
    after = chores.next_up([n for n, _ in rotation], [*chores.history(cur, chore), (person, 1)])
    return who, f" (Next time: {after})"


def chore_done(cur, robot, chore, person):
    chores.record(cur, robot.serial, chore, None if person == NOBODY else person)
    log.info("%s: %s, counted as %s's turn", robot.name,
             "drawer emptied" if chore == "drawer" else "litter topped up", person)


def drawer_alerts(cur, robots) -> list[analysis.Alert]:
    """One alert a day while a drawer is full, to whoever's turn it is in DRAWER_ROTATION; daily
    reminders stay with the same person. Emptying it before it's flagged full counts too."""
    alerts = []
    today = datetime.now(TZ).date()
    for r in robots:
        if not r.is_online:
            continue  # stale readings
        key = f"drawer_turn:{r.serial}"  # who was asked, "" once emptied
        turn = kv_get(cur, key)
        # The status can show e.g. "Cat Detected" while the drawer is full, so check the flag too.
        if not (r.is_waste_drawer_full or r.status in DRAWER_FULL):
            used = f"drawer_used:{r.serial}"  # "1" once there's enough in it to be worth emptying
            if r.waste_drawer_level < DRAWER_EMPTIED_PCT:
                if turn or kv_get(cur, used):  # after an alert, or before one
                    chore_done(cur, r, "drawer", assignee(cur, "drawer", DRAWER_ROTATION, turn))
                if turn:
                    kv_set(cur, key, "")
                if kv_get(cur, used):
                    kv_set(cur, used, "")
            elif r.waste_drawer_level >= DRAWER_USED_PCT and not kv_get(cur, used):
                kv_set(cur, used, "1")
            continue
        reminder = bool(turn)
        person = assignee(cur, "drawer", DRAWER_ROTATION, turn)
        if person != turn:
            kv_set(cur, key, person)
        text = f"🗑️ **{r.name}** waste drawer is full. Empty it."
        if DRAWER_ROTATION:
            who, after = turn_text(cur, "drawer", DRAWER_ROTATION, person)
            text = (f"🗑️ {who}, it's your turn: **{r.name}**'s waste drawer is "
                    f"{'still ' if reminder else ''}full. Please empty it.{after}")
        alerts.append(analysis.Alert(f"drawer:{r.serial}:{today}", "warn", text))
    return alerts


def litter_alerts(cur, robots) -> list[analysis.Alert]:
    """One alert a day while the litter is low, with LITTER_ROTATION taking turns like the drawer.
    Topping it up before the alert counts as the turn of whoever was next."""
    alerts = []
    now = datetime.now(TZ)
    for r in robots:
        # Only trust readings with the globe at rest. 0 means Whisker sent no level.
        if (LITTER_LOW_PCT <= 0 or not r.is_online or not r.litter_level
                or r.status not in {LitterBoxStatus.READY, *DRAWER_FULL}):
            continue
        level = float(r.litter_level)
        key = f"litter:{r.serial}"  # min: lowest since the last refill, low: low readings in a row
        old = kv_get(cur, key)
        st = json.loads(old) if old else {"min": level, "low": 0, "turn": None}
        if level - st["min"] >= LITTER_REFILL_RISE:
            chore_done(cur, r, "litter", assignee(cur, "litter", LITTER_ROTATION, st["turn"]))
            st = {"min": level, "low": 0, "turn": None}
        st["min"] = min(st["min"], level)
        st["low"] = min(st["low"] + 1, 2) if level <= LITTER_LOW_PCT else 0
        # Two readings in a row, and not in the middle of the night: this can wait.
        if st["low"] >= 2 and now.hour >= DAILY_HOUR:
            reminder = st["turn"] is not None
            st["turn"] = assignee(cur, "litter", LITTER_ROTATION, st["turn"])
            text = f"🪣 **{r.name}** is low on litter ({level:.0f}%). Top it up."
            if LITTER_ROTATION:
                who, after = turn_text(cur, "litter", LITTER_ROTATION, st["turn"])
                text = (f"🪣 {who}, it's your turn: **{r.name}** is {'still ' if reminder else ''}"
                        f"low on litter ({level:.0f}%). Please top it up.{after}")
            alerts.append(analysis.Alert(f"litter:{r.serial}:{now.date()}", "warn", text))
        new = json.dumps(st)
        if new != old:
            kv_set(cur, key, new)
    return alerts


def stale_alerts(cur, robots) -> list[analysis.Alert]:
    """The robot is online but its activity log has gone quiet: readings may not be coming through."""
    alerts = []
    for r in robots:
        cur.execute("SELECT MAX(ts) FROM robot_events WHERE serial=%s", (r.serial,))
        last = cur.fetchone()[0]
        if not r.is_online or last is None:
            continue
        hours = (naive_utc(utcnow()) - last).total_seconds() / 3600
        if hours >= CFG.no_visit_hours:
            alerts.append(analysis.Alert(f"stale:{r.serial}:{datetime.now(TZ).date()}", "warn",
                f"📡 Whisker says **{r.name}** is online, but nothing has appeared in its activity log for "
                f"{hours:.0f} h. Data may have stopped coming through, so check the robot and the cats."))
    return alerts


def robot_alerts(robots) -> list[analysis.Alert]:
    alerts = []
    today = datetime.now(TZ).date()
    for r in robots:
        st = r.status
        if st in FAULTS:
            alerts.append(analysis.Alert(f"fault:{r.serial}:{st.name}:{today}", "warn",
                f"🔧 **{r.name}** reports **{st.text}**."))
        if not r.is_online and r.last_seen:
            gap = (utcnow() - r.last_seen).total_seconds() / 60
            if gap >= OFFLINE_MINUTES:
                alerts.append(analysis.Alert(f"offline:{r.serial}:{r.last_seen.isoformat()}",
                    "warn", f"📡 **{r.name}** has been offline for {gap / 60:.1f} h. "
                            f"Check its Wi-Fi/power. Visits won't be recorded while offline."))
    return alerts


async def run_cycle(account: Account, http):
    conn = db()
    try:
        cur = conn.cursor()
        robots = await collect(account, cur)
        if kv_get(cur, "hello") == "pending":  # once, after the first successful check
            cur.execute("SELECT COUNT(*), MIN(local_date) FROM visits")
            n, since = cur.fetchone()
            cur.execute("SELECT name FROM pets ORDER BY name")
            cats = (", ".join(f"**{r[0]}**" for r in cur.fetchall())
                    or "no cats yet (add pet profiles in the Whisker app)")
            await discord(http, f"✅ **whisker-local is set up.** Tracking {cats} on "
                                f"{', '.join(r.name for r in robots)}. "
                                + (f"Loaded {n} past visits, back to {since:%b %d, %Y}. " if n else "")
                                + "Alerts and the daily recap will appear here.")
            kv_set(cur, "hello", "sent")
        visits = pet_visits(cur)
        now_local = datetime.now(TZ)
        alerts = robot_alerts(robots) + drawer_alerts(cur, robots) + stale_alerts(cur, robots)
        alerts += litter_alerts(cur, robots) + frequent_alerts(cur, utcnow())
        done = {}  # marked only after the alerts are out, so a failed send is retried

        # robot offline means "no visits" is probably just missing data
        robots_ok = all(r.is_online for r in robots)
        for name, v in visits.items():
            usual = analysis.usual_per_day(v, TZ, now_local.date(), CFG)
            if robots_ok and (a := analysis.check_no_visit(name, v[-1][0], utcnow(), usual, CFG)):
                if n := unmatched_readings(cur, utcnow() - timedelta(hours=CFG.no_visit_hours), utcnow()):
                    a = dataclasses.replace(a, text=a.text + (
                        f" ({readings(n)} in that time couldn't be matched to a cat, so check in person.)"))
                alerts.append(a)

        wk = now_local.date().isocalendar()
        tag = f"{wk.year}-W{wk.week}"
        weekly = ENV("FORCE_WEEKLY") == "1" or (now_local.hour >= DAILY_HOUR and now_local.weekday() == WEEKLY_DAY
                                                and kv_get(cur, "weekly_done") != tag)
        recap, extra = {}, []  # on the weekly report's day, the recap goes into it

        if now_local.hour >= DAILY_HOUR:
            yesterday = now_local.date() - timedelta(days=1)
            if kv_get(cur, "daily_done") != yesterday.isoformat():
                lines, per_cat, counts = [], {}, {}
                habits = pet_habits(cur)
                active = {analysis.local_day(ts, TZ) for v in visits.values() for ts, _ in v}
                for name, v in sorted(visits.items()):
                    a, s = analysis.check_daily(name, v, yesterday, TZ, CFG)
                    a2, h = analysis.check_habits(name, habits.get(name, []), yesterday, TZ, CFG,
                                                  night=NIGHT)
                    if low := analysis.check_low_days(name, v, yesterday, TZ, CFG, active):
                        if n := unmatched_readings(cur, midnight(yesterday - timedelta(days=1)),
                                                   midnight(now_local.date())):
                            low = dataclasses.replace(low, text=low.text + (
                                f" ({readings(n)} in the last 2 days couldn't be matched to a cat, "
                                "so there may have been more.)"))
                        a2.append(low)
                    per_cat[name], counts[name] = a + a2, s["visits"]
                    lines.append(summary_line(s, h))
                    recap[name] = short_line(yesterday, s)
                alerts.extend(analysis.drop_if_no_data(per_cat, counts))
                if counts and not any(counts.values()):
                    extra.append("_No visits recorded for any cat: the robot was probably off or offline._")
                if n := unmatched_readings(cur, midnight(yesterday), midnight(now_local.date())):
                    extra.append(f"_{readings(n)} on {yesterday:%a} couldn't be matched to a cat and {'are' if n > 1 else 'is'}n't counted._")
                if not DAILY_SUMMARY:
                    recap, extra = {}, []
                elif lines and not weekly:
                    await discord(http, f"🐾 **Recap for {yesterday:%a %b %d}**\n" + "\n".join(lines + extra))
                done["daily_done"] = yesterday.isoformat()

        if weekly:
            alerts.extend(await weekly_job(cur, http, now_local.date(), recap, extra))
            if ENV("FORCE_WEEKLY") != "1":  # a forced test run shouldn't skip Sunday's
                done["weekly_done"] = tag

        await send_alerts(cur, http, alerts)
        for k, v in done.items():
            kv_set(cur, k, v)
    finally:
        conn.close()


async def weekly_job(cur, http, today, recap: dict, extra: list) -> list[analysis.Alert]:
    """Weekly: fill visit gaps from the robot log, check 3-month trends, post a weekly report."""
    infer_old_visits(cur)
    compute_durations(cur)
    visits = pet_visits(cur)
    habits = pet_habits(cur, days=91)
    lengths = pet_habits(cur, days=100)
    active = {analysis.local_day(ts, TZ) for v in visits.values() for ts, _ in v}
    week_start = today - timedelta(days=7)
    alerts, lines = [], []
    for name, v in sorted(visits.items()):
        a, s = analysis.check_long_term(name, v, today, TZ, LONG_WEIGHT_PCT)
        if a:
            alerts.append(a)
        line = (f"• **{name}**: {visit_count(s['week_visits'])} "
                f"({s['per_day_week']:.1f} a day, usually {s['per_day_90']:.1f})")
        if "weight_now" in s:
            line += (f", 30-day weight {s['weight_now']:.2f} lb "
                     f"({s['weight_3mo_pct']:+.1f}% vs 3 months ago)")
        h = habits.get(name, [])
        wk = [(ts, d) for ts, d in h if analysis.local_day(ts, TZ) >= week_start]
        old = [(ts, d) for ts, d in h if analysis.local_day(ts, TZ) < week_start]
        wk_d = [d for _, d in wk if d and d > 0]
        old_d = [d for _, d in old if d and d > 0]
        if wk_d and old_d:
            line += (f", typical visit {analysis.fmt_s(statistics.median(wk_d))} "
                     f"(usually {analysis.fmt_s(statistics.median(old_d))})")
        night = lambda rs: sum(1 for ts, _ in rs if NIGHT[0] <= ts.astimezone(TZ).hour < NIGHT[1])  # noqa: E731
        old_weeks = max(len({analysis.local_day(ts, TZ) for ts, _ in old}) / 7, 1)
        line += f", {night(wk)} overnight (usually {night(old) / old_weeks:.1f})"
        lines.append(line)
        length = dict(lengths.get(name, []))
        lines += [f"  ⚠️ {note}" for note in analysis.week_notes(
            [(ts, w, length.get(ts)) for ts, w in v], today, TZ, NIGHT, active)]
        if name in recap:
            lines.append(recap[name])
    cur.execute("""SELECT ROUND(MIN(litter_level_pct)) FROM robot_status
                   WHERE ts >= UTC_TIMESTAMP() - INTERVAL 7 DAY""")
    litter = cur.fetchone()[0]
    if lines:
        lines += extra
        robot = f"\nRobot: litter level low point {litter}%." if litter is not None else ""
        robot += chores.week_line(cur)
        await discord(http, f"📊 **Weekly report, week of {today:%b %d}**\n" + "\n".join(lines) + robot)
    return alerts


def visit_count(n: int) -> str:
    return f"{n} visit{'' if n == 1 else 's'}"


def short_line(day, s: dict) -> str:
    """The recap for one cat, when it's part of the weekly report."""
    return (f"  {day:%a}: {visit_count(s['visits'])}" + ("" if s["learning"] else f" (normal {s['visit_mean']:.1f})")
            + (f", {s['weight']:.2f} lb" if "weight" in s else ""))


def summary_line(s: dict, h: dict | None = None) -> str:
    line = f"• **{s['name']}**: {visit_count(s['visits'])}"
    if s["learning"]:
        line += " (still learning what's normal)"
    else:
        line += f" (normal {s['visit_mean']:.1f})"
    if "weight" in s:
        line += f", {s['weight']:.2f} lb ({s['weight_pct']:+.1f}% vs before)"
    if h and h.get("dur_med"):
        line += f", typical visit {analysis.fmt_s(h['dur_med'])}"
        if h.get("dur_base"):
            line += f" (normal {analysis.fmt_s(h['dur_base'])})"
    if h and h.get("night"):
        line += f", {h['night']} overnight"
    return line


class Health:
    """Notices when checks stop succeeding and says so on Discord. Kept in a file, not the
    database, so it also works when the database is the problem."""

    def __init__(self, path: Path):
        self.path = path
        self.fails = 0
        try:
            self.state = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            self.state = {}

    def _save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.state))
        except OSError as e:
            log.error("Could not save %s: %s", self.path, e)

    def _since(self, key) -> timedelta | None:
        v = self.state.get(key)
        return utcnow() - datetime.fromisoformat(v) if v else None

    async def ok(self, http):
        if self.state.get("alerted"):
            gap = self._since("last_ok").total_seconds() / 3600
            await discord(http, f"✅ **Data collection is working again** after {gap:.1f} h. Visits from the "
                                "gap are filled in from the robot's log where Whisker still has it.")
        self.fails = 0
        self.state = {"last_ok": utcnow().isoformat()}
        self._save()

    async def failed(self, http, err: BaseException):
        self.fails += 1
        if not self.state.get("last_ok"):  # never worked yet: count from the first failure
            self.state["last_ok"], self.state["never"] = utcnow().isoformat(), True
            self._save()
        gap, alerted = self._since("last_ok"), self._since("alerted")
        if self.fails < 2 or gap < timedelta(minutes=COLLECT_FAIL_MINUTES):
            return
        if alerted is not None and alerted < timedelta(hours=24):
            return
        last = datetime.fromisoformat(self.state["last_ok"]).astimezone(TZ)
        when = ("It has not worked since it was started" if self.state.get("never") else
                f"The last successful check was {last:%a %b %d at %H:%M}")
        await discord(http, f"🚨 **Data collection has stopped.** {when} ({gap.total_seconds() / 3600:.1f} h ago). "
                            f"Cause: {describe(err)}. Visits aren't being recorded and health alerts can't run, "
                            "so keep an eye on the cats yourself. Details are in the container's log.", ping=True)
        self.state["alerted"] = utcnow().isoformat()
        self._save()


def describe(err: BaseException) -> str:
    """Plain-language cause. Never includes the error's own text, which could hold private data."""
    if isinstance(err, pymysql.err.MySQLError):
        return "the database can't be reached or returned an error"
    if isinstance(err, LitterRobotLoginException):
        return "Whisker rejected the login (has the password changed?)"
    if isinstance(err, NoRobotData):
        return "Whisker returned no Litter-Robot 4 data"
    if isinstance(err, (aiohttp.ClientError, asyncio.TimeoutError, LitterRobotException, OSError)):
        return f"Whisker's cloud didn't respond properly ({type(err).__name__})"
    return f"unexpected error ({type(err).__name__})"


async def connect() -> Account:
    """Log in with the saved token, or with the password if there is none or it no longer works."""
    login = {"username": ENV("WHISKER_EMAIL"), "password": ENV("WHISKER_PASSWORD")}
    token = load_token()
    account = Account(token=token, token_update_callback=save_token)
    try:
        await account.connect(**login)
    except Exception as e:  # noqa: BLE001
        await close(account)
        if not token or not all(login.values()):
            raise
        log.warning("Saved login didn't work (%s); using the password", type(e).__name__)
        account = Account(token_update_callback=save_token)
        try:
            await account.connect(**login)
        except Exception:
            await close(account)
            raise
    save_token(account.session.tokens)
    log.info("Logged in to Whisker; polling every %d min", POLL_MINUTES)
    return account


async def close(account: Account | None):
    if account:
        try:
            await account.disconnect()
        except Exception as e:  # noqa: BLE001
            log.debug("Disconnect: %s", type(e).__name__)


def bootstrap_db():
    """Only if DB_ROOT_PASSWORD is set: create the database and its logins, so nobody has to run
    SQL by hand. Changes nothing that already exists."""
    root_pw = ENV("DB_ROOT_PASSWORD")
    if not root_pw:
        return
    name, user, pw = ENV("DB_NAME", "whisker"), ENV("DB_USER", "whisker"), ENV("DB_PASSWORD", "")
    try:
        if not pw or not all(x.replace("_", "").isalnum() for x in (name, user)):
            raise ValueError("DB_PASSWORD is empty, or DB_NAME / DB_USER has unusual characters")
        conn = pymysql.connect(host=ENV("DB_HOST", "127.0.0.1"), port=int(ENV("DB_PORT", "3306")),
                               user=ENV("DB_ROOT_USER", "root"), password=root_pw, autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4")
                cur.execute("CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s", (user, pw))
                cur.execute("GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, CREATE VIEW, ALTER, DROP, INDEX "
                            f"ON `{name}`.* TO %s@'%%'", (user,))
                if grafana_pw := ENV("GRAFANA_DB_PASSWORD"):
                    cur.execute("CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s", ("grafana_ro", grafana_pw))
                    cur.execute(f"GRANT SELECT ON `{name}`.* TO %s@'%%'", ("grafana_ro",))
        finally:
            conn.close()
        log.info("Database '%s' and its logins are ready. You can remove DB_ROOT_PASSWORD now.", name)
    except Exception as e:  # noqa: BLE001  (if the normal login works anyway, carry on)
        log.warning("Database setup with DB_ROOT_PASSWORD failed (%s%s)", type(e).__name__,
                    f" {e.args[0]}" if e.args and isinstance(e.args[0], int) else f": {e}"
                    if isinstance(e, ValueError) else "")


def create_schema():
    bootstrap_db()
    conn = db()
    try:
        with conn.cursor() as cur:
            for stmt in SCHEMA:
                cur.execute(stmt)
    finally:
        conn.close()


async def main() -> int:
    logging.basicConfig(level=ENV("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    health = Health(DATA_DIR / "health.json")
    account, schema_ok, error = None, False, None
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as http:
        if ENV("TEST_DISCORD") == "1":
            await discord(http, "✅ whisker-local is connected to this channel.")
        while not stop.is_set():
            error = None
            try:
                if not schema_ok:
                    create_schema()
                    schema_ok = True
                    chores.start_bot(db, {"drawer": DRAWER_ROTATION, "litter": LITTER_ROTATION,
                                          "helpers": CHORE_HELPERS},
                                     ENV("DISCORD_BOT_TOKEN", ""), DISCORD_WEBHOOK, ENV("DISCORD_CHANNEL_ID", ""),
                                     vet.Report(pet_names, vet_facts, DATA_DIR / "summary", VET_SUMMARY_FOR,
                                                tz=TZ, photos=DATA_DIR / "vomit"))
                if account is None:
                    account = await asyncio.wait_for(connect(), CYCLE_TIMEOUT_S)
                await asyncio.wait_for(run_cycle(account, http), CYCLE_TIMEOUT_S)
            except DiscordError as e:  # the data itself was collected; unsent alerts are retried
                log.error("%s", e)
            except Exception as e:  # keep running; log in again and retry next cycle
                log.exception("Cycle failed")
                error = e
                await close(account)
                account = None
            try:
                await (health.failed(http, error) if error else health.ok(http))
            except DiscordError as e:  # retried next cycle
                log.error("%s", e)
            if ENV("RUN_ONCE") == "1":
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_MINUTES * 60)
            except asyncio.TimeoutError:
                pass
    await close(account)
    return 1 if error else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
