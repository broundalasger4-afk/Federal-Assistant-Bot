"""Shift start/end messages and the on-duty role, set up in /dashboard."""
import json

import discord

import media
from tickets import AdminView, TextModal

DEFAULT = {"role": None,
           "start_title": "🟢 Shift started", "start_text": "{user}{callsign} went on duty {time}",
           "end_title": "🔴 Shift ended", "end_text": "{user} was on duty for **{duration}**"}
PICTURES = [("shift_start_top", "Shift start: picture above"), ("shift_start_bottom", "Shift start: picture below"),
            ("shift_end_top", "Shift end: picture above"), ("shift_end_bottom", "Shift end: picture below")]
db = None


def setup(connection):
    global db
    db = connection
    db.execute("CREATE TABLE IF NOT EXISTS shift_config(guild INTEGER PRIMARY KEY, data TEXT)")


def load(guild):
    r = db.execute("SELECT data FROM shift_config WHERE guild=?", (guild,)).fetchone()
    return {**DEFAULT, **(json.loads(r[0]) if r else {})}


def save(guild, c):
    with db:
        db.execute("INSERT OR REPLACE INTO shift_config VALUES(?,?)", (guild, json.dumps(c)))


def fill(template, values):
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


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
        return f"I could not change the {role.name} role. An admin must move the bot's role above it."


def status(guild):
    c = load(guild)
    e = discord.Embed(title="🕒 Shift messages",
                      description="You can use `{user}`, `{callsign}`, `{time}` and, when a shift ends, `{duration}`.")
    e.add_field(name="On-duty role", value=f"<@&{c['role']}>" if c["role"] else "Not set", inline=False)
    for kind, name in (("start", "When a shift starts"), ("end", "When a shift ends")):
        e.add_field(name=name, value=f"**{c[kind + '_title']}**\n{c[kind + '_text']}"[:1024], inline=False)
    e.add_field(name="Pictures", value=media.summary(guild, PICTURES), inline=False)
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
        save(i.guild_id, {**load(i.guild_id), "role": role.id if role else None})
        await self.refresh(i)

    @discord.ui.button(label="Edit text", row=1)
    async def text(self, i, button):
        c = load(i.guild_id)

        async def done(i, v):
            # an empty box goes back to the standard text
            save(i.guild_id, {**load(i.guild_id), **{k: x or DEFAULT[k] for k, x in v.items()}})
            await self.refresh(i)
        await i.response.send_modal(TextModal("Shift messages", [
            ("start_title", "Start: title", c["start_title"], 100, False),
            ("start_text", "Start: message", c["start_text"], 1000, False),
            ("end_title", "End: title", c["end_title"], 100, False),
            ("end_text", "End: message", c["end_text"], 1000, False)], done))

    @discord.ui.button(label="Pictures", emoji="🖼️", row=1)
    async def pictures(self, i, button):
        async def done(i):
            await i.edit_original_response(embed=status(i.guild_id), view=ShiftDashboard(i.guild_id))
        await i.response.send_modal(media.PictureModal(i.guild_id, PICTURES, done))
