"""Baseline / pattern detection. Pure functions: no DB, no network, easy to test."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


@dataclass
class Config:
    baseline_days: int = 28        # how far back "normal" looks
    min_baseline_days: int = 10    # don't judge until we know the cat this long
    visit_sd: float = 2.0          # std-devs away from normal to flag visit count
    visit_min_delta: float = 2.0   # ...and at least this many visits away
    weight_pct: float = 5.0        # % change in weight to flag
    weight_recent_days: int = 7    # "recent" weight window
    weight_outlier_pct: float = 25.0  # ignore readings this far off (misattributed cat)
    no_visit_hours: float = 24.0   # no visit at all for this long = urgent
    low_day_share: float = 0.6     # a day at or below this share of normal is a low day
    frequent_visits: int = 3       # this many visits (below 2 = off)...
    frequent_hours: float = 2.0    # ...within this long = frequent trips, reported the same day
    frequent_quiet_hours: float = 12.0  # then nothing more about that cat's trips for this long


@dataclass
class Alert:
    key: str        # dedupe key: same key is only sent once
    severity: str   # "urgent" | "warn" | "info"
    text: str


def local_day(ts: datetime, tz: ZoneInfo) -> date:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(tz).date()


def _baseline_counts(visits, tz, start: date, end: date) -> list[int]:
    """Visit counts per local day for start..end inclusive, only from the first visit we know of."""
    if not visits:
        return []
    first = min(local_day(ts, tz) for ts, _ in visits)
    counts: dict[date, int] = {}
    for ts, _ in visits:
        d = local_day(ts, tz)
        counts[d] = counts.get(d, 0) + 1
    out = []
    d = max(start, first)
    while d <= end:
        out.append(counts.get(d, 0))
        d += timedelta(days=1)
    return out


def check_daily(name: str, visits: list[tuple[datetime, float]], day: date,
                tz: ZoneInfo, cfg: Config) -> tuple[list[Alert], dict]:
    """Judge one completed local `day` for one cat. Returns (alerts, summary)."""
    alerts: list[Alert] = []
    base = _baseline_counts(visits, tz, day - timedelta(days=cfg.baseline_days),
                            day - timedelta(days=1))
    today_n = sum(1 for ts, _ in visits if local_day(ts, tz) == day)
    summary = {"name": name, "day": day, "visits": today_n, "learning": True}

    if len(base) >= cfg.min_baseline_days:
        mean = statistics.fmean(base)
        sd = statistics.pstdev(base)
        band = max(cfg.visit_sd * sd, cfg.visit_min_delta)
        summary.update(learning=False, visit_mean=mean, visit_sd=sd)
        if today_n > mean + band:
            alerts.append(Alert(f"visits_high:{name}:{day}", "warn",
                f"**{name}** used the box **{today_n}x** on {day:%a %b %d} "
                f"(normal {mean:.1f} ± {sd:.1f}). Frequent trips can mean a urinary issue."))
        elif today_n < mean - band:
            alerts.append(Alert(f"visits_low:{name}:{day}", "warn",
                f"**{name}** used the box only **{today_n}x** on {day:%a %b %d} "
                f"(normal {mean:.1f} ± {sd:.1f})."))

    # Weight: median of recent window vs median of the window before it.
    recent_start = day - timedelta(days=cfg.weight_recent_days - 1)
    base_start = recent_start - timedelta(days=cfg.baseline_days)
    base_w = [w for ts, w in visits if w and base_start <= local_day(ts, tz) < recent_start]
    recent_w = [w for ts, w in visits if w and recent_start <= local_day(ts, tz) <= day]
    if len(base_w) >= 5 and len(recent_w) >= 3:
        base_med = statistics.median(base_w)
        lim = base_med * cfg.weight_outlier_pct / 100
        recent_w = [w for w in recent_w if abs(w - base_med) <= lim]
        base_w = [w for w in base_w if abs(w - base_med) <= lim]
        if len(recent_w) >= 3:
            base_med = statistics.median(base_w)
            rec_med = statistics.median(recent_w)
            pct = (rec_med - base_med) / base_med * 100
            summary.update(weight=rec_med, weight_base=base_med, weight_pct=pct)
            if abs(pct) >= cfg.weight_pct:
                word = "down" if pct < 0 else "up"
                # one alert per direction per week, not every day
                wk = day.isocalendar()
                alerts.append(Alert(f"weight_{word}:{name}:{wk.year}-W{wk.week}", "warn",
                    f"**{name}**'s weight is **{word} {abs(pct):.1f}%**: "
                    f"{rec_med:.2f} lb last {cfg.weight_recent_days} days vs "
                    f"{base_med:.2f} lb before."))
    return alerts, summary


def check_low_days(name: str, visits: list[tuple[datetime, float]], day: date, tz: ZoneInfo,
                   cfg: Config, active: set[date]) -> Alert | None:
    """Two or more low days in a row, ending on `day`. check_daily can't see this for a cat that
    normally goes about twice a day: one visit is never far enough from normal by itself.
    active: days when any cat used the box; the others are data gaps, not low days."""
    base = _baseline_counts(visits, tz, day - timedelta(days=cfg.baseline_days + 1), day - timedelta(days=2))
    if len(base) < cfg.min_baseline_days:
        return None
    mean = statistics.fmean(base)
    counts: dict[date, int] = {}
    for ts, _ in visits:
        d = local_day(ts, tz)
        counts[d] = counts.get(d, 0) + 1
    low = []  # newest first
    d = day
    while len(low) < cfg.baseline_days and d in active and counts.get(d, 0) <= mean * cfg.low_day_share:
        low.append(d)
        d -= timedelta(days=1)
    if len(low) < 2:
        return None
    shown = ", ".join(f"{counts.get(d, 0)}x on {d:%a %b %d}" for d in reversed(low[:2]))
    # keyed by the first low day, so one stretch is reported once
    return Alert(f"low_days:{name}:{low[-1]}", "warn",
        f"**{name}** has used the box less than usual **{len(low)} days in a row**: {shown} "
        f"(normal {mean:.1f} a day). Check for normal-sized clumps. Straining, or little or no urine, "
        f"needs a vet right away.")


def check_habits(name: str, recs: list[tuple[datetime, int | None]], day: date,
                 tz: ZoneInfo, cfg: Config, night=(0, 6)) -> tuple[list[Alert], dict]:
    """Visit length and time of day for one completed local `day`.
    recs: (ts_utc, duration_seconds or None) per visit."""
    alerts: list[Alert] = []
    start = day - timedelta(days=cfg.baseline_days)
    base = [(ts, d) for ts, d in recs if start <= local_day(ts, tz) < day]
    today = [(ts, d) for ts, d in recs if local_day(ts, tz) == day]
    is_night = lambda ts: night[0] <= ts.astimezone(tz).hour < night[1]  # noqa: E731
    today_d = [d for _, d in today if d and d > 0]
    s = {"name": name, "dur_med": statistics.median(today_d) if today_d else None,
         "night": sum(1 for ts, _ in today if is_night(ts))}

    base_days = len({local_day(ts, tz) for ts, _ in base})
    if base_days < cfg.min_baseline_days:
        return alerts, s

    # Length baseline: the 28 days before the 3-day window, so a developing problem
    # doesn't quietly become part of "normal".
    win_start = day - timedelta(days=2)
    base_d = sorted(d for ts, d in recs if d and d > 0
                    and win_start - timedelta(days=cfg.baseline_days) <= local_day(ts, tz) < win_start)
    if len(base_d) >= 20:
        b_med = statistics.median(base_d)
        p90 = base_d[int(len(base_d) * 0.90) - 1]
        p95 = base_d[int(len(base_d) * 0.95) - 1]
        s.update(dur_base=b_med)
        # Visit length is naturally bimodal (quick pees, longer poops), so one long day means
        # little. Flag when, over 3 days, at least half the visits are longer than 90% of normal ones.
        win = [d for ts, d in recs if d and d > 0 and win_start <= local_day(ts, tz) <= day]
        long_share = sum(d > p90 for d in win) / len(win) if win else 0
        s.update(long_share=long_share)
        win_med = statistics.median(win) if win else 0
        if (len(win) >= 5 and long_share >= 0.5
                and win_med >= b_med * 1.3 and win_med >= b_med + 30):
            wk = day.isocalendar()
            alerts.append(Alert(f"dur_long:{name}:{wk.year}-W{wk.week}", "warn",
                f"**{name}**'s visits have been running long: **{sum(d > p90 for d in win)} of "
                f"{len(win)}** visits in the last 3 days were over {fmt_s(p90)} "
                f"(normally 1 in 10). Typical {fmt_s(statistics.median(win))} vs {fmt_s(b_med)}. "
                f"Long visits can mean straining."))
        long_ones = [d for d in today_d if d > max(p95, 240)]
        if len(long_ones) >= 2:
            alerts.append(Alert(f"dur_outliers:{name}:{day}", "warn",
                f"**{name}** had **{len(long_ones)} unusually long visits** on {day:%a %b %d} "
                f"({', '.join(fmt_s(d) for d in long_ones)}; normally under {fmt_s(p95)})."))

    nightly = {}
    for ts, _ in base:
        if is_night(ts):
            nightly[local_day(ts, tz)] = nightly.get(local_day(ts, tz), 0) + 1
    counts = [nightly.get(day - timedelta(days=i), 0) for i in range(1, base_days + 1)]
    n_mean, n_sd = statistics.fmean(counts), statistics.pstdev(counts)
    s.update(night_base=n_mean)
    if s["night"] > n_mean + max(cfg.visit_sd * n_sd, cfg.visit_min_delta):
        alerts.append(Alert(f"night:{name}:{day}", "warn",
            f"**{name}** used the box **{s['night']}x overnight** "
            f"({night[0]:02d}:00–{night[1]:02d}:00) on {day:%a %b %d}, normally {n_mean:.1f}."))
    return alerts, s


def drop_if_no_data(alerts_by_cat: dict[str, list[Alert]], visits_by_cat: dict[str, int]) -> list[Alert]:
    """If no cat used the box at all that day, it's a data gap (robot off/offline), not two cats
    who both stopped going: drop the 'fewer visits' alerts (the recap notes the gap instead)."""
    out = [a for al in alerts_by_cat.values() for a in al]
    if visits_by_cat and not any(visits_by_cat.values()):
        out = [a for a in out if not a.key.startswith("visits_low")]
    return out


def fmt_s(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def check_no_visit(name: str, last_visit: datetime | None, now: datetime,
                   usual_per_day: float | None, cfg: Config) -> Alert | None:
    """Urgent: a cat that normally goes daily hasn't been seen for a long time."""
    if last_visit is None or not usual_per_day or usual_per_day < 1:
        return None
    if last_visit.tzinfo is None:
        last_visit = last_visit.replace(tzinfo=timezone.utc)
    gap_h = (now - last_visit).total_seconds() / 3600
    if gap_h >= cfg.no_visit_hours:
        return Alert(f"no_visit:{name}:{last_visit.isoformat()}", "urgent",
            f"**{name}** hasn't used the box in **{gap_h:.0f} hours** "
            f"(normally ~{usual_per_day:.1f}x/day). Check on them: straining or not "
            f"peeing is a vet emergency, especially in male cats.")
    return None


