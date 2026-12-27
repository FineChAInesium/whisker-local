"""The recap and the weekly report, alone and on the same day. Run: python test_report.py"""

import asyncio
import os
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.update(DATA_DIR=tempfile.mkdtemp(), LOG_LEVEL="CRITICAL", DAILY_HOUR="0")
import collector as c  # noqa: E402

now = c.utcnow()
visits = {n: [(now - timedelta(days=d, hours=h), w) for d in range(100, -1, -1) for h in hours]
          for n, w, hours in (("Luna", 10.0, (1, 5, 9)), ("Milo", 9.0, (2,)))}
sent, kv, unmatched = [], {}, 0


async def nothing(*a):
    return []


async def discord(http, text, ping=False):
    sent.append(text)

cur = SimpleNamespace(execute=lambda *a: None, fetchone=lambda: (73,), fetchall=lambda: [])
c.db = lambda: SimpleNamespace(cursor=lambda: cur, close=lambda: None)
c.collect, c.discord, c.send_alerts = nothing, discord, nothing
c.pet_visits = lambda cur, **k: visits
c.pet_habits = lambda cur, **k: {n: [(ts, 60) for ts, _ in v] for n, v in visits.items()}
c.infer_old_visits = c.compute_durations = lambda cur: None
c.unmatched_readings = lambda *a: unmatched
c.chores.week_line = lambda cur: ""
c.drawer_alerts = c.stale_alerts = c.litter_alerts = lambda *a: []
c.kv_get = lambda cur, k: kv.get(k)
c.kv_set = lambda cur, k, v: kv.__setitem__(k, v)
today = datetime.now(c.TZ).weekday()


def run(weekly_today, summary=True):
    sent.clear()
    c.WEEKLY_DAY, c.DAILY_SUMMARY = today if weekly_today else (today + 1) % 7, summary
    asyncio.run(c.run_cycle(None, None))
    return list(sent)


yesterday = datetime.now(c.TZ).date() - timedelta(days=1)
short = f"  {yesterday:%a}: "

out = run(False)                                                    # an ordinary day
assert len(out) == 1 and out[0].startswith("🐾") and "Weekly" not in out[0] and short not in out[0], out
assert run(False) == []                                             # only once

kv.clear()
unmatched = 2
out = run(True)                                                     # both due: one message
assert len(out) == 1 and out[0].startswith("📊 **Weekly report") and "Recap" not in out[0], out
lines = out[0].splitlines()
assert [x[:9] for x in lines if x.startswith("•")] == ["• **Luna*", "• **Milo*"], lines
assert sum(x.startswith(short) for x in lines) == 2 and "10.00 lb" in lines[2], lines
assert "couldn't be matched" in out[0] and "litter level low point 73%" in out[0]
assert ": 1 visits" not in out[0] and ": 1 visit (" in out[0] and len(out[0]) < 1990
assert kv["daily_done"] == yesterday.isoformat() and "weekly_done" in kv
assert run(True) == []

del kv["weekly_done"]                                               # the recap went out earlier
out = run(True)
assert len(out) == 1 and out[0].startswith("📊") and short not in out[0], out

kv.clear()                                                          # no recaps wanted
out = run(True, summary=False)
assert len(out) == 1 and short not in out[0] and "matched" not in out[0], out
print("all tests passed")
