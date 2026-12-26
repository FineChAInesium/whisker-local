"""Chore history and the bot's buttons. Run: python test_chores.py
Uses SQLite, or a real MariaDB if TEST_DB=1 (then set DB_HOST, DB_PASSWORD etc. to an EMPTY database)."""

import asyncio
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace

import discord

import chores

ROT = {"drawer": [("Alex", ""), ("Sam", "42")], "litter": [("Alex", ""), ("Sam", "42")],
       "helpers": [("Cat sitter", "")]}
KV = "CREATE TABLE IF NOT EXISTS kv (k VARCHAR(64) PRIMARY KEY, v VARCHAR(255) NOT NULL)"

if os.environ.get("TEST_DB") == "1":
    import collector
    db = collector.db
    collector.create_schema()
else:
    PATH = os.path.join(tempfile.mkdtemp(), "t.db")
    sqlite3.register_adapter(__import__("datetime").datetime, lambda d: d.isoformat(" "))
    sqlite3.register_converter("DATETIME", lambda b: __import__("datetime").datetime.fromisoformat(b.decode()))

    class Db:
        def __init__(self):
            self.c = sqlite3.connect(PATH, detect_types=sqlite3.PARSE_DECLTYPES, isolation_level=None)

        @contextmanager
        def cursor(self):
            cur = self.c.cursor()
            yield SimpleNamespace(execute=lambda q, a=(): cur.execute(q.replace("%s", "?"), a),
                                  fetchone=cur.fetchone, fetchall=cur.fetchall)

        def close(self):
            self.c.close()
    db = Db
    ddl = re.sub(r" COMMENT '[^']*'", "", chores.SCHEMA).replace("INT AUTO_INCREMENT", "INTEGER")
    ddl = re.sub(r",\s*KEY \([^)]*\)\)$", ")", ddl)
    with db().cursor() as cur:
        cur.execute(ddl)
        cur.execute(KV)


def q(sql, *a):
    conn = db()
    with conn.cursor() as cur:
        cur.execute(sql, a)
        rows = cur.fetchall()
    conn.close()
    return [tuple(r) for r in rows]


def do(fn, *a):
    conn = db()
    with conn.cursor() as cur:
        out = fn(cur, *a)
    conn.close()
    return out


def next_turn(chore):
    return chores.next_up(["Alex", "Sam"], do(chores.history, chore))


def banking():
    two, up, lead = ["Alex", "Sam"], chores.next_up, chores.leads
    a, s = ("Alex", 1), ("Sam", 1)
    assert up(two, []) == "Alex" and up([], []) is None
    assert up(two, [a]) == "Sam" and up(two, [a, s]) == "Alex" and up(two, [s, a]) == "Sam"
    assert lead(two, [a, a, a]) == {"Alex": 3, "Sam": 0}
    turns, rows = [], [a, a, a]                  # Alex did three in a row: Sam does three, then it alternates
    for _ in range(5):
        turns.append(up(two, rows))
        rows.append((turns[-1], 1))
    assert turns == ["Sam", "Sam", "Sam", "Alex", "Sam"], turns
    assert lead(two, [a] * 9) == {"Alex": 3, "Sam": 0}          # no more than 3 are banked
    assert lead(two, [a, ("Alex", 0)]) == {"Alex": 1, "Sam": 0}  # a guess can't add to a lead
    assert lead(two, [a, ("Sam", 0)]) == {"Alex": 0, "Sam": 0}   # but it does count as a turn
    assert lead(two, [a, ("Gone", 1), a]) == {"Alex": 2, "Sam": 0}
    three = ["A", "B", "C"]
    rows = []
    for _ in range(6):
        rows.append((up(three, rows), 1))
    assert [r[0] for r in rows] == three * 2
    assert up(three, [("A", 1), ("A", 1), ("B", 1), ("C", 1)]) == "B"


