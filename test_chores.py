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

ROT = {"drawer": [("Alex", ""), ("Sam", "42")], "litter": [("Alex", ""), ("Sam", "42")]}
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
    rows = q("SELECT v FROM kv WHERE k=%s", f"{chore}_next")
    return int(rows[0][0]) % 2 if rows else None


async def main():
    client = chores.make_client(discord, db, ROT, "token", "hook", "1")
    sent = []

    class Channel:
        async def send(self, text, view, allowed_mentions):
            sent.append((text, [i.item.label for i in view.children], [i.item.custom_id for i in view.children]))
            return SimpleNamespace(id=1000 + len(sent))

    async def tap(custom_id):
        """What discord.py does when someone taps a button, also after a restart."""
        got = {}

        async def edit_message(content):
            got["edit"] = content

        async def send_message(content, ephemeral):
            got["error"] = content
        match = re.fullmatch(client.DoneButton.__discord_ui_compiled_template__, custom_id)
        button = await client.DoneButton.from_custom_id(None, None, match)
        await button.callback(SimpleNamespace(response=SimpleNamespace(
            edit_message=edit_message, send_message=send_message)))
        return got

    # Drawer emptied, assumed to be Alex; asked once
    do(chores.record, "X", "drawer", "Alex")
    for row in do(chores.unasked):
        await client.ask(Channel(), *row)
    assert do(chores.unasked) == [] or list(do(chores.unasked)) == []
    text, labels, ids = sent[0]
    assert labels == ["Alex", "Sam"] and "counts as **Alex**'s turn" in text, sent
    print(text)
    assert "(1 assumed)" in do(chores.week_line)

    # It was Sam: next is Alex. A second tap corrects it.
    got = await tap(ids[1])
    assert "Done by **Sam**. Next: **Alex**" in got["edit"].replace("**.", "**."), got
    print(got["edit"])
    assert next_turn("drawer") == 0
    got = await tap(ids[0])
    assert "Done by **Alex**. Next: **Sam**" in got["edit"], got
    assert next_turn("drawer") == 1
    assert q("SELECT done_by, confirmed, message_id FROM chores WHERE id=1") == [("Alex", 1, "1001")]

    # Litter has its own turns
    do(chores.record, "X", "litter", "Alex")
    assert next_turn("litter") is None
    await tap("chore:2:Sam")
    assert next_turn("litter") == 0 and next_turn("drawer") == 1

    # Correcting an older one changes the history, not whose turn it is
    do(chores.record, "X", "drawer", "Sam")
    got = await tap(ids[1])
    assert "Done by **Sam**." in got["edit"] and "Next" not in got["edit"], got
    assert next_turn("drawer") == 1

    # The next alert is already out: its turn stays
    do(lambda cur: cur.execute("REPLACE INTO kv (k, v) VALUES (%s, %s)", ("drawer_turn:X", "0")))
    assert "Next" not in (await tap("chore:3:Sam"))["edit"]
    do(lambda cur: cur.execute("REPLACE INTO kv (k, v) VALUES (%s, %s)", ("litter:X", '{"min": 60, "low": 2, "turn": 1}')))
    assert "Next" not in (await tap("chore:2:Alex"))["edit"]

    # Unknown name or chore: nothing is saved
    assert "error" in await tap("chore:3:Mallory") and "error" in await tap("chore:99:Sam")
    assert q("SELECT done_by FROM chores WHERE id=3") == [("Sam",)]
    line = do(chores.week_line)
    print(line.strip())
    assert "drawer emptied by Sam 2x; litter topped up by Alex 1x." in line, line

    # Off unless there's a token and someone to choose between
    assert chores.start_bot(db, ROT, "", "hook") is None
    assert chores.start_bot(db, {"drawer": [("Alex", "")]}, "t", "hook") is None

asyncio.run(main())
print("all tests passed")
