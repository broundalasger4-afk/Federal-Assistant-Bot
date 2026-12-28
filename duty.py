"""Shifts: the /shift manage panel, quota, messages and on-duty role. All set up in /dashboard."""
import json
import re
import time
from datetime import datetime, time as clock, timedelta, timezone
from zoneinfo import ZoneInfo

import discord

import media
import texts
from tickets import STYLES, AdminView, TextModal

DEFAULT = {
    "role": None, "quota_hours": 2, "quota_period": "week",
    "panel_title": "🕒 Shift Management",
    "panel_text": "**Status:** {status}\n**This shift:** {shift_time}\n**Time this {period}:** {worked} / {quota}\n"
                  "**Left until quota:** {remaining}",
    "status_off": "🔴 Off duty", "status_on": "🟢 On duty", "status_break": "🟡 On break",
    "start_title": "🟢 Shift started", "start_text": "{user}{callsign} went on duty {time}",
    "break_title": "🟡 Break started", "break_text": "{user}{callsign} went on break {time}",
    "resume_title": "🟢 Break ended", "resume_text": "{user}{callsign} is back on duty {time}",
    "end_title": "🔴 Shift ended", "end_text": "{user} was on duty for **{shift_time}**",
    "button_start": "▶️, Start, green", "button_break": "⏸️, Break, grey", "button_resume": "⏯️, End break, blue",
    "button_end": "⏹️, End, red", "button_refresh": "🔄, Refresh, grey",
}
PERIODS = ("day", "week", "month", "all time")
COPENHAGEN = ZoneInfo("Europe/Copenhagen")
PANEL_PICTURES = [("shift_panel_top", "Panel: picture above"), ("shift_panel_bottom", "Panel: picture below")]
LOG_PICTURES = [("shift_start_top", "Shift start: picture above"), ("shift_start_bottom", "Shift start: picture below"),
                ("shift_end_top", "Shift end: picture above"), ("shift_end_bottom", "Shift end: picture below")]
BREAK_PICTURES = [("shift_break_top", "Break start: picture above"), ("shift_break_bottom", "Break start: below"),
                  ("shift_resume_top", "Break end: picture above"), ("shift_resume_bottom", "Break end: below")]
db = make_embed = write_log = tag = allowed = None  # set by setup()


def setup(connection, embed_maker, log, callsign_tag, is_allowed):
    global db, make_embed, write_log, tag, allowed
    db, make_embed, write_log, tag, allowed = connection, embed_maker, log, callsign_tag, is_allowed
    db.execute("CREATE TABLE IF NOT EXISTS shift_config(guild INTEGER PRIMARY KEY, data TEXT)")
    columns = [r[1] for r in db.execute("PRAGMA table_info(shifts)")]
    with db:
        if "break_start" not in columns:
            db.execute("ALTER TABLE shifts ADD COLUMN break_start INT")
        if "paused" not in columns:
            db.execute("ALTER TABLE shifts ADD COLUMN paused INT DEFAULT 0")


def load(guild):
    r = db.execute("SELECT data FROM shift_config WHERE guild=?", (guild,)).fetchone()
    c = {**DEFAULT, **(json.loads(r[0]) if r else {})}
    c["end_text"] = c["end_text"].replace("{duration}", "{shift_time}")
    return c


def save(guild, **values):
    r = db.execute("SELECT data FROM shift_config WHERE guild=?", (guild,)).fetchone()
    c = {**(json.loads(r[0]) if r else {}), **values}
    with db:
        db.execute("INSERT OR REPLACE INTO shift_config VALUES(?,?)", (guild, json.dumps(c)))


def fill(template, values):
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


def duration(seconds):
    return f"{seconds // 3600}h {seconds % 3600 // 60}m"


# ---------- Time and quota ----------
def active(guild, user):
    return db.execute("SELECT * FROM shifts WHERE guild=? AND user=? AND stop IS NULL", (guild, user)).fetchone()


def worked(shift, now):
    """Seconds on duty in one shift, without breaks."""
    return (shift["stop"] or shift["break_start"] or now) - shift["start"] - (shift["paused"] or 0)


