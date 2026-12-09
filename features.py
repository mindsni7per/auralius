"""Server tools added to the bot: antiraid, autoresponders, reaction roles, starboard,
member counter, vanity roles, booster roles, webhook creation and command on/off.
Like extras.py and catfish.py, it reads the running bot from main.py through sys.modules["__main__"].
"""
import asyncio
import math
import random
import re
import sys
import time
from collections import defaultdict, deque
from datetime import timedelta

import discord
from discord.ext import commands, tasks

M = sys.modules["__main__"]
bot = M.bot
db, save, gold = M.db, M.save, M.gold


def fdata(data, guild_id):
    """Settings for one server, stored under data["features"]."""
    return data.setdefault("features", {}).setdefault(str(guild_id), {})


async def _log(channel, embed_title, text):
    """Posts a short note in a channel. Failures are ignored so a missing channel never breaks a feature."""
    if channel is None:
        return
    try:
        await channel.send(embed=gold(embed_title, text))
    except discord.HTTPException:
        pass


def _can_give(guild, role):
    return role is not None and not role.is_default() and guild.me.top_role > role


# ================================================================
# ANTIRAID: members who keep spamming messages have them deleted and get a timeout
# ================================================================

_spam = defaultdict(deque)      # (guild id, user id) -> recent (time, message)


def _antiraid_cfg(data, gid):
    cfg = fdata(data, gid).setdefault("antiraid", {})
    cfg.setdefault("enabled", False)
    cfg.setdefault("threshold", 6)
    cfg.setdefault("seconds", 5)
    cfg.setdefault("timeout", 10)
    cfg.setdefault("log", None)
    return cfg


@bot.listen("on_message")
async def antiraid_spam(message):
    """More messages than the threshold inside the window counts as spam.
    The spam is deleted and the member is timed out for a few minutes."""
    if message.author.bot or message.guild is None:
        return
    gid = message.guild.id
    cfg = _antiraid_cfg(db(), gid)
    if not cfg["enabled"]:
        return
    member = message.author
    if member.guild_permissions.manage_messages or member.id in (message.guild.owner_id, M.OWNER_ID):
        return
    now = time.time()
    dq = _spam[(gid, member.id)]
    dq.append((now, message))
    while dq and now - dq[0][0] > cfg["seconds"]:
        dq.popleft()
    if len(dq) <= cfg["threshold"]:
        return
    spam = [m for _, m in dq]
    dq.clear()
    for m in spam:
        try:
            await m.delete()
        except discord.HTTPException:
            pass
    try:
        await member.timeout(timedelta(minutes=cfg["timeout"]), reason="Antiraid: message spam")
    except discord.HTTPException:
        pass
    log = message.guild.get_channel(cfg["log"]) if cfg["log"] else None
    await _log(log, "Antiraid", f"{member.mention} sent {len(spam)} messages in {cfg['seconds']} seconds. "
                                f"Their messages were deleted and they are timed out for {cfg['timeout']} minutes.")


@bot.hybrid_group(name="antiraid", invoke_without_command=True)
@commands.guild_only()
async def antiraid_group(ctx):
    """Deletes spam and times out members who keep spamming."""
    await ctx.send("Usage: ``antiraid enable``, ``antiraid disable``, ``antiraid threshold <messages> <seconds>``, "
                   "``antiraid timeout <minutes>``, ``antiraid log <channel>``, ``antiraid status``")


@antiraid_group.command(name="enable")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def antiraid_enable(ctx):
    data = db()
    _antiraid_cfg(data, ctx.guild.id)["enabled"] = True
    save(data)
    await ctx.send("Antiraid is on. Members who keep spamming will be timed out.")


@antiraid_group.command(name="disable")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def antiraid_disable(ctx):
    data = db()
    _antiraid_cfg(data, ctx.guild.id)["enabled"] = False
    save(data)
    await ctx.send("Antiraid is off.")


@antiraid_group.command(name="threshold")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def antiraid_threshold(ctx, messages: int, seconds: int = 5):
    """More than this many messages within this many seconds counts as spam. Default 6 in 5."""
    if not 2 <= messages <= 50 or not 2 <= seconds <= 60:
        return await ctx.send("Use 2 to 50 messages and 2 to 60 seconds.")
    data = db()
    cfg = _antiraid_cfg(data, ctx.guild.id)
    cfg["threshold"], cfg["seconds"] = messages, seconds
    save(data)
    await ctx.send(f"Spam is more than {messages} messages within {seconds} seconds.")


