"""Who emptied the drawer or topped up the litter: a history table, and an optional Discord bot
that asks with one button per person. Without a bot, the person whose turn it was is assumed.
The bot also answers /vet with a PDF report about a cat (vet.py), and /vomit (vomit.py)."""

import asyncio
import io
import json
import logging
import threading
from datetime import datetime, timedelta, timezone

log = logging.getLogger("whisker-local.bot")

TEXT = {"drawer": ("🗑️", "The waste drawer was emptied"), "litter": ("🪣", "The litter was topped up")}
SCHEMA = """CREATE TABLE IF NOT EXISTS chores (
        id INT AUTO_INCREMENT PRIMARY KEY,
        serial VARCHAR(64) NOT NULL,
        chore VARCHAR(10) NOT NULL COMMENT 'drawer or litter',
        done_at DATETIME NOT NULL COMMENT 'UTC, when it was noticed',
        done_by VARCHAR(80) NULL,
        confirmed TINYINT(1) NOT NULL DEFAULT 0 COMMENT '0 = assumed from whose turn it was',
        message_id VARCHAR(32) NULL,
        answered_at DATETIME NULL COMMENT 'UTC',
        closed TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1 = the buttons are gone',
        KEY (chore, done_at))"""
CLOSE_AFTER = timedelta(hours=1)  # after the last answer, so there's time to fix a slip
GIVE_UP_AFTER = timedelta(days=1)  # when nobody answers


MAX_LEAD = 3  # turns that can be banked, so nobody comes back from a trip to a long run of them


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def record(cur, serial, chore, person):
    cur.execute("INSERT INTO chores (serial, chore, done_at, done_by) VALUES (%s,%s,%s,%s)",
                (serial, chore, utcnow(), person))


def helpers(rotations) -> list:
    """People who can be picked but don't take turns, like a cat sitter: saved, but not counted."""
    return [n for n, _ in rotations.get("helpers", [])]


def history(cur, chore) -> list:
    """[(who, confirmed), ...], oldest first."""
    cur.execute("SELECT done_by, confirmed FROM chores WHERE chore=%s AND done_by IS NOT NULL "
                "ORDER BY done_at, id", (chore,))
    return list(cur.fetchall())


def leads(names, rows) -> dict:
    """How many turns each person is ahead of whoever has done the fewest. Extra turns are banked,
    up to MAX_LEAD. An unconfirmed one can't add to a lead: it's only a guess."""
    n = dict.fromkeys(names, 0)
    for who, confirmed in rows:
        if who not in n or (n[who] and not confirmed):
            continue
        n[who] = min(n[who] + 1, MAX_LEAD)
        low = min(n.values())
        n = {k: v - low for k, v in n.items()}
    return n


def next_up(names, rows) -> str | None:
    """Whoever has done it the fewest times; if that's a tie, whoever did it longest ago."""
    if not names:
        return None
    n = leads(names, rows)
    last = {who: i for i, (who, _) in enumerate(rows)}
    return min(names, key=lambda k: (n[k], last.get(k, -1)))


def confirm(cur, chore_id: int, name: str, rotations: dict) -> str | None:
    """Save who did it. Returns the new message text, or None if the chore or name is unknown."""
    cur.execute("SELECT serial, chore, done_at, done_by, confirmed FROM chores WHERE id=%s", (chore_id,))
    row = cur.fetchone()
    if not row:
        return None
    serial, chore, done_at, before, answered = row
    names = [n for n, _ in rotations.get(chore, [])]
    if name not in names + helpers(rotations):
        return None
    cur.execute("UPDATE chores SET done_by=%s, confirmed=1, answered_at=%s WHERE id=%s", (name, utcnow(), chore_id))
    text = f"{headline(chore, done_at)}\n✅ Done by **{name}**{f' (changed from {before})' if answered and before != name else ''}."
    if name not in names:
        text += " It doesn't count as anyone's turn."
    if _alert_open(cur, serial, chore):  # the next person has already been asked
        return text
    rows = history(cur, chore)
    due, ahead = next_up(names, rows), leads(names, rows)
    text += f" Next: **{due}**"
    if due == name or max(ahead.values()) > 1:  # otherwise it's plain turn-taking
        text += " (" + ", ".join(f"{k} is {v} ahead" + (", the most that counts" if v == MAX_LEAD else "")
                                 for k, v in ahead.items() if v) + ")"
    return text + "."


