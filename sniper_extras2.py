"""Extra features in one file:
- [label](url) in a message replies with an embed and a link button.
- levels setup panel with buttons (command: levelsetup).
- A log channel that gets a line every time someone levels up.

Load it from main.py after leveling, right before bot.run:
    import sniper_extras2

Reads the running bot through sys.modules["__main__"], like extras.py.
"""
import re
import sys
from urllib.parse import urlparse

import discord
from discord.ext import commands

import leveling

M = sys.modules["__main__"]
bot = M.bot
db, save, gold = M.db, M.save, M.gold
cfg = leveling.cfg
MAX_LEVEL = leveling.MAX_LEVEL


# ================================================================
# LINK BUTTONS: [label](url)
# ================================================================

LINK_RE = re.compile(r"\[([^\[\]\n]{1,80})\]\(\s*([^\s()<>]+)\s*\)")
MAX_LINKS = 5


def _clean_url(raw):
    """Adds https:// when the link has no scheme. Returns None if it isn't a usable web link."""
    url = raw.strip()
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or "." not in parts.netloc or len(url) > 512:
        return None
    return url


def find_links(text):
    """Returns (label, url) pairs found in the text, at most MAX_LINKS."""
    found = []
    for label, raw in LINK_RE.findall(text):
        url = _clean_url(raw)
        if url:
            found.append((label.strip() or url, url))
    return found[:MAX_LINKS]


@bot.listen("on_message")
async def link_buttons(message):
    if message.author.bot or message.guild is None or not message.content:
        return
    if message.content.startswith(M.guild_prefix(message.guild)):
        return  # commands are not link messages
    links = find_links(message.content)
    if not links:
        return

    view = discord.ui.View(timeout=None)
    for label, url in links:
        view.add_item(discord.ui.Button(label=label[:80], url=url, style=discord.ButtonStyle.link))

    title = links[0][0][:256] if len(links) == 1 else "Links"
    embed = discord.Embed(title=title, description="Press a button to open the link.", color=M.GOLD)
    try:
        await message.channel.send(embed=embed, view=view, reference=message, mention_author=False)
    except discord.HTTPException as e:
        print(f"Link buttons failed: {e}")


# ================================================================
# LEVELS: log channel, one line per level-up
# ================================================================

_base_level_up = leveling._level_up


async def _level_up_with_log(guild, member, c, level, xp, where):
    await _base_level_up(guild, member, c, level, xp, where)
    log_id = c.get("log_channel")
    channel = guild.get_channel(log_id) if log_id else None
    if channel is not None:
        try:
            await channel.send(embed=gold("Level log", f"{member.mention} reached level {level} ({xp} XP)."))
        except discord.HTTPException:
            pass


leveling._level_up = _level_up_with_log


# ================================================================
# LEVELS SETUP PANEL (top-level command: levelsetup)
# ================================================================

def _setup_embed(guild):
    c = cfg(db(), guild.id)
    channel = f"<#{c['channel']}>" if c.get("channel") else "Where people chat"
    log = f"<#{c['log_channel']}>" if c.get("log_channel") else "Not set"
    message = c["message"] or "Off"
    lines = [
        f"**Levels:** {'On' if c['enabled'] else 'Off'}",
        f"**Level-up channel:** {channel}",
        f"**Log channel:** {log}",
        f"**Level-up message:** {message[:200]}",
        f"**Message XP:** {c['xp_min']} to {c['xp_max']}",
        f"**Cooldown:** {c['cooldown']} seconds",
        f"**Multiplier:** {c['multiplier']}x",
        f"**Rewards set:** {len(c['rewards'])}",
        f"**Voice XP:** {'On' if c['voice'] else 'Off'}",
        f"**Ignored channels:** {len(c['ignored_channels'])}, **ignored roles:** {len(c['ignored_roles'])}",
    ]
    return gold("Levels setup", "Press a button to change a setting.\n\n" + "\n".join(lines))


class _SettingModal(discord.ui.Modal):
    """A form with text boxes. The handler gets the typed values as a dict."""

    def __init__(self, title, fields, handler):
        super().__init__(title=title[:45])
        self.handler = handler
        self.inputs = []
        for key, label, default, max_len, paragraph in fields:
            box = discord.ui.TextInput(
                label=label[:45], default=str(default) if default is not None else None,
                max_length=max_len, required=True,
                style=discord.TextStyle.paragraph if paragraph else discord.TextStyle.short)
            self.add_item(box)
            self.inputs.append((key, box))

    async def on_submit(self, interaction: discord.Interaction):
        values = {key: box.value.strip() for key, box in self.inputs}
        await self.handler(interaction, values)


def _int_in(text, lo, hi):
    try:
        n = int(text)
    except ValueError:
        return None
    return n if lo <= n <= hi else None


def _float_in(text, lo, hi):
    try:
        x = float(text)
    except ValueError:
        return None
    return x if lo <= x <= hi else None


async def _reply(interaction, text):
    await interaction.response.send_message(text, ephemeral=True)


async def _save_xp(interaction, values):
    lo, hi = _int_in(values["min"], 1, 1000), _int_in(values["max"], 1, 1000)
    if lo is None or hi is None or lo > hi:
        return await _reply(interaction, "Use two numbers from 1 to 1000, with the smaller one first.")
    data = db()
    c = cfg(data, interaction.guild.id)
    c["xp_min"], c["xp_max"] = lo, hi
    save(data)
    await _reply(interaction, f"A message gives {lo} to {hi} XP.")