@antiraid_group.command(name="timeout")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def antiraid_timeout(ctx, minutes: int):
    if not 1 <= minutes <= 10080:
        return await ctx.send("Use 1 to 10080 minutes.")
    data = db()
    _antiraid_cfg(data, ctx.guild.id)["timeout"] = minutes
    save(data)
    await ctx.send(f"Spamming members are timed out for {minutes} minutes.")


@antiraid_group.command(name="log")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def antiraid_log(ctx, channel: discord.TextChannel):
    data = db()
    _antiraid_cfg(data, ctx.guild.id)["log"] = channel.id
    save(data)
    await ctx.send(f"Antiraid alerts will go to {channel.mention}.")


@antiraid_group.command(name="status")
@commands.guild_only()
async def antiraid_status(ctx):
    cfg = _antiraid_cfg(db(), ctx.guild.id)
    state = "On" if cfg["enabled"] else "Off"
    await ctx.send(f"Antiraid: **{state}**. Spam = more than {cfg['threshold']} messages in "
                   f"{cfg['seconds']} seconds. Timeout {cfg['timeout']} minutes.")


# ================================================================
# AUTORESPONDERS: a word or phrase in a message gets a fixed reply
# ================================================================

_ar_last = {}
AR_LIMIT = 50


@bot.hybrid_group(name="autoresponder", invoke_without_command=True)
@commands.guild_only()
async def ar_group(ctx):
    await ctx.send("Usage: ``autoresponder add <trigger> <reply>``, ``autoresponder remove <trigger>``, "
                   "``autoresponder list``")


@ar_group.command(name="add")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def ar_add(ctx, trigger: str, *, reply: str):
    """Replies when someone says the trigger. Use quotes for a trigger with spaces."""
    trig = trigger.strip().lower()[:50]
    if not trig:
        return await ctx.send("The trigger can't be empty.")
    if len(reply) > 1000:
        return await ctx.send("The reply is too long. Keep it under 1000 characters.")
    data = db()
    store = fdata(data, ctx.guild.id).setdefault("autoresponders", {})
    if trig not in store and len(store) >= AR_LIMIT:
        return await ctx.send(f"This server already has {AR_LIMIT} autoresponders. Remove one first.")
    store[trig] = reply
    save(data)
    await ctx.send(f"When someone says **{trig}**, the bot will reply.")


@ar_group.command(name="remove")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def ar_remove(ctx, *, trigger: str):
    data = db()
    store = fdata(data, ctx.guild.id).get("autoresponders", {})
    if store.pop(trigger.strip().lower(), None) is None:
        return await ctx.send("No autoresponder uses that trigger.")
    save(data)
    await ctx.send("Autoresponder removed.")


@ar_group.command(name="list")
@commands.guild_only()
async def ar_list(ctx):
    store = fdata(db(), ctx.guild.id).get("autoresponders", {})
    if not store:
        return await ctx.send("No autoresponders yet.")
    lines = [f"``{t}`` → {r[:80]}" for t, r in store.items()]
    await ctx.send(embed=gold(f"Autoresponders ({len(store)})", "\n".join(lines)[:4000]))


@bot.listen("on_message")
async def autoresponder_listener(message):
    if message.author.bot or message.guild is None or not message.content:
        return
    if message.content.startswith(M.guild_prefix(message.guild)):
        return
    store = fdata(db(), message.guild.id).get("autoresponders")
    if not store:
        return
    text = message.content.lower()
    for trig, reply in store.items():
        if re.search(rf"(?<!\w){re.escape(trig)}(?!\w)", text):
            key = (message.guild.id, trig)
            now = time.time()
            if now - _ar_last.get(key, 0) < 10:
                return
            _ar_last[key] = now
            await message.channel.send(reply, allowed_mentions=discord.AllowedMentions.none())
            return


# ================================================================
# REACTION ROLES: reacting with an emoji gives or removes a role
# ================================================================

@bot.hybrid_group(name="reactionrole", aliases=["rr"], invoke_without_command=True)
@commands.guild_only()
async def rr_group(ctx):
    await ctx.send("Usage: ``reactionrole add <channel> <message id> <emoji> <role>``, "
                   "``reactionrole remove <message id> <emoji>``, ``reactionrole list``")


