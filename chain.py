"""Chain of command: one message listing each rank and who holds it, kept up to date."""
import asyncio
import json

import discord

import media
from tickets import AdminView, TextModal

DEFAULT = {"roles": [], "title": "🏛️ Chain of Command", "intro": "", "vacant": "*Vacant*",
           "channel": None, "message": None}
PICTURES = [("chain_top", "Picture above"), ("chain_bottom", "Picture below")]
NOBODY = discord.AllowedMentions.none()  # listing someone must never ping them
db = config = None  # set by setup()
waiting = {}  # guild -> pending update task


def setup(connection, load_settings):
    global db, config
    db, config = connection, load_settings
    db.execute("CREATE TABLE IF NOT EXISTS chain_config(guild INTEGER PRIMARY KEY, data TEXT)")


def load(guild):
    r = db.execute("SELECT data FROM chain_config WHERE guild=?", (guild,)).fetchone()
    return {**DEFAULT, **(json.loads(r[0]) if r else {})}


def save(guild, **values):
    with db:
        db.execute("INSERT OR REPLACE INTO chain_config VALUES(?,?)",
                   (guild, json.dumps({**load(guild), **values})))


def message(guild):
    """(view, files) of the message. Ranks are listed in the saved order, top rank first."""
    c = load(guild.id)
    parts = [f"## {c['title']}"] + ([c["intro"]] if c["intro"] else [])
    roles = [r for r in map(guild.get_role, c["roles"]) if r]
    for role in roles:
        members = sorted(role.members, key=lambda m: m.display_name.lower())
        lines = [m.mention for m in members[:20]] or [c["vacant"]]
        if len(members) > 20:
            lines.append(f"+{len(members) - 20} more")
        parts.append("\n".join([f"**{role.mention}**"] + lines))
    color = int(config(guild.id)["color"], 16)
    text = "\n\n".join(parts)
    if len(text) > 4000:  # Discord's limit for one message
        text = text[:3990].rsplit("\n", 1)[0] + "\n…"
    return media.card(text, color, *media.pair(guild.id, "chain"))


async def update(guild):
    """Edit the posted message, if there is one."""
    c = load(guild.id)
    channel = guild.get_channel(c["channel"] or 0)
    if not channel or not c["message"]:
        return
    view, files = message(guild)
    try:
        await channel.get_partial_message(c["message"]).edit(view=view, attachments=files, allowed_mentions=NOBODY)
    except discord.NotFound:
        save(guild.id, message=None)  # someone deleted it
    except discord.HTTPException as error:
        print("Chain of command update failed:", error)


def schedule(guild, delay=10):
    """Update soon; several changes in a row become one edit."""
    if guild.id in waiting:
        return

    async def later():
        await asyncio.sleep(delay)
        waiting.pop(guild.id, None)
        await update(guild)
    waiting[guild.id] = asyncio.create_task(later())


def member_changed(before, after):
    ranks = set(load(after.guild.id)["roles"])
    old, new = {r.id for r in before.roles}, {r.id for r in after.roles}
    renamed = before.display_name != after.display_name and new & ranks
    if (old ^ new) & ranks or renamed:
        schedule(after.guild)


def member_left(member):
    if {r.id for r in member.roles} & set(load(member.guild.id)["roles"]):
        schedule(member.guild)


def status(guild, members_on=True):
    c = load(guild)
    e = discord.Embed(title="🏛️ Chain of command", description=(
        "Use `/chain-of-command` to set the ranks in your own order. Or pick them below (ordered as in Server "
        "Settings) and press **Post here**. The message updates itself when someone's rank changes."))
    if not members_on:
        e.description += "\n\n⚠️ Turn on **Server Members Intent** and restart the bot, or members are not listed."
    e.add_field(name="Ranks, top first", value="\n".join(f"<@&{r}>" for r in c["roles"]) or "None")
    e.add_field(name="Title", value=c["title"], inline=False)
    e.add_field(name="Text under the title", value=c["intro"][:1024] or "None", inline=False)
    e.add_field(name="Empty rank shows", value=c["vacant"])
    e.add_field(name="Pictures", value=media.summary(guild, PICTURES))
    return e


class ChainDashboard(AdminView):
    def __init__(self, guild, members_on=True):
        super().__init__(timeout=900)
        self.members_on = members_on
        self.roles = discord.ui.RoleSelect(
            placeholder="Rank roles", min_values=0, max_values=25, row=0,
            default_values=[discord.SelectDefaultValue(id=r, type=discord.SelectDefaultValueType.role)
                            for r in load(guild)["roles"]])
        self.roles.callback = self.pick_roles
        self.add_item(self.roles)

    def overview(self, guild):
        return {"embed": status(guild, self.members_on), "view": ChainDashboard(guild, self.members_on)}

    async def pick_roles(self, i):
        # the menu cannot keep an order, so it uses Server Settings; /chain-of-command sets any order
        save(i.guild_id, roles=[r.id for r in sorted(self.roles.values, reverse=True)])
        await i.response.edit_message(**self.overview(i.guild_id))
        schedule(i.guild, 1)

    @discord.ui.button(label="Edit text", row=1)
    async def text(self, i, button):
        c = load(i.guild_id)

        async def done(i, v):
            save(i.guild_id, title=v["title"] or DEFAULT["title"], intro=v["intro"],
                 vacant=v["vacant"] or DEFAULT["vacant"])
            await i.response.edit_message(**self.overview(i.guild_id))
            schedule(i.guild, 1)
        await i.response.send_modal(TextModal("Chain of command", [
            ("title", "Title", c["title"], 100, False), ("intro", "Text under the title", c["intro"], 1000, False),
            ("vacant", "Shown when nobody has the rank", c["vacant"], 100, False)], done))

    @discord.ui.button(label="Pictures", emoji="🖼️", row=1)
    async def pictures(self, i, button):
        async def done(i):
            await i.edit_original_response(**self.overview(i.guild_id))
            schedule(i.guild, 1)
        await i.response.send_modal(media.PictureModal(i.guild_id, PICTURES, done))

    @discord.ui.button(label="Post here", style=discord.ButtonStyle.success, row=1)
    async def post(self, i, button):
        if not load(i.guild_id)["roles"]:
            return await i.response.send_message("Choose the rank roles first.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        await post(i)


async def post(i):
    """Send the message in this channel and keep it updated. The interaction must be deferred."""
    view, files = message(i.guild)
    try:
        sent = await i.channel.send(view=view, files=files, allowed_mentions=NOBODY)
    except discord.HTTPException:
        return await i.followup.send("Could not send. Check the bot's access to this channel.", ephemeral=True)
    save(i.guild_id, channel=i.channel.id, message=sent.id)
    await i.followup.send("Chain of command posted.", ephemeral=True)
