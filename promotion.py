"""Weekly promotions: every Friday 20:00 Copenhagen, everyone who reached the quota moves up one rank."""
import json
import time

import discord
from discord.ext import tasks

import duty
import media
from tickets import AdminView, TextModal

DEFAULT = {"on": False, "ranks": [], "channel": None, "handpicked": None, "last_run": 0,
           "title": "📈 Weekly Promotions", "intro": "Congratulations to everyone who reached their quota!",
           "line": "{user}: {old} ➜ {new}", "nobody": "No promotions this week."}
HANDPICKED_NAME = "executive assistant director"
PICTURES = [("promotion_top", "Picture above"), ("promotion_bottom", "Picture below")]
db = config = write_log = None  # set by setup()


def setup(connection, load_settings, log):
    global db, config, write_log
    db, config, write_log = connection, load_settings, log
    db.execute("CREATE TABLE IF NOT EXISTS promotion_config(guild INTEGER PRIMARY KEY, data TEXT)")


def load(guild):
    r = db.execute("SELECT data FROM promotion_config WHERE guild=?", (guild,)).fetchone()
    return {**DEFAULT, **(json.loads(r[0]) if r else {})}


def save(guild, **values):
    with db:
        db.execute("INSERT OR REPLACE INTO promotion_config VALUES(?,?)",
                   (guild, json.dumps({**load(guild), **values})))


def ladder(guild):
    """The promotion ranks, highest first."""
    return [r for r in map(guild.get_role, load(guild.id)["ranks"]) if r]


def handpicked(guild):
    """The first rank that is chosen by hand: the saved one, else the role with the standard name."""
    chosen = load(guild.id)["handpicked"]
    for role in ladder(guild):
        if role.id == chosen if chosen else HANDPICKED_NAME in role.name.lower():
            return role
    return None


def channel_for(guild):
    chosen = guild.get_channel(load(guild.id)["channel"] or 0)
    return chosen or next((c for c in guild.text_channels if "promotions" in c.name.lower()), None)


def problem(guild):
    """Why promotions cannot run, or None."""
    if not ladder(guild):
        return "Set the ranks first with /promotion-ranks."
    if not handpicked(guild):
        return "Choose the handpicked rank (it must be one of the promotion ranks)."
    if not channel_for(guild):
        return "Choose the promotion channel."


def eligible(guild, since, until):
    """[(member, old role, new role)] for everyone who reached the quota between since and until."""
    ranks = ladder(guild)
    stop_at = ranks.index(handpicked(guild))  # nobody is moved to this position or above
    quota = int(duty.load(guild.id)["quota_hours"] * 3600)
    current = {}  # member -> position of their highest rank
    for position, role in enumerate(ranks):
        for member in role.members:
            current.setdefault(member, position)
    result = []
    for member, position in current.items():
        if member.bot or position - 1 <= stop_at:
            continue
        if duty.worked_between(guild.id, member.id, since, until) >= quota:
            result.append((member, ranks[position], ranks[position - 1]))
    return sorted(result, key=lambda p: (ranks.index(p[2]), p[0].display_name.lower()))


def posts(guild, promoted):
    """send() arguments for the announcement, split if it is too long for one message."""
    c = load(guild.id)

    def line(member, old, new):
        text = c["line"]
        for key, value in (("user", member.mention), ("old", old.mention), ("new", new.mention)):
            text = text.replace("{" + key + "}", value)
        return text

    head = f"## {c['title']}" + (f"\n{c['intro']}" if c["intro"] else "")
    pages = [head]
    for text in [line(*p) for p in promoted] or [c["nobody"]]:
        if len(pages[-1]) + len(text) > 3900:
            pages.append(text)
        else:
            pages[-1] += ("\n\n" if pages[-1] == head else "\n") + text
    color = int(config(guild.id)["color"], 16)
    top, bottom = media.pair(guild.id, "promotion")
    result = []
    for number, page in enumerate(pages):
        view, files = media.card(page, color, top if number == 0 else None,
                                 bottom if number == len(pages) - 1 else None)
        # ping the people, never the rank roles
        result.append({"view": view, "files": files,
                       "allowed_mentions": discord.AllowedMentions(everyone=False, roles=False, users=True)})
    return result


async def promote(guild, since, until):
    promoted, failed = [], []
    for member, old, new in eligible(guild, since, until):
        try:
            await member.add_roles(new, reason="Weekly promotion")
        except discord.HTTPException:
            failed.append(f"{member.mention} → {new.name}")
            continue
        try:
            await member.remove_roles(old, reason="Weekly promotion")
        except discord.HTTPException:
            failed.append(f"{member.mention}: remove {old.name} by hand")
        promoted.append((member, old, new))
    for message in posts(guild, promoted):
        await channel_for(guild).send(**message)
    if failed:
        await report(guild, "Move the bot's role above the rank roles.\n" + "\n".join(failed))


async def report(guild, text):
    print("Promotions:", guild.id, text)
    await write_log(guild, discord.Embed(title="⚠️ Weekly promotions", description=text[:4000]))


async def check(guild, now):
    """Run this week's promotions if they are due."""
    c = load(guild.id)
    due = duty.week_start(now)
    if not c["on"] or c["last_run"] >= due:
        return
    save(guild.id, last_run=due)  # saved first, so nobody can be promoted twice
    reason = problem(guild)
    if reason:
        return await report(guild, reason)
    await promote(guild, duty.week_start(due - 1), due)