@rr_group.command(name="add")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def rr_add(ctx, channel: discord.TextChannel, message_id: str, emoji: str, role: discord.Role):
    """Adds a reaction role to a message. The bot reacts with the emoji itself."""
    if not _can_give(ctx.guild, role):
        return await ctx.send("I can't give that role. Move my role above it first.")
    try:
        mid = int(message_id)
        msg = await channel.fetch_message(mid)
    except (ValueError, discord.HTTPException):
        return await ctx.send("I couldn't find that message in that channel.")
    pe = discord.PartialEmoji.from_str(emoji)
    try:
        await msg.add_reaction(pe)
    except discord.HTTPException:
        return await ctx.send("I couldn't use that emoji. Check it and try again.")
    data = db()
    entries = fdata(data, ctx.guild.id).setdefault("reaction_roles", [])
    entries[:] = [e for e in entries if not (e["message"] == mid and e["emoji"] == str(pe))]
    entries.append({"channel": channel.id, "message": mid, "emoji": str(pe), "role": role.id})
    save(data)
    await ctx.send(f"Reacting with {emoji} on that message gives {role.mention}.")


@rr_group.command(name="remove")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def rr_remove(ctx, message_id: str, emoji: str):
    try:
        mid = int(message_id)
    except ValueError:
        return await ctx.send("That isn't a message id.")
    key = str(discord.PartialEmoji.from_str(emoji))
    data = db()
    entries = fdata(data, ctx.guild.id).get("reaction_roles", [])
    before = len(entries)
    entries[:] = [e for e in entries if not (e["message"] == mid and e["emoji"] == key)]
    if len(entries) == before:
        return await ctx.send("No reaction role uses that message and emoji.")
    save(data)
    await ctx.send("Reaction role removed. The reaction stays on the message.")


@rr_group.command(name="list")
@commands.guild_only()
async def rr_list(ctx):
    entries = fdata(db(), ctx.guild.id).get("reaction_roles", [])
    if not entries:
        return await ctx.send("No reaction roles yet.")
    lines = [f"{e['emoji']} on message ``{e['message']}`` → <@&{e['role']}>" for e in entries]
    await ctx.send(embed=gold(f"Reaction roles ({len(entries)})", "\n".join(lines)[:4000]))


def _rr_entry(data, guild_id, message_id, emoji_key):
    for e in fdata(data, guild_id).get("reaction_roles", []):
        if e["message"] == message_id and e["emoji"] == emoji_key:
            return e
    return None


@bot.listen("on_raw_reaction_add")
async def rr_add_listener(payload):
    if payload.guild_id is None or payload.user_id == bot.user.id:
        return
    entry = _rr_entry(db(), payload.guild_id, payload.message_id, str(payload.emoji))
    if not entry:
        return
    guild = bot.get_guild(payload.guild_id)
    role = guild.get_role(entry["role"]) if guild else None
    member = payload.member or (guild.get_member(payload.user_id) if guild else None)
    if role and member and not member.bot:
        try:
            await member.add_roles(role, reason="Reaction role")
        except discord.HTTPException:
            pass


@bot.listen("on_raw_reaction_remove")
async def rr_remove_listener(payload):
    if payload.guild_id is None or payload.user_id == bot.user.id:
        return
    entry = _rr_entry(db(), payload.guild_id, payload.message_id, str(payload.emoji))
    if not entry:
        return
    guild = bot.get_guild(payload.guild_id)
    role = guild.get_role(entry["role"]) if guild else None
    member = guild.get_member(payload.user_id) if guild else None
    if role and member and not member.bot:
        try:
            await member.remove_roles(role, reason="Reaction role removed")
        except discord.HTTPException:
            pass


# ================================================================
# STARBOARD: messages with enough ⭐ reactions are copied to a channel
# ================================================================

STAR = "⭐"


@bot.hybrid_group(name="starboard", invoke_without_command=True)
@commands.guild_only()
async def star_group(ctx):
    await ctx.send("Usage: ``starboard setup <channel> [threshold]``, ``starboard off``")


@star_group.command(name="setup")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def star_setup(ctx, channel: discord.TextChannel, threshold: int = 3):
    """Messages with this many ⭐ reactions get posted to the channel."""
    if not 1 <= threshold <= 50:
        return await ctx.send("Pick a threshold from 1 to 50.")
    data = db()
    fdata(data, ctx.guild.id)["starboard"] = {"channel": channel.id, "threshold": threshold, "posts": {}}
    save(data)
    await ctx.send(f"Starboard is set. Messages with {threshold} {STAR} go to {channel.mention}.")


