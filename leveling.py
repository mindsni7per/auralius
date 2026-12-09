"""Leveling, in the style of Lurkr: chatting and time in voice give XP, each level can give roles,
with a leaderboard, rank cards, boosts for roles, ignored channels and roles, and staff tools.
Like extras.py and catfish.py, it reads the running bot through sys.modules["__main__"].
"""
import bisect
import copy
import random
import sys
import time

import discord
from discord.ext import commands, tasks

M = sys.modules["__main__"]
bot = M.bot
db, save, gold = M.db, M.save, M.gold

MAX_LEVEL = 200
PAGE = 10

# TABLE[n] is the total XP needed to reach level n. Each level needs more XP than the one before.
TABLE = []
_total = 0
for _i in range(MAX_LEVEL + 2):
    TABLE.append(_total)
    _total += 5 * _i * _i + 50 * _i + 100

DEFAULT_MESSAGE = "🎉 {mention} reached **level {level}**!"

DEFAULTS = {
    "enabled": True,
    "xp_min": 15,
    "xp_max": 25,
    "cooldown": 60,
    "multiplier": 1.0,
    "channel": None,            # None means level-up messages go where people chat
    "message": DEFAULT_MESSAGE,  # None means no level-up message
    "stack": True,              # keep every reward role, or only the highest one
    "rewards": {},              # level -> role id
    "bonus": {},                # role id -> XP multiplier
    "ignored_channels": [],
    "ignored_roles": [],
    "voice": False,
    "voice_min": 10,
    "voice_max": 20,
    "users": {},                # user id -> {"xp": int}
}

_last_xp = {}  # (guild id, user id) -> time of the last message that gave XP


def level_of(xp):
    """The level for a total amount of XP."""
    return min(MAX_LEVEL, bisect.bisect_right(TABLE, xp) - 1)


def cfg(data, guild_id):
    """Level settings for one server, stored under data["levels"]. Old levels from the features module are moved in."""
    store = data.setdefault("levels", {})
    c = store.setdefault(str(guild_id), {})
    old = data.get("features", {}).get(str(guild_id), {}).pop("levels", None)
    if old:
        c.setdefault("users", {}).update({k: {"xp": v.get("xp", 0)} for k, v in old.get("users", {}).items()})
        c.setdefault("rewards", {}).update({str(k): v for k, v in old.get("roles", {}).items()})
        if old.get("channel") and not c.get("channel"):
            c["channel"] = old["channel"]
    for key, value in DEFAULTS.items():
        if key not in c:
            c[key] = copy.deepcopy(value)
    return c


def fill(text, member, guild, level, xp):
    return (text.replace("{user}", member.display_name).replace("{mention}", member.mention)
            .replace("{level}", str(level)).replace("{server}", guild.name).replace("{xp}", str(xp)))


def _can_give(guild, role):
    return role is not None and not role.is_default() and guild.me.top_role > role


def _gain(c, member, lo, hi):
    """Random XP for one reward, with the server multiplier and the best role boost."""
    amount = random.randint(lo, hi) * c["multiplier"]
    best = 1.0
    for role in member.roles:
        boost = c["bonus"].get(str(role.id))
        if boost and boost > best:
            best = boost
    return max(1, round(amount * best))


def _ignored(c, member, channel):
    if channel is not None and channel.id in c["ignored_channels"]:
        return True
    return any(role.id in c["ignored_roles"] for role in member.roles)


async def apply_rewards(guild, member, c, level):
    """Gives the reward roles this level earns. With stacking off, only the highest one is kept."""
    rewards = {int(k): v for k, v in c["rewards"].items()}
    earned = sorted(lv for lv in rewards if lv <= level)
    if not earned:
        return
    if c["stack"]:
        give, take = [rewards[lv] for lv in earned], []
    else:
        give, take = [rewards[earned[-1]]], [rewards[lv] for lv in earned[:-1]]
    for rid in give:
        role = guild.get_role(rid)
        if _can_give(guild, role) and role not in member.roles:
            try:
                await member.add_roles(role, reason="Level reward")
            except discord.HTTPException:
                pass
    for rid in take:
        role = guild.get_role(rid)
        if _can_give(guild, role) and role in member.roles:
            try:
                await member.remove_roles(role, reason="Higher level reward")
            except discord.HTTPException:
                pass