async def _save_cooldown(interaction, values):
    n = _int_in(values["seconds"], 0, 3600)
    if n is None:
        return await _reply(interaction, "Pick a cooldown from 0 to 3600 seconds.")
    data = db()
    cfg(data, interaction.guild.id)["cooldown"] = n
    save(data)
    await _reply(interaction, f"Members get XP once every {n} seconds.")


async def _save_multiplier(interaction, values):
    x = _float_in(values["amount"], 0.1, 10)
    if x is None:
        return await _reply(interaction, "Pick a multiplier from 0.1 to 10.")
    data = db()
    cfg(data, interaction.guild.id)["multiplier"] = x
    save(data)
    await _reply(interaction, f"All XP is multiplied by {x}.")


async def _save_message(interaction, values):
    text = values["text"]
    data = db()
    c = cfg(data, interaction.guild.id)
    c["message"] = None if text.lower() == "off" else text[:500]
    save(data)
    await _reply(interaction, "Level-up messages are off." if c["message"] is None else "Level-up message saved.")


class ChannelPick(discord.ui.View):
    """Picks one text channel for: channel, log, or ignore (ignore toggles the channel)."""

    def __init__(self, kind):
        super().__init__(timeout=120)
        self.kind = kind
        placeholder = {"channel": "Pick the level-up channel",
                       "log": "Pick the log channel",
                       "ignore": "Pick a channel to turn XP on or off"}[kind]
        self.sel = discord.ui.ChannelSelect(placeholder=placeholder, channel_types=[discord.ChannelType.text])
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        channel = self.sel.values[0]
        data = db()
        c = cfg(data, interaction.guild.id)
        if self.kind == "channel":
            c["channel"] = channel.id
            text = f"Level-up messages go to {channel.mention}."
        elif self.kind == "log":
            c["log_channel"] = channel.id
            text = f"Level logs go to {channel.mention}."
        else:
            ignored = c["ignored_channels"]
            if channel.id in ignored:
                ignored.remove(channel.id)
                text = f"{channel.mention} gives XP again."
            else:
                ignored.append(channel.id)
                text = f"{channel.mention} gives no XP now."
        save(data)
        await interaction.response.edit_message(content=text, view=None)


class LevelsSetupView(discord.ui.View):
    def __init__(self, author_id):
        super().__init__(timeout=600)
        self.author_id = author_id

    async def _check(self, interaction):
        if interaction.user.id != self.author_id:
            await _reply(interaction, "Only the person who ran this command can use these buttons.")
            return False
        if not interaction.user.guild_permissions.manage_guild:
            await _reply(interaction, "You need Manage Server to change levels.")
            return False
        return True

    # Row 0
    @discord.ui.button(label="Channel", style=discord.ButtonStyle.primary, row=0)
    async def b_channel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._check(interaction):
            await interaction.response.send_message(view=ChannelPick("channel"), ephemeral=True)

    @discord.ui.button(label="Log Channel", style=discord.ButtonStyle.primary, row=0)
    async def b_log(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._check(interaction):
            await interaction.response.send_message(view=ChannelPick("log"), ephemeral=True)

    @discord.ui.button(label="Message", style=discord.ButtonStyle.secondary, row=0)
    async def b_message(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        current = cfg(db(), interaction.guild.id)["message"] or "off"
        modal = _SettingModal(
            "Level-up message",
            [("text", "Use {user} {mention} {level} {server} {xp}. Off to disable.", current, 500, True)],
            _save_message)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="XP", style=discord.ButtonStyle.secondary, row=0)
    async def b_xp(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        c = cfg(db(), interaction.guild.id)
        modal = _SettingModal(
            "Message XP",
            [("min", "Minimum XP per message", c["xp_min"], 4, False),
             ("max", "Maximum XP per message", c["xp_max"], 4, False)],
            _save_xp)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Cooldown", style=discord.ButtonStyle.secondary, row=0)
    async def b_cooldown(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        c = cfg(db(), interaction.guild.id)
        modal = _SettingModal("Cooldown", [("seconds", "Seconds between XP messages", c["cooldown"], 4, False)],
                              _save_cooldown)
        await interaction.response.send_modal(modal)

    # Row 1
    @discord.ui.button(label="Multiplier", style=discord.ButtonStyle.secondary, row=1)
    async def b_multiplier(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        c = cfg(db(), interaction.guild.id)
        modal = _SettingModal("XP multiplier", [("amount", "2 is double, 0.5 is half", c["multiplier"], 6, False)],
                              _save_multiplier)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Rewards", style=discord.ButtonStyle.secondary, row=1)
    async def b_rewards(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        rewards = cfg(db(), interaction.guild.id)["rewards"]
        if not rewards:
            text = "No level gives a role yet."
        else:
            text = "\n".join(f"Level {lv} · <@&{rid}>"
                             for lv, rid in sorted(rewards.items(), key=lambda kv: int(kv[0])))
        await interaction.response.send_message(
            f"{text}\n\nAdd one with ``levels reward <level> <role>``.", ephemeral=True)

    @discord.ui.button(label="Voice", style=discord.ButtonStyle.secondary, row=1)
    async def b_voice(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        data = db()
        c = cfg(data, interaction.guild.id)
        c["voice"] = not c["voice"]
        save(data)
        await _reply(interaction, f"Voice XP is {'on' if c['voice'] else 'off'}.")

    @discord.ui.button(label="Ignore", style=discord.ButtonStyle.secondary, row=1)
    async def b_ignore(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._check(interaction):
            await interaction.response.send_message(view=ChannelPick("ignore"), ephemeral=True)


@bot.hybrid_command(name="levelsetup")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_setup(ctx):
    """Opens the levels settings panel with buttons."""
    await ctx.send(embed=_setup_embed(ctx.guild), view=LevelsSetupView(ctx.author.id))