@star_group.command(name="off")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def star_off(ctx):
    data = db()
    fdata(data, ctx.guild.id).pop("starboard", None)
    save(data)
    await ctx.send("Starboard is off.")


async def _starboard_check(payload):
    if payload.guild_id is None or str(payload.emoji) != STAR:
        return
    data = db()
    cfg = fdata(data, payload.guild_id).get("starboard")
    if not cfg or payload.channel_id == cfg["channel"]:
        return
    guild = bot.get_guild(payload.guild_id)
    if guild is None:
        return
    star_channel = guild.get_channel(cfg["channel"])
    source = guild.get_channel_or_thread(payload.channel_id)
    if star_channel is None or source is None:
        return
    try:
        msg = await source.fetch_message(payload.message_id)
    except discord.HTTPException:
        return
    if msg.author.bot:
        return
    count = next((r.count for r in msg.reactions if str(r.emoji) == STAR), 0)
    posts = cfg.setdefault("posts", {})
    key = str(msg.id)
    if key in posts:
        try:
            star_msg = await star_channel.fetch_message(posts[key])
            await star_msg.edit(content=f"{STAR} **{count}** {source.mention}")
        except discord.HTTPException:
            pass
        return
    if count < cfg["threshold"]:
        return
    embed = discord.Embed(description=msg.content[:1000] or None, url=msg.jump_url)
    embed.set_author(name=msg.author.display_name, icon_url=msg.author.display_avatar.url)
    if msg.attachments:
        embed.set_image(url=msg.attachments[0].url)
    try:
        star_msg = await star_channel.send(content=f"{STAR} **{count}** {source.mention}", embed=embed)
    except discord.HTTPException:
        return
    posts[key] = star_msg.id
    save(data)


@bot.listen("on_raw_reaction_add")
async def starboard_add_listener(payload):
    await _starboard_check(payload)


@bot.listen("on_raw_reaction_remove")
async def starboard_remove_listener(payload):
    await _starboard_check(payload)


# ================================================================
# MEMBER COUNTER: a voice channel shows the member count
# Discord only allows a few renames per channel every 10 minutes, so this updates on a timer.
# ================================================================

async def _refresh_counter(guild, cfg):
    channel = guild.get_channel(cfg["channel"])
    if channel is None:
        return
    name = cfg.get("template", "Members: {count}").replace("{count}", str(guild.member_count or 0))[:100]
    if channel.name != name:
        try:
            await channel.edit(name=name, reason="Member counter")
        except discord.HTTPException:
            pass


@tasks.loop(minutes=10)
async def update_counters():
    data = db()
    for gid, fd in data.get("features", {}).items():
        cfg = fd.get("counter")
        guild = bot.get_guild(int(gid))
        if cfg and guild:
            await _refresh_counter(guild, cfg)


@bot.hybrid_group(name="counter", invoke_without_command=True)
@commands.guild_only()
async def counter_group(ctx):
    await ctx.send("Usage: ``counter set <voice channel> [template]``, ``counter off``. "
                   "Use {count} in the template, for example ``Members: {count}``.")


@counter_group.command(name="set")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
async def counter_set(ctx, channel: discord.VoiceChannel, *, template: str = "Members: {count}"):
    if "{count}" not in template:
        return await ctx.send("The template needs {count} in it.")
    if not channel.permissions_for(ctx.guild.me).manage_channels:
        return await ctx.send("I need Manage Channels on that voice channel.")
    cfg = {"channel": channel.id, "template": template[:80]}
    data = db()
    fdata(data, ctx.guild.id)["counter"] = cfg
    save(data)
    await _refresh_counter(ctx.guild, cfg)
    await ctx.send(f"{channel.mention} will show the member count. It updates every 10 minutes.")


@counter_group.command(name="off")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
async def counter_off(ctx):
    data = db()
    fdata(data, ctx.guild.id).pop("counter", None)
    save(data)
    await ctx.send("Member counter is off. The channel keeps its last name.")


# ================================================================
# VANITY ROLES: members with a text in their custom status get a role
# ================================================================

def _custom_text(member):
    for act in member.activities:
        if isinstance(act, discord.CustomActivity):
            return f"{act.name or ''} {act.state or ''}"
    return ""


async def _vanity_sync(member):
    cfg = fdata(db(), member.guild.id).get("vanity")
    if not cfg:
        return
    role = member.guild.get_role(cfg["role"])
    if not role or not _can_give(member.guild, role):
        return
    has_text = cfg["text"].lower() in _custom_text(member).lower()
    has_role = role in member.roles
    try:
        if has_text and not has_role:
            await member.add_roles(role, reason="Vanity status")
        elif has_role and not has_text:
            await member.remove_roles(role, reason="Vanity status removed")
    except discord.HTTPException:
        pass


