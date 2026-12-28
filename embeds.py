"""/embed: build a message with text, pictures and buttons or a dropdown that each reply with their own message."""
import json
import re

import discord

import media
from tickets import STYLES, TextModal

db = make_embed = None  # set by setup()
MAX_ITEMS = 10


def setup(connection, embed_maker):
    global db, make_embed
    db, make_embed = connection, embed_maker
    db.execute("CREATE TABLE IF NOT EXISTS embeds(id INTEGER PRIMARY KEY, guild INT, data TEXT)")


def create(guild, data):
    with db:
        return db.execute("INSERT INTO embeds(guild,data) VALUES(?,?)", (guild, json.dumps(data))).lastrowid


def load(guild, nr):
    r = db.execute("SELECT data FROM embeds WHERE id=? AND guild=?", (nr, guild)).fetchone()
    return json.loads(r[0]) if r else None


def save(nr, data):
    with db:
        db.execute("UPDATE embeds SET data=? WHERE id=?", (json.dumps(data), nr))


def save_picture(guild, slot, picture):
    with db:
        db.execute("INSERT OR REPLACE INTO pictures VALUES(?,?,?,?)", (guild, slot, *picture))


async def reply(i, nr, key):
    data = load(i.guild_id, nr)
    item = next((x for x in data["items"] if x["id"] == key), None) if data else None
    if not item:
        return await i.response.send_message("This option is no longer available.", ephemeral=True)
    await i.response.send_message(item["reply"] or item["link"] or item["label"], ephemeral=True,
                                  allowed_mentions=discord.AllowedMentions.none())


class ItemButton(discord.ui.DynamicItem[discord.ui.Button], template=r"em:(?P<nr>\d+):(?P<key>\d+)"):
    def __init__(self, nr, key, item=None):
        o = item or {}
        self.nr, self.key = nr, key
        super().__init__(discord.ui.Button(label=o.get("label", "Button"), emoji=o.get("emoji") or None,
                                           style=STYLES[o.get("style", "blue")], custom_id=f"em:{nr}:{key}"))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(int(match["nr"]), int(match["key"]))

    async def callback(self, i):
        await reply(i, self.nr, self.key)


class ItemSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"em:(?P<nr>\d+):select"):
    def __init__(self, nr, data=None, item=None):
        self.nr = nr
        super().__init__(item or discord.ui.Select(
            custom_id=f"em:{nr}:select", placeholder=data["placeholder"],
            options=[discord.SelectOption(label=o["label"], value=str(o["id"]), emoji=o["emoji"] or None)
                     for o in data["items"]]))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(int(match["nr"]), item=item)

    async def callback(self, i):
        await reply(i, self.nr, int(self.item.values[0]))


def controls(nr, data):
    if not data["items"]:
        return []
    if data["mode"] == "dropdown":
        return [ItemSelect(nr, data)]
    return [discord.ui.Button(label=o["label"], emoji=o["emoji"] or None, url=o["link"]) if o["link"]
            else ItemButton(nr, o["id"], o) for o in data["items"]]


def message(guild, nr):
    """Arguments for send()."""
    data = load(guild, nr)
    e = make_embed(data["title"], data["text"])
    if data["color"]:
        e.color = int(data["color"], 16)
    top, bottom = media.pair(guild, f"embed{nr}")
    if top or bottom:
        text = f"## {e.title}\n{e.description}\n-# {e.footer.text}"
        view, files = media.card(text[:4000], e.color, top, bottom, controls(nr, data))
        return {"view": view, "files": files, "allowed_mentions": discord.AllowedMentions.none()}
    if not data["items"]:
        return {"embed": e}
    view = discord.ui.View(timeout=None)
    for item in controls(nr, data):
        view.add_item(item)
    return {"embed": e, "view": view}


