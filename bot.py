import inspect
import os
import re
import sqlite3
import sys
import time
from contextvars import ContextVar
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

import applications
import chain
import deployment
import duty
import embeds
import media
import promotion
import quota
import texts
import tickets
import welcome

os.chdir(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(".env")
TOKEN = os.getenv("DISCORD_TOKEN")
BLUE = 0x0B2A5B
NO_PINGS = discord.AllowedMentions.none()
MODULES = {"shifts": "Shifts", "warrants": "Warrants", "loa": "LOA", "say": "Messages", "embeds": "Embeds", "callsigns": "Callsigns", "tickets": "Tickets", "applications": "Applications"}

db = sqlite3.connect(os.path.join(os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "."), "fbi_v2.db"))
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS shifts(id INTEGER PRIMARY KEY, guild INT, user INT, start INT, stop INT);
CREATE TABLE IF NOT EXISTS warrants(id INTEGER PRIMARY KEY, guild INT, suspect TEXT, charge TEXT,
  details TEXT, priority TEXT, active INT DEFAULT 1, issued_by INT, time INT, closed_by INT);
CREATE TABLE IF NOT EXISTS loa(id INTEGER PRIMARY KEY, guild INT, user INT, date_from TEXT, date_to TEXT,
  reason TEXT, status TEXT DEFAULT 'Pending', handled_by INT);
CREATE TABLE IF NOT EXISTS settings(guild INTEGER PRIMARY KEY,
  modules TEXT DEFAULT 'shifts,warrants,loa,say,embeds,callsigns,tickets,applications',
  agent_role INT, command_role INT, loa_channel INT, log_channel INT);
CREATE TABLE IF NOT EXISTS callsigns(guild INT, user INT, callsign TEXT COLLATE NOCASE,
  PRIMARY KEY(guild, user), UNIQUE(guild, callsign));
