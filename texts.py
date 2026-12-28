"""Every reply the bot sends, editable per server under /dashboard -> Messages."""
import re

import discord

# category -> key -> (name shown in the dashboard, standard title or None, standard text)
CATALOG = {
    "Shifts": {
        "shift.quota_reached": ("Quota reached", None, "✅ Quota reached"),
        "shift.not_yours": ("Cannot use this panel", None, "You cannot use this shift panel."),
        "shift.role_failed": ("Role could not be changed", None,
                              "I could not change the {role} role. An admin must move the bot's role above it."),
        "shift.active": ("/shift active", "Agents on duty", "{list}"),
        "shift.active_line": ("/shift active: one agent", None, "{user}{callsign} since {since}{break}"),
        "shift.active_break": ("/shift active: break marker", None, " (on break)"),
        "shift.active_none": ("Nobody on duty", None, "Nobody is on duty."),
        "shift.top": ("Leaderboard", "🏆 Top 10 shift time", "{list}"),
        "shift.top_line": ("Leaderboard: one agent", None, "**{place}.** {user}: {time}"),
        "shift.top_none": ("Leaderboard is empty", None, "No shifts yet."),
        "shift.quota_dm": ("/quota-dm: DM to agents", "⏰ Shift quota reminder",
                           "Hi {user}, you have **{worked}** of **{quota}** this {period} in {server}. "
                           "You still need **{remaining}**."),
    },
    "Warrants": {
        "warrant.embed": ("Warrant title and text", "🚨 Warrant #{number}: {suspect}", ""),
        "warrant.charge": ("Heading: charge", None, "Charge"),
        "warrant.details": ("Heading: details", None, "Details"),
        "warrant.priority": ("Heading: priority", None, "Priority"),
        "warrant.status": ("Heading: status", None, "Status"),
        "warrant.issued": ("Heading: issued by", None, "Issued by"),
        "warrant.active": ("Status: active", None, "Active"),
        "warrant.closed_by": ("Status: closed", None, "Closed by {user}"),
        "warrant.not_found": ("Warrant not found", None, "Warrant not found."),
        "warrant.list": ("Warrant list", "Active warrants", "{list}"),
        "warrant.list_line": ("Warrant list: one line", None, "**#{number}** {suspect}: {charge} ({priority})"),
        "warrant.list_none": ("Warrant list is empty", None, "None found."),
        "warrant.list_more": ("Warrant list: too long", None, "…and {count} more. Use search."),
        "warrant.close_ok": ("Warrant closed", None, "✅ Warrant #{number} is now closed."),
        "warrant.close_none": ("Nothing to close", None, "No active warrant with that number."),
    },
    "LOA": {
        "loa.request": ("Request posted to staff", "📅 LOA request #{number}",
                        "{user}\n**From:** {from}\n**To:** {to}\n**Reason:** {reason}"),
        "loa.approve": ("Button: approve", None, "Approve"),
        "loa.deny": ("Button: deny", None, "Deny"),
        "loa.decision": ("Decision added to request", "Decision", "{status} by {user}"),
        "loa.approved": ("Word: approved", None, "Approved"),
        "loa.denied": ("Word: denied", None, "Denied"),
        "loa.sent": ("Request sent", None, "Your request has been sent."),
        "loa.bad_dates": ("Invalid dates", None, "Invalid dates. Use DD-MM-YYYY."),
        "loa.no_channel": ("No LOA channel", None, "No LOA channel set. An admin can set it in /dashboard."),
        "loa.staff_only": ("Command staff only", None, "Command staff only."),
        "loa.handled": ("Already handled", None, "Already handled."),
        "loa.view": ("/loa view", "LOA", "{list}"),
        "loa.view_line": ("/loa view: one line", None, "**#{number}** {user} {from} → {to}: {status}"),
        "loa.view_none": ("/loa view is empty", None, "No LOA."),
    },
    "Callsigns": {
        "callsign.set": ("Callsign set", None, "✅ {user} now has callsign **{callsign}**"),
        "callsign.taken": ("Callsign taken", None, "That callsign is already taken."),
        "callsign.set_denied": ("Cannot set for others", None, "Only command staff can change others' callsigns."),
        "callsign.removed": ("Callsign removed", None, "Callsign removed."),
        "callsign.nothing": ("Nothing to remove", None, "No callsign to remove."),
        "callsign.remove_denied": ("Cannot remove for others", None,
                                   "Only command staff can remove others' callsigns."),
        "callsign.list": ("Callsign list", "Callsigns", "{list}"),
        "callsign.list_line": ("Callsign list: one line", None, "**{callsign}** {user}"),
        "callsign.list_none": ("Callsign list is empty", None, "None found."),
        "callsign.list_more": ("Callsign list: too long", None, "…and {count} more. Use search."),
    },
    "Tickets": {
        "ticket.unavailable": ("Option unavailable", None, "This option is not available."),
        "ticket.no_staff": ("No staff role", None, "An admin must choose a staff role in /dashboard."),
        "ticket.exists": ("Already has a ticket", None, "You already have a ticket: {channel}"),
        "ticket.creating": ("Being created", None, "Your ticket is being created."),
        "ticket.created": ("Ticket created", None, "Ticket created: {channel}"),
        "ticket.close_button": ("Button: close", None, "Close ticket"),
        "ticket.cannot_close": ("Cannot close", None, "You cannot close this ticket."),
        "ticket.closing": ("Closing", None, "Closing in 5 seconds..."),
        "ticket.log": ("Ticket log line", None, "🔒 #{channel}: opened by {opener}, closed by {user}"),
    },
    "Applications": {
        "app.closed": ("Position closed", None, "Applications for this position are closed."),
        "app.pending": ("Already applied", None, "You already have a pending application."),
        "app.next_page": ("Next page", None, "Saved. Continue to the next page."),
        "app.continue": ("Button: continue", None, "Continue"),
        "app.restart": ("Start again", None, "Please start the application again."),
        "app.no_channel": ("No review channel", None, "An admin must choose a review channel in /dashboard."),
        "app.failed": ("Sending failed", None, "Could not send your application. Contact an admin."),
        "app.sent": ("Application sent", None, "✅ Your application has been sent."),
        "app.review": ("Posted to reviewers", "Application #{number}: {position}", "{user}"),
        "app.accept": ("Button: accept", None, "Accept"),
        "app.deny": ("Button: deny", None, "Deny"),
        "app.accepted": ("Word: accepted", None, "Accepted"),
        "app.denied": ("Word: denied", None, "Denied"),
        "app.reviewers_only": ("Reviewers only", None, "Only reviewers can do that."),
        "app.handled": ("Already handled", None, "Already handled."),
        "app.dm": ("DM to applicant", None, "**{server}**: {message}{reason}"),
        "app.decided": ("Reviewed footer", None, "{status} by {user}{reason}"),
    },
    "General": {
        "general.off": ("Feature turned off", None, "{feature} is turned off in the dashboard."),
        "general.no_access": ("No access", None, "You do not have access to this command."),
        "general.error": ("Something went wrong", None, "Something went wrong. Check the bot can access the channel."),
        "general.say_sent": ("/say sent", None, "Sent in {channel}"),
    },
}
ENTRIES = {key: entry for group in CATALOG.values() for key, entry in group.items()}
db = None