@bot.listen("on_member_update")
async def vanity_listener(before, after):
    if after.bot or _custom_text(before) == _custom_text(after):
        return
    await _vanity_sync(after)


@bot.listen("on_member_join")
async def vanity_join(member):
    if not member.bot:
        await _vanity_sync(member)


@bot.hybrid_group(name="vanity", invoke_without_command=True)
@commands.guild_only()
async def vanity_group(ctx):
    await ctx.send("Usage: ``vanity set <role> <text>``, ``vanity off``, ``vanity status``")


@vanity_group.command(name="set")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def vanity_set(ctx, role: discord.Role, *, text: str):
    """Members with this text in their custom status get the role. Example: vanity set @Fans /myserver"""
    if not _can_give(ctx.guild, role):
        return await ctx.send("I can't give that role. Move my role above it first.")
    text = text.strip()[:100]
    if not text:
        return await ctx.send("Write the text to look for.")
    data = db()
    fdata(data, ctx.guild.id)["vanity"] = {"text": text, "role": role.id}
    save(data)
    await ctx.send(f"Members with **{text}** in their status get {role.mention}.")


@vanity_group.command(name="off")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def vanity_off(ctx):
    data = db()
    fdata(data, ctx.guild.id).pop("vanity", None)
    save(data)
    await ctx.send("Vanity roles are off. Members keep the role they already have.")


@vanity_group.command(name="status")
@commands.guild_only()
async def vanity_status(ctx):
    cfg = fdata(db(), ctx.guild.id).get("vanity")
    if not cfg:
        return await ctx.send("No vanity role is set.")
    await ctx.send(f"Members with **{cfg['text']}** in their status get <@&{cfg['role']}>.")


# ================================================================
# BOOSTER ROLES: boosters get a role while they boost
# ================================================================

@bot.hybrid_group(name="boostrole", invoke_without_command=True)
@commands.guild_only()
async def boostrole_group(ctx):
    await ctx.send("Usage: ``boostrole set <role>``, ``boostrole off``")


@boostrole_group.command(name="set")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def boostrole_set(ctx, role: discord.Role):
    if not _can_give(ctx.guild, role):
        return await ctx.send("I can't give that role. Move my role above it first.")
    data = db()
    fdata(data, ctx.guild.id)["booster_role"] = role.id
    save(data)
    await ctx.send(f"Boosters get {role.mention} while they boost.")


@boostrole_group.command(name="off")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def boostrole_off(ctx):
    data = db()
    fdata(data, ctx.guild.id).pop("booster_role", None)
    save(data)
    await ctx.send("Booster roles are off.")


@bot.listen("on_member_update")
async def booster_role_listener(before, after):
    if before.premium_since == after.premium_since or after.bot:
        return
    role_id = fdata(db(), after.guild.id).get("booster_role")
    role = after.guild.get_role(role_id) if role_id else None
    if not _can_give(after.guild, role):
        return
    try:
        if after.premium_since and role not in after.roles:
            await after.add_roles(role, reason="Server booster")
        elif not after.premium_since and role in after.roles:
            await after.remove_roles(role, reason="Stopped boosting")
    except discord.HTTPException:
        pass


# ================================================================
# WEBHOOK CREATION: the URL goes to your DMs, never into the channel
# ================================================================

@bot.hybrid_group(name="webhook", invoke_without_command=True)
@commands.guild_only()
async def webhook_group(ctx):
    await ctx.send("Usage: ``webhook create <channel> <name>``")


@webhook_group.command(name="create")
@commands.guild_only()
@commands.has_permissions(manage_webhooks=True)
@commands.bot_has_permissions(manage_webhooks=True)
async def webhook_create(ctx, channel: discord.TextChannel, *, name: str):
    """Creates a webhook in a channel and DMs you its URL."""
    try:
        hook = await channel.create_webhook(name=name.strip()[:80],
                                            reason=f"Created by {ctx.author} with the webhook command")
    except discord.HTTPException as e:
        return await ctx.send(f"I couldn't create the webhook: {str(e)[:150]}")
    try:
        await ctx.author.send(f"Webhook **{hook.name}** in {channel.mention}. Keep this URL private. "
                              f"Anyone who has it can post as the webhook.\n{hook.url}")
    except discord.HTTPException:
        await hook.delete(reason="Could not DM the URL")
        return await ctx.send("I couldn't DM you the URL, so I deleted the webhook. "
                              "Open your DMs to this server and try again.")
    await ctx.send(f"Created **{hook.name}** in {channel.mention}. The URL was sent to your DMs.")


