"""The vomit log, with made-up cats and a stand-in for Discord. Run: python test_vomit.py [folder to put example PDFs in]"""

import asyncio
import io
import re
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
from PIL import Image

import analysis
import chores
import vet
import vomit

TZ = ZoneInfo("America/New_York")
sqlite3.register_adapter(datetime, lambda d: d.isoformat(" "))
sqlite3.register_adapter(date, lambda d: d.isoformat())
sqlite3.register_converter("DATETIME", lambda b: datetime.fromisoformat(b.decode()))
sqlite3.register_converter("DATE", lambda b: date.fromisoformat(b.decode()))
con = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES, check_same_thread=False)
con.executescript("""CREATE TABLE pets (pet_id TEXT, name TEXT); CREATE TABLE kv (k TEXT, v TEXT);
    CREATE TABLE visits (pet_id TEXT, ts DATETIME, weight_lb REAL, duration_s INT);
    CREATE TABLE alerts_sent (alert_key TEXT, text TEXT, sent_at DATETIME);
    CREATE TABLE vomits (id INTEGER PRIMARY KEY, cat TEXT, kind TEXT, blood TEXT, day DATE, timing TEXT, noted_at DATETIME,
        changed_at DATETIME, note TEXT DEFAULT '', message_id TEXT, closed INT DEFAULT 0, removed INT DEFAULT 0);
    INSERT INTO pets VALUES ('a','Luna'), ('b','Milo')""")


class Cur:
    def __init__(self):
        self.c = con.cursor()
        self.fetchall, self.fetchone = self.c.fetchall, self.c.fetchone

    def execute(self, q, a=()):
        self.c.execute(q.replace("%s", "?"), a)
        self.lastrowid = self.c.lastrowid


class Db:
    @contextmanager
    def cursor(self):
        yield Cur()

    def close(self):
        pass


cur = Cur()
TODAY = datetime.now(TZ).date()
cur.execute("INSERT INTO kv VALUES ('vomit_log_since', %s)", (str(TODAY - timedelta(days=80)),))
FOLDER = Path(tempfile.mkdtemp()) / "vomit"

# Which day an entry belongs to, late in the evening (already the next day in UTC)
late = datetime(2026, 12, 28, 3, 0)
assert vomit.day_for("now", late, TZ) == date(2026, 12, 27) and vomit.day_for("yesterday", late, TZ) == date(2026, 12, 26)


def make_client():
    report = vet.Report(lambda cur: ["Luna", "Milo"], lambda cur, n: None, FOLDER, tz=TZ, photos=FOLDER)
    client = chores.make_client(discord, Db, {}, "t", "hook", "", report)
    client.channel_id = 5
    sent = {}

    class Channel:
        def get_partial_message(self, i):
            async def edit(**change):
                sent[i].update(change)
            return SimpleNamespace(edit=edit)

        async def send(self, content, view=None, allowed_mentions=None):  # no file: photos stay out of the channel
            assert allowed_mentions.everyone is False
            i = 1000 + len(sent)
            sent[i] = {"content": content, "view": view}
            return SimpleNamespace(id=i)
    client.get_partial_messageable = lambda _: Channel()
    return client, sent


def inter(message=None, channel=5):
    got = []

    async def send(content, view=None, ephemeral=False, **_):
        assert ephemeral
        got.append((content, view))

    async def edit(content=None, view=None):
        got.append((content, view))

    async def defer(**_):
        pass
    return SimpleNamespace(channel_id=channel, message=message, got=got, edit_original_response=edit, followup=SimpleNamespace(send=send),
                           response=SimpleNamespace(defer=defer, send_message=send, edit_message=edit))


async def fill(form, **answers):
    for select in [i for i in form.children if isinstance(i, discord.ui.Select)]:
        if select.key in answers:
            current = next(i for i in form.children if getattr(i, "key", None) == select.key)
            current._values = [answers[select.key]]
            await current.callback(inter())
    return form.children[-1]


def picture():
    im, out = Image.new("RGB", (3000, 2000), "tan"), io.BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "SecretPhoneMaker"
    im.save(out, "JPEG", exif=exif)
    return out.getvalue()


