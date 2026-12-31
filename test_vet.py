"""The vet report, from made-up visits. Run: python test_vet.py"""

import asyncio
import json
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord

import analysis
import chores
import vet

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 16, 10, 0, tzinfo=TZ)
sqlite3.register_adapter(datetime, lambda d: d.isoformat(" "))
sqlite3.register_converter("DATETIME", lambda b: datetime.fromisoformat(b.decode()))
con = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES, check_same_thread=False)
con.executescript("""CREATE TABLE pets (pet_id TEXT, name TEXT);
    CREATE TABLE visits (pet_id TEXT, ts DATETIME, weight_lb REAL, duration_s INT);
    CREATE TABLE kv (k TEXT, v TEXT);
    CREATE TABLE vomits (id INTEGER, cat TEXT, kind TEXT, blood TEXT, day DATE, timing TEXT, noted_at DATETIME, note TEXT, removed INT);
    CREATE TABLE alerts_sent (alert_key TEXT, text TEXT, sent_at DATETIME);
    INSERT INTO pets VALUES ('a','Luna'), ('b','Milo'), ('c','New')""")
c = con.cursor()
cur = SimpleNamespace(execute=lambda q, a=(): c.execute(q.replace("%s", "?"), a), fetchall=c.fetchall)


def visit(pet, back, hour, w, s):
    d = NOW.date() - timedelta(days=back)
    ts = datetime(d.year, d.month, d.day, hour, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)
    c.execute("INSERT INTO visits VALUES (?,?,?,?)", (pet, ts, w, s))


for back in range(380, 0, -1):
    if back == 20:
        continue                                    # a day without any data
    for hour in (3, 9, 15):
        visit("a", back, hour, 10 if back > 60 else 11, 90)
    for hour in (8, 18) if back > 2 else (8,):      # two low days at the end
        visit("b", back, hour, 9, -1 if hour == 18 else 120)
visit("b", 0, 7, 9, 200)
c.execute("INSERT INTO alerts_sent VALUES ('low_days:Milo:x', '**Milo** has used → the box less 🐾', ?)", (datetime(2026, 12, 16, 14),))
c.execute("INSERT INTO alerts_sent VALUES ('low_days:Luna:x', 'about Luna', ?)", (datetime(2026, 12, 10, 14),))
get = lambda name, **k: vet.facts(cur, name, NOW, TZ, (0, 6), analysis.Config(), **k)  # noqa: E731

f = get("Luna")
assert f["week"] == {"per_day": "3.0", "weight": "11.00 lb (4.99 kg)", "length": "1m30s", "longest": "1m30s",
                     "night": "7.0", "gap": "12 h"}, f["week"]
assert f["month"]["per_day"] == "3.0" and f["month"]["gap"] == "12 h", f["month"]  # the day without data isn't a gap in visits
assert [x[0] for x in f["changes"]] == ["1 month ago", "3 months ago", "6 months ago", "1 year ago"]
assert f["changes"][0][2] == "+0.00 lb (+0.0%)" and f["changes"][1][2] == "+1.00 lb (+10.0%)", f["changes"]
assert dict(f["daily"])[NOW.date() - timedelta(days=20)] is None and len(f["daily"]) == 30
assert f["notes"] == [] and f["last"] == "Tue Dec 15 at 15:00, 19 hours before this report", f["last"]
assert [a[1] for a in f["alerts"]] == ["about Luna"]                              # only this cat's

m = get("Milo", unmatched=2)
assert len(m["notes"]) == 1 and "2 days in a row" in m["notes"][0] and "Check for" not in m["notes"][0], m["notes"]
assert m["days"][0] == ("Wed Dec 16 (so far)", "1", "07:00 (3m20s)", "9.00 lb"), m["days"][0]
assert m["days"][3][1:3] == ("2", "08:00 (2m00s), 18:00 (length unknown)"), m["days"][3]
assert m["alerts"] == [("Dec 16", "Milo has used to the box less")], m["alerts"]
assert vet.filename(m) == "milo-litter-box-report-2026-12-16.pdf"
late = vet.facts(cur, "Luna", NOW + timedelta(hours=9), TZ, (0, 6), analysis.Config())
assert late["notes"][0] == "No visit recorded for 28 hours", late["notes"]