def check_frequent(name: str, recs: list[tuple[datetime, int | None]], now: datetime,
                   tz: ZoneInfo, cfg: Config) -> Alert | None:
    """Several trips close together, told the same day: check_daily only judges yesterday.
    recs: (ts_utc, duration_seconds or None) per visit, oldest first. Visits that show up late still count."""
    recs = [(ts, d) for ts, d in recs if ts <= now]
    n, span = cfg.frequent_visits, timedelta(hours=cfg.frequent_hours)
    if n < 2:
        return None
    for i in range(len(recs) - 1, n - 2, -1):  # the latest group
        end = recs[i][0]
        if now - end >= timedelta(hours=cfg.frequent_quiet_hours):
            return None
        if end - recs[i - n + 1][0] > span:
            continue
        group = [r for r in recs[:i + 1] if end - r[0] <= span]
        times = ", ".join(f"{ts.astimezone(tz):%H:%M}" + (f" ({fmt_s(d)})" if d and d > 0 else "") for ts, d in group)
        minutes = max(1, round((end - group[0][0]).total_seconds() / 60))
        took = f"{minutes // 60}h{minutes % 60:02d}m" if minutes >= 60 else f"{minutes} min"
        return Alert(f"frequent:{name}:{group[0][0].isoformat()}", "warn",
            f"**{name}** has used the box **{len(group)} times in {took}**: {times}. "
            f"Frequent trips can mean a urinary issue. Check for normal-sized clumps. Straining, or little or no "
            f"urine, needs a vet right away.")
    return None