def check_first(cur, chore_id: int, name: str, rotations: dict) -> str | None:
    """What to ask before saving, so a stray tap can't change anything. None = nothing to ask:
    confirm() saves it, or refuses an unknown name."""
    cur.execute("SELECT chore, done_at, done_by, confirmed FROM chores WHERE id=%s", (chore_id,))
    row = cur.fetchone()
    if not row or name not in [n for n, _ in rotations.get(row[0], [])] + helpers(rotations):
        return None
    _, done_at, before, answered = row
    if answered and before != name:
        return f"Change this from **{before}** to **{name}**?"
    if not answered and utcnow() - done_at > timedelta(days=1):
        return f"This one is from <t:{int(done_at.replace(tzinfo=timezone.utc).timestamp())}:D>. Save it as done by **{name}**?"
    return None


def _alert_open(cur, serial, chore) -> bool:
    cur.execute("SELECT v FROM kv WHERE k=%s", (f"drawer_turn:{serial}" if chore == "drawer" else f"litter:{serial}",))
    row = cur.fetchone()
    if not row or not row[0]:
        return False
    return True if chore == "drawer" else json.loads(row[0]).get("turn") is not None


def headline(chore, done_at) -> str:
    icon, what = TEXT[chore]
    return f"{icon} **{what}** (<t:{int(done_at.replace(tzinfo=timezone.utc).timestamp())}:f>)."


def question(chore, done_at, assumed) -> str:
    return f"{headline(chore, done_at)}\nWho did it? If nobody answers, it counts as **{assumed}**'s turn."


def unasked(cur) -> list:
    """Chores nobody was asked about yet. Older than a day: too late to ask."""
    cur.execute("SELECT id, chore, done_at, done_by FROM chores WHERE message_id IS NULL AND confirmed=0 "
                "AND done_at >= %s ORDER BY id", (utcnow() - timedelta(days=1),))
    return list(cur.fetchall())


def to_close(cur) -> list:
    """Questions whose buttons should go now."""
    cur.execute("SELECT id, message_id, chore, done_at, done_by, confirmed FROM chores WHERE closed=0 AND "
                "message_id IS NOT NULL AND ((confirmed=1 AND answered_at < %s) OR (confirmed=0 AND done_at < %s))",
                (utcnow() - CLOSE_AFTER, utcnow() - GIVE_UP_AFTER))
    return list(cur.fetchall())


def week_line(cur) -> str:
    cur.execute("SELECT chore, done_by, confirmed FROM chores WHERE done_at >= %s AND done_by IS NOT NULL",
                (utcnow() - timedelta(days=7),))
    rows = cur.fetchall()
    parts = []
    for chore, label in (("drawer", "drawer emptied"), ("litter", "litter topped up")):
        by = [r[1] for r in rows if r[0] == chore]
        if by:
            parts.append(f"{label} by " + ", ".join(f"{n} {by.count(n)}x" for n in sorted(set(by))))
    if not parts:
        return ""
    guessed = sum(1 for r in rows if not r[2])
    return "\nChores: " + "; ".join(parts) + (f" ({guessed} assumed)" if guessed else "") + "."


# ---------------------------------------------------------------- Discord bot
FAILED = "That couldn't be saved. Please try again later."


def start_bot(db, rotations: dict, token: str, webhook: str, channel: str = "", report=None):
    """Runs in its own thread, so a problem here never stops data collection or health alerts."""
    if not token:
        return None
    if not report and not any(len(rotations.get(c, [])) > 1 for c in TEXT):
        log.warning("DISCORD_BOT_TOKEN is set, but the bot needs at least two names in DRAWER_ROTATION")
        return None
    t = threading.Thread(target=_thread, args=(db, rotations, token, webhook, channel, report), daemon=True, name="bot")
    t.start()
    return t


def _thread(*args):
    try:
        import discord
    except ImportError:
        log.error("discord.py isn't installed; the bot is off")
        return
    logging.getLogger("discord").setLevel(logging.ERROR)

    async def run():
        while True:
            try:
                async with make_client(discord, *args) as client:
                    await client.start(args[2])
            except discord.LoginFailure:
                log.error("Discord rejected DISCORD_BOT_TOKEN; the bot is off until it's corrected")
                return
            except Exception as e:  # noqa: BLE001  (type only: the text could hold private data)
                log.warning("Bot stopped (%s); trying again in 5 min", type(e).__name__)
            await asyncio.sleep(300)
    asyncio.run(run())