def week_start(now):
    """The last Friday 20:00 Copenhagen time: when the week resets and promotions happen."""
    local = datetime.fromtimestamp(now, COPENHAGEN)
    friday = local.date() - timedelta(days=(local.weekday() - 4) % 7)
    start = datetime.combine(friday, clock(20), COPENHAGEN)
    if start > local:
        start = datetime.combine(friday - timedelta(days=7), clock(20), COPENHAGEN)
    return int(start.timestamp())


def worked_between(guild, user, since, until):
    """Seconds on duty in shifts started in [since, until), counted no later than until."""
    rows = db.execute("SELECT * FROM shifts WHERE guild=? AND user=? AND start>=? AND start<?",
                      (guild, user, since, until)).fetchall()
    return sum(max(0, min(worked(r, until), until - r["start"])) for r in rows)


def period_start(period, now):
    if period == "week":
        return week_start(now)
    day = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        day = day.replace(day=1)
    return 0 if period == "all time" else int(day.timestamp())


def total_worked(guild, user, now):
    """Seconds on duty in the current quota period."""
    since = period_start(load(guild)["quota_period"], now)
    rows = db.execute("SELECT * FROM shifts WHERE guild=? AND user=? AND (start>=? OR stop IS NULL)",
                      (guild, user, since)).fetchall()
    return sum(worked(r, now) for r in rows)