def check_long_term(name: str, visits: list[tuple[datetime, float]], today: date,
                    tz: ZoneInfo, pct_limit: float = 5.0) -> tuple[Alert | None, dict]:
    """Slow drift the weekly check can't see: last 30 days vs the 30 days ending 90 days ago,
    plus this week's visits vs the 90-day average."""
    def window(days_back_start: int, days_back_end: int):
        lo, hi = today - timedelta(days=days_back_start), today - timedelta(days=days_back_end)
        return [(ts, w) for ts, w in visits if lo <= local_day(ts, tz) < hi]

    now30 = [w for _, w in window(30, 0) if w]
    then30 = [w for _, w in window(120, 90) if w]
    week = window(7, 0)
    q = window(90, 0)
    days90 = len({local_day(ts, tz) for ts, _ in q}) or 1
    s = {"name": name, "week_visits": len(week), "per_day_week": len(week) / 7,
         "per_day_90": len(q) / max(days90, 1)}
    alert = None
    if len(now30) >= 10 and len(then30) >= 10:
        a, b = statistics.median(now30), statistics.median(then30)
        pct = (a - b) / b * 100
        s.update(weight_now=a, weight_3mo=b, weight_3mo_pct=pct)
        if abs(pct) >= pct_limit:
            word = "down" if pct < 0 else "up"
            wk = today.isocalendar()
            alert = Alert(f"longterm_{word}:{name}:{wk.year}-W{wk.week}", "warn",
                f"**{name}**'s weight is **{word} {abs(pct):.1f}% over ~3 months**: "
                f"{a:.2f} lb (last 30 days) vs {b:.2f} lb (3 months ago). "
                f"Slow changes like this are easy to miss day to day.")
    return alert, s