async def tests():
    client, sent = make_client()
    command = client.tree.get_command("vomit").callback
    elsewhere = inter(channel=9)
    await command(elsewhere)
    assert "in <#5>" in elsewhere.got[0][0]

    # Save only works once everything is answered
    i = inter()
    raw = picture()

    async def read():
        return raw
    await command(i, "by the sofa", SimpleNamespace(size=len(raw), read=read))
    form = i.got[0][1]
    assert len(form.children) == 5 and form.children[-1].disabled and "Already" not in i.got[0][0]
    button = await fill(form, cat="Luna", kind="hairball")
    assert button.disabled
    button = await fill(form, blood="no")
    assert not button.disabled and [o.label for o in form.children[0].options if o.default] == ["Luna"]
    i = inter()
    await asyncio.gather(form.save(i), form.save(inter()))                       # a double tap saves once
    assert i.got[-1][0] == "Saved." and len(sent) == 1, (i.got, sent)
    m = sent[1000]
    assert m["content"].startswith("🤮 **Luna**: hairball, no blood (<t:") and "> by the sofa" in m["content"] and "⚠️" not in m["content"]
    photo = (FOLDER / "1.jpg").read_bytes()
    assert b"SecretPhoneMaker" in raw and b"SecretPhoneMaker" not in photo and max(Image.open(io.BytesIO(photo)).size) == 1200
    assert "Photo kept for the vet report" in m["content"] and [b.item.label for b in m["view"].children] == ["Correct it", "Remove"]

    # Correcting it: private, already filled in, and the message changes
    i = inter(SimpleNamespace(id=1000))
    await client.Fix("change", 1).callback(i)
    text, form = i.got[0]
    assert text.startswith("Now: **Luna**: hairball") and form.children[-1].label == "Yes, change it" and not form.children[-1].disabled
    assert vomit.get(cur, 1)["cat"] == "Luna"                                    # nothing changed yet
    await fill(form, cat="Milo", kind="liquid", blood="yes", when="yesterday")
    await form.save(inter())
    e = vomit.get(cur, 1)
    assert (e["cat"], e["kind"], e["day"], e["note"]) == ("Milo", "liquid", TODAY - timedelta(days=1), "by the sofa"), e
    assert "**Milo**: liquid or foam, blood" in m["content"] and "call to the vet today" in m["content"], m["content"]

    # A second entry sees the first; an unreadable photo doesn't stop it; not knowing which cat is fine
    i = inter()

    async def bad():
        return b"not a photo"
    await command(i, "", SimpleNamespace(size=5, read=bad))
    assert "Already logged: **Milo**" in i.got[0][0] and "can't read that photo" in i.got[0][0]
    await fill(i.got[0][1], cat="?", kind="food", blood="unsure", when="found")
    await i.got[0][1].save(inter())
    assert "Photo" not in sent[1001]["content"]
    assert "**Not sure which cat**: food" in sent[1001]["content"] and vomit.get(cur, 2)["cat"] is None and not (FOLDER / "2.jpg").exists()

    # Buttons go an hour after the last change, and only then
    await client.close_vomits()
    assert sent[1000]["view"] and sent[1001]["view"]
    cur.execute("UPDATE vomits SET changed_at=%s WHERE id=1", (vomit.utcnow() - timedelta(minutes=61),))
    await client.close_vomits()
    assert sent[1000]["view"] is None and sent[1001]["view"] and vomit.to_close(cur) == []

    # Removing asks first, then it's gone everywhere
    i = inter(SimpleNamespace(id=1000))
    await client.Fix("remove", 1).callback(i)
    assert i.got[0][0].startswith("Remove **Milo**") and vomit.get(cur, 1)
    await i.got[0][1].children[0].callback(inter())
    assert vomit.get(cur, 1) is None and not (FOLDER / "1.jpg").exists() and "removed" in m["content"]
    i = inter(SimpleNamespace(id=1000))
    await client.Fix("change", 1).callback(i)
    assert "already removed" in i.got[0][0]

    # What Discord is told about the commands
    names = {c.name: c.to_dict(client.tree) for c in client.tree.get_commands()}
    assert set(names) == {"vet", "vomit"}
    options = {o["name"]: o for o in names["vet"]["options"]}
    assert [n for n, o in options.items() if o.get("required")] == ["cat", "appetite", "thirst"]
    assert [c["name"] for c in options["appetite"]["choices"]] == ["Normal", "Less than usual", "More than usual", "Not sure"]
    return client


