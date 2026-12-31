"""/vomit: a log of vomiting, filled in by hand in Discord, with hairballs kept apart. Used by the vet report."""

import asyncio
import io
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("whisker-local.bot")

KINDS = {"hairball": ("Hairball", "A tube or clump of fur"), "food": ("Food", "Digested or not"),
         "liquid": ("Liquid or foam", "Clear, white or yellow"),
         "retch": ("Retched, nothing came up", "Can also be a cough"), "other": ("Something else or not sure", None)}
BLOOD = {"no": "No blood", "yes": "Blood", "unsure": "Can't tell if there was blood"}
WHEN = {"now": "Just now", "today": "Earlier today", "yesterday": "Yesterday", "found": "Found it later, not sure when"}
UNKNOWN = "?"  # which cat isn't known
CLOSE_AFTER = timedelta(hours=1)  # after the last change, like the chore buttons
FAILED = "That couldn't be saved. Please try again later."

SCHEMA = ["""CREATE TABLE IF NOT EXISTS vomits (
        id INT AUTO_INCREMENT PRIMARY KEY,
        cat VARCHAR(100) NULL COMMENT 'NULL = not known which cat',
        kind VARCHAR(10) NOT NULL COMMENT 'hairball, food, liquid, retch or other',
        blood VARCHAR(8) NOT NULL COMMENT 'yes, no or unsure',
        day DATE NOT NULL COMMENT 'local; the day it was found if timing is found',
        timing VARCHAR(10) NOT NULL COMMENT 'now, today, yesterday or found',
        noted_at DATETIME NOT NULL COMMENT 'UTC; when it happened if timing is now',
        changed_at DATETIME NOT NULL COMMENT 'UTC',
        note VARCHAR(500) NOT NULL DEFAULT '',
        message_id VARCHAR(32) NULL,
        closed TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1 = the buttons are gone',
        removed TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1 = logged by mistake',
        KEY (day))""",
          "INSERT IGNORE INTO kv (k, v) VALUES ('vomit_log_since', DATE(UTC_TIMESTAMP()))"]
FIELDS = "id, cat, kind, blood, day, timing, noted_at, note"


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def local(ts: datetime, tz) -> datetime:
    return ts.replace(tzinfo=timezone.utc).astimezone(tz)


# ---------------------------------------------------------------- database
def fetch(cur, where: str, args=()) -> list:
    cur.execute(f"SELECT {FIELDS} FROM vomits WHERE removed=0 AND {where}", args)
    return [dict(zip(FIELDS.split(", "), r)) for r in cur.fetchall()]


def get(cur, entry_id: int) -> dict | None:
    rows = fetch(cur, "id=%s", (entry_id,))
    return rows[0] if rows else None


def day_for(timing: str, noted_at: datetime, tz):
    return local(noted_at, tz).date() - timedelta(days=timing == "yesterday")