async def _level_up(guild, member, c, level, xp, where):
    if c["message"]:
        channel = guild.get_channel(c["channel"]) if c["channel"] else where
        if channel is not None:
            try:
                await channel.send(embed=gold("Level up", fill(c["message"], member, guild, level, xp)))
            except discord.HTTPException:
                pass
    await apply_rewards(guild, member, c, level)


async def grant(guild, member, c, data, new_xp, where=None):
    """Sets a member's XP, saves it, then announces a level up and gives rewards. Returns the new level."""
    u = c["users"].setdefault(str(member.id), {"xp": 0})
    before = level_of(u["xp"])
    u["xp"] = max(0, int(new_xp))
    after = level_of(u["xp"])
    save(data)
    if after > before:
        await _level_up(guild, member, c, after, u["xp"], where)
    return after


@bot.listen("on_message")
async def leveling_listener(message):
    if message.author.bot or message.guild is None or not message.content:
        return
    if message.content.startswith(M.guild_prefix(message.guild)):
        return
    data = db()
    c = cfg(data, message.guild.id)
    member = message.author
    if not c["enabled"] or _ignored(c, member, message.channel):
        return
    key = (message.guild.id, member.id)
    now = time.time()
    if now - _last_xp.get(key, 0) < c["cooldown"]:
        return
    _last_xp[key] = now
    amount = _gain(c, member, c["xp_min"], c["xp_max"])
    new_xp = c["users"].get(str(member.id), {"xp": 0})["xp"] + amount
    await grant(message.guild, member, c, data, new_xp, message.channel)


@tasks.loop(seconds=60)
async def voice_xp_loop():
    """Gives voice XP to members who are talking in a voice channel with at least one other person."""
    data = db()
    changed = False
    pending = []
    for guild in bot.guilds:
        c = cfg(data, guild.id)
        if not c["enabled"] or not c["voice"]:
            continue
        for vc in guild.voice_channels:
            if vc.id in c["ignored_channels"]:
                continue
            humans = [m for m in vc.members if not m.bot]
            if len(humans) < 2:
                continue
            for member in humans:
                v = member.voice
                if v is None or v.afk or v.deaf or v.self_deaf or _ignored(c, member, None):
                    continue
                amount = _gain(c, member, c["voice_min"], c["voice_max"])
                u = c["users"].setdefault(str(member.id), {"xp": 0})
                before = level_of(u["xp"])
                u["xp"] += amount
                changed = True
                after = level_of(u["xp"])
                if after > before:
                    pending.append((guild, member, c, after, u["xp"]))
    if changed:
        save(data)
    for guild, member, c, level, xp in pending:
        await _level_up(guild, member, c, level, xp, None)


@bot.listen("on_ready")
async def leveling_start_voice():
    if not voice_xp_loop.is_running():
        voice_xp_loop.start()


# ================================================================
# RANK AND LEADERBOARD
# ================================================================

@bot.hybrid_command(name="rank", aliases=["level"])
@commands.guild_only()
async def rank_cmd(ctx, member: discord.Member = None):
    """Shows the level, XP and place of you or someone else."""
    member = member or ctx.author
    c = cfg(db(), ctx.guild.id)
    users = c["users"]
    xp = users.get(str(member.id), {"xp": 0})["xp"]
    lvl = level_of(xp)
    place = 1 + sum(1 for v in users.values() if v["xp"] > xp)
    if lvl >= MAX_LEVEL:
        done, need = 10, "Max level reached"
    else:
        start, nxt = TABLE[lvl], TABLE[lvl + 1]
        done = min(10, int(10 * (xp - start) / (nxt - start)))
        need = f"{nxt - xp} XP to level {lvl + 1}"
    bar = "█" * done + "░" * (10 - done)
    embed = gold(f"Rank · {member.display_name}", f"``{bar}``\n-# {need}")
    embed.add_field(name="Level", value=str(lvl))
    embed.add_field(name="XP", value=str(xp))
    embed.add_field(name="Place", value=f"#{place}")
    await ctx.send(embed=embed)