def setup(connection):
    global db
    db = connection
    db.execute("CREATE TABLE IF NOT EXISTS texts(guild INT, key TEXT, title TEXT, body TEXT, "
               "PRIMARY KEY(guild, key))")


def raw(guild, key):
    """(title, text) as the server has set it, placeholders not filled in."""
    r = db.execute("SELECT title, body FROM texts WHERE guild=? AND key=?", (guild, key)).fetchone()
    _, title, body = ENTRIES[key]
    return (r[0] or title, r[1] or body) if r else (title, body)


def fill(template, values):
    # one pass, so text typed by a member is never treated as a placeholder
    pattern = "|".join(re.escape("{%s}" % k) for k in values)
    return re.sub(pattern, lambda m: str(values[m[0][1:-1]]), template) if values else template


def get(guild, key, **values):
    return fill(raw(guild, key)[1], values)


def title(guild, key, **values):
    return fill(raw(guild, key)[0], values)


class EditModal(discord.ui.Modal):
    def __init__(self, guild, key):
        name, default_title, default_body = ENTRIES[key]
        super().__init__(title=name[:45])
        self.key, self.title_box = key, None
        current_title, body = raw(guild, key)
        if default_title is not None:
            self.title_box = discord.ui.TextInput(label="Title (empty = standard)", default=current_title,
                                                  max_length=100, required=False)
            self.add_item(self.title_box)
        words = " ".join(sorted(set(re.findall(r"\{\w+\}", f"{default_title} {default_body}"))))
        self.box = discord.ui.TextInput(label="Text (empty = standard)", default=body, max_length=1000,
                                        required=False, style=discord.TextStyle.paragraph,
                                        placeholder=f"You can use: {words}"[:100] if words else None)
        self.add_item(self.box)

    async def on_submit(self, i):
        _, default_title, default_body = ENTRIES[self.key]
        new_title = self.title_box.value.strip() if self.title_box else ""
        body = self.box.value
        new_title = "" if new_title == default_title else new_title
        body = "" if body == default_body or not body.strip() else body
        with db:
            if new_title or body:
                db.execute("INSERT OR REPLACE INTO texts VALUES(?,?,?,?)", (i.guild_id, self.key, new_title, body))
            else:
                db.execute("DELETE FROM texts WHERE guild=? AND key=?", (i.guild_id, self.key))
        await i.response.send_message(f"Saved **{ENTRIES[self.key][0]}**.", ephemeral=True)


class MessagesDashboard(discord.ui.View):
    def __init__(self, category=None):
        super().__init__(timeout=900)
        self.pick_category = discord.ui.Select(placeholder="1. Choose a category", options=[
            discord.SelectOption(label=c, default=c == category) for c in CATALOG])
        self.pick_category.callback = self.category_chosen
        self.add_item(self.pick_category)
        if category:
            self.pick_message = discord.ui.Select(placeholder="2. Choose a message to edit", options=[
                discord.SelectOption(label=name, value=key, description=(body or title_)[:100])
                for key, (name, title_, body) in CATALOG[category].items()])
            self.pick_message.callback = self.message_chosen
            self.add_item(self.pick_message)

    async def interaction_check(self, i):
        return i.user.guild_permissions.administrator

    async def category_chosen(self, i):
        await i.response.edit_message(view=MessagesDashboard(self.pick_category.values[0]))

    async def message_chosen(self, i):
        await i.response.send_modal(EditModal(i.guild_id, self.pick_message.values[0]))