class Builder(discord.ui.View):
    """Private editor shown after /embed, until the message is sent."""

    def __init__(self, guild, nr, channel):
        super().__init__(timeout=900)
        self.nr, self.channel = nr, channel
        data = load(guild, nr)
        if data["items"]:
            pick = discord.ui.Select(placeholder="Edit or delete a button / option", row=0, options=[
                discord.SelectOption(label=o["label"], value=str(o["id"])) for o in data["items"]])
            pick.callback = lambda i: self.edit_item(i, int(pick.values[0]))
            self.add_item(pick)

    def overview(self, guild):
        data = load(guild, self.nr)
        e = discord.Embed(title=data["title"], description=data["text"][:3500],
                          color=int(data["color"], 16) if data["color"] else None)
        names = ", ".join(o["label"] for o in data["items"]) or "none yet"
        e.add_field(name=f"Shown as {data['mode']}", value=names[:1024])
        return {"content": f"Not sent yet. It will go to {self.channel.mention}.", "embed": e,
                "view": Builder(guild, self.nr, self.channel)}

    async def refresh(self, i):
        await i.response.edit_message(**self.overview(i.guild_id))

    async def edit_item(self, i, key):
        data = load(i.guild_id, self.nr)
        o = next((x for x in data["items"] if x["id"] == key), {})

        async def done(i, v):
            data = load(i.guild_id, self.nr)
            old = next((x for x in data["items"] if x["id"] == key), None)
            if not v["label"]:
                data["items"] = [x for x in data["items"] if x["id"] != key]
            else:
                if v["link"] and not re.match(r"https://\S+$", v["link"]):
                    return await i.response.send_message("A link must start with https://", ephemeral=True)
                v["style"] = v["style"].lower() if v["style"].lower() in STYLES else "blue"
                if old:
                    old.update(v)
                elif len(data["items"]) < MAX_ITEMS:
                    data["items"].append({"id": data["next"], **v})
                    data["next"] += 1
                else:
                    return await i.response.send_message("Maximum 10.", ephemeral=True)
            save(self.nr, data)
            await self.refresh(i)
        await i.response.send_modal(TextModal("Button or option", [
            ("label", "Name (leave empty to delete)", o.get("label", ""), 80, False),
            ("emoji", "Emoji", o.get("emoji", ""), 60, False),
            ("style", "Button color: blue, grey, green, red", o.get("style", "blue"), 5, False),
            ("reply", "Message it replies with", o.get("reply", ""), 2000, False),
            ("link", "Or open a link (buttons only)", o.get("link", ""), 100, False)], done))

    @discord.ui.button(label="Add button / option", emoji="➕", row=1)
    async def add(self, i, button):
        await self.edit_item(i, 0)

    @discord.ui.button(label="Buttons / Dropdown", row=1)
    async def mode(self, i, button):
        data = load(i.guild_id, self.nr)
        data["mode"] = "dropdown" if data["mode"] == "buttons" else "buttons"
        save(self.nr, data)
        await self.refresh(i)

    @discord.ui.button(label="Dropdown text", row=1)
    async def placeholder(self, i, button):
        async def done(i, v):
            data = load(i.guild_id, self.nr)
            data["placeholder"] = v["placeholder"] or "Make a selection"
            save(self.nr, data)
            await self.refresh(i)
        await i.response.send_modal(TextModal("Dropdown", [
            ("placeholder", "Text shown in the dropdown", load(i.guild_id, self.nr)["placeholder"], 100, False)], done))

    @discord.ui.button(label="Preview", row=2)
    async def preview(self, i, button):
        await i.response.defer(ephemeral=True)
        try:
            await i.followup.send(**message(i.guild_id, self.nr), ephemeral=True)
        except discord.HTTPException:
            await i.followup.send("Could not show it. Check the emojis.", ephemeral=True)

    @discord.ui.button(label="Send", style=discord.ButtonStyle.success, row=2)
    async def send(self, i, button):
        await i.response.defer()
        try:
            await self.channel.send(**message(i.guild_id, self.nr))
        except discord.HTTPException:
            return await i.followup.send("Could not send. Check the emojis and the bot's access to the channel.",
                                         ephemeral=True)
        await i.edit_original_response(content=f"Sent in {self.channel.mention}", embed=None, view=None)