@bot.hybrid_group(name="levels", invoke_without_command=True)
@commands.guild_only()
async def levels_group(ctx):
    await ctx.send(embed=gold("Levels", "``levels top`` shows the leaderboard and ``rank`` shows your level. "
                                        "Staff settings are listed with ``levels settings``."))


@levels_group.command(name="top")
@commands.guild_only()
async def levels_top(ctx, page: int = 1):
    """Shows the leaderboard, ten members per page."""
    users = cfg(db(), ctx.guild.id)["users"]
    ranked = sorted(users.items(), key=lambda kv: -kv[1]["xp"])
    if not ranked:
        return await ctx.send("Nobody has any XP yet.")
    pages = (len(ranked) - 1) // PAGE + 1
    if not 1 <= page <= pages:
        return await ctx.send(f"Pick a page from 1 to {pages}.")
    start = (page - 1) * PAGE
    lines = []
    for i, (uid, u) in enumerate(ranked[start:start + PAGE], start + 1):
        lines.append(f"**{i}.** <@{uid}> · level {level_of(u['xp'])} · {u['xp']} XP")
    await ctx.send(embed=gold(f"Leaderboard · page {page} of {pages}", "\n".join(lines)))


# ================================================================
# STAFF SETTINGS
# ================================================================

def _on_off(text):
    value = (text or "").strip().lower()
    if value in ("on", "yes", "true", "enable", "enabled"):
        return True
    if value in ("off", "no", "false", "disable", "disabled"):
        return False
    return None


@levels_group.command(name="enable")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_enable(ctx):
    data = db()
    cfg(data, ctx.guild.id)["enabled"] = True
    save(data)
    await ctx.send("Levels are on. Chatting gives XP.")


@levels_group.command(name="disable")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_disable(ctx):
    data = db()
    cfg(data, ctx.guild.id)["enabled"] = False
    save(data)
    await ctx.send("Levels are off. Nobody gets XP until you turn them back on.")


@levels_group.command(name="xp")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_xp(ctx, minimum: int, maximum: int):
    """How much XP one message gives, picked at random between the two numbers."""
    if not 1 <= minimum <= maximum <= 1000:
        return await ctx.send("Pick two numbers from 1 to 1000, with the smaller one first.")
    data = db()
    c = cfg(data, ctx.guild.id)
    c["xp_min"], c["xp_max"] = minimum, maximum
    save(data)
    await ctx.send(f"A message gives {minimum} to {maximum} XP.")


@levels_group.command(name="cooldown")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_cooldown(ctx, seconds: int):
    """How long a member has to wait between messages that give XP."""
    if not 0 <= seconds <= 3600:
        return await ctx.send("Pick a cooldown from 0 to 3600 seconds.")
    data = db()
    cfg(data, ctx.guild.id)["cooldown"] = seconds
    save(data)
    await ctx.send(f"Members get XP once every {seconds} seconds.")


@levels_group.command(name="multiplier")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_multiplier(ctx, amount: float):
    """Scales all XP in this server. 2 means double XP, 0.5 means half."""
    if not 0.1 <= amount <= 10:
        return await ctx.send("Pick a multiplier from 0.1 to 10.")
    data = db()
    cfg(data, ctx.guild.id)["multiplier"] = amount
    save(data)
    await ctx.send(f"All XP is multiplied by {amount}.")


@levels_group.command(name="channel")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_channel(ctx, channel: discord.TextChannel = None):
    """Sends level-up messages to one channel. Leave it out to send them where people chat."""
    data = db()
    cfg(data, ctx.guild.id)["channel"] = channel.id if channel else None
    save(data)
    await ctx.send(f"Level-up messages go to {channel.mention}." if channel
                   else "Level-up messages go where people chat.")


