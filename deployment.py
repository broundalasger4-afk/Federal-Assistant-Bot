"""/deployment vote and /deployment start: roleplay deployments, set up in /dashboard."""
import asyncio
import json
import re

import discord

import duty
import media
from tickets import STYLES, AdminView, TextModal

DEFAULT = {
    "needed": 5, "channel": None, "ping": None,
    "vote_title": "🗳️ Deployment Vote",
    "vote_text": "{host} wants to start a deployment.\nPress the button to vote.\n\n**Votes:** {votes} / {needed}",
    "vote_button": "✅, Vote, green", "voters_button": "👥, View voters, grey",
    "reached_text": "{host}, the vote has enough votes ({votes} / {needed}). Run /deployment start.",
    "start_title": "🚨 Deployment Started",
    "start_text": "{host} has started a deployment. Join now!\n\n**Voters, you are expected to join:** {voters}",
    "link_label": "Join server", "link_url": "",
}
PICTURES = [("deploy_vote_top", "Vote: picture above"), ("deploy_vote_bottom", "Vote: picture below"),
            ("deploy_start_top", "Start: picture above"), ("deploy_start_bottom", "Start: picture below")]
VOTE_HOURS = 12  # an older vote is forgotten
db = make_embed = config = None  # set by setup()
locks = {}  # message id -> lock, so quick votes redraw in order


def setup(connection, embed_maker, load_settings):
    global db, make_embed, config
    db, make_embed, config = connection, embed_maker, load_settings
    db.execute("CREATE TABLE IF NOT EXISTS deploy_config(guild INTEGER PRIMARY KEY, data TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS deploy_votes(message INTEGER PRIMARY KEY, guild INT, channel INT, "
               "host INT, needed INT, voters TEXT DEFAULT '[]', open INT DEFAULT 1, reached INT DEFAULT 0)")


def load(guild):
    r = db.execute("SELECT data FROM deploy_config WHERE guild=?", (guild,)).fetchone()
    return {**DEFAULT, **(json.loads(r[0]) if r else {})}


def save(guild, **values):
    with db:
        db.execute("INSERT OR REPLACE INTO deploy_config VALUES(?,?)",
                   (guild, json.dumps({**load(guild), **values})))


def get_vote(message):
    return db.execute("SELECT * FROM deploy_votes WHERE message=?", (message,)).fetchone()


def latest_vote(guild):
    """The open vote in this server, if it is recent."""
    row = db.execute("SELECT * FROM deploy_votes WHERE guild=? AND open=1 ORDER BY message DESC", (guild,)).fetchone()
    if not row:
        return None
    age = discord.utils.utcnow() - discord.utils.snowflake_time(row["message"])
    return row if age.total_seconds() < VOTE_HOURS * 3600 else None


def mentions(voters):
    text = ""
    for number, user in enumerate(voters):
        if len(text) > 1500:
            return text + f" +{len(voters) - number} more"
        text += f"<@{user}> "
    return text.strip() or "—"


def render(guild, kind, values, controls=(), ping=None):
    """(view, files) of the vote or start message. `ping` is a role mention line."""
    c = load(guild.id)

    def fill(template):
        for key, value in {**values, "server": guild.name}.items():
            template = template.replace("{" + key + "}", str(value))
        return template

    config(guild.id)  # loads the server's color and footer
    e = make_embed(fill(c[f"{kind}_title"])[:256], fill(c[f"{kind}_text"]))
    text = f"## {e.title}\n{e.description}\n-# {e.footer.text}"
    if ping:
        text = f"{ping}\n{text}"
    return media.card(text[:4000], e.color, *media.pair(guild.id, f"deploy_{kind}"), controls=controls)


def button(c, key):
    emoji, label, style = duty.parse_button(c[key], DEFAULT[key])
    return {"emoji": emoji, "label": label, "style": STYLES[style]}


class VoteButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dep:vote"):
    def __init__(self, look=None):
        super().__init__(discord.ui.Button(custom_id="dep:vote", **(look or {"label": "Vote"})))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls({"label": item.label, "emoji": item.emoji, "style": item.style})

    async def callback(self, i):
        await cast(i)


class VotersButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dep:voters"):
    def __init__(self, look=None):
        super().__init__(discord.ui.Button(custom_id="dep:voters", **(look or {"label": "View voters"})))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls({"label": item.label, "emoji": item.emoji, "style": item.style})

    async def callback(self, i):
        vote = get_vote(i.message.id)
        voters = json.loads(vote["voters"]) if vote else []
        await i.response.send_message(mentions(voters) if voters else "Nobody has voted yet.", ephemeral=True,
                                      allowed_mentions=discord.AllowedMentions.none())


