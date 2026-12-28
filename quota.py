"""/quota-dm: send a DM to every agent who has not reached the shift quota."""
import time
from datetime import datetime, timezone

import discord

import duty
import media
import texts

NOBODY = discord.AllowedMentions.none()
db = config = None  # set by setup()


def setup(connection, load_settings):
    global db, config
    db, config = connection, load_settings


def on_leave(guild, now):
    """Members with an approved LOA that covers today."""
    today = datetime.fromtimestamp(now, timezone.utc).date()
    away = set()
    for row in db.execute("SELECT user, date_from, date_to FROM loa WHERE guild=? AND status='Approved'", (guild,)):
        start, end = (datetime.strptime(row[k], "%d-%m-%Y").date() for k in ("date_from", "date_to"))
        if start <= today <= end:
            away.add(row["user"])
    return away


def behind(guild, role, now):
    """[(member, seconds worked)] for agents under the quota, and how many were skipped for LOA."""
    quota = int(duty.load(guild.id)["quota_hours"] * 3600)
    away = on_leave(guild.id, now)
    result, skipped = [], 0
    for member in role.members:
        if member.bot:
            continue
        total = duty.total_worked(guild.id, member.id, now)
        if total >= quota:
            continue
        if member.id in away:
            skipped += 1
        else:
            result.append((member, total))
    return sorted(result, key=lambda pair: pair[1]), skipped


def dm(guild, member, total, pictures):
    """Arguments for member.send()."""
    c = duty.load(guild.id)
    quota = int(c["quota_hours"] * 3600)
    values = {"user": member.mention, "server": guild.name, "worked": duty.duration(total),
              "quota": duty.duration(quota), "period": c["quota_period"],
              "remaining": duty.duration((quota - total + 59) // 60 * 60)}
    title = texts.title(guild.id, "shift.quota_dm", **values)[:256]
    text = texts.get(guild.id, "shift.quota_dm", **values)[:3500]
    color = int(config(guild.id)["color"], 16)
    if any(pictures):
        view, files = media.card(f"## {title}\n{text}", color, *pictures)
        return {"view": view, "files": files}
    return {"embed": discord.Embed(title=title, description=text, color=color)}


class Confirm(discord.ui.View):
    """Nothing is sent until the person who ran the command presses Send."""

    def __init__(self, owner, role, pictures):
        super().__init__(timeout=300)
        self.owner, self.role, self.pictures, self.used = owner, role, pictures, False

    async def interaction_check(self, i):
        return i.user.id == self.owner

    @discord.ui.button(label="Send", style=discord.ButtonStyle.success)
    async def send(self, i, button):
        if self.used:
            return await i.response.defer()
        self.used = True
        self.stop()
        await i.response.edit_message(content="Sending…", embed=None, view=None)
        members, _ = behind(i.guild, self.role, int(time.time()))  # someone may have caught up
        failed = []
        for member, total in members:
            try:
                await member.send(**dm(i.guild, member, total, self.pictures))
            except discord.HTTPException:
                failed.append(member.mention)
        report = f"Sent {len(members) - len(failed)} of {len(members)} DMs."
        if failed:
            report += "\nCould not DM (their DMs are closed): " + " ".join(failed)
        await i.followup.send(report[:2000], ephemeral=True, allowed_mentions=NOBODY)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, i, button):
        self.used = True
        self.stop()
        await i.response.edit_message(content="Cancelled. Nothing was sent.", embed=None, view=None)


async def run(i, pictures):
    """The command, after the interaction has been deferred."""
    role = i.guild.get_role(config(i.guild_id)["agent_role"] or 0)
    if not i.client.intents.members:
        return await i.followup.send("Turn on Server Members Intent in the Developer Portal and restart the bot.",
                                     ephemeral=True)
    if not role:
        return await i.followup.send("Choose an Agent role first: /dashboard → Features & roles.", ephemeral=True)
    members, skipped = behind(i.guild, role, int(time.time()))
    note = f"\n{skipped} on approved LOA will not be messaged." if skipped else ""
    if not members:
        return await i.followup.send("Nobody needs a reminder." + note, ephemeral=True)
    lines = [f"{m.mention}: {duty.duration(total)}" for m, total in members[:40]]
    if len(members) > 40:
        lines.append(f"+{len(members) - 40} more")
    preview = dm(i.guild, members[0][0], members[0][1], (None, None))["embed"]
    await i.followup.send(f"**{len(members)} under quota:**\n" + "\n".join(lines) + note + "\n\nPreview of the DM:",
                          embed=preview, view=Confirm(i.user.id, role, pictures), ephemeral=True,
                          allowed_mentions=NOBODY)
