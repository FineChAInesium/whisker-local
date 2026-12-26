"""Drawer-full rotation with a fake robot and database. Run: python test_drawer.py"""

import asyncio
import os
from types import SimpleNamespace

os.environ["DRAWER_ROTATION"] = "Alex, Sam:42"
import collector as c  # noqa: E402
from pylitterbot.enums import LitterBoxStatus as S  # noqa: E402

kv = {}
c.kv_get = lambda cur, k: kv.get(k)
c.kv_set = lambda cur, k, v: kv.__setitem__(k, str(v))
chores = []
c.chores.record = lambda cur, serial, chore, person: chores.append((chore, person))
c.chores.history = lambda cur, chore: [(p, 0) for ch, p in chores if ch == chore and p]


def poll(full, level, status=S.READY, online=True):
    r = SimpleNamespace(name="Robot", serial="X", is_online=online, status=status,
                        is_waste_drawer_full=full, waste_drawer_level=level)
    a = c.drawer_alerts(None, [r])
    return a[0].text if a else None


assert poll(False, 89) is None
t = poll(True, 100)
assert "**Alex**, it's your turn" in t and "Next time: Sam" in t and "still" not in t, t
print(t)
t = poll(True, 100, S.CAT_DETECTED)       # another status hides "drawer full"; same person
assert "**Alex**" in t and "still full" in t, t
assert poll(False, 97) is None            # the flag flickers off: not emptied, turn is kept
assert "**Alex**" in poll(True, 100)
assert poll(False, 0, online=False) is None  # offline readings don't count as emptied
assert "**Alex**" in poll(True, 100)
assert poll(False, 3) is None             # emptied
t = poll(True, 100, S.DRAWER_FULL)
assert "**Sam** <@42>, it's your turn" in t and "Next time: Alex" in t, t
print(t)
assert poll(False, 0) is None
assert "**Alex**" in poll(True, 100)      # back to the first person

# Emptied before it was ever flagged full: counts as the turn of whoever was next
assert poll(False, 0) is None             # closes Alex's turn; Sam is next
assert len(chores) == 3
for level in (30, 47, 52, 48, 55, 49):    # readings wobble around 50%: nobody emptied anything
    poll(False, level)
assert len(chores) == 3
poll(False, 95)
poll(False, 0, online=False)              # offline readings don't count
assert len(chores) == 3
poll(False, 0)                            # emptied early: that was Sam's turn
poll(False, 0)
poll(False, 2)
assert len(chores) == 4           # counted once
poll(False, 80)
t2 = poll(True, 100)
assert "**Alex**" in t2 and "still" not in t2, t2
poll(False, 97)                           # the flag flickers, then it's emptied: still one turn
poll(False, 0)
poll(False, 0)
assert len(chores) == 5

# Each emptying is recorded once, for the person whose turn it was
assert chores == [("drawer", p) for p in ("Alex", "Sam", "Alex", "Sam", "Alex")], chores

# Only the person whose turn it is gets pinged
sent = []


class Http:
    def post(self, url, json):
        sent.append(json)
        return self

    async def __aenter__(self):
        return SimpleNamespace(status=204)

    async def __aexit__(self, *a):
        pass


c.DISCORD_WEBHOOK = "x"
asyncio.run(c.discord(Http(), t))
asyncio.run(c.discord(Http(), "no mention"))
assert sent[0]["allowed_mentions"] == {"parse": [], "users": ["42"]}, sent
assert sent[1]["allowed_mentions"] == {"parse": [], "users": []}, sent

c.DRAWER_ROTATION = []                    # no rotation set: plain alert
poll(False, 0)
assert poll(True, 100) == "🗑️ **Robot** waste drawer is full. Empty it."
print("all tests passed")