def vote_message(guild, host, voters, needed):
    c = load(guild.id)
    controls = [VoteButton(button(c, "vote_button")), VotersButton(button(c, "voters_button"))]
    values = {"host": f"<@{host}>", "votes": len(voters), "needed": needed, "voters": mentions(voters)}
    return render(guild, "vote", values, controls)


async def cast(i):
    """Add or take back a vote."""
    vote = get_vote(i.message.id)
    if not vote or not vote["open"]:
        return await i.response.send_message("This vote is closed.", ephemeral=True)
    voters = json.loads(vote["voters"])
    added = i.user.id not in voters
    voters.append(i.user.id) if added else voters.remove(i.user.id)
    reached = bool(vote["reached"]) or len(voters) >= vote["needed"]
    with db:  # saved before any waiting, so two clicks cannot overwrite each other
        db.execute("UPDATE deploy_votes SET voters=?, reached=? WHERE message=?",
                   (json.dumps(voters), reached, i.message.id))
    await i.response.defer()
    async with locks.setdefault(i.message.id, asyncio.Lock()):
        now = get_vote(i.message.id)
        if now["open"]:
            view, files = vote_message(i.guild, now["host"], json.loads(now["voters"]), now["needed"])
            await i.message.edit(view=view, attachments=files, allowed_mentions=discord.AllowedMentions.none())
    await i.followup.send("Your vote is counted." if added else "Your vote was removed.", ephemeral=True)
    if reached and not vote["reached"]:  # tell the host once
        text = load(i.guild_id)["reached_text"]
        for key, value in (("host", f"<@{vote['host']}>"), ("votes", len(voters)), ("needed", vote["needed"]),
                           ("server", i.guild.name)):
            text = text.replace("{" + key + "}", str(value))
        await i.channel.send(text[:2000], allowed_mentions=discord.AllowedMentions(
            everyone=False, roles=False, users=[discord.Object(vote["host"])]))


def target(i):
    return i.guild.get_channel(load(i.guild_id)["channel"] or 0) or i.channel


async def start_vote(i, needed=None):
    """/deployment vote"""
    await i.response.defer(ephemeral=True)
    c = load(i.guild_id)
    needed = needed or c["needed"]
    channel = target(i)
    role = i.guild.get_role(c["ping"] or 0)
    view, files = vote_message(i.guild, i.user.id, [], needed)
    try:
        sent = await channel.send(view=view, files=files, allowed_mentions=discord.AllowedMentions.none())
        if role:  # a separate line, so redrawing the vote never pings again
            await channel.send(role.mention, allowed_mentions=discord.AllowedMentions(roles=[role]))
    except discord.HTTPException:
        return await i.followup.send("Could not send. Check the emojis and the bot's access to the channel.",
                                     ephemeral=True)
    with db:
        db.execute("UPDATE deploy_votes SET open=0 WHERE guild=?", (i.guild_id,))
        db.execute("INSERT INTO deploy_votes(message,guild,channel,host,needed) VALUES(?,?,?,?,?)",
                   (sent.id, i.guild_id, channel.id, i.user.id, needed))
    await i.followup.send(f"Vote posted in {channel.mention}.", ephemeral=True)


async def start(i):
    """/deployment start"""
    await i.response.defer(ephemeral=True)
    c = load(i.guild_id)
    vote = latest_vote(i.guild_id)
    voters = json.loads(vote["voters"]) if vote else []
    channel = target(i)
    role = i.guild.get_role(c["ping"] or 0)
    controls = []
    if c["link_url"]:
        controls.append(discord.ui.Button(label=c["link_label"][:80] or "Join", url=c["link_url"]))
    values = {"host": i.user.mention, "votes": len(voters), "needed": vote["needed"] if vote else c["needed"],
              "voters": mentions(voters)}
    view, files = render(i.guild, "start", values, controls, ping=role.mention if role else None)
    ping = discord.AllowedMentions(everyone=False, users=True, roles=[role] if role else False)
    try:
        await channel.send(view=view, files=files, allowed_mentions=ping)
    except discord.HTTPException:
        return await i.followup.send("Could not send. Check the link and the bot's access to the channel.",
                                     ephemeral=True)
    with db:
        db.execute("UPDATE deploy_votes SET open=0 WHERE guild=?", (i.guild_id,))
    await i.followup.send(f"Deployment announced in {channel.mention}.", ephemeral=True)


