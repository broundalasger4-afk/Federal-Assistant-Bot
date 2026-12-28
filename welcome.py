"""Roles and a welcome message for everyone who joins, set up in /dashboard."""
import json

import discord

import media
from tickets import AdminView, TextModal

DEFAULT = {"roles": [], "channel": None, "title": "👋 Welcome to {server}",
           "text": "Welcome {user}! You are member number {count}."}
PICTURES = [("welcome_top", "Picture above"), ("welcome_bottom", "Picture below")]
db = make_embed = config = None  # set by setup()


def setup(connection, embed_maker, load_settings):
    global db, make_embed, config
    db, make_embed, config = connection, embed_maker, load_settings
    db.execute("CREATE TABLE IF NOT EXISTS welcome_config(guild INTEGER PRIMARY KEY, data TEXT)")


def load(guild):
    r = db.execute("SELECT data FROM welcome_config WHERE guild=?", (guild,)).fetchone()
    return {**DEFAULT, **(json.loads(r[0]) if r else {})}


def save(guild, **values):
    with db:
        db.execute("INSERT OR REPLACE INTO welcome_config VALUES(?,?)",
                   (guild, json.dumps({**load(guild), **values})))


async def send(member):
    """Post the welcome message. Returns False if no channel is chosen."""
    c = load(member.guild.id)
    channel = member.guild.get_channel(c["channel"] or 0)
    if not channel:
        return False

    def fill(template):
        for key, value in (("user", member.mention), ("name", member.display_name),
                           ("server", member.guild.name), ("count", str(member.guild.member_count))):
            template = template.replace("{" + key + "}", value)
        return template

    config(member.guild.id)  # loads the server's color and footer
    e = make_embed(fill(c["title"])[:256], fill(c["text"]))
    ping = discord.AllowedMentions(everyone=False, roles=False, users=[member])
    top, bottom = media.pair(member.guild.id, "welcome")
    if top or bottom:
        text = f"{member.mention}\n## {e.title}\n{e.description}\n-# {e.footer.text}"
        view, files = media.card(text[:4000], e.color, top, bottom)
        await channel.send(view=view, files=files, allowed_mentions=ping)
    else:
        await channel.send(member.mention, embed=e, allowed_mentions=ping)
    return True


async def joined(member):
    if member.bot:
        return
    # one at a time, so a role the bot can't give doesn't block the others
    for role_id in load(member.guild.id)["roles"]:
        role = member.guild.get_role(role_id)
        if role:
            try:
                await member.add_roles(role, reason="Joined the server")
            except discord.HTTPException as error:
                print(f"Join role {role.name} failed:", error)
    try:
        await send(member)
    except discord.HTTPException as error:
        print("Welcome message failed:", error)


def status(guild, members_on=True):
    c = load(guild)
    e = discord.Embed(title="👋 Join roles and welcome",
                      description="Words you can use: `{user}` `{name}` `{server}` `{count}`.")
    if not members_on:
        e.description += ("\n\n⚠️ **Not working yet.** Turn on **Server Members Intent** in the Discord Developer "
                          "Portal (your app → Bot), then restart the bot.")
    e.add_field(name="Roles for new members", value=" ".join(f"<@&{r}>" for r in c["roles"]) or "None")
    e.add_field(name="Welcome channel", value=f"<#{c['channel']}>" if c["channel"] else "Not set")
    e.add_field(name="Message", value=f"**{c['title']}**\n{c['text']}"[:1024], inline=False)
    e.add_field(name="Pictures", value=media.summary(guild, PICTURES), inline=False)
    return e


class WelcomeDashboard(AdminView):
    def __init__(self, guild, members_on=True):
        super().__init__(timeout=900)
        self.members_on = members_on
        c = load(guild)
        kinds = discord.SelectDefaultValueType
        self.roles = discord.ui.RoleSelect(
            placeholder="Roles for new members", min_values=0, max_values=10, row=0,
            default_values=[discord.SelectDefaultValue(id=r, type=kinds.role) for r in c["roles"]])
        self.roles.callback = self.pick_roles
        self.channel = discord.ui.ChannelSelect(
            placeholder="Welcome channel", min_values=0, row=1, channel_types=[discord.ChannelType.text],
            default_values=[discord.SelectDefaultValue(id=c["channel"], type=kinds.channel)] if c["channel"] else [])
        self.channel.callback = self.pick_channel
        self.add_item(self.roles)
        self.add_item(self.channel)

    async def refresh(self, i):
        await i.response.edit_message(embed=status(i.guild_id, self.members_on),
                                      view=WelcomeDashboard(i.guild_id, self.members_on))

    async def pick_roles(self, i):
        if not all(r.is_assignable() for r in self.roles.values):
            return await i.response.send_message(
                "I can't give one of those roles. Pick normal roles that are below the bot's role.", ephemeral=True)
        save(i.guild_id, roles=[r.id for r in self.roles.values])
        await self.refresh(i)

    async def pick_channel(self, i):
        save(i.guild_id, channel=self.channel.values[0].id if self.channel.values else None)
        await self.refresh(i)

    @discord.ui.button(label="Edit message", row=2)
    async def text(self, i, button):
        c = load(i.guild_id)

        async def done(i, v):
            save(i.guild_id, **{k: x or DEFAULT[k] for k, x in v.items()})
            await self.refresh(i)
        await i.response.send_modal(TextModal("Welcome message", [
            ("title", "Title", c["title"], 100, False), ("text", "Message", c["text"], 2000, False)], done))

    @discord.ui.button(label="Pictures", emoji="🖼️", row=2)
    async def pictures(self, i, button):
        async def done(i):
            await i.edit_original_response(embed=status(i.guild_id, self.members_on),
                                           view=WelcomeDashboard(i.guild_id, self.members_on))
        await i.response.send_modal(media.PictureModal(i.guild_id, PICTURES, done))

    @discord.ui.button(label="Test with me", row=2)
    async def test(self, i, button):
        await i.response.defer(ephemeral=True)
        try:
            sent = await send(i.user)
        except discord.HTTPException:
            return await i.followup.send("Could not send. Check the bot's access to the channel.", ephemeral=True)
        await i.followup.send("Test message sent (roles are not changed)." if sent
                              else "Choose a welcome channel first.", ephemeral=True)