def start(bot):
    @tasks.loop(minutes=1)
    async def timer():
        for guild in bot.guilds:
            try:
                if bot.intents.members:
                    await check(guild, int(time.time()))
            except Exception as error:  # one server must not stop the timer
                print("Promotions failed:", guild.id, repr(error))

    timer.before_loop(bot.wait_until_ready)
    timer.start()


def status(guild, members_on=True):
    c = load(guild.id)
    first = handpicked(guild)
    channel = channel_for(guild)
    reason = problem(guild)
    e = discord.Embed(title="📈 Weekly promotions", description=(
        "Every Friday at 20:00 Copenhagen time, everyone who reached the quota since last Friday moves up one "
        "promotion rank. Set them in your own order with `/promotion-ranks`, or pick them below (ordered as in "
        "Server Settings). Words for the line: `{user}` `{old}` `{new}`."))
    if reason:
        e.description += f"\n\n⚠️ {reason}"
    if not members_on:
        e.description += "\n\n⚠️ Turn on **Server Members Intent** and restart the bot."
    e.add_field(name="Ranks, top first", value="\n".join(r.mention for r in ladder(guild))[:1024] or "None",
                inline=False)
    e.add_field(name="Status", value="🟢 On" if c["on"] else "🔴 Off")
    e.add_field(name="Channel", value=channel.mention if channel else "Not set")
    e.add_field(name="Handpicked from", value=first.mention if first else "Not set")
    e.add_field(name="Post", value=f"**{c['title']}**\n{c['intro']}\n{c['line']}"[:1024], inline=False)
    e.add_field(name="Empty week", value=c["nobody"][:1024])
    e.add_field(name="Pictures", value=media.summary(guild.id, PICTURES))
    return e


class PromotionDashboard(AdminView):
    def __init__(self, guild, members_on=True):
        super().__init__(timeout=900)
        self.members_on = members_on
        self.ranks = discord.ui.RoleSelect(placeholder="Promotion ranks", max_values=25, row=0)
        self.ranks.callback = self.pick_ranks
        self.add_item(self.ranks)
        self.channel = discord.ui.ChannelSelect(placeholder="Promotion channel", row=2,
                                                channel_types=[discord.ChannelType.text, discord.ChannelType.news])
        self.channel.callback = self.pick_channel
        self.rank = discord.ui.RoleSelect(placeholder="Handpicked from this rank and up", row=1)
        self.rank.callback = self.pick_rank
        self.add_item(self.channel)
        self.add_item(self.rank)
        self.toggle.label = "Turn off" if load(guild)["on"] else "Turn on"

    def overview(self, guild):
        return {"embed": status(guild, self.members_on), "view": PromotionDashboard(guild.id, self.members_on)}

    async def pick_ranks(self, i):
        save(i.guild_id, ranks=[r.id for r in sorted(self.ranks.values, reverse=True)])
        await i.response.edit_message(**self.overview(i.guild))

    async def pick_channel(self, i):
        save(i.guild_id, channel=self.channel.values[0].id)
        await i.response.edit_message(**self.overview(i.guild))

    async def pick_rank(self, i):
        role = self.rank.values[0]
        if role.id not in load(i.guild_id)["ranks"]:
            return await i.response.send_message("Pick one of the promotion ranks.", ephemeral=True)
        save(i.guild_id, handpicked=role.id)
        await i.response.edit_message(**self.overview(i.guild))

    @discord.ui.button(label="Turn on", style=discord.ButtonStyle.success, row=3)
    async def toggle(self, i, button):
        c = load(i.guild_id)
        if not c["on"]:
            reason = problem(i.guild)
            if reason:
                return await i.response.send_message(reason, ephemeral=True)
            # start with the next Friday, not the one that already passed
            save(i.guild_id, on=True, last_run=duty.week_start(int(time.time())))
        else:
            save(i.guild_id, on=False)
        await i.response.edit_message(**self.overview(i.guild))

    @discord.ui.button(label="Edit text", row=3)
    async def text(self, i, button):
        c = load(i.guild_id)

        async def done(i, v):
            save(i.guild_id, title=v["title"] or DEFAULT["title"], intro=v["intro"],
                 line=v["line"] or DEFAULT["line"], nobody=v["nobody"] or DEFAULT["nobody"])
            await i.response.edit_message(**self.overview(i.guild))
        await i.response.send_modal(TextModal("Promotion post", [
            ("title", "Title", c["title"], 100, False), ("intro", "Text under the title", c["intro"], 1000, False),
            ("line", "Line per person: {user} {old} {new}", c["line"], 200, False),
            ("nobody", "Text when nobody is promoted", c["nobody"], 500, False)], done))

    @discord.ui.button(label="Pictures", emoji="🖼️", row=3)
    async def pictures(self, i, button):
        async def done(i):
            await i.edit_original_response(**self.overview(i.guild))
        await i.response.send_modal(media.PictureModal(i.guild_id, PICTURES, done))

    @discord.ui.button(label="Preview", row=3)
    async def preview(self, i, button):
        reason = problem(i.guild)
        if reason:
            return await i.response.send_message(reason, ephemeral=True)
        await i.response.defer(ephemeral=True)
        now = int(time.time())
        for message in posts(i.guild, eligible(i.guild, duty.week_start(now), now)):
            message["allowed_mentions"] = discord.AllowedMentions.none()  # a preview pings nobody
            await i.followup.send(**message, ephemeral=True)