""")
# one-time upgrade: turn callsigns on for servers that already have settings
if db.execute("PRAGMA user_version").fetchone()[0] < 1:
    with db:
        db.execute("UPDATE settings SET modules=modules||',callsigns' WHERE modules NOT LIKE '%callsigns%'")
        db.execute("PRAGMA user_version=1")
if db.execute("PRAGMA user_version").fetchone()[0] < 2:
    with db:
        db.execute("UPDATE settings SET modules=modules||',tickets' WHERE modules NOT LIKE '%tickets%'")
        db.execute("ALTER TABLE settings ADD COLUMN color TEXT DEFAULT '0B2A5B'")
        db.execute("ALTER TABLE settings ADD COLUMN footer TEXT DEFAULT 'FBI Roleplay'")
        db.execute("PRAGMA user_version=2")
if db.execute("PRAGMA user_version").fetchone()[0] < 3:
    with db:
        db.execute("UPDATE settings SET modules=modules||',applications' WHERE modules NOT LIKE '%applications%'")
        db.execute("PRAGMA user_version=3")
media.setup(db)
texts.setup(db)
applications.setup(db, lambda g: "applications" in config(g)["modules"].split(","))
current = ContextVar("current_settings", default=None)
tickets.setup(db, lambda g: "tickets" in config(g)["modules"].split(","))


def db_write(sql, *args):
    with db:
        return db.execute(sql, args)


def db_read(sql, *args):
    return db.execute(sql, args).fetchall()


# ---------- Settings and access ----------
def config(guild):
    db_write("INSERT OR IGNORE INTO settings(guild) VALUES(?)", guild)
    c = db_read("SELECT * FROM settings WHERE guild=?", guild)[0]
    current.set(c)
    return c


def has_role(user, *roles):
    return user.guild_permissions.administrator or any(r.id in roles for r in user.roles)


def is_command(i):
    return has_role(i.user, config(i.guild_id)["command_role"])


class TurnedOff(app_commands.CheckFailure):
    pass


def message_embed(guild, key, **values):
    """An editable message with a title, as an embed."""
    config(guild)  # loads the server's color and footer
    return make_embed(texts.title(guild, key, **values)[:256], texts.get(guild, key, **values)[:4000] or None)


def access(module, command_only=False):
    def check(i):
        c = config(i.guild_id)
        if module not in c["modules"].split(","):
            raise TurnedOff(texts.get(i.guild_id, "general.off", feature=MODULES[module]))
        roles = [c["command_role"]] if command_only else [c["command_role"], c["agent_role"]]
        return has_role(i.user, *roles)
    return app_commands.check(check)


def duration(sek):
    return f"{sek // 3600}h {sek % 3600 // 60}m"


def make_embed(titel, text=None):
    e = discord.Embed(title=titel, description=text, color=int(current.get()["color"], 16) if current.get() else BLUE, timestamp=discord.utils.utcnow())
    e.set_footer(text=current.get()["footer"] if current.get() else "FBI Roleplay")
    return e


async def log(guild, embed, message=None):
    channel = guild.get_channel(config(guild.id)["log_channel"] or 0)
    if channel:
        try:
            await channel.send(**(message or {"embed": embed}))
        except discord.HTTPException as error:
            print("Log error:", error)


# ---------- Callsigns ----------
callsign = app_commands.Group(name="callsign", description="Callsign system", guild_only=True)


def tag(guild, user):
    """Callsign shown next to a name in the shift system."""
    name = get_callsign(guild, user)
    on = "callsigns" in config(guild)["modules"].split(",")
    return f" [{discord.utils.escape_markdown(name)}]" if name and on else ""


def get_callsign(guild, user):
    r = db_read("SELECT callsign FROM callsigns WHERE guild=? AND user=?", guild, user)
    return r[0]["callsign"] if r else None


@callsign.command(name="set", description="Set your callsign (command staff can set for others)")
@access("callsigns")
async def callsign_set(i: discord.Interaction, name: app_commands.Range[str, 1, 20], member: discord.Member = None):
    member = member or i.user
    if member.id != i.user.id and not is_command(i):
        return await i.response.send_message(texts.get(i.guild_id, "callsign.set_denied"), ephemeral=True)
    try:
        db_write("INSERT INTO callsigns(guild,user,callsign) VALUES(?,?,?) "
                 "ON CONFLICT(guild,user) DO UPDATE SET callsign=excluded.callsign", i.guild_id, member.id, name)
    except sqlite3.IntegrityError:
        return await i.response.send_message(texts.get(i.guild_id, "callsign.taken"), ephemeral=True)
    await i.response.send_message(texts.get(i.guild_id, "callsign.set", user=member.mention,
                                            callsign=discord.utils.escape_markdown(name)),
                                  allowed_mentions=NO_PINGS)


@callsign.command(name="remove", description="Remove a callsign")
@access("callsigns")
async def callsign_remove(i: discord.Interaction, member: discord.Member = None):
    member = member or i.user
    if member.id != i.user.id and not is_command(i):
        return await i.response.send_message(texts.get(i.guild_id, "callsign.remove_denied"), ephemeral=True)
    cur = db_write("DELETE FROM callsigns WHERE guild=? AND user=?", i.guild_id, member.id)
    await i.response.send_message(texts.get(i.guild_id, "callsign.removed" if cur.rowcount else "callsign.nothing"), ephemeral=True)


@callsign.command(name="list", description="See all callsigns")
@access("callsigns")
async def callsign_list(i: discord.Interaction, search: str = ""):
    r = db_read("SELECT * FROM callsigns WHERE guild=? AND callsign LIKE ? ORDER BY callsign",
                i.guild_id, f"%{search}%")
    text = "\n".join(texts.get(i.guild_id, "callsign.list_line", user=f"<@{c['user']}>",
                               callsign=discord.utils.escape_markdown(c['callsign'])) for c in r[:40])
    if len(r) > 40:
        text += "\n" + texts.get(i.guild_id, "callsign.list_more", count=len(r) - 40)
    text = text or texts.get(i.guild_id, "callsign.list_none")
    await i.response.send_message(embed=message_embed(i.guild_id, "callsign.list", list=text))


duty.setup(db, make_embed, log, tag, lambda i: can_use_shifts(i))
embeds.setup(db, make_embed)
chain.setup(db, config)
quota.setup(db, config)
deployment.setup(db, make_embed, config)
promotion.setup(db, config, log)


welcome.setup(db, make_embed, config)


# ---------- Shifts ----------
shift = app_commands.Group(name="shift", description="Shift system", guild_only=True)


def can_use_shifts(i):
    c = config(i.guild_id)
    return "shifts" in c["modules"].split(",") and has_role(i.user, c["command_role"], c["agent_role"])


@shift.command(name="manage", description="Start, pause and end your shift and see your quota")
@access("shifts")
async def shift_manage(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    view, files = duty.panel(i)
    await i.followup.send(view=view, files=files, ephemeral=True)


@shift.command(name="active", description="See who is on duty")
@access("shifts")
async def shift_active(i: discord.Interaction):
    r = db_read("SELECT * FROM shifts WHERE guild=? AND stop IS NULL ORDER BY start", i.guild_id)
    text = "\n".join(texts.get(i.guild_id, "shift.active_line", **{
        "user": f"<@{v['user']}>", "callsign": tag(i.guild_id, v['user']), "since": f"<t:{v['start']}:R>",
        "break": texts.get(i.guild_id, "shift.active_break") if v["break_start"] else ""}) for v in r[:40])
    text = text or texts.get(i.guild_id, "shift.active_none")
    await i.response.send_message(embed=message_embed(i.guild_id, "shift.active", list=text))


@shift.command(name="leaderboard", description="Total shift time")
@access("shifts")
async def shift_top(i: discord.Interaction):
    r = db_read("SELECT user, SUM(stop-start-IFNULL(paused,0)) AS total FROM shifts WHERE guild=? AND stop IS NOT NULL "
             "GROUP BY user ORDER BY total DESC LIMIT 10", i.guild_id)
    text = "\n".join(texts.get(i.guild_id, "shift.top_line", place=n, user=f"<@{v['user']}>",
                               time=duration(v['total'])) for n, v in enumerate(r, 1))
    text = text or texts.get(i.guild_id, "shift.top_none")
    await i.response.send_message(embed=message_embed(i.guild_id, "shift.top", list=text))


async def chain_of_command(i: discord.Interaction, **ranks):
    if not is_command(i):
        return await i.response.send_message(texts.get(i.guild_id, "general.no_access"), ephemeral=True)
    chain.save(i.guild_id, roles=in_order(ranks))
    await i.response.defer(ephemeral=True)
    await chain.post(i)


def in_order(ranks):
    """Role ids from rank1, rank2, ... in that order, each role once."""
    ordered = sorted((int(name[4:]), role) for name, role in ranks.items() if role)
    return list(dict.fromkeys(role.id for _, role in ordered))


# Discord allows 25 options: build rank1..rank25 instead of writing them all out
RANK_OPTIONS = inspect.Signature(
    [inspect.Parameter("i", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=discord.Interaction)]
    + [inspect.Parameter(f"rank{n}", inspect.Parameter.KEYWORD_ONLY, annotation=discord.Role,
                         default=inspect.Parameter.empty if n == 1 else None) for n in range(1, 26)])
chain_of_command.__signature__ = RANK_OPTIONS
chain_cmd = app_commands.guild_only()(app_commands.command(
    name="chain-of-command", description="Post the chain of command, rank1 is the highest")(chain_of_command))


async def promotion_ranks(i: discord.Interaction, **ranks):
    # administrators only: these are roles the bot hands out by itself
    if not i.user.guild_permissions.administrator:
        return await i.response.send_message(texts.get(i.guild_id, "general.no_access"), ephemeral=True)
    ids = in_order(ranks)
    promotion.save(i.guild_id, ranks=ids)
    listed = "\n".join(f"{n}. <@&{role}>" for n, role in enumerate(ids, 1))
    await i.response.send_message(f"Promotion ranks saved, highest first:\n{listed}", ephemeral=True,
                                  allowed_mentions=NO_PINGS)


promotion_ranks.__signature__ = RANK_OPTIONS
ranks_cmd = app_commands.default_permissions(administrator=True)(app_commands.guild_only()(app_commands.command(
    name="promotion-ranks", description="Set the ranks for weekly promotions, rank1 is the highest")(promotion_ranks)))


@app_commands.command(name="quota-dm", description="DM every agent who has not reached the quota")
@app_commands.guild_only()
@access("shifts", True)
@app_commands.describe(picture_above="Picture shown above the text", picture_below="Picture shown under the text")
async def quota_dm(i: discord.Interaction, picture_above: discord.Attachment = None,
                   picture_below: discord.Attachment = None):
    await i.response.defer(ephemeral=True)
    try:
        pictures = (await media.read(picture_above), await media.read(picture_below))
    except ValueError as error:
        return await i.followup.send(str(error), ephemeral=True)
    await quota.run(i, pictures)


# ---------- Deployments ----------
deploy = app_commands.Group(name="deployment", description="Roleplay deployments", guild_only=True)


@deploy.command(name="vote", description="Start a vote for a deployment")
@app_commands.describe(votes="Votes needed (otherwise the number set in /dashboard)")
async def deployment_vote(i: discord.Interaction, votes: app_commands.Range[int, 1, 500] = None):
    if not is_command(i):
        return await i.response.send_message(texts.get(i.guild_id, "general.no_access"), ephemeral=True)
    await deployment.start_vote(i, votes)


@deploy.command(name="start", description="Announce that the deployment has started")
async def deployment_start(i: discord.Interaction):
    if not is_command(i):
        return await i.response.send_message(texts.get(i.guild_id, "general.no_access"), ephemeral=True)
    await deployment.start(i)


# ---------- Warrants ----------
warrant = app_commands.Group(name="warrant", description="Warrant system", guild_only=True)


@warrant.command(name="create", description="Issue a warrant")
@app_commands.choices(priority=[app_commands.Choice(name=p, value=p) for p in ("Low", "Medium", "High")])
@access("warrants")
async def warrant_create(i: discord.Interaction, suspect: app_commands.Range[str, 1, 100],
                        charge: app_commands.Range[str, 1, 200], priority: str,
                        details: app_commands.Range[str, 1, 1000] = "None"):
    cur = db_write("INSERT INTO warrants(guild,suspect,charge,details,priority,issued_by,time) VALUES(?,?,?,?,?,?,?)",
              i.guild_id, suspect, charge, details, priority, i.user.id, int(time.time()))
    await i.response.send_message(embed=warrant_embed(i.guild_id, cur.lastrowid))


def warrant_embed(guild, nr):
    r = db_read("SELECT * FROM warrants WHERE id=? AND guild=?", nr, guild)
    if not r:
        return None
    w = r[0]
    e = message_embed(guild, "warrant.embed", number=w['id'], suspect=w['suspect'])
    e.add_field(name=texts.get(guild, "warrant.charge")[:256], value=w["charge"], inline=False)
    e.add_field(name=texts.get(guild, "warrant.details")[:256], value=w["details"], inline=False)
    e.add_field(name=texts.get(guild, "warrant.priority")[:256], value=w["priority"])
    e.add_field(name=texts.get(guild, "warrant.status")[:256], value=texts.get(guild, "warrant.active") if w["active"]
                else texts.get(guild, "warrant.closed_by", user=f"<@{w['closed_by']}>"))
    e.add_field(name=texts.get(guild, "warrant.issued")[:256], value=f"<@{w['issued_by']}> <t:{w['time']}:d>")
    return e


@warrant.command(name="view", description="View a warrant")
@access("warrants")
async def warrant_view(i: discord.Interaction, number: int):
    e = warrant_embed(i.guild_id, number)
    if not e:
        return await i.response.send_message(texts.get(i.guild_id, "warrant.not_found"), ephemeral=True)
    await i.response.send_message(embed=e)


@warrant.command(name="list", description="List active warrants")
@access("warrants")
async def warrant_list(i: discord.Interaction, search: str = ""):
    r = db_read("SELECT * FROM warrants WHERE guild=? AND active=1 AND suspect LIKE ? ORDER BY id DESC",
             i.guild_id, f"%{search}%")
    text = "\n".join(texts.get(i.guild_id, "warrant.list_line", number=w['id'], suspect=w['suspect'],
                               charge=w['charge'][:80], priority=w['priority']) for w in r[:15])
    if len(r) > 15:
        text += "\n" + texts.get(i.guild_id, "warrant.list_more", count=len(r) - 15)
    text = text or texts.get(i.guild_id, "warrant.list_none")
    await i.response.send_message(embed=message_embed(i.guild_id, "warrant.list", list=text))


@warrant.command(name="close", description="Close a warrant")
@access("warrants")
async def warrant_close(i: discord.Interaction, number: int):
    cur = db_write("UPDATE warrants SET active=0, closed_by=? WHERE id=? AND guild=? AND active=1",
              i.user.id, number, i.guild_id)
    reply = texts.get(i.guild_id, "warrant.close_ok" if cur.rowcount else "warrant.close_none", number=number)
    await i.response.send_message(reply, ephemeral=not cur.rowcount)


# ---------- LOA ----------
loa = app_commands.Group(name="loa", description="Leave of absence", guild_only=True)


class LoaButton(discord.ui.DynamicItem[discord.ui.Button], template=r"loa:(?P<choice>yes|no):(?P<nr>\d+)"):
    def __init__(self, choice: str, nr: int, label: str = None):
        self.choice, self.nr = choice, nr
        super().__init__(discord.ui.Button(
            label=(label or ("Approve" if choice == "yes" else "Deny"))[:80],
            style=discord.ButtonStyle.success if choice == "yes" else discord.ButtonStyle.danger,
            custom_id=f"loa:{choice}:{nr}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["choice"], int(match["nr"]))

    async def callback(self, i: discord.Interaction):
        if not is_command(i):
            return await i.response.send_message(texts.get(i.guild_id, "loa.staff_only"), ephemeral=True)
        status = "Approved" if self.choice == "yes" else "Denied"  # stored value
        cur = db_write("UPDATE loa SET status=?, handled_by=? WHERE id=? AND guild=? AND status='Pending'",
                  status, i.user.id, self.nr, i.guild_id)
        if not cur.rowcount:
            return await i.response.send_message(texts.get(i.guild_id, "loa.handled"), ephemeral=True)
        e = i.message.embeds[0]
        word = texts.get(i.guild_id, "loa.approved" if self.choice == "yes" else "loa.denied")
        e.add_field(name=texts.title(i.guild_id, "loa.decision")[:256], inline=False,
                    value=texts.get(i.guild_id, "loa.decision", status=word, user=i.user.mention))
        await i.response.edit_message(embed=e, view=None)


@loa.command(name="request", description="Request leave (dates: DD-MM-YYYY)")
@access("loa")
async def loa_request(i: discord.Interaction, date_from: str, date_to: str, reason: app_commands.Range[str, 1, 1000]):
    try:
        start, end_date = (datetime.strptime(d, "%d-%m-%Y") for d in (date_from, date_to))
        if end_date < start:
            raise ValueError
    except ValueError:
        return await i.response.send_message(texts.get(i.guild_id, "loa.bad_dates"), ephemeral=True)
    channel = i.guild.get_channel(config(i.guild_id)["loa_channel"] or 0)
    if not channel:
        return await i.response.send_message(texts.get(i.guild_id, "loa.no_channel"), ephemeral=True)
    nr = db_write("INSERT INTO loa(guild,user,date_from,date_to,reason) VALUES(?,?,?,?,?)",
             i.guild_id, i.user.id, date_from, date_to, reason).lastrowid
    e = message_embed(i.guild_id, "loa.request", **{"number": nr, "user": i.user.mention, "from": date_from,
                                                   "to": date_to, "reason": reason})
    view = discord.ui.View(timeout=None)
    view.add_item(LoaButton("yes", nr, texts.get(i.guild_id, "loa.approve")))
    view.add_item(LoaButton("no", nr, texts.get(i.guild_id, "loa.deny")))
    await channel.send(embed=e, view=view)
    await i.response.send_message(texts.get(i.guild_id, "loa.sent"), ephemeral=True)


@loa.command(name="view", description="View LOA (yours, or all for command staff)")
@access("loa")
async def loa_view(i: discord.Interaction):
    show_all = is_command(i)
    r = db_read("SELECT * FROM loa WHERE guild=? AND (? OR user=?) ORDER BY id DESC LIMIT 15",
             i.guild_id, show_all, i.user.id)
    words = {"Approved": texts.get(i.guild_id, "loa.approved"), "Denied": texts.get(i.guild_id, "loa.denied")}
    text = "\n".join(texts.get(i.guild_id, "loa.view_line", **{
        "number": x['id'], "user": f"<@{x['user']}>", "from": x['date_from'], "to": x['date_to'],
        "status": words.get(x['status'], x['status'])}) for x in r)
    text = text or texts.get(i.guild_id, "loa.view_none")
    await i.response.send_message(embed=message_embed(i.guild_id, "loa.view", list=text), ephemeral=True)


# ---------- Messages and embeds ----------
@app_commands.command(name="say", description="Send a message as the bot")
@app_commands.guild_only()
@access("say", True)
@app_commands.describe(picture_above="Picture shown above the text", picture_below="Picture shown under the text")
async def say(i: discord.Interaction, channel: discord.TextChannel, text: app_commands.Range[str, 1, 2000],
              picture_above: discord.Attachment = None, picture_below: discord.Attachment = None):
    await i.response.defer(ephemeral=True)
    try:
        top, bottom = await media.read(picture_above), await media.read(picture_below)
    except ValueError as error:
        return await i.followup.send(str(error), ephemeral=True)
    if top or bottom:
        color = config(i.guild_id)["color"]
        view, files = media.card(text, int(color, 16), top, bottom)
        await channel.send(view=view, files=files, allowed_mentions=NO_PINGS)
    else:
        await channel.send(text, allowed_mentions=NO_PINGS)
    await i.followup.send(texts.get(i.guild_id, "general.say_sent", channel=channel.mention), ephemeral=True)


class EmbedModal(discord.ui.Modal, title="Create embed"):
    titel = discord.ui.TextInput(label="Title", max_length=256)
    text = discord.ui.TextInput(label="Text", style=discord.TextStyle.paragraph, max_length=4000)
    farve = discord.ui.TextInput(label="Color (hex, e.g. 0B2A5B)", required=False, max_length=7)

    def __init__(self, channel):
        super().__init__()
        self.channel = channel
        self.above = discord.ui.FileUpload(required=False, max_values=1)
        self.below = discord.ui.FileUpload(required=False, max_values=1)
        self.add_item(discord.ui.Label(text="Picture above the text", component=self.above))
        self.add_item(discord.ui.Label(text="Picture under the text", component=self.below))

    async def on_submit(self, i: discord.Interaction):
        config(i.guild_id)
        e = make_embed(self.titel.value, self.text.value)
        if re.fullmatch(r"#?[0-9a-fA-F]{6}", self.farve.value):
            e.color = int(self.farve.value.lstrip("#"), 16)
        await i.response.defer(ephemeral=True)
        try:
            top, bottom = [await media.read(u.values[0] if u.values else None) for u in (self.above, self.below)]
        except ValueError as error:
            return await i.followup.send(str(error), ephemeral=True)
        if (top or bottom) and len(f"## {e.title}\n{e.description}\n-# {e.footer.text}") > 4000:
            return await i.followup.send("With pictures, the text can be about 3600 characters.", ephemeral=True)
        nr = embeds.create(i.guild_id, {"title": e.title, "text": e.description, "color": f"{e.color.value:06x}",
                                        "mode": "buttons", "placeholder": "Make a selection", "items": [], "next": 1})
        for slot, picture in (("top", top), ("bottom", bottom)):
            if picture:
                embeds.save_picture(i.guild_id, f"embed{nr}_{slot}", picture)
        builder = embeds.Builder(i.guild_id, nr, self.channel)
        await i.followup.send(**builder.overview(i.guild_id), ephemeral=True)


@app_commands.command(name="embed", description="Build and send an embed")
@app_commands.guild_only()
@access("embeds", True)
async def embed_cmd(i: discord.Interaction, channel: discord.TextChannel):
    await i.response.send_modal(EmbedModal(channel))


# ---------- Dashboard ----------
def dashboard_embed(guild):
    c = config(guild)
    on = c["modules"].split(",")
    status = "\n".join(f"{'🟢' if k in on else '🔴'} {v}" for k, v in MODULES.items())
    e = make_embed("⚙️ FBI Dashboard", status)
    for name, key, fmt in (("Agent role", "agent_role", "<@&{}>"), ("Command role", "command_role", "<@&{}>"),
                           ("LOA channel", "loa_channel", "<#{}>"), ("Shift log", "log_channel", "<#{}>")):
        e.add_field(name=name, value=fmt.format(c[key]) if c[key] else "Not set")
    return e


class Dashboard(discord.ui.View):
    def __init__(self, guild):
        super().__init__(timeout=600)
        c = config(guild)
        on = c["modules"].split(",")
        modules = discord.ui.Select(
            placeholder="Features turned on", min_values=0, max_values=len(MODULES), row=0,
            options=[discord.SelectOption(label=v, value=k, default=k in on) for k, v in MODULES.items()])
        modules.callback = lambda i: self.save(i, "modules", ",".join(modules.values))
        self.add_item(modules)
        kinds = discord.SelectDefaultValueType
        for row, (key, label, cls, kind) in enumerate((
                ("agent_role", "Agent role", discord.ui.RoleSelect, kinds.role),
                ("command_role", "Command role", discord.ui.RoleSelect, kinds.role),
                ("loa_channel", "LOA channel", discord.ui.ChannelSelect, kinds.channel),
                ("log_channel", "Shift log channel", discord.ui.ChannelSelect, kinds.channel)), 1):
            extra = {"channel_types": [discord.ChannelType.text]} if cls is discord.ui.ChannelSelect else {}
            if c[key]:
                extra["default_values"] = [discord.SelectDefaultValue(id=c[key], type=kind)]
            item = cls(placeholder=label, min_values=0, row=row, **extra)
            item.callback = lambda i, k=key, s=item: self.save(i, k, s.values[0].id if s.values else None)
            self.add_item(item)

    async def save(self, i, column, value):
        if not i.user.guild_permissions.administrator:
            return await i.response.send_message("Administrators only.", ephemeral=True)
        config(i.guild_id)
        db_write(f"UPDATE settings SET {column}=? WHERE guild=?", value, i.guild_id)
        await i.response.edit_message(embed=dashboard_embed(i.guild_id), view=Dashboard(i.guild_id))


class Home(tickets.AdminView):
    @discord.ui.button(label="Features & roles", emoji="⚙️")
    async def features(self, i, button):
        await i.response.send_message(embed=dashboard_embed(i.guild_id), view=Dashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Ticket panel", emoji="🎫")
    async def ticket(self, i, button):
        await i.response.send_message(embed=tickets.dashboard_status(i.guild_id),
                                      view=tickets.TicketDashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Applications", emoji="📋")
    async def apps(self, i, button):
        await i.response.send_message(embed=applications.dashboard_status(i.guild_id),
                                      view=applications.AppDashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Shifts", emoji="🕒")
    async def shifts(self, i, button):
        await i.response.send_message(embed=duty.status(i.guild_id), view=duty.ShiftDashboard(i.guild_id),
                                      ephemeral=True)

    @discord.ui.button(label="Join & welcome", emoji="👋")
    async def joining(self, i, button):
        on = i.client.intents.members
        await i.response.send_message(embed=welcome.status(i.guild_id, on),
                                      view=welcome.WelcomeDashboard(i.guild_id, on), ephemeral=True)

    @discord.ui.button(label="Chain of command", emoji="🏛️")
    async def command_chain(self, i, button):
        on = i.client.intents.members
        await i.response.send_message(embed=chain.status(i.guild_id, on),
                                      view=chain.ChainDashboard(i.guild_id, on), ephemeral=True)

    @discord.ui.button(label="Promotions", emoji="📈")
    async def promotions(self, i, button):
        on = i.client.intents.members
        await i.response.send_message(embed=promotion.status(i.guild, on),
                                      view=promotion.PromotionDashboard(i.guild_id, on), ephemeral=True)

    @discord.ui.button(label="Deployments", emoji="🚨")
    async def deployments(self, i, button):
        await i.response.send_message(embed=deployment.status(i.guild_id),
                                      view=deployment.DeploymentDashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Messages", emoji="💬")
    async def messages(self, i, button):
        await i.response.send_message("Edit any reply the bot sends. Shift panel, ticket, application and welcome "
                                      "texts are under their own buttons.", view=texts.MessagesDashboard(),
                                      ephemeral=True)

    @discord.ui.button(label="Appearance", emoji="🎨")
    async def look(self, i, button):
        c = config(i.guild_id)

        async def done(i, v):
            color = v["color"].lstrip("#")
            if not re.fullmatch(r"[0-9a-fA-F]{6}", color):
                return await i.response.send_message("Color must be hex, e.g. 0B2A5B.", ephemeral=True)
            db_write("UPDATE settings SET color=?, footer=? WHERE guild=?", color, v["footer"], i.guild_id)
            await i.response.send_message("Appearance saved.", ephemeral=True)
        await i.response.send_modal(tickets.TextModal("Appearance", [
            ("color", "Embed color (hex)", c["color"], 7, True),
            ("footer", "Footer text", c["footer"], 100, True)], done))


@app_commands.command(name="dashboard", description="Turn features on/off and set up the bot")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.check(lambda i: i.user.guild_permissions.administrator)
async def dashboard(i: discord.Interaction):
    await i.response.send_message("**⚙️ FBI Dashboard**: what do you want to change?", view=Home(), ephemeral=True)


# ---------- Bot ----------
class FBIBot(commands.Bot):
    async def setup_hook(self):
        self.add_dynamic_items(LoaButton, embeds.ItemButton, embeds.ItemSelect)
        for c in (shift, warrant, loa, say, embed_cmd, dashboard, callsign, quota_dm, chain_cmd, ranks_cmd, deploy):
            self.tree.add_command(c)
        self.add_dynamic_items(deployment.VoteButton, deployment.VotersButton)
        promotion.start(self)
        self.add_dynamic_items(tickets.OpenButton, tickets.OpenSelect, applications.Apply,
                               applications.ApplySelect, applications.Review)
        self.add_view(tickets.CloseView())
        await self.http.bulk_upsert_global_commands(self.application_id, [])

    async def sync_to(self, guild):
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self):
        for guild in self.guilds:
            await self.sync_to(guild)
            chain.schedule(guild)  # catch rank changes made while the bot was offline
        perms = discord.Permissions(view_channel=True, send_messages=True, embed_links=True, attach_files=True,
                                    read_message_history=True, manage_channels=True, manage_roles=True, mention_everyone=True)
        print("Bot is online! Invite link:", discord.utils.oauth_url(self.user.id, permissions=perms))

    async def on_member_join(self, member):
        await welcome.joined(member)

    async def on_member_update(self, before, after):
        chain.member_changed(before, after)

    async def on_member_remove(self, member):
        chain.member_left(member)

    async def on_guild_join(self, guild):
        await self.sync_to(guild)


intents = discord.Intents.default()
# Seeing who joins needs "Server Members Intent" switched on in the Developer Portal
intents.members = not os.getenv("NO_MEMBERS_INTENT")
bot = FBIBot(command_prefix="!", intents=intents)


@bot.tree.error
async def on_error(i: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, TurnedOff):
        text = str(error)
    elif isinstance(error, app_commands.CheckFailure):
        text = texts.get(i.guild_id, "general.no_access")
    else:
        print("Fejl:", repr(error))
        text = texts.get(i.guild_id, "general.error")
    send = i.followup.send if i.response.is_done() else i.response.send_message
    await send(text, ephemeral=True)


if __name__ == "__main__":
    if not TOKEN:
        TOKEN = input("Paste your bot token and press Enter: ").strip()
        with open(".env", "w") as f:
            f.write(f"DISCORD_TOKEN={TOKEN}\n")
    try:
        bot.run(TOKEN)
    except discord.PrivilegedIntentsRequired:
        # start again without it, so everything except join roles and welcome keeps working
        print("Server Members Intent is off: join roles and welcome messages are disabled.")
        os.environ["NO_MEMBERS_INTENT"] = "1"
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])