# ---------- Dashboard ----------
def status(guild):
    c = load(guild)
    e = discord.Embed(title="🚨 Deployments", description=(
        "Words you can use: `{host}` `{votes}` `{needed}` `{voters}` `{server}`.\n"
        "Buttons are written as `emoji, name, color`."))
    e.add_field(name="Votes needed", value=str(c["needed"]))
    e.add_field(name="Channel", value=f"<#{c['channel']}>" if c["channel"] else "Where the command is used")
    e.add_field(name="Ping role", value=f"<@&{c['ping']}>" if c["ping"] else "None")
    e.add_field(name="Vote", value=f"**{c['vote_title']}**\n{c['vote_text']}"[:1024], inline=False)
    e.add_field(name="Vote buttons", value=f"{c['vote_button']}\n{c['voters_button']}")
    e.add_field(name="Enough votes", value=c["reached_text"][:1024], inline=False)
    e.add_field(name="Start", value=f"**{c['start_title']}**\n{c['start_text']}"[:1024], inline=False)
    e.add_field(name="Join link", value=f"{c['link_label']}: {c['link_url']}" if c["link_url"] else "None")
    e.add_field(name="Pictures", value=media.summary(guild, PICTURES)[:1024])
    return e


class DeploymentDashboard(AdminView):
    def __init__(self, guild):
        super().__init__(timeout=900)
        c = load(guild)
        kinds = discord.SelectDefaultValueType
        self.channel = discord.ui.ChannelSelect(
            placeholder="Deployment channel", min_values=0, row=0,
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            default_values=[discord.SelectDefaultValue(id=c["channel"], type=kinds.channel)] if c["channel"] else [])
        self.channel.callback = self.pick_channel
        self.role = discord.ui.RoleSelect(
            placeholder="Role to ping", min_values=0, row=1,
            default_values=[discord.SelectDefaultValue(id=c["ping"], type=kinds.role)] if c["ping"] else [])
        self.role.callback = self.pick_role
        self.add_item(self.channel)
        self.add_item(self.role)

    async def refresh(self, i):
        await i.response.edit_message(embed=status(i.guild_id), view=DeploymentDashboard(i.guild_id))

    async def pick_channel(self, i):
        save(i.guild_id, channel=self.channel.values[0].id if self.channel.values else None)
        await self.refresh(i)

    async def pick_role(self, i):
        save(i.guild_id, ping=self.role.values[0].id if self.role.values else None)
        await self.refresh(i)

    async def edit(self, i, title, fields):
        c = load(i.guild_id)

        async def done(i, v):
            # an empty box goes back to the standard value
            save(i.guild_id, **{k: x or DEFAULT[k] for k, x in v.items()})
            await self.refresh(i)
        await i.response.send_modal(TextModal(title, [(k, label, c[k], limit, False)
                                                      for k, label, limit in fields], done))

    @discord.ui.button(label="Vote text", row=2)
    async def vote_text(self, i, button):
        await self.edit(i, "Deployment vote", [
            ("vote_title", "Title", 100), ("vote_text", "Text", 1500), ("vote_button", "Vote: emoji, name, color", 90),
            ("voters_button", "Voters: emoji, name, color", 90), ("reached_text", "Message when enough votes", 1000)])

    @discord.ui.button(label="Start text", row=2)
    async def start_text(self, i, button):
        c = load(i.guild_id)

        async def done(i, v):
            url = v["link_url"]
            if url and not re.fullmatch(r"https://\S+", url):
                return await i.response.send_message("The link must start with https://", ephemeral=True)
            save(i.guild_id, start_title=v["start_title"] or DEFAULT["start_title"],
                 start_text=v["start_text"] or DEFAULT["start_text"],
                 link_label=v["link_label"] or DEFAULT["link_label"], link_url=url)
            await self.refresh(i)
        await i.response.send_modal(TextModal("Deployment start", [
            ("start_title", "Title", c["start_title"], 100, False), ("start_text", "Text", c["start_text"], 1500, False),
            ("link_label", "Link button name", c["link_label"], 80, False),
            ("link_url", "Join link (empty = no button)", c["link_url"], 400, False)], done))

    @discord.ui.button(label="Votes needed", row=2)
    async def needed(self, i, button):
        async def done(i, v):
            if not v["needed"].isdigit() or not 1 <= int(v["needed"]) <= 500:
                return await i.response.send_message("Use a number from 1 to 500.", ephemeral=True)
            save(i.guild_id, needed=int(v["needed"]))
            await self.refresh(i)
        await i.response.send_modal(TextModal("Votes needed", [
            ("needed", "Votes needed", str(load(i.guild_id)["needed"]), 3, True)], done))

    @discord.ui.button(label="Pictures", emoji="🖼️", row=2)
    async def pictures(self, i, button):
        async def done(i):
            await i.edit_original_response(embed=status(i.guild_id), view=DeploymentDashboard(i.guild_id))
        await i.response.send_modal(media.PictureModal(i.guild_id, PICTURES, done))