@levels_group.command(name="message")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_message(ctx, *, text: str = None):
    """Sets the level-up text. Use {user}, {mention}, {level}, {server} or {xp}. Type off to turn it off."""
    data = db()
    c = cfg(data, ctx.guild.id)
    if text is None:
        shown = c["message"] or "Off"
        return await ctx.send(embed=gold("Level-up message", f"``{shown}``\n-# Placeholders: {{user}} {{mention}} "
                                                             "{{level}} {{server}} {{xp}}"))
    c["message"] = None if text.lower() == "off" else text[:500]
    save(data)
    await ctx.send("Level-up messages are off." if c["message"] is None else "Level-up message saved.")


@levels_group.command(name="reward")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def levels_reward(ctx, level: int, role: discord.Role):
    """Reaching this level gives the role."""
    if not 1 <= level <= MAX_LEVEL:
        return await ctx.send(f"Pick a level from 1 to {MAX_LEVEL}.")
    if not _can_give(ctx.guild, role):
        return await ctx.send("I can't give that role. Move my role above it first.")
    data = db()
    cfg(data, ctx.guild.id)["rewards"][str(level)] = role.id
    save(data)
    await ctx.send(f"Reaching level {level} gives {role.mention}.")


@levels_group.command(name="unreward")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def levels_unreward(ctx, level: int):
    data = db()
    if cfg(data, ctx.guild.id)["rewards"].pop(str(level), None) is None:
        return await ctx.send(f"No role is set for level {level}.")
    save(data)
    await ctx.send(f"Level {level} no longer gives a role.")


@levels_group.command(name="rewards")
@commands.guild_only()
async def levels_rewards(ctx):
    rewards = cfg(db(), ctx.guild.id)["rewards"]
    if not rewards:
        return await ctx.send("No level gives a role yet.")
    lines = [f"**Level {lv}** · <@&{rid}>" for lv, rid in sorted(rewards.items(), key=lambda kv: int(kv[0]))]
    await ctx.send(embed=gold("Level rewards", "\n".join(lines)))


@levels_group.command(name="stack")
@commands.guild_only()
@commands.has_permissions(manage_roles=True)
async def levels_stack(ctx, state: str):
    """on keeps every reward role. off keeps only the highest one."""
    value = _on_off(state)
    if value is None:
        return await ctx.send("Type ``on`` or ``off``.")
    data = db()
    cfg(data, ctx.guild.id)["stack"] = value
    save(data)
    await ctx.send("Reward roles stack." if value else "Only the highest reward role is kept.")


@levels_group.command(name="ignorechannel")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_ignorechannel(ctx, channel: discord.TextChannel):
    """Turns XP off in a channel. Use it again on the same channel to turn it back on."""
    data = db()
    ignored = cfg(data, ctx.guild.id)["ignored_channels"]
    if channel.id in ignored:
        ignored.remove(channel.id)
        msg = f"{channel.mention} gives XP again."
    else:
        ignored.append(channel.id)
        msg = f"{channel.mention} gives no XP now."
    save(data)
    await ctx.send(msg)


@levels_group.command(name="ignorerole")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_ignorerole(ctx, role: discord.Role):
    """Members with this role get no XP. Use it again on the same role to turn it back on."""
    data = db()
    ignored = cfg(data, ctx.guild.id)["ignored_roles"]
    if role.id in ignored:
        ignored.remove(role.id)
        msg = f"{role.mention} members get XP again."
    else:
        ignored.append(role.id)
        msg = f"{role.mention} members get no XP now."
    save(data)
    await ctx.send(msg)


