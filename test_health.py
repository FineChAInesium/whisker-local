"""The "collection stopped" alert, with fake Whisker, database and Discord. Run: python test_health.py"""

import asyncio
import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

os.environ.update(DATA_DIR=tempfile.mkdtemp(), WHISKER_EMAIL="a@example.com", WHISKER_PASSWORD="hunter2",
                  DISCORD_WEBHOOK_URL="https://hook.example/secret", LOG_LEVEL="CRITICAL")
import aiohttp  # noqa: E402
import pymysql  # noqa: E402
import collector as c  # noqa: E402

sent, http_status = [], 204
clock = c.utcnow()
c.utcnow = lambda: clock


class Http:
    def __init__(self, **kw):
        pass

    def post(self, url, json):
        if http_status == 0:
            raise aiohttp.ClientConnectionError(url)
        if http_status < 300:
            sent.append(json)
        return self

    async def __aenter__(self):
        self.status = http_status
        return self

    async def __aexit__(self, *a):
        pass


def later(**kw):
    global clock
    clock += timedelta(**kw)


async def health_rules():
    global http_status
    path = Path(tempfile.mkdtemp()) / "health.json"
    h, http, err = c.Health(path), Http(), pymysql.err.OperationalError(2003, "secret-host")
    await h.ok(http)
    for _ in range(3):                                # 45 min: too early
        later(minutes=15)
        await h.failed(http, err)
    assert not sent
    later(minutes=15)
    http_status = 0                                   # Discord is down too: keep trying
    try:
        await h.failed(http, err)
        raise SystemExit("should have raised")
    except c.DiscordError as e:
        assert "secret" not in str(e)
    http_status = 204
    later(minutes=15)
    await h.failed(http, err)
    assert len(sent) == 1 and "has stopped" in sent[0]["content"] and "database" in sent[0]["content"], sent
    assert sent[0]["content"].startswith("@here") and "secret" not in sent[0]["content"]
    print(sent[0]["content"])
    h = c.Health(path)                                # survives a restart without repeating itself
    for _ in range(20):
        later(hours=1)
        await h.failed(http, err)
    assert len(sent) == 1
    later(hours=5)
    await h.failed(http, err)
    assert len(sent) == 2                             # daily reminder
    await h.ok(http)
    await h.ok(http)
    assert len(sent) == 3 and "working again" in sent[2]["content"], sent
    print(sent[2]["content"])
    later(days=3)                                     # server was off: one blip is not an outage
    await c.Health(path).failed(http, err)
    assert len(sent) == 3


async def failed_robot_request():
    """pylitterbot hides this and returns old readings; collect() must not."""
    async def down(account):
        raise aiohttp.ClientConnectionError()

    async def empty(account):
        return []
    for fetch, expected in ((down, aiohttp.ClientConnectionError), (empty, c.NoRobotData)):
        c.LitterRobot4.fetch_for_account = fetch
        try:
            await c.collect(None, None)
            raise SystemExit("should have raised")
        except expected:
            pass


async def login_fallback():
    calls = []

    class Account:
        def __init__(self, token=None, token_update_callback=None):
            self.token, self.session = token, SimpleNamespace(tokens={"id_token": "new"})

        async def connect(self, username, password):
            calls.append("token" if self.token else "password")
            if self.token:
                raise KeyError("message")

        async def disconnect(self):
            pass
    c.Account = Account
    c.save_token({"id_token": "expired"})
    await c.connect()
    assert calls == ["token", "password"] and json.loads(c.TOKEN_FILE.read_text())["id_token"] == "new"


async def whole_loop():
    """Failures at startup, during login and in a check never end the program."""
    sent.clear()
    steps = iter(["db", "login", "login", "login", "login", "login", "cycle", "ok", "discord", "stop"])
    log = []

    def schema():
        step()

    def step():
        global clock
        clock += timedelta(minutes=15)
        s = next(steps)
        log.append(s)
        if s == "db":
            raise pymysql.err.OperationalError(2003, "x")
        if s == "login":
            raise c.LitterRobotLoginException("x")
        if s == "cycle":
            raise RuntimeError("x")
        if s == "discord":
            raise c.DiscordError("x")
        if s == "stop":
            os.environ["RUN_ONCE"] = "1"

    async def connect():
        if len(log) < 6:
            step()
        return SimpleNamespace(disconnect=lambda: asyncio.sleep(0))

    async def run_cycle(account, http):
        step()
    ok_after_first = iter([True])
    c.create_schema = lambda: schema() if next(ok_after_first, False) else None
    c.connect, c.run_cycle, c.POLL_MINUTES = connect, run_cycle, 0
    c.aiohttp = SimpleNamespace(**{**vars(aiohttp), "ClientSession": Http})
    (c.DATA_DIR / "health.json").unlink(missing_ok=True)
    assert await c.main() == 0
    texts = [m["content"] for m in sent]
    assert len(texts) == 2 and "rejected the login" in texts[0] and "working again" in texts[1], (texts, log)
    print(texts[0])


def database_setup():
    """With DB_ROOT_PASSWORD, the database and logins are created; without it, nothing is touched."""
    ran, real = [], pymysql.connect

    class Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def execute(self, sql, args=None):
            ran.append(sql % tuple(f"'{a}'" for a in args) if args else sql)
    pymysql.connect = lambda **kw: ran.append(f"connect {kw['user']}") or SimpleNamespace(cursor=Cur, close=lambda: None)
    try:
        c.bootstrap_db()
        assert ran == []
        os.environ.update(DB_ROOT_PASSWORD="rootpw", DB_PASSWORD="apppw", GRAFANA_DB_PASSWORD="ropw")
        c.bootstrap_db()
        assert ran[0] == "connect root" and len(ran) == 6, ran
        assert ran[2] == "CREATE USER IF NOT EXISTS 'whisker'@'%' IDENTIFIED BY 'apppw'", ran[2]
        assert ran[5] == "GRANT SELECT ON `whisker`.* TO 'grafana_ro'@'%'", ran[5]
        ran.clear()
        os.environ["DB_NAME"] = "bad`name"
        c.bootstrap_db()                              # refused, and not fatal
        assert ran == []
    finally:
        pymysql.connect = real
        for k in ("DB_ROOT_PASSWORD", "DB_PASSWORD", "GRAFANA_DB_PASSWORD", "DB_NAME"):
            os.environ.pop(k, None)


async def main():
    await health_rules()
    await failed_robot_request()
    await login_fallback()
    await whole_loop()
    database_setup()
    print("all tests passed")

asyncio.run(main())