def make_client(discord, db, rotations, token, webhook, channel, report=None):
    def query(fn, *a):
        conn = db()
        try:
            with conn.cursor() as cur:
                return fn(cur, *a)
        finally:
            conn.close()

    async def save(chore_id, name):
        text = await asyncio.to_thread(query, confirm, chore_id, name, rotations)
        if text:
            log.info("Chore %d: done by %s", chore_id, name)
        return text

    class SureButton(discord.ui.DynamicItem[discord.ui.Button],
                     template=r"sure:(?P<id>\d+):(?P<msg>\d+):(?P<name>.+)"):
        """The private "are you sure?" step. Only the person who tapped sees it."""

        def __init__(self, chore_id: int, name: str, message_id: int):
            super().__init__(discord.ui.Button(label="Yes, change it", style=discord.ButtonStyle.danger,
                                               custom_id=f"sure:{chore_id}:{message_id}:{name}"[:100]))
            self.chore_id, self.name, self.message_id = chore_id, name, message_id

        @classmethod
        async def from_custom_id(cls, interaction, item, match):
            return cls(int(match["id"]), match["name"], int(match["msg"]))

        async def callback(self, interaction):
            try:
                text = await save(self.chore_id, self.name)
            except Exception as e:  # noqa: BLE001
                log.warning("Answer not saved (%s)", type(e).__name__)
                text = None
            await interaction.response.edit_message(content="Saved." if text else FAILED, view=None)
            if text:
                question_msg = interaction.client.get_partial_messageable(
                    interaction.channel_id).get_partial_message(self.message_id)
                await question_msg.edit(content=text)

    class DoneButton(discord.ui.DynamicItem[discord.ui.Button], template=r"chore:(?P<id>\d+):(?P<name>.+)"):
        """Keeps working after a restart: everything it needs is in its custom_id."""

        def __init__(self, chore_id: int, name: str, counts: bool = True):
            style = discord.ButtonStyle.primary if counts else discord.ButtonStyle.secondary
            super().__init__(discord.ui.Button(label=name, style=style,
                                               custom_id=f"chore:{chore_id}:{name}"[:100]))
            self.chore_id, self.name = chore_id, name

        @classmethod
        async def from_custom_id(cls, interaction, item, match):
            return cls(int(match["id"]), match["name"])

        async def callback(self, interaction):
            try:
                ask = await asyncio.to_thread(query, check_first, self.chore_id, self.name, rotations)
                text = None if ask else await save(self.chore_id, self.name)
            except Exception as e:  # noqa: BLE001
                log.warning("Answer not saved (%s)", type(e).__name__)
                ask = text = None
            if ask:
                view = discord.ui.View(timeout=None)
                view.add_item(SureButton(self.chore_id, self.name, interaction.message.id))
                await interaction.response.send_message(ask + " If not, just dismiss this.", view=view, ephemeral=True)
            elif text is None:
                await interaction.response.send_message(FAILED, ephemeral=True)
            else:
                await interaction.response.edit_message(content=text)  # buttons stay, to correct a mistake

    class Client(discord.Client):
        async def setup_hook(self):
            self.add_dynamic_items(DoneButton, SureButton, *([self.Fix] if report else []))
            self.asker = asyncio.create_task(self.ask_loop())

        async def ask_loop(self):
            await self.wait_until_ready()
            target, warned, commands = None, False, not report
            while not self.is_closed():
                wait = 20
                try:
                    if target is None:
                        target = await self.find_channel()
                        self.channel_id = target.id
                        log.info("Bot connected; it will ask who did each chore")
                    if not commands:
                        commands = True
                        await self.add_commands(target.guild)
                    for row in await asyncio.to_thread(query, unasked):
                        await self.ask(target, *row)
                    for row in await asyncio.to_thread(query, to_close):
                        await self.close_question(target, *row)
                    if report:
                        await self.close_vomits()
                    warned = False
                except (discord.Forbidden, discord.NotFound):
                    if not warned:
                        log.warning("The bot can't post in the alert channel. Invite it with this link, or allow it "
                                    "to view the channel and send messages: https://discord.com/oauth2/authorize"
                                    "?client_id=%s&scope=bot&permissions=3072", self.application_id)
                    target, warned, wait = None, True, 60
                except Exception as e:  # noqa: BLE001
                    log.warning("Bot: %s; trying again in 5 min", type(e).__name__)
                    wait = 300
                await asyncio.sleep(wait)

        async def add_commands(self, guild):
            try:
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
                log.info("The /vet and /vomit commands are ready")
            except discord.HTTPException as e:  # the buttons still work without it
                log.warning("The commands couldn't be added (%s). Open the bot's invite link again: "
                            "https://discord.com/oauth2/authorize?client_id=%s&scope=bot+applications.commands"
                            "&permissions=3072", type(e).__name__, self.application_id)

        async def find_channel(self):
            cid = channel
            if not cid:  # the channel the alerts already go to
                import aiohttp
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as http:
                    async with http.get(webhook) as r:
                        cid = (await r.json())["channel_id"]
            return await self.fetch_channel(int(cid))

        async def close_question(self, target, chore_id, message_id, chore, done_at, who, answered):
            change = {} if answered else {
                "content": f"{headline(chore, done_at)}\nNobody answered, so it counts as **{who}**'s turn."}
            try:
                await target.get_partial_message(int(message_id)).edit(view=None, **change)
            except discord.NotFound:
                pass  # someone deleted the message
            await asyncio.to_thread(query, lambda cur: cur.execute(
                "UPDATE chores SET closed=1 WHERE id=%s", (chore_id,)))

        async def ask(self, target, chore_id, chore, done_at, assumed):
            names = [n for n, _ in rotations.get(chore, [])]
            if len(names) < 2:
                return
            view = discord.ui.View(timeout=None)
            for name in (names + helpers(rotations))[:25]:
                view.add_item(DoneButton(chore_id, name, counts=name in names))
            msg = await target.send(question(chore, done_at, assumed), view=view,
                                    allowed_mentions=discord.AllowedMentions.none())
            await asyncio.to_thread(query, lambda cur: cur.execute(
                "UPDATE chores SET message_id=%s WHERE id=%s", (str(msg.id), chore_id)))

    client = Client(intents=discord.Intents.none())
    client.DoneButton, client.SureButton = DoneButton, SureButton
    client.channel_id = None
    if report:
        _add_vet(discord, client, query, report)
    return client


