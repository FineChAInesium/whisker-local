"""Low-litter alert and rotation with a fake robot and database. Run: python test_litter.py"""

import os
from types import SimpleNamespace

os.environ.update(DRAWER_ROTATION="Alex, Sam:42", DAILY_HOUR="0")
os.environ.pop("LITTER_ROTATION", None)
os.environ.pop("LITTER_LOW_PCT", None)
import collector as c  # noqa: E402
from pylitterbot.enums import LitterBoxStatus as S  # noqa: E402

kv = {}
c.kv_get = lambda cur, k: kv.get(k)
c.kv_set = lambda cur, k, v: kv.__setitem__(k, str(v))
chores = []
c.chores.record = lambda cur, serial, chore, person: chores.append((chore, person))
c.chores.history = lambda cur, chore: [(p, 0) for ch, p in chores if ch == chore and p]


def poll(level, status=S.READY, online=True):
    a = c.litter_alerts(None, [SimpleNamespace(name="Robot", serial="X", is_online=online,
                                               status=status, litter_level=level)])
    return a[0].text if a else None


assert c.LITTER_ROTATION == c.DRAWER_ROTATION  # same people unless set separately

# Topped up before any alert: one turn, for whoever was next. Wobble is not a refill.
for level in (90, 86.5, 82.4, 86.5, 78.4, 74.3, 78.4, 75.7):
    assert poll(level) is None
assert chores == []
assert poll(90) is None
assert poll(90) is None and poll(87) is None
assert len(chores) == 1

# Low: needs two readings in a row, then reminds the same person until it's topped up
assert poll(68) is None
t = poll(68)
assert "**Sam** <@42>, it's your turn" in t and "Next time: Alex" in t and "still" not in t, t
print(t)
assert "still low" in poll(66) and "**Sam**" in poll(66)
assert poll(71) is None                         # wobble back over the line: turn is kept
poll(68)
assert "**Sam**" in poll(68)
assert poll(90) is None and len(chores) == 2
poll(65)
assert "**Alex**" in poll(65)
poll(90)

assert chores == [("litter", p) for p in ("Alex", "Sam", "Alex")], chores

# Readings that don't count
before = dict(kv)
assert poll(0) is None                          # no level sent
assert poll(20, S.CLEAN_CYCLE) is None          # globe turning
assert poll(20, online=False) is None
assert kv == before
assert poll(20) is None and poll(90) is None    # a single odd reading never alerts

c.DAILY_HOUR = 24                               # too early in the day: wait, and don't use up a turn
poll(60)
assert poll(60) is None and '"turn": null' in kv["litter:X"]
c.DAILY_HOUR = 0
assert "it's your turn" in poll(60) and "still" not in t

c.LITTER_ROTATION = []
poll(90), poll(60)
assert poll(60) == "🪣 **Robot** is low on litter (60%). Top it up."
c.LITTER_LOW_PCT = 0
assert poll(60) is None
print("all tests passed")
