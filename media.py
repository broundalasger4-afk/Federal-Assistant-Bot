"""Pictures above and below a message: upload, storage and the card that shows them."""
import io

import discord

TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
MAX_BYTES = 5 * 1024 * 1024  # two pictures must fit in Discord's upload limit
db = None


def setup(connection):
    global db
    db = connection
    db.execute("CREATE TABLE IF NOT EXISTS pictures(guild INT, slot TEXT, name TEXT, data BLOB, "
               "PRIMARY KEY(guild, slot))")


async def read(attachment):
    """(extension, bytes) of an uploaded picture, or None if nothing was uploaded."""
    if attachment is None:
        return None
    kind = (attachment.content_type or "").split(";")[0]
    if kind not in TYPES or attachment.size > MAX_BYTES:
        raise ValueError("Pictures must be PNG, JPG, GIF or WEBP, max 5 MB.")
    return TYPES[kind], await attachment.read()


def load(guild, slot):
    r = db.execute("SELECT name, data FROM pictures WHERE guild=? AND slot=?", (guild, slot)).fetchone()
    return (r[0], r[1]) if r else None


def pair(guild, prefix):
    return load(guild, f"{prefix}_top"), load(guild, f"{prefix}_bottom")


def card(text, color, top=None, bottom=None, controls=()):
    """A framed message: picture, text, buttons/menu, picture. Returns (view, files)."""
    view = discord.ui.LayoutView(timeout=None)
    box = discord.ui.Container(accent_color=color)
    files = []

    def picture(position, saved):
        name = f"{position}.{saved[0]}"
        files.append(discord.File(io.BytesIO(saved[1]), filename=name))
        box.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{name}")))

    if top:
        picture("top", top)
        box.add_item(discord.ui.Separator())
    box.add_item(discord.ui.TextDisplay(text))
    buttons = []
    for item in controls:
        if item.type is discord.ComponentType.button:
            buttons.append(item)
        else:
            box.add_item(discord.ui.ActionRow(item))
    for start in range(0, len(buttons), 5):
        box.add_item(discord.ui.ActionRow(*buttons[start:start + 5]))
    if bottom:
        box.add_item(discord.ui.Separator())
        picture("bottom", bottom)
    view.add_item(box)
    return view, files


def summary(guild, slots):
    return ", ".join(label for slot, label in slots if load(guild, slot)) or "none"


class PictureModal(discord.ui.Modal):
    def __init__(self, guild, slots, done):
        super().__init__(title="Pictures")
        self.done, self.uploads, self.remove = done, {}, None
        for slot, label in slots:
            upload = discord.ui.FileUpload(required=False, max_values=1)
            self.uploads[slot] = upload
            self.add_item(discord.ui.Label(text=label, component=upload))
        saved = [discord.SelectOption(label=label, value=slot) for slot, label in slots if load(guild, slot)]
        if saved:
            self.remove = discord.ui.Select(required=False, min_values=0, max_values=len(saved), options=saved)
            self.add_item(discord.ui.Label(text="Remove saved pictures", component=self.remove))

    async def on_submit(self, i):
        await i.response.defer()  # downloading can take longer than Discord waits
        try:
            new = {slot: await read(u.values[0]) for slot, u in self.uploads.items() if u.values}
        except ValueError as error:
            return await i.followup.send(str(error), ephemeral=True)
        with db:
            for slot in self.remove.values if self.remove else []:
                db.execute("DELETE FROM pictures WHERE guild=? AND slot=?", (i.guild_id, slot))
            for slot, (name, data) in new.items():
                db.execute("INSERT OR REPLACE INTO pictures VALUES(?,?,?,?)", (i.guild_id, slot, name, data))
        await self.done(i)