# ================================================================
# COMMAND ON/OFF: staff can switch a command off in this server
# ================================================================

PROTECTED_COMMANDS = {"enable", "disable", "disabled", "help"}


async def _command_switch(ctx):
    if ctx.guild is None or ctx.command is None:
        return True
    off = fdata(db(), ctx.guild.id).get("disabled", [])
    if not off:
        return True
    parts = ctx.command.qualified_name.split()
    for i in range(1, len(parts) + 1):
        if " ".join(parts[:i]) in off:
            raise commands.DisabledCommand()
    return True


bot.add_check(_command_switch)


@bot.hybrid_command(name="disable")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def disable_cmd(ctx, *, command_name: str):
    """Turns a command off in this server. Example: disable fish."""
    cmd = bot.get_command(command_name.strip().lower())
    if cmd is None:
        return await ctx.send("No command has that name.")
    name = cmd.qualified_name
    if name.split()[0] in PROTECTED_COMMANDS:
        return await ctx.send("That command can't be turned off.")
    data = db()
    off = fdata(data, ctx.guild.id).setdefault("disabled", [])
    if name not in off:
        off.append(name)
    save(data)
    await ctx.send(f"``{name}`` is off in this server. Turn it back on with ``enable {name}``.")


@bot.hybrid_command(name="enable")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def enable_cmd(ctx, *, command_name: str):
    """Turns a command back on in this server."""
    name = command_name.strip().lower()
    data = db()
    off = fdata(data, ctx.guild.id).get("disabled", [])
    if name not in off:
        return await ctx.send("That command is already on.")
    off.remove(name)
    save(data)
    await ctx.send(f"``{name}`` is on again.")


@bot.hybrid_command(name="disabled")
@commands.guild_only()
async def disabled_cmd(ctx):
    """Lists the commands that are off in this server."""
    off = fdata(db(), ctx.guild.id).get("disabled", [])
    await ctx.send("Off in this server: " + ", ".join(f"``{n}``" for n in off) if off
                   else "No commands are off in this server.")


# ================================================================
# ANTINUKE: channel deletes or creates over the limit. The bot restores the deleted
# channels, deletes the new ones and kicks the user. Settings and whitelist are in bot.py (per server).
# ================================================================

NUKE_WINDOW = 10
_nuke_events = defaultdict(list)    # (guild id, user id) -> [[time, kind, payload, handled]]
_nuke_busy = set()                  # users being punished right now
antinuke_group = bot.get_command("antinuke")


def _snapshot(ch):
    """What is needed to rebuild a deleted channel. None for channel types the bot doesn't rebuild."""
    if isinstance(ch, discord.TextChannel):
        kind = "text"
    elif isinstance(ch, discord.VoiceChannel):
        kind = "voice"
    elif isinstance(ch, discord.CategoryChannel):
        kind = "category"
    else:
        return None
    return {"kind": kind, "name": ch.name, "category": getattr(ch, "category_id", None),
            "position": ch.position, "overwrites": dict(ch.overwrites),
            "topic": getattr(ch, "topic", None), "nsfw": getattr(ch, "nsfw", False),
            "slowmode": getattr(ch, "slowmode_delay", 0), "bitrate": getattr(ch, "bitrate", None) or 64000,
            "user_limit": getattr(ch, "user_limit", 0) or 0}


async def _restore(guild, snap):
    cat = guild.get_channel(snap["category"]) if snap["category"] else None
    reason = "Antinuke: restoring a deleted channel"
    if snap["kind"] == "text":
        await guild.create_text_channel(snap["name"], category=cat, overwrites=snap["overwrites"],
                                        topic=snap["topic"], nsfw=snap["nsfw"],
                                        slowmode_delay=snap["slowmode"], position=snap["position"], reason=reason)
    elif snap["kind"] == "voice":
        await guild.create_voice_channel(snap["name"], category=cat, overwrites=snap["overwrites"],
                                         bitrate=snap["bitrate"], user_limit=snap["user_limit"],
                                         position=snap["position"], reason=reason)
    else:
        await guild.create_category(snap["name"], overwrites=snap["overwrites"],
                                    position=snap["position"], reason=reason)