async def main():
    client = chores.make_client(discord, db, ROT, "token", "hook", "1")
    sent = []

    class Channel:
        async def send(self, text, view, allowed_mentions):
            sent.append((text, [i.item.label for i in view.children], [i.item.custom_id for i in view.children]))
            return SimpleNamespace(id=1000 + len(sent))

    async def tap(custom_id, sure=True):
        """What discord.py does when someone taps a button, also after a restart. If it asks "are you
        sure?", answer yes unless told otherwise."""
        got = {}

        async def edit_message(content, view=None):
            got["private" if "ask" in got else "edit"] = content

        async def send_message(content, ephemeral, view=None):
            assert ephemeral
            got["ask" if view else "error"] = content
            got["view"] = view

        async def edit_question(content):
            got["edit"] = content
        asked = SimpleNamespace(get_partial_message=lambda mid: SimpleNamespace(edit=edit_question))
        inter = SimpleNamespace(
            response=SimpleNamespace(edit_message=edit_message, send_message=send_message), channel_id=5,
            message=SimpleNamespace(id=777), client=SimpleNamespace(get_partial_messageable=lambda cid: asked))

        async def press(cls, cid):
            match = re.fullmatch(cls.__discord_ui_compiled_template__, cid)
            await (await cls.from_custom_id(None, None, match)).callback(inter)
        await press(client.DoneButton, custom_id)
        if sure and got.get("view"):
            await press(client.SureButton, got["view"].children[0].item.custom_id)
            assert got["private"] in ("Saved.", chores.FAILED), got
        return got

    # Drawer emptied, assumed to be Alex; asked once
    do(chores.record, "X", "drawer", "Alex")
    for row in do(chores.unasked):
        await client.ask(Channel(), *row)
    assert do(chores.unasked) == [] or list(do(chores.unasked)) == []
    text, labels, ids = sent[0]
    assert labels == ["Alex", "Sam", "Cat sitter"] and "counts as **Alex**'s turn" in text, sent
    print(text)
    assert "(1 assumed)" in do(chores.week_line)

    # It was Sam: next is Alex. A second tap corrects it.
    got = await tap(ids[1])
    assert "Done by **Sam**. Next: **Alex**" in got["edit"].replace("**.", "**."), got
    print(got["edit"])
    assert next_turn("drawer") == "Alex"
    got = await tap(ids[0], sure=False)        # a stray tap changes nothing until it's confirmed
    assert "Change this from **Sam** to **Alex**?" in got["ask"] and "edit" not in got, got
    assert q("SELECT done_by FROM chores WHERE id=1") == [("Sam",)] and next_turn("drawer") == "Alex"
    assert "ask" not in await tap(ids[1])      # same answer again: nothing to ask
    got = await tap(ids[0])
    assert "Done by **Alex** (changed from Sam). Next: **Sam**." in got["edit"], got
    print(got["edit"])
    assert next_turn("drawer") == "Sam"
    assert q("SELECT done_by, confirmed, message_id FROM chores WHERE id=1") == [("Alex", 1, "1001")]

    # Litter has its own turns
    do(chores.record, "X", "litter", "Alex")
    await tap("chore:2:Sam")
    assert next_turn("litter") == "Alex" and next_turn("drawer") == "Sam"

    # Alex does it again: banked, and Sam's one turn doesn't settle it
    do(chores.record, "X", "drawer", "Sam")
    got = await tap("chore:3:Alex")
    assert "Next: **Sam** (Alex is 2 ahead)." in got["edit"], got
    print(got["edit"])
    do(chores.record, "X", "drawer", "Sam")
    got = await tap("chore:4:Sam")
    assert "Done by **Sam**. Next: **Sam** (Alex is 1 ahead)." in got["edit"], got
    # Correcting an old answer corrects the balance: Sam 3, Alex 0
    await tap(ids[1])
    got = await tap("chore:3:Sam")
    assert "Next: **Alex** (Sam is 3 ahead, the most that counts)." in got["edit"], got
    assert next_turn("litter") == "Alex"
    do(lambda cur: cur.execute("DELETE FROM chores WHERE id=%s", (4,)))

    # The next alert is already out: its turn stays
    do(lambda cur: cur.execute("REPLACE INTO kv (k, v) VALUES (%s, %s)", ("drawer_turn:X", "Alex")))
    assert "Next" not in (await tap("chore:3:Sam"))["edit"]
    do(lambda cur: cur.execute("REPLACE INTO kv (k, v) VALUES (%s, %s)", ("litter:X", '{"min": 60, "low": 2, "turn": "Sam"}')))
    assert "Next" not in (await tap("chore:2:Alex"))["edit"]

    # A question from days ago: asks first, even if nobody answered it
    do(chores.record, "Y", "litter", "Sam")
    new = q("SELECT MAX(id) FROM chores")[0][0]
    do(lambda cur: cur.execute("UPDATE chores SET done_at=%s WHERE id=%s", (chores.utcnow() - chores.timedelta(days=3), new)))
    got = await tap(f"chore:{new}:Sam", sure=False)
    assert "Save it as done by **Sam**?" in got["ask"], got
    assert q("SELECT confirmed FROM chores WHERE id=%s", new) == [(0,)]
    do(lambda cur: cur.execute("DELETE FROM chores WHERE id=%s", (new,)))

    # A cat sitter is saved, but moves nobody's balance
    before = chores.leads(["Alex", "Sam"], do(chores.history, "drawer"))
    due = next_turn("drawer")
    do(chores.record, "Y", "drawer", due)
    cid = q("SELECT MAX(id) FROM chores")[0][0]
    got = await tap(f"chore:{cid}:Cat sitter")
    assert f"Done by **Cat sitter**. It doesn't count as anyone's turn. Next: **{due}**" in got["edit"], got
    print(got["edit"])
    assert chores.leads(["Alex", "Sam"], do(chores.history, "drawer")) == before and next_turn("drawer") == due
    assert "Cat sitter 1x" in do(chores.week_line)
    got = await tap(f"chore:{cid}:Sam")                    # picked by mistake: can be changed like any other
    assert "Done by **Sam** (changed from Cat sitter)" in got["edit"], got
    do(lambda cur: cur.execute("DELETE FROM chores WHERE id=%s", (cid,)))

    # Buttons go an hour after the last answer, or after a day without one
    edits = []

    class Asked:
        def get_partial_message(self, mid):
            async def edit(**kw):
                edits.append((mid, kw))
                if mid == 9:
                    raise discord.NotFound(SimpleNamespace(status=404, reason=""), "gone")
            return SimpleNamespace(edit=edit)

    def backdate(cid, mid, **ago):
        for col, delta in ago.items():
            do(lambda cur: cur.execute(f"UPDATE chores SET {col}=%s, message_id=%s WHERE id=%s",
                                       (chores.utcnow() - delta, str(mid), cid)))

    async def tidy():
        edits.clear()
        for row in do(chores.to_close):
            await client.close_question(Asked(), *row)
        return edits
    hour, minute = chores.timedelta(hours=1), chores.timedelta(minutes=1)
    made = []
    for mid in (7, 8, 9):
        do(chores.record, "Y", "litter", "Sam")
        made.append(q("SELECT MAX(id) FROM chores")[0][0])
        backdate(made[-1], mid, done_at=20 * hour)
    assert await tidy() == []                              # unanswered overnight: still open
    await tap(f"chore:{made[0]}:Alex")
    backdate(made[0], 7, answered_at=59 * minute)
    assert await tidy() == []                              # still time to fix a slip
    await tap(f"chore:{made[0]}:Sam")                      # which starts the hour again
    backdate(made[0], 7, answered_at=61 * minute)
    assert await tidy() == [(7, {"view": None})]           # the answer stays, the buttons go
    assert await tidy() == []                              # once
    backdate(made[1], 8, done_at=25 * hour)
    [(mid, kw)] = await tidy()
    assert mid == 8 and kw["view"] is None and "Nobody answered, so it counts as **Sam**" in kw["content"], kw
    print(kw["content"])
    backdate(made[2], 9, done_at=25 * hour)
    assert len(await tidy()) == 1 and await tidy() == []   # a deleted message is only tried once
    for cid in made:
        do(lambda cur, cid=cid: cur.execute("DELETE FROM chores WHERE id=%s", (cid,)))

    # Unknown name or chore: nothing is saved
    assert "error" in await tap("chore:3:Mallory") and "error" in await tap("chore:99:Sam")
    assert q("SELECT done_by FROM chores WHERE id=3") == [("Sam",)]
    line = do(chores.week_line)
    print(line.strip())
    assert "drawer emptied by Sam 2x; litter topped up by Alex 1x." in line, line

    # Off unless there's a token and someone to choose between
    assert chores.start_bot(db, ROT, "", "hook") is None
    assert chores.start_bot(db, {"drawer": [("Alex", "")], "helpers": [("A", ""), ("B", "")]}, "t", "hook") is None

banking()
asyncio.run(main())
print("all tests passed")