def placeholders(user, guild, shift, now):
    c = load(guild)
    total = total_worked(guild, user.id, now)
    quota = int(c["quota_hours"] * 3600)
    state = "off" if not shift or shift["stop"] else "break" if shift["break_start"] else "on"
    left = quota - total
    return {"user": user.mention, "callsign": tag(guild, user.id), "status": c[f"status_{state}"],
            "time": f"<t:{now}:t>", "shift_time": duration(worked(shift, now)) if shift else "0h 0m",
            "worked": duration(total), "quota": duration(quota), "period": c["quota_period"],
            # round up so "0h 0m" only shows once the quota is really reached
            "remaining": duration((left + 59) // 60 * 60) if left > 0 else texts.get(guild, "shift.quota_reached")}


# ---------- Messages ----------
def message(guild, kind, embed):
    """Arguments for send(). Call once per send: uploaded files can only be used once."""
    top, bottom = media.pair(guild, f"shift_{kind}")
    if not (top or bottom):
        return {"embed": embed}
    text = f"## {embed.title}\n{embed.description}\n-# {embed.footer.text}"
    view, files = media.card(text, embed.color, top, bottom)
    return {"view": view, "files": files, "allowed_mentions": discord.AllowedMentions.none()}


async def set_role(i, on_duty):
    """Give or take the on-duty role. Returns a warning if Discord refuses."""
    role = i.guild.get_role(load(i.guild_id)["role"] or 0)
    if not role:
        return None
    try:
        await (i.user.add_roles if on_duty else i.user.remove_roles)(role, reason="Shift")
    except discord.HTTPException:
        return texts.get(i.guild_id, "shift.role_failed", role=role.name)


# ---------- /shift manage ----------
def parse_button(value, fallback):
    """'emoji, name, color' -> (emoji, name, style name). Anything invalid uses the standard button."""
    parts = [p.strip() for p in value.split(",")]
    if len(parts) != 3 or not (parts[0] or parts[1]) or parts[2].lower() not in STYLES:
        parts = [p.strip() for p in fallback.split(",")]
    return parts[0] or None, parts[1][:80] or None, parts[2].lower()


def panel(i, shift=None):
    """(view, files) of the member's shift panel. `shift` is the one just ended, if any."""
    guild = i.guild_id
    c = load(guild)
    shift = active(guild, i.user.id) or shift
    running = bool(shift) and not shift["stop"]
    on_break = running and bool(shift["break_start"])
    values = placeholders(i.user, guild, shift, int(time.time()))
    embed = make_embed(fill(c["panel_title"], values), fill(c["panel_text"], values))
    buttons = [ShiftButton(c, "start", i.user.id, disabled=running),
               ShiftButton(c, "resume" if on_break else "break", i.user.id, disabled=not running),
               ShiftButton(c, "end", i.user.id, disabled=not running),
               ShiftButton(c, "refresh", i.user.id)]
    text = f"## {embed.title}\n{embed.description}\n-# {embed.footer.text}"
    view, files = media.card(text[:4000], embed.color, *media.pair(guild, "shift_panel"), controls=buttons)
    view.timeout = 900
    return view, files


class ShiftButton(discord.ui.Button):
    def __init__(self, c, action, owner, disabled=False):
        emoji, label, style = parse_button(c[f"button_{action}"], DEFAULT[f"button_{action}"])
        super().__init__(label=label, emoji=emoji, style=STYLES[style], disabled=disabled)
        self.action, self.owner = action, owner

    async def callback(self, i):
        if i.user.id != self.owner or not allowed(i):
            return await i.response.send_message(texts.get(i.guild_id, "shift.not_yours"), ephemeral=True)
        await press(i, self.action)


def change_shift(guild, user, action, now):
    """Apply a button to the database. Returns the shift, or None if the button no longer fits."""
    shift = active(guild, user)
    with db:
        if action == "start" and not shift:
            db.execute("INSERT INTO shifts(guild,user,start) VALUES(?,?,?)", (guild, user, now))
        elif action == "break" and shift and not shift["break_start"]:
            db.execute("UPDATE shifts SET break_start=? WHERE id=?", (now, shift["id"]))
        elif action == "resume" and shift and shift["break_start"]:
            db.execute("UPDATE shifts SET paused=?, break_start=NULL WHERE id=?",
                       ((shift["paused"] or 0) + now - shift["break_start"], shift["id"]))
        elif action == "end" and shift:
            paused = (shift["paused"] or 0) + (now - shift["break_start"] if shift["break_start"] else 0)
            db.execute("UPDATE shifts SET stop=?, paused=?, break_start=NULL WHERE id=?", (now, paused, shift["id"]))
        else:
            return None
    if action == "start":
        return active(guild, user)
    return db.execute("SELECT * FROM shifts WHERE id=?", (shift["id"],)).fetchone()


async def press(i, action):
    now = int(time.time())
    changed = None if action == "refresh" else change_shift(i.guild_id, i.user.id, action, now)
    await i.response.defer()  # uploading pictures can take longer than Discord waits
    view, files = panel(i, changed if action == "end" else None)
    await i.edit_original_response(view=view, attachments=files)
    if not changed:
        return
    if action in ("start", "end"):
        warning = await set_role(i, action == "start")
        if warning:
            await i.followup.send(warning, ephemeral=True)
    c = load(i.guild_id)
    values = placeholders(i.user, i.guild_id, changed, now)
    e = make_embed(fill(c[f"{action}_title"], values)[:256], fill(c[f"{action}_text"], values)[:3500])
    await write_log(i.guild, e, message(i.guild_id, action, e))


# ---------- Dashboard ----------
def status(guild):
    c = load(guild)
    e = discord.Embed(title="🕒 Shift settings", description=(
        "Words you can use in texts: `{user}` `{callsign}` `{status}` `{time}` `{shift_time}` `{worked}` "
        "`{quota}` `{remaining}` `{period}`.\nStart, break and end messages are posted in the shift log channel "
        "(set it under Features & roles)."))
    e.add_field(name="On-duty role", value=f"<@&{c['role']}>" if c["role"] else "Not set")
    e.add_field(name="Quota", value=f"{c['quota_hours']:g} hours per {c['quota_period']}")
    e.add_field(name="Panel", value=f"**{c['panel_title']}**\n{c['panel_text']}"[:1024], inline=False)
    names = ["start", "break", "resume", "end", "refresh"]
    e.add_field(name="Buttons", value="\n".join(c[f"button_{n}"] for n in names)[:1024], inline=False)
    slots = PANEL_PICTURES + LOG_PICTURES + BREAK_PICTURES
    e.add_field(name="Pictures", value=media.summary(guild, slots)[:1024], inline=False)
    return e


class ShiftDashboard(AdminView):
    def __init__(self, guild):
        super().__init__(timeout=900)
        current = load(guild)["role"]
        extra = {"default_values": [discord.SelectDefaultValue(
            id=current, type=discord.SelectDefaultValueType.role)]} if current else {}
        self.role = discord.ui.RoleSelect(placeholder="On-duty role", min_values=0, row=0, **extra)
        self.role.callback = self.pick_role
        self.add_item(self.role)

    async def refresh(self, i):
        await i.response.edit_message(embed=status(i.guild_id), view=ShiftDashboard(i.guild_id))

    async def pick_role(self, i):
        role = self.role.values[0] if self.role.values else None
        if role and not role.is_assignable():
            return await i.response.send_message(
                "I can't give that role. Pick a normal role that is below the bot's role.", ephemeral=True)
        save(i.guild_id, role=role.id if role else None)
        await self.refresh(i)

    async def edit_texts(self, i, title, fields):
        c = load(i.guild_id)

        async def done(i, v):
            # an empty box goes back to the standard text
            save(i.guild_id, **{k: x or DEFAULT[k] for k, x in v.items()})
            await self.refresh(i)
        await i.response.send_modal(TextModal(title, [(k, label, c[k], limit, False)
                                                      for k, label, limit in fields], done))

    async def edit_pictures(self, i, slots):
        async def done(i):
            await i.edit_original_response(embed=status(i.guild_id), view=ShiftDashboard(i.guild_id))
        await i.response.send_modal(media.PictureModal(i.guild_id, slots, done))

    @discord.ui.button(label="Panel text", row=1)
    async def panel_text(self, i, button):
        await self.edit_texts(i, "Shift panel", [
            ("panel_title", "Title", 100), ("panel_text", "Text", 1000), ("status_off", "Status: off duty", 100),
            ("status_on", "Status: on duty", 100), ("status_break", "Status: on break", 100)])

    @discord.ui.button(label="Start & end text", row=1)
    async def shift_text(self, i, button):
        await self.edit_texts(i, "Start and end messages", [
            ("start_title", "Start: title", 100), ("start_text", "Start: message", 1000),
            ("end_title", "End: title", 100), ("end_text", "End: message", 1000)])

    @discord.ui.button(label="Break text", row=1)
    async def break_text(self, i, button):
        await self.edit_texts(i, "Break messages", [
            ("break_title", "Break start: title", 100), ("break_text", "Break start: message", 1000),
            ("resume_title", "Break end: title", 100), ("resume_text", "Break end: message", 1000)])

    @discord.ui.button(label="Buttons", row=1)
    async def buttons(self, i, button):
        await self.edit_texts(i, "Buttons: emoji, name, color", [
            ("button_start", "Start (color: blue, grey, green, red)", 90), ("button_break", "Break", 90),
            ("button_resume", "End break", 90), ("button_end", "End", 90), ("button_refresh", "Refresh", 90)])

    @discord.ui.button(label="Quota", row=1)
    async def quota(self, i, button):
        c = load(i.guild_id)

        async def done(i, v):
            hours, period = v["hours"].replace(",", "."), v["period"].lower()
            if not re.fullmatch(r"\d{1,3}(\.\d{1,2})?", hours) or period not in PERIODS:
                return await i.response.send_message(
                    "Use a number of hours, and day, week, month or all time.", ephemeral=True)
            save(i.guild_id, quota_hours=float(hours), quota_period=period)
            await self.refresh(i)
        await i.response.send_modal(TextModal("Quota", [
            ("hours", "Hours", f"{c['quota_hours']:g}", 6, True),
            ("period", "Resets every: day, week, month, all time", c["quota_period"], 8, True)], done))

    @discord.ui.button(label="Panel pictures", emoji="🖼️", row=2)
    async def panel_pictures(self, i, button):
        await self.edit_pictures(i, PANEL_PICTURES)

    @discord.ui.button(label="Start & end pictures", emoji="🖼️", row=2)
    async def log_pictures(self, i, button):
        await self.edit_pictures(i, LOG_PICTURES)

    @discord.ui.button(label="Break pictures", emoji="🖼️", row=2)
    async def break_pictures(self, i, button):
        await self.edit_pictures(i, BREAK_PICTURES)