asyncio.run(tests())

# Advice
base = {"cat": "Luna", "day": TODAY, "timing": "today", "noted_at": vomit.utcnow(), "note": "", "blood": "no"}
assert "⚠️" not in vomit.post(base | {"kind": "food"}, 2) and "3 times" in vomit.post(base | {"kind": "food"}, 3)
assert "⚠️" not in vomit.post(base | {"kind": "hairball"}, 3) and "call a vet now" in vomit.post(base | {"kind": "retch"})

# The report
cur.execute("DELETE FROM vomits")
now = datetime.now(TZ)
for back, cat, kind, blood in ((0, "Luna", "food", "no"), (2, "Luna", "liquid", "no"), (3, "Luna", "hairball", "no"), (6, "Luna", "hairball", "no"),
                               (7, "Luna", "hairball", "no"), (29, "Luna", "retch", "no"), (30, "Luna", "hairball", "no"), (59, "Luna", "food", "no"),
                               (60, "Luna", "food", "no"), (1, None, "food", "yes"), (1, "Milo", "food", "yes")):
    cur.execute("INSERT INTO vomits (cat, kind, blood, day, timing, noted_at, changed_at, note) VALUES (%s,%s,%s,%s,'today',%s,%s,%s)",
                (cat, kind, blood, TODAY - timedelta(days=back), vomit.utcnow() - timedelta(days=back), vomit.utcnow(), "a <b>note</b> & more"))
v = vomit.facts(cur, "Luna", TODAY, TZ)
assert v["counts"] == [["Hairball", "2", "3", "1"], ["Food", "1", "1", "1"], ["Liquid or foam", "1", "1", "0"],
                       ["Retched, nothing came up", "0", "1", "0"], ["Something else or not sure", "0", "0", "0"]], v["counts"]
assert v["notes"] == ["Vomited 2 times in the past 7 days, not counting hairballs"] and v["unknown"] == 1 and sum("not known which cat" in w for _, w in v["photo_ids"]) == 1 and len(v["list"]) == 10, v
assert vomit.facts(cur, "Milo", TODAY, TZ)["notes"] == ["Blood seen in vomit or while retching once in the past 7 days"]

for back in range(100, 0, -1):
    for hour in (8, 14, 20):
        d = TODAY - timedelta(days=back)
        for pet, w in (("a", 10), ("b", 12)):
            cur.execute("INSERT INTO visits VALUES (%s,%s,%s,90)", (pet, datetime(d.year, d.month, d.day, hour, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None), w))
FOLDER.mkdir(exist_ok=True)
for n in (1, 2):
    (FOLDER / f"{n}.jpg").write_bytes(vomit.shrink(picture()))
f = vet.facts(cur, "Luna", now, TZ, (0, 6), analysis.Config())
assert "Vomited 2 times in the past 7 days, not counting hairballs" in f["notes"]
assert "vomit" not in vet.for_summary(f).lower()                                # what the AI sees hasn't changed
answers = [("Appetite", "Less than usual"), ("Thirst", "Not sure"), ("Problem started", "Friday"), ("Medicine", ""), ("Food", "Dry, <new> brand")]
full = vet.pdf(f, "A bit quiet.", "", answers, FOLDER)
assert len(re.findall(rb"/Subtype\s*/Image", full)) >= 1, "no photos"
cur.execute("DELETE FROM vomits")
cur.execute("UPDATE kv SET v=%s", (str(TODAY),))
f = vet.facts(cur, "Luna", now, TZ, (0, 6), analysis.Config())
assert f["vomit"]["counts"][0] == ["Hairball", "0", "0", "not logged yet"] and f["vomit"]["list"] == []
new = vet.pdf(f, "", "", answers[:2], FOLDER)
if len(sys.argv) > 1:
    Path(sys.argv[1], "full.pdf").write_bytes(full)
    Path(sys.argv[1], "new.pdf").write_bytes(new)
print("all vomit tests passed")