async def _find_executor(guild, action, target_id):
    """Finds who did the action from the audit log, matching on the channel id."""
    try:
        async for entry in guild.audit_logs(limit=6, action=action):
            if entry.target is not None and getattr(entry.target, "id", None) == target_id:
                return entry.user
    except discord.HTTPException:
        return None
    return None


async def _nuke_event(guild, action, kind, channel, payload):
    cfg = M.nuke_cfg(db(), guild.id)
    if not cfg["enabled"]:
        return
    executor = await _find_executor(guild, action, channel.id)
    if executor is None or M.nuke_exempt(guild, executor):
        return
    key = (guild.id, executor.id)
    now = time.time()
    events = [e for e in _nuke_events[key] if now - e[0] < NUKE_WINDOW]
    events.append([now, kind, payload, False])
    _nuke_events[key] = events
    deletes = sum(1 for e in events if e[1] == "delete")
    creates = sum(1 for e in events if e[1] == "create")
    if key in _nuke_busy or (deletes <= cfg["limit"] and creates <= cfg["limit"]):
        return

    # Over the limit: undo everything this user did in the window, then kick them.
    # Events that arrive while this runs are picked up by the loop, not punished twice.
    _nuke_busy.add(key)
    restored = removed = 0
    try:
        while True:
            pending = [e for e in _nuke_events[key] if not e[3]]
            if not pending:
                break
            for e in pending:
                e[3] = True
                if e[1] == "delete" and e[2]:
                    try:
                        await _restore(guild, e[2])
                        restored += 1
                    except Exception as err:
                        print(f"Antinuke could not restore a channel: {err}")
                elif e[1] == "create" and e[2]:
                    try:
                        await e[2].delete(reason="Antinuke: removing a channel created by a user over the limit")
                        removed += 1
                    except Exception as err:
                        print(f"Antinuke could not delete a channel: {err}")
        _nuke_events[key] = []
        member = guild.get_member(executor.id)
        if member:
            try:
                await member.kick(reason="Antinuke: too many channel deletes or creates")
            except discord.HTTPException:
                pass
        log = guild.get_channel(cfg["log"]) if cfg["log"] else None
        await _log(log, "Antinuke", f"{executor.mention} made too many channel changes in {NUKE_WINDOW} seconds. "
                                    f"Restored {restored} channel(s), deleted {removed} new one(s) and kicked them.")
    finally:
        _nuke_busy.discard(key)


@bot.listen("on_guild_channel_delete")
async def antinuke_channel_deleted(channel):
    await _nuke_event(channel.guild, discord.AuditLogAction.channel_delete, "delete", channel, _snapshot(channel))


@bot.listen("on_guild_channel_create")
async def antinuke_channel_created(channel):
    await _nuke_event(channel.guild, discord.AuditLogAction.channel_create, "create", channel, channel)


@antinuke_group.command(name="allow")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def antinuke_allow(ctx, member: discord.Member):
    """Whitelists a user. Antinuke will never punish them."""
    data = db()
    wl = M.nuke_cfg(data, ctx.guild.id).setdefault("whitelist", [])
    if member.id not in wl:
        wl.append(member.id)
    save(data)
    await ctx.send(f"{member.mention} is whitelisted. Antinuke won't punish them.")


@antinuke_group.command(name="unallow")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def antinuke_unallow(ctx, member: discord.Member):
    data = db()
    wl = M.nuke_cfg(data, ctx.guild.id).setdefault("whitelist", [])
    if member.id not in wl:
        return await ctx.send(f"{member.mention} isn't whitelisted.")
    wl.remove(member.id)
    save(data)
    await ctx.send(f"{member.mention} is no longer whitelisted.")


@antinuke_group.command(name="allowed")
@commands.guild_only()
async def antinuke_allowed(ctx):
    wl = M.nuke_cfg(db(), ctx.guild.id).get("whitelist", [])
    await ctx.send("Whitelisted: " + (", ".join(f"<@{uid}>" for uid in wl) if wl else "nobody"))


# ================================================================
# PREMIUM: per-server bot name and banner
# ================================================================

def premium_only():
    """Uses the same premium check as bot.py: premium servers, premium members and the bot owner."""
    async def predicate(ctx):
        if ctx.guild is None:
            return False
        if M.is_premium(ctx.guild, ctx.author):
            return True
        await ctx.send(embed=gold("Premium only",
                                  "This command needs Premium for this server or for you. Ask the bot owner to enable it."))
        return False
    return commands.check(predicate)