def _add_vet(discord, client, query, report):
    import vet
    import vomit
    client.tree = discord.app_commands.CommandTree(client)
    vomit.add_command(discord, client, query, report.cats, report.tz, report.photos)
    choices = discord.app_commands.choices
    levels = [discord.app_commands.Choice(name=n, value=n) for n in ("Normal", "Less than usual", "More than usual", "Not sure")]

    @client.tree.command(name="vet", description="Litter box report about a cat, to show or send to a vet")
    @choices(appetite=levels, thirst=levels)
    @discord.app_commands.describe(cat="Which cat", appetite="Eating, as far as you can tell", thirst="Drinking, as far as you can tell",
                                   since="When the problem started, if there is one", medicine="Medicine or supplements",
                                   food="Usual food, and any recent change", notes="Anything else you've noticed",
                                   share="Show it to everyone in this channel (otherwise only you see it)")
    async def vet_command(interaction, cat: str, appetite: str, thirst: str, since: discord.app_commands.Range[str, 0, 200] = "",
                          medicine: discord.app_commands.Range[str, 0, 300] = "", food: discord.app_commands.Range[str, 0, 300] = "",
                          notes: discord.app_commands.Range[str, 0, 1000] = "", share: bool = False):
        answers = [("Appetite", appetite), ("Thirst", thirst), ("Problem started", since), ("Medicine", medicine), ("Food", food)]
        if interaction.channel_id != client.channel_id:  # only people who can see the alerts get the reports
            where = f"<#{client.channel_id}>" if client.channel_id else "the alert channel, in a minute"
            await interaction.response.send_message(f"Please use this in {where}.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=not share, thinking=True)

        async def file(summary=""):
            data = await asyncio.to_thread(vet.pdf, facts, notes, summary, answers, report.photos)
            return discord.File(io.BytesIO(data), vet.filename(facts))
        try:
            facts = await asyncio.to_thread(query, report.facts, cat)
            if facts is None:
                await interaction.followup.send("I don't know that cat. Pick one from the list.", ephemeral=True)
                return
            text = (f"Report for **{facts['name']}**. If a cat is straining, or passing little or no urine, "
                    "don't wait: call a vet now.")
            wants = report.wants(interaction.user.id)
            msg = await interaction.followup.send(text + ("\n_Adding a short AI summary; the report is complete without it._" if wants else ""),
                                                  file=await file(), ephemeral=not share, wait=True,
                                                  allowed_mentions=discord.AllowedMentions.none())
            log.info("Vet report made")
        except Exception as e:  # noqa: BLE001
            log.warning("Vet report failed (%s)", type(e).__name__)
            await interaction.followup.send("The report couldn't be made. Please try again later.", ephemeral=True)
            return
        if wants:
            try:
                summary = await report.summary(facts)
                if summary:
                    await msg.edit(content=text, attachments=[await file(summary)])
                else:
                    await msg.edit(content=text + "\n_No AI summary this time; the report is complete without it._")
            except Exception as e:  # noqa: BLE001  (the report itself has been sent)
                log.warning("Summary not added (%s)", type(e).__name__)

    @vet_command.autocomplete("cat")
    async def cats(interaction, current: str):
        names = await asyncio.to_thread(query, report.cats)
        return [discord.app_commands.Choice(name=n, value=n) for n in names if current.lower() in n.lower()][:25]