# What the weekly report compares with the 12 weeks before:
# (name, how to show it, smallest change that counts as a share of normal, and as a number)
WEEK_MEASURES = {
    "weight": ("weight", lambda x: f"{x:.2f} lb", 0.02, 0),
    "length": ("typical visit", lambda x: fmt_s(x), 0.40, 0),
    "visits": ("visits", lambda x: f"{x:.0f}", 0.35, 4),
    "overnight": ("overnight visits", lambda x: f"{x:.0f}", 0, 4),
}
STEADY = {"weight": 0.03, "length": 0.40}  # total change over 8 weeks that counts as a slow rise or fall
STEADY_WEEKS = 8


def week_stats(recs, end: date, tz: ZoneInfo, night, active: set[date]) -> dict:
    """The 7 days before `end`. recs: (ts_utc, weight or None, seconds or None). Counts are None when
    a day has no visits from any cat: that's a data gap."""
    days = {end - timedelta(days=i) for i in range(1, 8)}
    r = [x for x in recs if local_day(x[0], tz) in days]
    weights = [w for _, w, _ in r if w]
    lengths = [d for _, _, d in r if d and d > 0]
    full = days <= active
    return {"weight": statistics.median(weights) if len(weights) >= 5 else None,
            "length": statistics.median(lengths) if len(lengths) >= 5 else None,
            "visits": len(r) if full else None,
            "overnight": sum(night[0] <= ts.astimezone(tz).hour < night[1] for ts, _, _ in r) if full else None}


def week_notes(recs, today: date, tz: ZoneInfo, night, active: set[date]) -> list[str]:
    """What stands out in the 7 days before `today`: clearly outside the range of the 12 weeks
    before, or slowly moving one way. The daily rules can't see slow changes."""
    recs = [x for x in recs if today - timedelta(days=13 * 7) <= local_day(x[0], tz) < today]
    weeks = [week_stats(recs, today - timedelta(days=7 * i), tz, night, active) for i in range(12, -1, -1)]
    notes = []
    for key, (label, show, share, least) in WEEK_MEASURES.items():
        vals = [w[key] for w in weeks]
        now, prev = vals[-1], [x for x in vals[:-1] if x is not None]
        if now is None or len(prev) < 8:
            continue
        if key in STEADY and (first := _steady(vals[-STEADY_WEEKS:], STEADY[key])) is not None:
            notes.append(f"{label} has been slowly going {'up' if now > first else 'down'} for {STEADY_WEEKS} weeks: "
                         f"{show(first)} → {show(now)} ({(now - first) / first * 100:+.0f}%)")
            continue
        med = statistics.median(prev)
        if (not min(prev) <= now <= max(prev)
                and abs(now - med) >= max(med * share, least, 2.5 * statistics.pstdev(prev))):
            notes.append(f"{label} {'higher' if now > med else 'lower'} than in the last {len(prev)} weeks: "
                         f"{show(now)} (was {show(min(prev))} to {show(max(prev))})")
    return notes


def _steady(vals, share: float) -> float | None:
    """The first value, if the weeks move one way: at least 80% of all pairs do, and the typical
    slope adds up to `share`. One missing week is fine."""
    p = [(i, x) for i, x in enumerate(vals) if x is not None]
    if len(p) < len(vals) - 1 or vals[-1] is None:
        return None
    slopes = [(b[1] - a[1]) / (b[0] - a[0]) for i, a in enumerate(p) for b in p[i + 1:]]
    slope = statistics.median(slopes)
    same_way = sum(s * slope > 0 for s in slopes) / len(slopes)
    change = abs(slope) * (len(vals) - 1) / statistics.median(x for _, x in p)
    first = p[0][1]
    return first if same_way >= 0.8 and change >= share and (vals[-1] - first) * slope > 0 else None


def usual_per_day(visits, tz, today: date, cfg: Config) -> float | None:
    base = _baseline_counts(visits, tz, today - timedelta(days=cfg.baseline_days),
                            today - timedelta(days=1))
    if len(base) < cfg.min_baseline_days:
        return None
    return statistics.fmean(base)