def _bot_tag():
    """The #1234 part of the bot's account name, or empty if the account has no tag."""
    disc = getattr(bot.user, "discriminator", "0")
    return f"#{disc}" if disc and disc != "0" else ""


@bot.hybrid_command(name="botuser")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
@premium_only()
async def botuser_cmd(ctx, *, username: str):
    """Changes the bot's name in this server only. Premium only."""
    base = username.strip()
    if not base:
        return await ctx.send("Write a name for the bot.")
    name = (base + _bot_tag())[:32]
    try:
        await ctx.guild.me.edit(nick=name, reason=f"Premium botuser by {ctx.author}")
    except discord.HTTPException:
        return await ctx.send("I couldn't change my name here. Check that I have Change Nickname.")
    data = db()
    fdata(data, ctx.guild.id).setdefault("identity", {})["name"] = name
    save(data)
    await ctx.send(f"In this server I'm now called **{name}**. Other servers are not affected.")


@bot.command(name="botbanner")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
@premium_only()
async def botbanner_cmd(ctx):
    """Sets the bot's banner image for this server. Attach an image to the message. Premium only."""
    if not ctx.message.attachments:
        return await ctx.send("Attach an image (PNG, JPG or GIF) to the message.")
    image = ctx.message.attachments[0]
    if not image.content_type or not image.content_type.startswith("image/"):
        return await ctx.send("That file isn't an image.")
    if image.size > 10 * 1024 * 1024:
        return await ctx.send("That image is too big. Keep it under 10 MB.")
    data = db()
    fdata(data, ctx.guild.id).setdefault("identity", {})["banner"] = image.url
    save(data)
    await ctx.send(embed=gold("Banner set", "This server's bot banner is saved. Other servers are not affected."))


@bot.command(name="botglobalname")
@commands.is_owner()
async def botglobalname_cmd(ctx, *, username: str):
    """Owner only. Changes the bot's real username in every server. Limited to 2 changes per hour."""
    try:
        await bot.user.edit(username=username.strip()[:32])
    except discord.HTTPException as e:
        return await ctx.send(f"Discord refused the change: {str(e)[:150]}")
    await ctx.send(f"My username is now **{bot.user.name}** in every server.")


# ================================================================
# Startup and help
# ================================================================

_started = False


@bot.listen("on_ready")
async def features_ready():
    global _started
    if not _started:
        _started = True
        update_counters.start()


FEATURE_HELP = [
    ("antiraid enable / disable / status", "Staff only. Deletes spam and times out members who keep spamming."),
    ("antiraid threshold <messages> <seconds>", "Staff only. More than this many messages in this time counts as spam. Default 6 in 5."),
    ("antiraid timeout <minutes> / log <channel>", "Staff only. How long a spammer is timed out, and where alerts go."),
    ("antinuke allow <user> / unallow <user> / allowed", "Staff only. Whitelisted users are never punished by antinuke."),
    ("autoresponder add <trigger> <reply>", "Staff only. The bot replies when someone says the trigger word. Use quotes for a phrase."),
    ("autoresponder remove / list", "Staff only, removes a trigger. Anyone can list them."),
    ("reactionrole add <channel> <message id> <emoji> <role>", "Staff only. Reacting with the emoji on that message gives the role."),
    ("reactionrole remove <message id> <emoji> / list", "Staff only, removes a reaction role. Anyone can list them."),
    ("starboard setup <channel> [threshold] / off", "Staff only. Messages with enough ⭐ reactions are posted to the channel."),
    ("counter set <voice channel> [template] / off", "Staff only. A voice channel shows the member count, for example Members: {count}. Updates every 10 minutes."),
    ("vanity set <role> <text> / off / status", "Staff only. Members with the text in their custom status get the role."),
    ("boostrole set <role> / off", "Staff only. Boosters get the role while they boost."),
    ("webhook create <channel> <name>", "Needs Manage Webhooks. Creates a webhook and DMs you its URL. The URL is never posted in the channel."),
    ("disable <command> / enable <command>", "Staff only. Turns a command off or on in this server. Help and these two stay on."),
    ("disabled", "Lists the commands that are off in this server."),
    ("botuser <name>", "Premium, staff only. Sets the bot's name in this server only."),
    ("botbanner (attach image)", "Premium, staff only. Saves a banner image for this server's bot cards."),
]
M.HELP_CATS["features"] = ("Server Tools", "sn_staff", FEATURE_HELP)