def add(cur, a: dict, tz, note: str = "") -> dict:
    now = utcnow()
    cur.execute("INSERT INTO vomits (cat, kind, blood, day, timing, noted_at, changed_at, note) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (None if a["cat"] == UNKNOWN else a["cat"], a["kind"], a["blood"], day_for(a["when"], now, tz), a["when"], now, now, note[:500]))
    return get(cur, cur.lastrowid)


def change(cur, entry_id: int, a: dict, tz) -> dict | None:
    old = get(cur, entry_id)
    if not old:
        return None
    cur.execute("UPDATE vomits SET cat=%s, kind=%s, blood=%s, day=%s, timing=%s, changed_at=%s WHERE id=%s",
                (None if a["cat"] == UNKNOWN else a["cat"], a["kind"], a["blood"], day_for(a["when"], old["noted_at"], tz), a["when"],
                 utcnow(), entry_id))
    return get(cur, entry_id)


def to_close(cur) -> list:
    """[(id, message_id), ...] of entries whose buttons should go now."""
    cur.execute("SELECT id, message_id FROM vomits WHERE closed=0 AND removed=0 AND message_id IS NOT NULL AND changed_at < %s",
                (utcnow() - CLOSE_AFTER,))
    return list(cur.fetchall())


def run(cur, sql, *args):
    cur.execute(sql, args)


# ---------------------------------------------------------------- texts
def describe(e: dict) -> str:
    when = {"now": f"<t:{int(e['noted_at'].replace(tzinfo=timezone.utc).timestamp())}:f>", "today": f"earlier on {e['day']:%b %d}",
            "yesterday": f"{e['day']:%b %d}", "found": f"found on {e['day']:%b %d}, not sure when"}[e["timing"]]
    kind, blood = KINDS[e["kind"]][0], BLOOD[e["blood"]]
    return f"**{e['cat'] or 'Not sure which cat'}**: {kind[0].lower() + kind[1:]}, {blood[0].lower() + blood[1:]} ({when})"


def post(e: dict, recent: int = 1, photo: bool = False) -> str:
    """The message everyone sees. recent: this cat's entries today and yesterday, without hairballs."""
    text = f"🤮 {describe(e)}." + (f"\n> {' '.join(e['note'].split())}" if e["note"] else "")
    if photo:  # never shown in the channel
        text += "\n_Photo kept for the vet report._"
    if e["blood"] == "yes":
        text += "\n⚠️ Blood in vomit is worth a call to the vet today."
    elif e["kind"] == "retch":
        text += "\n⚠️ If the retching goes on, or breathing looks hard, call a vet now."
    elif e["kind"] != "hairball" and recent >= 3:
        text += f"\n⚠️ That's {recent} times since yesterday. Call the vet, sooner if the cat isn't drinking or seems weak."
    return text


def recent_count(cur, e: dict) -> int:
    if not e["cat"]:
        return 1
    return len(fetch(cur, "cat=%s AND kind<>'hairball' AND day BETWEEN %s AND %s", (e["cat"], e["day"] - timedelta(days=1), e["day"])))


# ---------------------------------------------------------------- vet report
def facts(cur, name: str, today, tz) -> dict:
    cur.execute("SELECT v FROM kv WHERE k='vomit_log_since'")
    row = cur.fetchall()
    if not row:
        return {}
    since = datetime.fromisoformat(row[0][0]).date()
    rows = fetch(cur, "(cat=%s OR cat IS NULL) AND day > %s ORDER BY day DESC, noted_at DESC", (name, today - timedelta(days=90)))
    mine = [e for e in rows if e["cat"]]
    since = min([since] + [e["day"] for e in mine])
    windows = ((7, 0), (30, 0), (60, 30))

    def count(kind, back_from, back_to):
        if today - timedelta(days=back_from) < since - timedelta(days=1) and back_to:
            return "not logged yet"
        return str(sum(e["kind"] == kind and today - timedelta(days=back_from) < e["day"] <= today - timedelta(days=back_to) for e in mine))
    week = [e for e in mine if e["day"] > today - timedelta(days=7)]
    notes = []
    if n := sum(e["blood"] == "yes" for e in week):
        notes.append(f"Blood seen in vomit or while retching {times(n)} in the past 7 days")
    if (n := sum(e["kind"] not in ("hairball", "retch") for e in week)) >= 2:
        notes.append(f"Vomited {times(n)} in the past 7 days, not counting hairballs")
    if (n := sum(e["kind"] == "retch" for e in week)) >= 2:
        notes.append(f"Retched {times(n)} without bringing anything up in the past 7 days")

    def when(e):
        return f"{e['day']:%b %d}" + {"now": f", {local(e['noted_at'], tz):%H:%M}", "found": " (found)"}.get(e["timing"], "")
    return {"since": f"{since:%b %d, %Y}", "short": since > today - timedelta(days=30),
            "counts": [[label] + [count(k, *w) for w in windows] for k, (label, _) in KINDS.items()],
            "list": [(when(e), KINDS[e["kind"]][0], {"no": "No", "yes": "Yes", "unsure": "Can't tell"}[e["blood"]],
                      ("" if e["cat"] else "Not known which cat. ") + e["note"]) for e in rows[:15]],
            "more": max(len(rows) - 15, 0), "unknown": sum(not e["cat"] for e in rows), "notes": notes,
            "photo_ids": [(e["id"], when(e) + ("" if e["cat"] else ", not known which cat")) for e in rows]}


def times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


# ---------------------------------------------------------------- photos
def shrink(data: bytes) -> bytes:
    """Smaller, and without the location and other details phones hide in photos."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im.thumbnail((1200, 1200))
    out = io.BytesIO()
    Image.frombytes("RGB", im.size, im.tobytes()).save(out, "JPEG", quality=82)
    return out.getvalue()


# ---------------------------------------------------------------- Discord
def add_command(discord, client, query, cats, tz, folder: Path):
    ui = discord.ui
    nobody = discord.AllowedMentions.none()

    async def ask_db(fn, *a):
        return await asyncio.to_thread(query, fn, *a)

    def channel():
        return client.get_partial_messageable(client.channel_id)

    class Pick(ui.Select):
        def __init__(self, key, title, options, chosen):
            super().__init__(placeholder=title, options=[
                discord.SelectOption(label=f"{label}"[:100], value=v, description=more, default=v == chosen) for v, label, more in options])
            self.key = key

        async def callback(self, interaction):
            await self.view.picked(interaction, self.key, self.values[0])

    class Form(ui.View):
        """Private. Nothing is saved until the button is pressed, and that needs every answer."""

        def __init__(self, names, old=None, note="", photo=None):
            super().__init__(timeout=840)  # Discord lets a private message be edited for 15 minutes
            self.names, self.old, self.note, self.photo, self.used = names, old, note, photo, False
            self.a = {"cat": old["cat"] or UNKNOWN, "kind": old["kind"], "blood": old["blood"], "when": old["timing"]} if old else {"when": "now"}
            self.draw()

        def draw(self):
            self.clear_items()
            self.add_item(Pick("cat", "Which cat?", [(n, n, None) for n in self.names[:24]] + [(UNKNOWN, "Don't know which cat", None)], self.a.get("cat")))
            self.add_item(Pick("kind", "What was it?", [(k, a, b) for k, (a, b) in KINDS.items()], self.a.get("kind")))
            self.add_item(Pick("blood", "Any blood?", [(k, v, None) for k, v in BLOOD.items()], self.a.get("blood")))
            self.add_item(Pick("when", "When?", [(k, v, None) for k, v in WHEN.items()], self.a.get("when")))
            button = ui.Button(label="Yes, change it" if self.old else "Save", disabled=len(self.a) < 4,
                               style=discord.ButtonStyle.danger if self.old else discord.ButtonStyle.primary)
            button.callback = self.save
            self.add_item(button)

        async def picked(self, interaction, key, value):
            self.a[key] = value
            self.draw()
            await interaction.response.edit_message(view=self)

        async def save(self, interaction):
            if self.used:  # a double tap
                await interaction.response.defer()
                return
            self.used = True
            await interaction.response.edit_message(content="Saving…", view=None)
            entry = None
            try:
                if self.old:
                    entry = await ask_db(change, self.old["id"], self.a, tz)
                    if entry:
                        await show(entry, self.old["message"])
                else:
                    entry = await ask_db(add, self.a, tz, self.note)
                    if self.photo:
                        await asyncio.to_thread(keep_photo, entry["id"], self.photo)
                    await show(entry)
                log.info("Vomiting %s", "entry changed" if self.old else "logged")
                text = "Saved." if entry else "That entry was removed, so it can't be changed."
            except Exception as e:  # noqa: BLE001  (type only: the text could hold private data)
                log.warning("/vomit: %s", type(e).__name__)
                text = "Saved, but I couldn't show it in the channel." if entry else FAILED
            await interaction.edit_original_response(content=text)

    def keep_photo(entry_id, data):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{entry_id}.jpg").write_bytes(data)

    async def show(entry, message_id=None):
        text = post(entry, await ask_db(recent_count, entry), (folder / f"{entry['id']}.jpg").exists())
        if message_id:
            await channel().get_partial_message(int(message_id)).edit(content=text, allowed_mentions=nobody)
            return
        view = ui.View(timeout=None)
        view.add_item(Fix("change", entry["id"]))
        view.add_item(Fix("remove", entry["id"]))
        msg = await channel().send(text, view=view, allowed_mentions=nobody)
        await ask_db(run, "UPDATE vomits SET message_id=%s WHERE id=%s", str(msg.id), entry["id"])

    class Fix(ui.DynamicItem[ui.Button], template=r"vomit:(?P<what>change|remove):(?P<id>\d+)"):
        """Under the message everyone sees. Keeps working after a restart. Always asks before changing anything."""

        def __init__(self, what: str, entry_id: int):
            super().__init__(ui.Button(label={"change": "Correct it", "remove": "Remove"}[what],
                                       style=discord.ButtonStyle.secondary, custom_id=f"vomit:{what}:{entry_id}"))
            self.what, self.entry_id = what, entry_id

        @classmethod
        async def from_custom_id(cls, interaction, item, match):
            return cls(match["what"], int(match["id"]))

        async def callback(self, interaction):
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                old = await ask_db(get, self.entry_id)
                if not old:
                    await interaction.followup.send("That entry was already removed.", ephemeral=True)
                    return
                old["message"] = interaction.message.id
                if self.what == "change":
                    names = await ask_db(cats)
                    text, view = f"Now: {describe(old)}.\nPick what's wrong, then confirm. If it's right, just dismiss this.", Form(names, old)
                else:
                    text, view = f"Remove {describe(old)}? If not, just dismiss this.", Remove(old)
                await interaction.followup.send(text, view=view, ephemeral=True)
            except Exception as e:  # noqa: BLE001
                log.warning("/vomit: %s", type(e).__name__)
                await interaction.followup.send(FAILED, ephemeral=True)

    class Remove(ui.View):
        def __init__(self, old):
            super().__init__(timeout=840)
            self.old = old

        @ui.button(label="Yes, remove it", style=discord.ButtonStyle.danger)
        async def yes(self, interaction, _button):
            await interaction.response.edit_message(content="Removing…", view=None)
            text = FAILED
            try:
                await ask_db(run, "UPDATE vomits SET removed=1, changed_at=%s WHERE id=%s", utcnow(), self.old["id"])
                text = "Removed."
                (folder / f"{self.old['id']}.jpg").unlink(missing_ok=True)
                await channel().get_partial_message(int(self.old["message"])).edit(
                    content="🤮 _A vomiting entry was logged by mistake and removed._", view=None)
            except Exception as e:  # noqa: BLE001
                log.warning("/vomit: %s", type(e).__name__)
            await interaction.edit_original_response(content=text)

    async def close_old():
        for entry_id, message_id in await ask_db(to_close):
            try:
                await channel().get_partial_message(int(message_id)).edit(view=None)
            except discord.NotFound:
                pass  # someone deleted the message
            await ask_db(run, "UPDATE vomits SET closed=1 WHERE id=%s", entry_id)

    @client.tree.command(name="vomit", description="Log vomiting or a hairball, for the vet report")
    @discord.app_commands.describe(note="Anything worth remembering, like colour or amount", photo="For the vet report only, not shown in the channel")
    async def vomit_command(interaction, note: discord.app_commands.Range[str, 0, 500] = "", photo: discord.Attachment = None):
        if interaction.channel_id != client.channel_id:
            where = f"<#{client.channel_id}>" if client.channel_id else "the alert channel, in a minute"
            await interaction.response.send_message(f"Please use this in {where}.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            names = await ask_db(cats)
            lines, small = ["**What happened?** Only you see this form."], None
            last = await ask_db(fetch, "noted_at >= %s ORDER BY noted_at DESC LIMIT 1", (utcnow() - timedelta(days=1),))
            if last:
                lines.append(f"Already logged: {describe(last[0])}. No need to log the same one twice.")
            if photo:
                try:
                    if photo.size > 25_000_000:
                        raise ValueError
                    small = await asyncio.to_thread(shrink, await photo.read())
                except Exception as e:  # noqa: BLE001
                    log.info("/vomit photo not used (%s)", type(e).__name__)
                    lines.append("⚠️ I can't read that photo, so it won't be saved. A JPG, PNG or screenshot works.")
            await interaction.followup.send("\n".join(lines), view=Form(names, None, note.strip(), small), ephemeral=True)
        except Exception as e:  # noqa: BLE001
            log.warning("/vomit: %s", type(e).__name__)
            await interaction.followup.send(FAILED, ephemeral=True)

    client.Fix, client.close_vomits = Fix, close_old