@levels_group.command(name="ignored")
@commands.guild_only()
async def levels_ignored(ctx):
    c = cfg(db(), ctx.guild.id)
    chans = " ".join(f"<#{i}>" for i in c["ignored_channels"]) or "None"
    roles = " ".join(f"<@&{i}>" for i in c["ignored_roles"]) or "None"
    await ctx.send(embed=gold("Ignored for XP", f"**Channels:** {chans}\n**Roles:** {roles}"))


@levels_group.command(name="bonus")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_bonus(ctx, role: discord.Role, multiplier: float):
    """Members with this role get more XP. Use 1 to remove the boost."""
    if not 0.1 <= multiplier <= 10:
        return await ctx.send("Pick a boost from 0.1 to 10. Use 1 to remove it.")
    data = db()
    bonus = cfg(data, ctx.guild.id)["bonus"]
    if multiplier == 1:
        bonus.pop(str(role.id), None)
        msg = f"{role.mention} has no XP boost."
    else:
        bonus[str(role.id)] = multiplier
        msg = f"{role.mention} members get {multiplier}x XP."
    save(data)
    await ctx.send(msg)


@levels_group.command(name="voice")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_voice(ctx, state: str):
    """on gives XP for time in voice channels with at least two people. off turns it off."""
    value = _on_off(state)
    if value is None:
        return await ctx.send("Type ``on`` or ``off``.")
    data = db()
    cfg(data, ctx.guild.id)["voice"] = value
    save(data)
    await ctx.send("Voice XP is on." if value else "Voice XP is off.")


@levels_group.command(name="voicexp")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_voicexp(ctx, minimum: int, maximum: int):
    """XP for each minute in voice, picked at random between the two numbers."""
    if not 1 <= minimum <= maximum <= 1000:
        return await ctx.send("Pick two numbers from 1 to 1000, with the smaller one first.")
    data = db()
    c = cfg(data, ctx.guild.id)
    c["voice_min"], c["voice_max"] = minimum, maximum
    save(data)
    await ctx.send(f"Each minute in voice gives {minimum} to {maximum} XP.")


@levels_group.command(name="settings")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_settings(ctx):
    c = cfg(db(), ctx.guild.id)
    channel = f"<#{c['channel']}>" if c["channel"] else "Where people chat"
    lines = [
        f"**Levels:** {'On' if c['enabled'] else 'Off'}",
        f"**Message XP:** {c['xp_min']} to {c['xp_max']} every {c['cooldown']} seconds",
        f"**Voice XP:** {'On' if c['voice'] else 'Off'}, {c['voice_min']} to {c['voice_max']} a minute",
        f"**Multiplier:** {c['multiplier']}x",
        f"**Level-up channel:** {channel}",
        f"**Reward roles:** {'Stack' if c['stack'] else 'Highest only'}",
        f"**Rewards set:** {len(c['rewards'])}",
        f"**Boosted roles:** {len(c['bonus'])}",
    ]
    await ctx.send(embed=gold("Level settings", "\n".join(lines)))


# ================================================================
# STAFF TOOLS FOR MEMBERS' XP
# ================================================================

@levels_group.command(name="set")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_set(ctx, member: discord.Member, level: int):
    """Sets a member to the start of this level."""
    if not 0 <= level <= MAX_LEVEL:
        return await ctx.send(f"Pick a level from 0 to {MAX_LEVEL}.")
    data = db()
    c = cfg(data, ctx.guild.id)
    await grant(ctx.guild, member, c, data, TABLE[level], ctx.channel)
    await ctx.send(f"{member.mention} is now level {level}.")


@levels_group.command(name="setxp")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_setxp(ctx, member: discord.Member, xp: int):
    if xp < 0:
        return await ctx.send("XP can't be negative.")
    data = db()
    c = cfg(data, ctx.guild.id)
    await grant(ctx.guild, member, c, data, xp, ctx.channel)
    await ctx.send(f"{member.mention} now has {xp} XP.")


