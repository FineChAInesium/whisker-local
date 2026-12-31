"""Simulated cats to check the alert rules. Run: python test_analysis.py"""

import random
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import analysis

TZ = ZoneInfo("America/New_York")
CFG = analysis.Config()
DAY = date(2026, 12, 16)


def make(days=35, per_day=4, weight=11.0, last_days=None, drift=0.0, seed=1):
    """visits for `days` ending on DAY; `last_days` overrides (count, weight) for the final days."""
    rnd = random.Random(seed)
    out = []
    for i in range(days, -1, -1):
        d = DAY - timedelta(days=i)
        n, w = per_day + rnd.choice([-1, 0, 0, 1]), weight
        if last_days and i < len(last_days):
            n, w = last_days[len(last_days) - 1 - i]
        for k in range(n):
            ts = (datetime(d.year, d.month, d.day, 1, tzinfo=TZ)
                  + timedelta(minutes=k * (22 * 60 // max(n, 1)))).astimezone(timezone.utc)
            out.append((ts, round(w + rnd.uniform(-0.15, 0.15), 2)))
    return out


def keys(alerts):
    return sorted(a.key.split(":")[0] for a in alerts)


# Normal cat: no alerts
a, s = analysis.check_daily("Luna", make(), DAY, TZ, CFG)
assert keys(a) == [], a
assert not s["learning"]

# Too many visits yesterday
a, _ = analysis.check_daily("Milo", make(last_days=[(11, 11.0)]), DAY, TZ, CFG)
assert keys(a) == ["visits_high"], a

# Weight down ~8% over the last week
a, _ = analysis.check_daily("Luna", make(last_days=[(4, 10.1)] * 7), DAY, TZ, CFG)
assert keys(a) == ["weight_down"], a

# A single misattributed reading (other cat on the scale) is ignored
v = make()
v[-1] = (v[-1][0], 16.5)
a, _ = analysis.check_daily("Luna", v, DAY, TZ, CFG)
assert keys(a) == [], a

# New cat: still learning, no judgement
a, s = analysis.check_daily("Luna", make(days=5), DAY, TZ, CFG)
assert a == [] and s["learning"]

# No visit for 30h -> urgent
v = make()
usual = analysis.usual_per_day(v, TZ, DAY + timedelta(days=1), CFG)
now = v[-1][0] + timedelta(hours=30)
alert = analysis.check_no_visit("Milo", v[-1][0], now, usual, CFG)
assert alert and alert.severity == "urgent", alert
assert analysis.check_no_visit("Milo", v[-1][0], v[-1][0] + timedelta(hours=10), usual, CFG) is None

# Slow drift (~2%/month, never 5% in any single week) is caught by the long-term check
slow = []
for ts, w in make(days=125):
    days_ago = (DAY - analysis.local_day(ts, TZ)).days
    slow.append((ts, w * (1 - 0.085 * (125 - days_ago) / 125)))
a, _ = analysis.check_daily("Milo", slow, DAY, TZ, CFG)
assert not [x for x in a if x.key.startswith("weight")], a  # weekly check misses it
lt, s = analysis.check_long_term("Milo", slow, DAY + timedelta(days=1), TZ)
assert lt and lt.key.startswith("longterm_down"), (lt, s)
lt, _ = analysis.check_long_term("Luna", make(days=125), DAY + timedelta(days=1), TZ)
assert lt is None
print(analysis.check_long_term("Milo", slow, DAY + timedelta(days=1), TZ)[0].text)

# Two low days in a row, for a cat that goes about twice a day
def low(*last, days=35, off=()):
    v = make(days=days, per_day=2, last_days=[(n, 11.0) for n in last], seed=3)
    active = {DAY - timedelta(days=i) for i in range(days + 1)} - {DAY - timedelta(days=i) for i in off}
    return analysis.check_low_days("Milo", v, DAY, TZ, CFG, active), v


x, v = low(2, 2, 1, 1)
assert x and x.severity == "warn" and "2 days in a row" in x.text and "1x on Tue Dec 15, 1x on Wed Dec 16" in x.text, x
assert keys(analysis.check_daily("Milo", v, DAY, TZ, CFG)[0]) == []  # the one-day rule can't see it
print(x.text)
assert low(2, 2, 2, 1)[0] is None and low(2, 1, 1, 2)[0] is None     # one low day, or back to normal
longer = low(2, 1, 1, 1)[0]
assert "3 days in a row" in longer.text and longer.key.endswith(str(DAY - timedelta(days=2)))
assert low(2, 2, 1, 0)[0] and low(2, 2, 0, 0, off=(0, 1))[0] is None  # a data gap isn't a low day
assert low(2, 2, 1, 1, days=8)[0] is None                            # still learning

# Weekly report: outside the usual range, and slow changes
def weekly(change=lambda back, w, d: (w, d), skip=lambda back, hour: False, days=13 * 7, off=()):
    """Three visits a day; `back` = days before the report. Returns the notes for the week before DAY."""
    rnd, recs = random.Random(4), []
    for back in range(days, 0, -1):
        d = DAY - timedelta(days=back)
        for hour in (3, 9, 15):
            if not skip(back, hour):
                w, s = change(back, 11 + rnd.uniform(-0.1, 0.1), rnd.randint(80, 100))
                recs.append((datetime(d.year, d.month, d.day, hour, tzinfo=TZ).astimezone(timezone.utc), w, s))
    active = {DAY - timedelta(days=b) for b in range(1, days + 1) if b not in off}
    return analysis.week_notes(recs, DAY, TZ, (0, 6), active)


assert weekly() == []
n = weekly(lambda b, w, s: (w * (1 + 0.006 * max(0, 8 - (b - 1) // 7)), s))
assert len(n) == 1 and n[0].startswith("weight has been slowly going up for 8 weeks: 11.0"), n
print(n[0])
n = weekly(lambda b, w, s: (w * (0.95 if b <= 7 else 1), s))
assert len(n) == 1 and n[0].startswith("weight lower than in the last 12 weeks"), n
n = weekly(lambda b, w, s: (w, s * (2 if b <= 7 else 1)))
assert len(n) == 1 and n[0].startswith("typical visit higher") and "(was 1m" in n[0], n
gone = lambda b, h: b <= 7 and h == 15 or b <= 7 and b % 2 and h == 9  # noqa: E731
n = weekly(skip=gone)
assert len(n) == 1 and n[0].startswith("visits lower than in the last 12 weeks: 10 (was 21 to 21)"), n
assert weekly(skip=gone, off=(2,)) == []          # a day without data: the counts aren't judged
assert weekly(skip=gone, days=7 * 7) == []        # too few weeks to know what's usual

# Visit length + overnight visits
def habits(days=30, today=None, seed=2):
    rnd = random.Random(seed)
    out = []
    for i in range(days, 0, -1):
        d = DAY - timedelta(days=i)
        for hour in (9, 15, 21):  # daytime visits, ~90s each
            ts = datetime(d.year, d.month, d.day, hour, tzinfo=TZ).astimezone(timezone.utc)
            out.append((ts, rnd.randint(70, 110)))
    for hour, dur in (today or [(9, 90), (15, 85), (21, 95)]):
        out.append((datetime(DAY.year, DAY.month, DAY.day, hour, tzinfo=TZ).astimezone(timezone.utc), dur))
    return out


a, h = analysis.check_habits("Luna", habits(), DAY, TZ, CFG)
assert a == [] and 80 <= h["dur_med"] <= 100, (a, h)
# one long day alone: only the "several very long visits" rule, not the 3-day pattern
a, _ = analysis.check_habits("Luna", habits(today=[(9, 300), (15, 280), (21, 260)]), DAY, TZ, CFG)
assert sorted(x.key.split(":")[0] for x in a) == ["dur_outliers"], a
# long visits 3 days running: the pattern rule fires
h3 = [r for r in habits() if analysis.local_day(r[0], TZ) < DAY - timedelta(days=2)]
for back in (2, 1, 0):
    d = DAY - timedelta(days=back)
    for hour in (9, 15, 21):
        h3.append((datetime(d.year, d.month, d.day, hour, tzinfo=TZ).astimezone(timezone.utc), 200))
a, _ = analysis.check_habits("Luna", h3, DAY, TZ, CFG)
assert "dur_long" in [x.key.split(":")[0] for x in a], a
# both cats at zero = data gap, not "fewer visits"
gap = {"Luna": [analysis.Alert("visits_low:Luna:x", "warn", "")],
       "Milo": [analysis.Alert("visits_low:Milo:x", "warn", "")]}
assert analysis.drop_if_no_data(gap, {"Luna": 0, "Milo": 0}) == []
assert len(analysis.drop_if_no_data(gap, {"Luna": 0, "Milo": 3})) == 2
a, _ = analysis.check_habits("Luna", habits(today=[(1, 90), (3, 90), (4, 80), (15, 90)]), DAY, TZ, CFG)
assert [x.key.split(":")[0] for x in a] == ["night"], a
a, h = analysis.check_habits("Luna", habits(today=[(9, None), (15, -1)]), DAY, TZ, CFG)
assert a == [] and h["dur_med"] is None  # unknown lengths are ignored
for x in analysis.check_habits("Luna", habits(today=[(1, 300), (3, 280), (4, 260)]), DAY, TZ, CFG)[0]:
    print(x.severity, "|", x.text)

for x in analysis.check_daily("Milo", make(last_days=[(11, 10.0)] * 7), DAY, TZ, CFG)[0] + [alert]:
    print(x.severity, "|", x.text)
# frequent trips: 3 visits within 2 hours, told the same day
T0 = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
trips = lambda *mins: [(T0 + timedelta(minutes=m), d) for m, d in mins]  # noqa: E731
freq = lambda recs, after=5: analysis.check_frequent("Luna", recs, recs[-1][0] + timedelta(minutes=after), TZ, CFG)  # noqa: E731
f = freq(trips((-600, 60), (0, 70), (50, 20), (80, None)))
assert f and f.severity == "warn" and "3 times in 1h20m" in f.text and "09:00 (1m10s), 09:50 (20s), 10:20." in f.text, f
assert freq(trips((0, 60), (120, 60), (240, 60))) is None           # spread out
assert freq(trips((0, 60), (60, 60), (120, 60)))                    # exactly 2 hours
assert freq(trips((0, 60), (60, 60), (121, 60))) is None
assert freq(trips((0, 60), (10, 60))) is None                       # only two
assert "4 times in 30 min" in freq(trips((0, 60), (10, 60), (20, 60), (30, -1))).text
assert freq(trips((0, 60), (10, 60), (20, 60), (400, 60)))          # a group earlier today that turned up late
assert freq(trips((0, 60), (10, 60), (20, 60)), after=12 * 60) is None  # too long ago
assert analysis.check_frequent("Luna", [], T0, TZ, CFG) is None
assert analysis.check_frequent("Luna", trips((0, 60), (10, 60), (20, 60)), T0, TZ, CFG) is None  # not from the future
for off in (0, 1):
    assert analysis.check_frequent("Luna", trips((0, 60), (10, 60), (20, 60)), T0 + timedelta(hours=1), TZ, analysis.Config(frequent_visits=off)) is None
print(f.severity, "|", f.text)

print("all tests passed")