def pages(data):
    assert data.startswith(b"%PDF") and data.rstrip().endswith(b"%%EOF")
    return len(re.findall(rb"/Type\s*/Page\b", data))


assert 1 <= pages(vet.pdf(f)) <= 3
assert pages(vet.pdf(m, "Straining since <b>Tuesday</b> & not eating\n" + "Changed food. " * 60)) <= 4
pages(vet.pdf(m, "\u5c0f\u4fbf\u56f0\u96be \U0001F63F"))                             # text the standard fonts can't write
empty = get("New")                                                               # a cat without visits yet
assert empty["week"] == {} and empty["last"] is None and pages(vet.pdf(empty)) >= 1


# The /vet command
class Db:
    @contextmanager
    def cursor(self):
        yield cur

    def close(self):
        pass


FOLDER = Path(tempfile.mkdtemp()) / "summary"
REPORT = vet.Report(lambda cur: ["Luna", "Milo"], lambda cur, n: get(n) if n in ("Luna", "Milo") else None, FOLDER, {"7"}, wait_s=3)


async def run(cat, user=1, channel=5, answer=None, **options):
    client = chores.make_client(discord, Db, {}, "t", "hook", "", REPORT)
    client.channel_id = 5
    got = []

    async def edit(content, attachments=()):
        got.append(("edit", content, [a.filename for a in attachments]))

    async def send(content, file=None, ephemeral=False, **_):
        got.append(("private" if ephemeral else "shared", content, file and (file.filename, file.fp.read(5))))
        return SimpleNamespace(edit=edit)

    async def defer(ephemeral, thinking):
        got.append(("defer", ephemeral))
    inter = SimpleNamespace(channel_id=channel, user=SimpleNamespace(id=user), followup=SimpleNamespace(send=send),
                            response=SimpleNamespace(defer=defer, send_message=send))

    async def writer():  # stands in for the program that writes summaries
        while not (asks := list(FOLDER.glob("*.json"))):
            await asyncio.sleep(0.05)
        seen = json.loads(asks[0].read_text())
        assert "Milo" not in seen["numbers"] and "secret note" not in seen["numbers"] and "2026" not in seen["numbers"], seen
        asks[0].with_suffix(".txt").write_text(answer)
    task = asyncio.create_task(writer()) if answer else None
    command = client.tree.get_command("vet")
    await command.callback(inter, cat, "Normal", "Not sure", **options)
    if task:
        await task
    return got


async def command_tests():
    name = "milo-litter-box-report-2026-12-16.pdf"
    got = await run("Milo", notes="secret note")
    assert got[0] == ("defer", True) and got[1][0] == "private" and got[1][2] == (name, b"%PDF-") and len(got) == 2, got
    assert (await run("Milo", share=True))[1][0] == "shared"
    assert "in <#5>" in (await run("Milo", channel=9))[0][1]
    assert "don't know that cat" in (await run("Nobody"))[1][1]
    assert len(await run("Milo", user=7)) == 2                                   # nothing there to write one
    FOLDER.mkdir(exist_ok=True)
    (FOLDER / "ready").touch()
    assert len(await run("Milo")) == 2                                           # not for this user
    got = await run("Milo", user=7, notes="secret note", answer="Visits have dropped.")
    assert got[2][0] == "edit" and got[2][2] == [name] and "AI" not in got[2][1], got
    got = await run("Milo", user=7)                                              # nobody writes a summary
    assert "No AI summary this time" in got[2][1] and got[2][2] == [], got
    assert [p.name for p in FOLDER.iterdir()] == ["ready"]


asyncio.run(command_tests())
print("all tests passed")