@levels_group.command(name="givexp")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_givexp(ctx, member: discord.Member, xp: int):
    if xp < 1:
        return await ctx.send("Pick at least 1 XP.")
    data = db()
    c = cfg(data, ctx.guild.id)
    current = c["users"].get(str(member.id), {"xp": 0})["xp"]
    await grant(ctx.guild, member, c, data, current + xp, ctx.channel)
    await ctx.send(f"Gave {member.mention} {xp} XP.")


@levels_group.command(name="takexp")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_takexp(ctx, member: discord.Member, xp: int):
    if xp < 1:
        return await ctx.send("Pick at least 1 XP.")
    data = db()
    c = cfg(data, ctx.guild.id)
    current = c["users"].get(str(member.id), {"xp": 0})["xp"]
    await grant(ctx.guild, member, c, data, current - xp, ctx.channel)
    await ctx.send(f"Took {xp} XP from {member.mention}.")


@levels_group.command(name="reset")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def levels_reset(ctx, member: discord.Member):
    """Clears one member's XP. Their reward roles stay."""
    data = db()
    cfg(data, ctx.guild.id)["users"].pop(str(member.id), None)
    save(data)
    await ctx.send(f"{member.mention}'s XP is cleared.")


@levels_group.command(name="resetall")
@commands.guild_only()
async def levels_resetall(ctx, confirm: str = None):
    """Clears everyone's XP in this server. Server owner only. Type confirm to do it."""
    if ctx.author.id not in (ctx.guild.owner_id, M.OWNER_ID):
        return await ctx.send("Only the server owner can do that.")
    if confirm != "confirm":
        return await ctx.send("This clears everyone's XP and can't be undone. Type ``levels resetall confirm`` to do it.")
    data = db()
    cfg(data, ctx.guild.id)["users"] = {}
    save(data)
    await ctx.send("Everyone's XP is cleared.")


LEVEL_HELP = [
    ("rank [member]", "Shows the level, XP and place of you or someone else. Also works as ``level``."),
    ("levels top [page]", "Shows the leaderboard, ten members per page."),
    ("levels rewards", "Lists the levels that give a role."),
    ("levels settings", "Staff only. Shows every level setting in this server."),
    ("levels enable / disable", "Staff only. Turns XP on or off for the whole server."),
    ("levels xp <minimum> <maximum>", "Staff only. XP per message, picked at random between the two numbers."),
    ("levels cooldown <seconds>", "Staff only. How long between messages that give XP."),
    ("levels multiplier <amount>", "Staff only. Scales all XP. 2 is double, 0.5 is half."),
    ("levels channel [channel]", "Staff only. Sends level-up messages to one channel. Leave it out for where people chat."),
    ("levels message [text] / off", "Staff only. Sets the level-up text. Placeholders: {user} {mention} {level} {server} {xp}."),
    ("levels reward <level> <role>", "Staff only. Reaching that level gives the role."),
    ("levels unreward <level>", "Staff only. Removes the role for that level."),
    ("levels stack on / off", "Staff only. On keeps every reward role. Off keeps only the highest."),
    ("levels ignorechannel <channel>", "Staff only. Turns XP off in a channel. Use it again to turn it back on."),
    ("levels ignorerole <role>", "Staff only. Members with the role get no XP. Use it again to turn it back on."),
    ("levels ignored", "Lists the channels and roles that give no XP."),
    ("levels bonus <role> <multiplier>", "Staff only. Members with the role get more XP. Use 1 to remove it."),
    ("levels voice on / off", "Staff only. Gives XP for time in voice with at least two people."),
    ("levels voicexp <minimum> <maximum>", "Staff only. XP for each minute in voice."),
    ("levels set <member> <level>", "Staff only. Sets a member to the start of a level."),
    ("levels setxp <member> <xp>", "Staff only. Sets a member's total XP."),
    ("levels givexp <member> <xp> / takexp", "Staff only. Adds or takes XP from a member."),
    ("levels reset <member>", "Staff only. Clears one member's XP."),
    ("levels resetall confirm", "Server owner only. Clears everyone's XP."),
]
M.HELP_CATS["levels"] = ("Levels", "sn_staff", LEVEL_HELP)
