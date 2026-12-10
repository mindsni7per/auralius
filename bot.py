import asyncio
import base64
import copy
import io
import json
import os
import random
import re
import time
import traceback
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import urllib.request

import discord
from discord import app_commands
from discord.ext import commands, tasks

import gifcards
import gifmaker
from gifcards import render_application_gif, render_question_gif

from functools import lru_cache
from PIL import Image, ImageDraw, ImageFilter


def load_env_file():
    here = os.path.dirname(os.path.abspath(__file__))
    for path in [os.path.join(here, ".env"), "/home/container/.env", "/.env", ".env"]:
        if os.path.exists(path):
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
            break

load_env_file()
TOKEN = os.getenv("DISCORD_TOKEN")
DATA_FILE = "vouches.json"

DIVIDER = "─" * 60

GOLD = 0xAF9F74
GREEN = 0x57F287
RED = 0xED4245
BLUE = GOLD
SILVER = GOLD
STYLE_COLORS = {"gold": GOLD, "silver": 0xBDC3C7, "blue": 0x5865F2, "green": GREEN, "red": RED}
DEFAULT_COOLDOWN = 60 * 60 * 24
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
PERMANENT = {"perm", "permanent", "lifetime", "forever"}
RANKS = [(0, "Unrated"), (1, "Newcomer"), (5, "Trusted"), (10, "Reliable"), (25, "Elite")]
DEFAULT_EMOJIS = {"title": "🤝", "by": "👤", "for": "🎯", "note": "📝", "total": "🔢", "divider": "━"}
PERIODS = {"day": 1, "week": 7, "month": 30}
REQ_FIELDS = {"role", "blocked_role", "extra_role", "extra_entries", "min_account", "min_server",
              "min_invites", "min_vouches", "min_messages", "min_messages_day", "min_messages_week",
              "min_messages_month", "bypass_role"}

DEFAULTS = {
    "vouches": [], "last": {}, "rewards": {}, "settings": {},
    "messages": {}, "msg_daily": {},
    "msg_settings": {"enabled": True, "minchars": 1, "cooldown": 0, "skipspam": False,
                     "skipemoji": False, "ignore": []},
    "proofs": [], "proof_roles": [], "proof_channel": None,
    "panels": {}, "tickets": {}, "ticket_log": None,
    "giveaways": {}, "gw_templates": {}, "gw_blacklist": [], "gw_hostroles": [], "gw_defaults": {},
    "warnings": {}, "case_count": 0,
    "temproles": [], "temprole_log": None,
    "joinping": [], "joinping_dm": {"enabled": False, "mode": "random", "start": None, "end": None,
                                    "messages": [], "channels": [], "index": 0},
    "invited_by": {}, "invite_counts": {},
    "ghostpings": [], "sticky": {},
    "embed_templates": {}, "loa_channel": None, "loa": {},
    "paid_tags": [], "boost": {"channel": None, "message": "Thanks for boosting, {user}!"},
    "antinuke": {"enabled": False, "limit": 3, "log": None},
    "stats": {"role": None, "channel": None, "message": None},
    "emoji_ids": {},
    "apps": {"settings": {}, "positions": {}, "applications": {}, "denied": {}, "next": 1},
}

intents = discord.Intents.default()
intents.members = True
intents.presences = True
intents.message_content = True
SUPPORT_URL = "https://discord.gg/5aGgNVH9nz"
DEFAULT_PREFIX = "a!"

def guild_prefix(guild):
    """The prefix for this server, or the default if none is set."""
    if guild is None:
        return DEFAULT_PREFIX
    return db().get("prefixes", {}).get(str(guild.id), DEFAULT_PREFIX)

async def get_prefix(bot_, message):
    custom = guild_prefix(message.guild)
    return commands.when_mentioned_or(custom)(bot_, message)

bot = commands.Bot(command_prefix=get_prefix, intents=intents, help_command=None)

invite_cache = {}
_ready_once = False
_msg_last = {}
_msg_text = {}
_nuke_hits = defaultdict(list)
_last_stats = 0

# ---------- storage and helpers ----------

_db_cache = {"mtime": None, "data": None}


def db():
    mtime = os.path.getmtime(DATA_FILE) if os.path.exists(DATA_FILE) else None
    if _db_cache["data"] is not None and _db_cache["mtime"] == mtime:
        return copy.deepcopy(_db_cache["data"])
    data = copy.deepcopy(DEFAULTS)
    if mtime is not None:
        with open(DATA_FILE) as f:
            loaded = json.load(f)
        for key, value in loaded.items():
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key].update(value)
            else:
                data[key] = value
    _db_cache["data"] = copy.deepcopy(data)
    _db_cache["mtime"] = mtime
    return data

def save(data):
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=60)).isoformat()
    data["msg_daily"] = {d: v for d, v in data["msg_daily"].items() if d >= cutoff}
    with open(DATA_FILE, "w") as f:
        json.dump(data, f)
    _db_cache["data"] = None
    _sync_apps_panel(data)

_apps_snapshot = {"value": None}

def _sync_apps_panel(data):
    """Re-draws the live applications panel whenever the applications data changes, whatever command changed it."""
    try:
        snap = json.dumps(data.get("apps", {}), sort_keys=True, default=str)
    except (TypeError, ValueError):
        return
    if snap == _apps_snapshot["value"]:
        return
    _apps_snapshot["value"] = snap
    st = data.get("apps", {}).get("settings", {})
    panels = list((st.get("panels") or {}).values()) or ([st["panel_msg"]] if st.get("panel_msg") else [])
    if not panels:
        return
    channel = bot.get_channel(panels[0]["channel"])
    if channel is None or channel.guild is None:
        return
    try:
        asyncio.get_running_loop().create_task(refresh_apps_panel(channel.guild, copy.deepcopy(data)))
    except RuntimeError:
        pass

def gold(title, desc=None):
    return discord.Embed(title=title, description=desc)

def gif(icon, **kw):
    # discord.File can only be sent once, so build a new one for every send
    return discord.File(gifcards.render_card_gif(icon, **kw), filename=f"{icon}.gif")

def next_id(items):
    return max((i["id"] for i in items), default=0) + 1

def next_case(data):
    data["case_count"] += 1
    return data["case_count"]

def parse_duration(text):
    total, num = 0, ""
    for ch in text.lower():
        if ch.isdigit():
            num += ch
        elif ch in UNITS and num:
            total += int(num) * UNITS[ch]
            num = ""
        else:
            return None
    if num or total <= 0:
        return None
    return total

def fmt_secs(s):
    for unit, size in (("week", 604800), ("day", 86400), ("hour", 3600), ("minute", 60)):
        if s >= size and s % size == 0:
            n = s // size
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return f"{s} seconds"

def parse_color(text):
    if not text:
        return None
    try:
        return int(text.strip().lstrip("#"), 16)
    except ValueError:
        return None

def in_hours(start, end):
    if start is None or end is None:
        return True
    h = datetime.now(timezone.utc).hour
    if start <= end:
        return start <= h < end
    return h >= start or h < end

def has_role(member, role_id):
    return any(r.id == role_id for r in member.roles)

def count_received(data, user_id):
    return sum(1 for v in data["vouches"] if v["target"] == user_id)

def rank_for(count):
    name = RANKS[0][1]
    for needed, rank_name in RANKS:
        if count >= needed:
            name = rank_name
    return name

def next_rank(count):
    for needed, rank_name in RANKS:
        if count < needed:
            return rank_name, needed
    return None, None

def is_staff(member):
    return member.guild_permissions.manage_guild

def can_post_proof(member, data):
    return is_staff(member) or any(r.id in data["proof_roles"] for r in member.roles)

def can_host(member, data):
    return is_staff(member) or any(r.id in data["gw_hostroles"] for r in member.roles)

def mentions(ids):
    return ", ".join(f"<@{i}>" for i in ids) if ids else "None"

def norm_period(p):
    p = (p or "all").lower()
    aliases = {"today": "day", "daily": "day", "weekly": "week", "monthly": "month",
               "alltime": "all", "all-time": "all"}
    p = aliases.get(p, p)
    return p if p in ("day", "week", "month", "all") else None

def messages_in(data, uid, period="all"):
    key = str(uid)
    if period == "all":
        return data["messages"].get(key, 0)
    today = datetime.now(timezone.utc).date()
    total = 0
    for i in range(PERIODS[period]):
        day = (today - timedelta(days=i)).isoformat()
        total += data["msg_daily"].get(day, {}).get(key, 0)
    return total

def period_counts(data, period):
    uids = set(data["messages"].keys())
    for bucket in data["msg_daily"].values():
        uids.update(bucket.keys())
    counts = Counter()
    for uid in uids:
        n = messages_in(data, uid, period)
        if n > 0:
            counts[int(uid)] = n
    return counts

def vouch_emojis(data):
    emojis = dict(DEFAULT_EMOJIS)
    emojis.update(data["settings"].get("emojis", {}))
    return emojis

def build_req(**kw):
    out = {}
    for key, value in kw.items():
        if value is None:
            continue
        if isinstance(value, discord.Role):
            value = value.id
        elif key in ("min_account", "min_server"):
            secs = parse_duration(str(value))
            if not secs:
                raise ValueError(f"Invalid duration for {key}. Use something like ``7d`` or ``12h``.")
            value = secs
        out[key] = value
    return out

def requirement_text(req):
    lines = []
    if req.get("role"):
        lines.append(f"Must have <@&{req['role']}>")
    if req.get("blocked_role"):
        lines.append(f"Cannot have <@&{req['blocked_role']}>")
    if req.get("min_account"):
        lines.append(f"Account older than {fmt_secs(req['min_account'])}")
    if req.get("min_server"):
        lines.append(f"In the server for {fmt_secs(req['min_server'])}")
    if req.get("min_invites"):
        lines.append(f"At least {req['min_invites']} invites")
    if req.get("min_vouches"):
        lines.append(f"At least {req['min_vouches']} vouches")
    if req.get("min_messages"):
        lines.append(f"At least {req['min_messages']} messages")
    for p in PERIODS:
        n = req.get(f"min_messages_{p}")
        if n:
            lines.append(f"At least {n} messages this {p}")
    if req.get("extra_role") and req.get("extra_entries"):
        lines.append(f"<@&{req['extra_role']}> gets {req['extra_entries']} extra entries")
    if req.get("bypass_role"):
        lines.append(f"<@&{req['bypass_role']}> skips the requirements")
    return lines or ["Anyone can enter"]

async def _noop(interaction):
    pass

def buttons_view(*items):
    view = discord.ui.View(timeout=None)
    for label, custom_id, style in items:
        button = discord.ui.Button(label=label, custom_id=custom_id, style=style)
        button.callback = _noop
        view.add_item(button)
    return view

async def refresh_giveaway(g, message_id, view=None):
    channel = bot.get_channel(g["channel"])
    if not channel:
        return
    try:
        msg = await channel.fetch_message(int(message_id))
        if view is None:
            await msg.edit(embed=giveaway_embed(g), classic=True)
        else:
            await msg.edit(embed=giveaway_embed(g), view=view, classic=True)
    except discord.HTTPException:
        pass

EMOJI_ALIASES = {
    "sn_overview": "sn_overview",
    "sn_community": "sn_community",
    "sn_tickets": "sn_tickets",
    "sn_giveaways": "sn_giveaways",
    "sn_roles": "sn_roles",
    "sn_mod": "sn_mod",
    "sn_staff": "sn_staff",
    "sn_fun": "sn_fun",
}

def guild_emoji(guild, name):
    """The server's own emoji first, then the bot's application emoji, then the unicode fallback."""
    alias = EMOJI_ALIASES.get(name)
    if guild and alias:
        found = discord.utils.find(lambda e: e.name.lower() == alias.lower(), guild.emojis)
        if found:
            return found
    if alias:
        app = APP_EMOJI_CACHE.get(alias) or db().get("app_emojis", {}).get(alias)
        if app:
            return discord.PartialEmoji(name=alias, id=app["id"], animated=app["animated"])
    info = db()["emoji_ids"].get(str(guild.id), {}).get(name) if guild else None
    if info:
        return discord.PartialEmoji(name=name, id=info["id"], animated=info["animated"])
    return EMOJI_SPECS[name][2]

APP_EMOJI_CACHE = {}

def sb(guild, name, fallback):
    """Your sb_ emoji: this server's copy first, then the bot's application emoji, then the fallback."""
    if guild is not None:
        found = discord.utils.find(lambda e: e.name.lower() == name.lower(), guild.emojis)
        if found:
            return str(found)
    app = APP_EMOJI_CACHE.get(name) or db().get("app_emojis", {}).get(name)
    if app:
        return str(discord.PartialEmoji(name=name, id=app["id"], animated=app["animated"]))
    return fallback

def ce(guild, name):
    """Custom server emoji as text for embed titles and descriptions, or the unicode fallback."""
    return str(guild_emoji(guild, name))

# ---------- events ----------

@bot.event
async def on_ready():
    global _ready_once
    print(f"Logged in as {bot.user} · discord.py {discord.__version__}")
    if not _ready_once:
        _ready_once = True
        fill_descriptions()
        await load_app_emojis()
        try:
            await asyncio.to_thread(lambda: [cd_white_bytes(n) for n in (1, 2, 3, 4)])
        except Exception as e:
            print(f"Colordice warm-up failed: {e}")
        for guild in bot.guilds:
            bot.tree.copy_global_to(guild=guild)
            try:
                await bot.tree.sync(guild=guild)
            except discord.HTTPException as e:
                print(f"Slash sync failed for {guild.name}: {e}")
            try:
                invite_cache[guild.id] = {i.code: i.uses for i in await guild.invites()}
            except discord.HTTPException:
                pass
        background.start()

@bot.listen("on_message")
async def count_messages(message):
    if message.author.bot or not message.guild:
        return
    data = db()
    s = data["msg_settings"]
    if not s["enabled"] or message.channel.id in s["ignore"]:
        return
    content = message.content.strip()
    if len(content) < s["minchars"]:
        return
    if s["skipemoji"] and not any(ch.isalnum() for ch in content):
        return
    uid = message.author.id
    now = time.time()
    if now - _msg_last.get(uid, 0) < s["cooldown"]:
        return
    if s["skipspam"] and _msg_text.get(uid) == content:
        return
    _msg_last[uid] = now
    _msg_text[uid] = content
    key = str(uid)
    data["messages"][key] = data["messages"].get(key, 0) + 1
    day = datetime.now(timezone.utc).date().isoformat()
    bucket = data["msg_daily"].setdefault(day, {})
    bucket[key] = bucket.get(key, 0) + 1
    save(data)

@bot.listen("on_message")
async def repost_sticky(message):
    if message.author.bot or not message.guild:
        return
    data = db()
    st = data["sticky"].get(str(message.channel.id))
    if not st:
        return
    if st.get("last"):
        try:
            old = await message.channel.fetch_message(st["last"])
            await old.delete()
        except discord.HTTPException:
            pass
    if st.get("animated"):
        new = await message.channel.send(embed=discord.Embed(description=st["text"], color=GOLD))
    else:
        new = await message.channel.send(st["text"])
    data = db()
    if str(message.channel.id) in data["sticky"]:
        data["sticky"][str(message.channel.id)]["last"] = new.id
        save(data)

@bot.listen("on_member_join")
async def on_join(member):
    data = db()
    for jp in data["joinping"]:
        channel = member.guild.get_channel(jp["channel"])
        if channel:
            text = jp["message"].replace("{user}", member.mention)
            try:
                await channel.send(text, delete_after=jp["delete"] or None)
            except discord.HTTPException:
                pass
    inviter = None
    try:
        current = await member.guild.invites()
    except discord.HTTPException:
        current = []
    old = invite_cache.get(member.guild.id, {})
    for inv in current:
        if inv.inviter and inv.uses > old.get(inv.code, 0):
            inviter = inv.inviter
            break
    invite_cache[member.guild.id] = {i.code: i.uses for i in current}
    if inviter and not member.bot:
        data["invited_by"][str(member.id)] = inviter.id
        key = str(inviter.id)
        data["invite_counts"][key] = data["invite_counts"].get(key, 0) + 1
    save(data)

@bot.listen("on_member_join")
async def welcome_dm(member):
    if member.bot:
        return
    data = db()
    cfg = data["joinping_dm"]
    if not cfg["enabled"] or not cfg["messages"]:
        return
    usable = []
    for m in cfg["messages"]:
        start = m.get("start") if m.get("start") is not None else cfg.get("start")
        end = m.get("end") if m.get("end") is not None else cfg.get("end")
        if in_hours(start, end):
            usable.append(m["text"])
    if not usable:
        return
    if cfg["mode"] == "order":
        text = usable[cfg.get("index", 0) % len(usable)]
        cfg["index"] = cfg.get("index", 0) + 1
        save(data)
    else:
        text = random.choice(usable)
    text = text.replace("{user}", member.mention)
    try:
        await member.send(text)
    except discord.HTTPException:
        pass
    for cid in cfg["channels"]:
        channel = member.guild.get_channel(cid)
        if channel:
            try:
                await channel.send(text)
            except discord.HTTPException:
                pass

@bot.listen("on_member_update")
async def boost_message(before, after):
    if before.premium_since is None and after.premium_since is not None:
        cfg = db()["boost"]
        if cfg["channel"]:
            channel = after.guild.get_channel(cfg["channel"])
            if channel:
                try:
                    await channel.send(file=gif("diamond", kicker="Server boosted", title="Thank you!",
                                                fields=[("Booster", after.display_name)],
                                                pills=[(f"Level {after.guild.premium_tier}", True)],
                                                accent="blue"))
                except discord.HTTPException:
                    pass

def nuke_cfg(data, guild_id):
    """Anti-nuke settings for one server. Stored per server, so one server never changes another."""
    return data.setdefault("antinuke_guilds", {}).setdefault(
        str(guild_id), {"enabled": False, "limit": 3, "log": None, "whitelist": []})

def nuke_exempt(guild, user):
    """The server owner, the bot, the bot owner and whitelisted users are never punished."""
    if user.id in (guild.owner_id, bot.user.id, OWNER_ID):
        return True
    return user.id in nuke_cfg(db(), guild.id).get("whitelist", [])

async def nuke_check(guild, action, label):
    cfg = nuke_cfg(db(), guild.id)
    if not cfg["enabled"]:
        return
    executor = None
    try:
        async for entry in guild.audit_logs(limit=1, action=action):
            executor = entry.user
    except discord.HTTPException:
        return
    if executor is None or nuke_exempt(guild, executor):
        return
    now = time.time()
    key = (guild.id, executor.id)
    hits = [t for t in _nuke_hits[key] if now - t < 10]
    hits.append(now)
    _nuke_hits[key] = hits
    if len(hits) <= cfg["limit"]:
        return
    _nuke_hits[key] = []
    member = guild.get_member(executor.id)
    if member:
        try:
            await member.edit(roles=[], reason=f"Anti-nuke: mass {label}")
        except discord.HTTPException:
            pass
    if cfg["log"]:
        log = guild.get_channel(cfg["log"])
        if log:
            await log.send(file=gif("shield", kicker="Anti-nuke triggered", title="Roles removed",
                                    fields=[("User", str(executor)), ("Action", f"Mass {label}")],
                                    pills=[("All roles removed", True)], accent="red"))

@bot.listen("on_guild_role_delete")
async def nuke_roles(role):
    await nuke_check(role.guild, discord.AuditLogAction.role_delete, "role deletes")

@bot.listen("on_member_ban")
async def nuke_bans(guild, user):
    await nuke_check(guild, discord.AuditLogAction.ban, "bans")

@bot.listen("on_interaction")
async def handle_components(interaction):
    if interaction.type != discord.InteractionType.component:
        return
    cid = interaction.data.get("custom_id", "")
    try:
        if cid == "gw:join":
            await join_giveaway(interaction)
        elif cid == "gw:participants":
            await show_participants(interaction)
        elif cid.startswith("panel:"):
            await open_ticket(interaction, cid)
        elif cid.startswith("panelsel:"):
            await open_ticket_at(interaction, cid.split(":", 1)[1], interaction.data["values"][0])
        elif cid == "ticket:claim":
            msg = await claim_ticket(interaction.channel, interaction.user)
            await interaction.response.send_message(msg)
        elif cid == "ticket:close":
            await interaction.response.defer()
            await close_ticket(interaction.channel, interaction.user, "Closed with button")
        elif cid == "loa:apply":
            await interaction.response.send_modal(LOAModal(interaction.guild))
        elif cid.startswith("loa:submit:"):
            await loa_submit(interaction, int(cid.split(":")[2]))
        elif cid.startswith("loa:cancel:"):
            await loa_cancel(interaction, int(cid.split(":")[2]))
        elif cid.startswith("loa:approve:") or cid.startswith("loa:deny:"):
            await decide_loa(interaction, cid)
        elif cid.startswith("admin:"):
            section = cid.split(":", 1)[1]
            await interaction.response.send_message(ADMIN_HELP.get(section, "Unknown section."), ephemeral=True)
        elif cid == "apps:apply":
            await apps_pick(interaction)
        elif cid.startswith("apps:qedit:"):
            await open_questions_modal(interaction, cid[len("apps:qedit:"):])
        elif cid.startswith("apps:"):
            parts = cid.split(":")
            if parts[1] in ("accept", "deny"):
                await apps_decide(interaction, parts[1], int(parts[2]))
            elif parts[1] == "submit":
                await apps_submit(interaction, int(parts[2]))
            elif parts[1] == "start":
                await apps_start(interaction, int(parts[2]))
            elif parts[1] == "cancel":
                await apps_cancel(interaction, int(parts[2]))
        elif cid.startswith("vm:"):
            await vm_interact(interaction, cid)
        elif cid.startswith("wel:"):
            await wel_interact(interaction, cid)
        elif cid.startswith("colordice:"):
            await colordice_interact(interaction, cid)
        elif cid == "lb:pick":
            await leaderboard_pick(interaction)
        elif cid.startswith("ttt:"):
            await ttt_interact(interaction, cid)
    except Exception as e:
        print(f"Button error ({cid}): {e}")
        traceback.print_exc()

ADMIN_HELP = {
    "loa": "**LOA:** ``loa setup`` sets the channel, leave role, max days, nickname tag and approve role. ``loa panel`` posts the LOA Apply button. Members press it or run ``loa apply``.",
    "paid": "**Paid role tags:** ``paidtag add <role> <label>``, ``paidtag remove <role>``, ``paidtag list``.",
    "antinuke": "**Anti-nuke:** ``antinuke enable``, ``antinuke disable``, ``antinuke limit <count>``, ``antinuke log <channel>``, ``antinuke status``, ``antinuke allow <user>``.",
    "boost": "**Boost messages:** ``boost channel <channel>``, ``boost message <text>``, ``boost test``. Use ``{user}`` for the mention.",
    "giveaways": "**Giveaways:** ``giveaway create``, ``giveaway list``, ``giveaway defaults``, ``giveaway template ...``, ``wheel``.",
}

_loa_drafts = {}
_loa_active = set()

def loa_cfg(data):
    return data.setdefault("loa_cfg", {})

def loa_status_embed(start, end, status):
    embed = gold("Leave of absence")
    embed.add_field(name="Begun", value=start)
    embed.add_field(name="Ending", value=end)
    embed.add_field(name="Status", value=status, inline=False)
    return embed

def loa_settings_embed(cfg):
    embed = gold("Leave of absence settings")
    embed.add_field(name="Channel", value=f"<#{cfg['channel']}>" if cfg.get("channel") else "Not set")
    embed.add_field(name="Leave role", value=f"<@&{cfg['role']}>" if cfg.get("role") else "None")
    embed.add_field(name="Max days", value=str(cfg.get("maxdays", 30)))
    embed.add_field(name="Nickname tag", value=cfg.get("tag", "ex-{loa} [user]"))
    embed.add_field(name="Approve role", inline=False,
                    value=f"<@&{cfg['approverole']}>" if cfg.get("approverole") else "Administrators only")
    return embed

def loa_notice(guild, title, text, icon, fallback):
    """Small gold notice. Uses this server's emoji first, then the application emoji."""
    return gold(f"{sb(guild, icon, fallback)} {title}", text)

class LOAModal(discord.ui.Modal, title="Leave of absence"):
    start_date = discord.ui.TextInput(label="Start date", placeholder="YYYY-MM-DD", max_length=10)
    end_date = discord.ui.TextInput(label="End date", placeholder="YYYY-MM-DD", max_length=10)
    reason = discord.ui.TextInput(label="Reason", style=discord.TextStyle.paragraph,
                                  placeholder="Tell us why you need leave", max_length=500)

    def __init__(self, guild):
        super().__init__()
        self.target_guild = guild

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild or self.target_guild
        data = db()
        cfg = loa_cfg(data)
        uid = interaction.user.id
        try:
            start = datetime.strptime(self.start_date.value.strip(), "%Y-%m-%d").date()
            end = datetime.strptime(self.end_date.value.strip(), "%Y-%m-%d").date()
        except ValueError:
            return await interaction.response.send_message(
                embed=loa_notice(guild, "Wrong format", "Use the date format YYYY-MM-DD, for example 2026-12-01.",
                                 "sb_X", "❌"), ephemeral=True)
        if end < start:
            return await interaction.response.send_message(
                embed=loa_notice(guild, "Not submitted", "The end date is before the start date.", "sb_X", "❌"),
                ephemeral=True)
        maxdays = cfg.get("maxdays", 30)
        days = (end - start).days + 1
        if days > maxdays:
            return await interaction.response.send_message(
                embed=loa_notice(guild, "Not submitted", f"Leave can be at most {maxdays} day(s). Your request was "
                                 f"{days} day(s).", "sb_X", "❌"), ephemeral=True)
        existing = data["loa"].get(str(uid))
        if existing and existing["status"] == "Pending":
            return await interaction.response.send_message(
                embed=loa_notice(guild, "Not submitted", "You already have a request waiting for a decision.",
                                 "sb_X", "❌"), ephemeral=True)
        channel = guild.get_channel(cfg.get("channel") or 0) if guild else None
        if not channel:
            return await interaction.response.send_message(
                embed=loa_notice(guild, "Not submitted", "The LOA channel is missing. Ask staff to run ``loa setup``.",
                                 "sb_X", "❌"), ephemeral=True)
        reason = self.reason.value.strip()[:500] or "No reason given"
        ping = f"<@&{cfg['approverole']}>" if cfg.get("approverole") else None
        view = buttons_view(("Approve", f"loa:approve:{uid}", discord.ButtonStyle.success),
                            ("Deny", f"loa:deny:{uid}", discord.ButtonStyle.danger))
        prefix = f"{ping} " if ping else ""
        msg = await channel.send(content=f"{prefix}**Reason:** {reason}",
                                 file=gif("calendar",
                                          kicker=f"Leave of absence · {interaction.user.display_name}",
                                          title="Pending",
                                          fields=[("Reason", " ".join(reason.split()))],
                                          pills=[(f"Begins {start.isoformat()}", False),
                                                 (f"Ends {end.isoformat()}", True)]),
                                 view=view)
        data["loa"][str(uid)] = {"status": "Pending", "start": start.isoformat(), "end": end.isoformat(),
                                 "reason": reason, "guild": guild.id, "message": msg.id,
                                 "channel": channel.id, "dm_message": None}
        save(data)
        await interaction.response.send_message(
            embed=loa_notice(guild, "LOA submitted", "Staff have been notified. Your request is in the leave channel.",
                             "sb_check", "✅"), ephemeral=True)

async def loa_begin(user, guild):
    data = db()
    cfg = loa_cfg(data)
    if not cfg.get("channel"):
        return False, "Leave of absence isn't set up yet. A staff member must run ``loa setup``."
    if user.id in _loa_active:
        return False, "You already have a leave of absence request in progress."
    existing = data["loa"].get(str(user.id))
    if existing and existing["status"] == "Pending":
        return False, "You already have a request waiting for a decision."
    try:
        dm = await user.create_dm()
        await dm.send(embed=gold("Leave of absence",
                                 f"Answer three questions here. The maximum length is {cfg.get('maxdays', 30)} day(s)."))
    except discord.HTTPException:
        return False, "I can't DM you. Open your DMs and try again."
    asyncio.create_task(run_loa(user, guild.id))
    return True, "Check your DMs. Your first question is waiting there."

async def run_loa(user, guild_id):
    _loa_active.add(user.id)
    try:
        await _run_loa(user, guild_id)
    finally:
        _loa_active.discard(user.id)

async def _run_loa(user, guild_id):
    maxdays = loa_cfg(db()).get("maxdays", 30)
    dm = await user.create_dm()
    answers = {}
    questions = [("start", "Start date (YYYY-MM-DD)"), ("end", "End date (YYYY-MM-DD)"),
                 ("reason", "Reason for leave")]
    for key, text in questions:
        await dm.send(embed=gold(f"LOA question: {text}"))
        while True:
            try:
                msg = await bot.wait_for(
                    "message", timeout=900,
                    check=lambda m, uid=user.id: m.author.id == uid and isinstance(m.channel, discord.DMChannel))
            except asyncio.TimeoutError:
                return await dm.send(embed=gold(f"{sb(None, 'sb_sleepy', '💬')} LOA cancelled", "No answer in time. Press LOA Apply to start again."))
            value = msg.content.strip()
            if key == "reason":
                answers[key] = value[:500] or "No reason given"
                break
            try:
                answers[key] = datetime.strptime(value, "%Y-%m-%d").date()
                break
            except ValueError:
                await dm.send(embed=gold(f"{sb(None, 'sb_X', '❌')} Wrong format", "Use the date format YYYY-MM-DD, for example 2026-12-01."))

    start, end = answers["start"], answers["end"]
    if end < start:
        return await dm.send(embed=gold(f"{sb(None, 'sb_X', '❌')} LOA not submitted",
                                        "The end date is before the start date. Press LOA Apply to try again."))
    days = (end - start).days + 1
    if days > maxdays:
        return await dm.send(embed=gold(f"{sb(None, 'sb_X', '❌')} LOA not submitted",
                                        f"Leave can be at most {maxdays} day(s). Your request was {days} day(s)."))
    _loa_drafts[user.id] = {"guild": guild_id, "start": start.isoformat(), "end": end.isoformat(),
                            "reason": answers["reason"]}
    view = buttons_view(("Submit", f"loa:submit:{user.id}", discord.ButtonStyle.success),
                        ("Cancel", f"loa:cancel:{user.id}", discord.ButtonStyle.danger))
    embed = loa_status_embed(start.isoformat(), end.isoformat(), "Not submitted")
    embed.add_field(name="Reason", value=answers["reason"], inline=False)
    embed.set_footer(text="Press Submit to send it to staff.")
    await dm.send(embed=embed, view=view)

async def loa_submit(interaction, uid):
    draft = _loa_drafts.get(uid)
    if interaction.user.id != uid or not draft:
        return await interaction.response.send_message("This request can't be submitted.", ephemeral=True)
    data = db()
    cfg = loa_cfg(data)
    existing = data["loa"].get(str(uid))
    if existing and existing["status"] == "Pending":
        _loa_drafts.pop(uid, None)
        return await interaction.response.send_message("You already have a request waiting for a decision.",
                                                       ephemeral=True)
    guild = bot.get_guild(draft["guild"])
    channel = guild.get_channel(cfg.get("channel") or 0) if guild else None
    if not channel:
        return await interaction.response.send_message(
            "The LOA channel is missing. Ask staff to run ``loa setup`` again.", ephemeral=True)
    _loa_drafts.pop(uid, None)
    ping = f"<@&{cfg['approverole']}>" if cfg.get("approverole") else None
    view = buttons_view(("Approve", f"loa:approve:{uid}", discord.ButtonStyle.success),
                        ("Deny", f"loa:deny:{uid}", discord.ButtonStyle.danger))
    reason_line = " ".join(draft["reason"].split())
    prefix = f"{ping} " if ping else ""
    msg = await channel.send(content=f"{prefix}**Reason:** {draft['reason']}",
                             file=gif("calendar",
                                      kicker=f"Leave of absence · {interaction.user.display_name}",
                                      title="Pending",
                                      fields=[("Reason", reason_line)],
                                      pills=[(f"Begins {draft['start']}", False),
                                             (f"Ends {draft['end']}", True)]),
                             view=view)
    data["loa"][str(uid)] = {"status": "Pending", "start": draft["start"], "end": draft["end"],
                             "reason": draft["reason"], "guild": guild.id, "message": msg.id,
                             "channel": channel.id, "dm_message": interaction.message.id}
    save(data)
    await interaction.response.edit_message(embed=loa_status_embed(draft["start"], draft["end"], "Pending"),
                                            view=None)

async def loa_cancel(interaction, uid):
    if interaction.user.id != uid:
        return await interaction.response.send_message("This isn't your request.", ephemeral=True)
    _loa_drafts.pop(uid, None)
    await interaction.response.edit_message(embed=gold(f"{sb(interaction.guild, 'sb_sleepy', '💬')} LOA cancelled"), view=None)

async def decide_loa(interaction, cid):
    _, action, uid_s = cid.split(":")
    uid = int(uid_s)
    data = db()
    cfg = loa_cfg(data)
    approver = interaction.user
    allowed = is_staff(approver) or bool(cfg.get("approverole") and has_role(approver, cfg["approverole"]))
    if not allowed:
        return await interaction.response.send_message(
            "Only administrators or the approve role can decide LOA requests.", ephemeral=True)
    req = data["loa"].get(str(uid))
    if not req or req["status"] != "Pending":
        return await interaction.response.send_message("This request was already decided.", ephemeral=True)

    guild = interaction.guild
    approved = action == "approve"
    req["status"] = "Approved" if approved else "Denied"
    req["decided_by"] = approver.id
    target = guild.get_member(uid)
    if approved and target:
        role = guild.get_role(cfg["role"]) if cfg.get("role") else None
        if role:
            try:
                await target.add_roles(role, reason="Approved leave of absence")
            except discord.HTTPException:
                pass
            expires = datetime.strptime(req["end"], "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
            data["temproles"] = [e for e in data["temproles"]
                                 if not (e["user"] == uid and e["role"] == role.id)]
            data["temproles"].append({"guild": guild.id, "user": uid, "role": role.id,
                                      "expires": expires.timestamp()})
        if cfg.get("tag"):
            nick = cfg["tag"].replace("[user]", target.display_name).replace("{loa}", "LOA")[:32]
            try:
                await target.edit(nick=nick, reason="Approved leave of absence")
            except discord.HTTPException:
                pass
    save(data)

    mascot_path = os.path.join(EMOJI_DIR, "sb_approve.gif" if approved else "sb_denied.gif")
    await interaction.response.edit_message(embed=None, view=None, attachments=[gif(
        "approve" if approved else "deny", kicker="Leave of absence", title=req["status"],
        fields=[("Member", target.display_name if target else str(uid)), ("By", approver.display_name)],
        pills=[(req["status"], True)], accent="green" if approved else "red",
        mascot=mascot_path if os.path.exists(mascot_path) else None)])
    if req.get("dm_message"):
        try:
            user = await bot.fetch_user(uid)
            dm = await user.create_dm()
            dm_msg = await dm.fetch_message(req["dm_message"])
            await dm_msg.edit(embed=loa_status_embed(req["start"], req["end"], req["status"]))
        except discord.HTTPException:
            pass

def fill_descriptions():
    for cmd in bot.walk_commands():
        if not cmd.description or cmd.description == "…":
            cmd.description = (cmd.help or f"{cmd.qualified_name} command").split("\n")[0][:100]
    for app in bot.tree.walk_commands():
        if not app.description or app.description == "…":
            app.description = f"{app.qualified_name} command"[:100]
        for param in getattr(app, "parameters", []):
            if not param.description or param.description == "…":
                try:
                    param.description = param.name.replace("_", " ")[:100]
                except Exception:
                    pass

@bot.tree.error
async def on_app_error(interaction, error):
    original = getattr(error, "original", error)
    if isinstance(original, (app_commands.MissingPermissions, commands.MissingPermissions, commands.CheckFailure)):
        text = "You don't have permission to do that."
    else:
        traceback.print_exception(type(original), original, original.__traceback__)
        text = f"Something went wrong: ``{type(original).__name__}: {str(original)[:150]}``"
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)

@bot.event
async def on_command_error(ctx, error):
    original = getattr(error, "original", error)
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.DisabledCommand):
        await ctx.send("That command is turned off in this server. Staff can turn it on with ``enable``.")
    elif isinstance(error, commands.CheckFailure):
        await ctx.send("You don't have permission to do that.")
    elif isinstance(error, commands.TooManyArguments):
        await ctx.send("Too many arguments. Put multi-word text in quotes.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"Missing argument: ``{error.param.name}``.")
    elif isinstance(error, (commands.MemberNotFound, commands.UserNotFound, commands.RoleNotFound,
                            commands.ChannelNotFound, commands.BadArgument)):
        await ctx.send(f"Invalid input: {error}")
    else:
        # Print the full error to the console and show a short version in chat, so failures are never silent.
        traceback.print_exception(type(original), original, original.__traceback__)
        try:
            await ctx.send(f"Something went wrong: ``{type(original).__name__}: {str(original)[:150]}``")
        except discord.HTTPException:
            pass

# ---------- background tasks ----------

async def expire_temproles():
    data = db()
    now = time.time()
    changed = False
    for entry in list(data["temproles"]):
        if entry["expires"] and entry["expires"] <= now:
            guild = bot.get_guild(entry["guild"])
            member = guild.get_member(entry["user"]) if guild else None
            role = guild.get_role(entry["role"]) if guild else None
            if member and role:
                try:
                    await member.remove_roles(role, reason="Temporary role expired")
                except discord.HTTPException:
                    pass
            if data["temprole_log"] and guild:
                log = guild.get_channel(data["temprole_log"])
                if log:
                    await log.send(file=gif("hourglass", kicker="Temporary role", title="Role expired",
                                            fields=[("User", member.display_name if member else str(entry["user"])),
                                                    ("Role", role.name if role else str(entry["role"]))],
                                            pills=[("Removed automatically", False)], accent="red"))
            data["temproles"].remove(entry)
            changed = True
    if changed:
        save(data)

async def run_ghosts():
    data = db()
    now = time.time()
    changed = False
    keep = []
    for g in data["ghostpings"]:
        if g.get("until") and now >= g["until"]:
            changed = True
            continue
        keep.append(g)
        if now < g["next"]:
            continue
        channel = bot.get_channel(g["channel"])
        if channel:
            try:
                msg = await channel.send(f"<@&{g['role']}> {g['message']}")
                if g["delete"]:
                    await msg.delete(delay=g["delete"])
                else:
                    await msg.delete()
            except discord.HTTPException:
                pass
        g["next"] = now + g["every"]
        changed = True
    if changed:
        data["ghostpings"] = keep
        save(data)

def stats_embed(guild, role=None):
    humans = sum(1 for m in guild.members if not m.bot)
    online = sum(1 for m in guild.members if m.status != discord.Status.offline)
    embed = gold("Server stats")
    embed.add_field(name="Total members", value=str(guild.member_count))
    embed.add_field(name="People", value=str(humans))
    embed.add_field(name="Bots", value=str(len(guild.members) - humans))
    embed.add_field(name="Online", value=str(online))
    if role:
        embed.add_field(name=f"Members with {role.name}", value=str(len(role.members)), inline=False)
    return embed

async def update_stats():
    global _last_stats
    if time.time() - _last_stats < 600:
        return
    _last_stats = time.time()
    cfg = db()["stats"]
    if not cfg["channel"] or not cfg["message"]:
        return
    channel = bot.get_channel(cfg["channel"])
    if not channel:
        return
    role = channel.guild.get_role(cfg["role"]) if cfg.get("role") else None
    try:
        msg = await channel.fetch_message(cfg["message"])
        await msg.edit(embed=stats_embed(channel.guild, role))
    except discord.HTTPException:
        pass

@tasks.loop(seconds=30)
async def background():
    await expire_temproles()
    data = db()
    now = time.time()
    due = [mid for mid, g in data["giveaways"].items()
           if not g["ended"] and not g["cancelled"] and g["ends"] <= now]
    for mid in due:
        await end_giveaway(mid)
    await run_ghosts()
    await update_stats()

# ---------- vouch ----------

@bot.hybrid_group(name="vouch", invoke_without_command=True)
async def vouch(ctx):
    await ctx.send("Usage: ``vouch add``, ``vouch profile``, ``vouch top``, ``vouch remove``, ``vouch setup``, ``vouch reward add/remove/list``")

@vouch.command(name="add")
async def vouch_add(ctx, member: discord.Member, reason: str, item: str = None):
    if member.bot or member.id == ctx.author.id:
        return await ctx.send("You can't vouch for yourself or a bot.")
    data = db()
    settings = data["settings"]
    cooldown = settings.get("cooldown", DEFAULT_COOLDOWN)
    key = f"{ctx.author.id}:{member.id}"
    elapsed = time.time() - data["last"].get(key, 0)
    if elapsed < cooldown:
        hours = int((cooldown - elapsed) // 3600) + 1
        return await ctx.send(f"You already vouched for {member.mention} recently. Try again in ~{hours}h.")

    new_id = next_id(data["vouches"])
    data["vouches"].append({"id": new_id, "giver": ctx.author.id, "target": member.id,
                            "reason": reason, "item": item, "time": int(time.time())})
    data["last"][key] = time.time()
    total = count_received(data, member.id)

    for threshold, role_id in sorted(data["rewards"].items(), key=lambda x: int(x[0])):
        role = ctx.guild.get_role(int(role_id))
        if role and total >= int(threshold) and role not in member.roles:
            try:
                await member.add_roles(role, reason="Vouch reward")
            except discord.HTTPException:
                pass
    save(data)

    def vouch_card():
        return gif("star", kicker="New successful vouch", title="Vouched",
                   fields=[("By", ctx.author.display_name), ("For", member.display_name)],
                   pills=[(f"Rank: {rank_for(total)}", True), (f"Vouch #{new_id}", False)],
                   accent=settings.get("style", "gold") if settings.get("style") in STYLE_COLORS else "gold")

    channel = ctx.guild.get_channel(settings.get("vouch_channel") or 0) or ctx.channel
    if channel.id == ctx.channel.id:
        await ctx.send(file=vouch_card())
    else:
        await channel.send(file=vouch_card())
        await ctx.send(f"Vouch posted in {channel.mention}.")

@vouch.command(name="profile")
async def vouch_profile(ctx, member: discord.Member = None):
    member = member or ctx.author
    data = db()
    received = count_received(data, member.id)
    given = sum(1 for v in data["vouches"] if v["giver"] == member.id)
    nxt, needed = next_rank(received)
    next_text = (f"{nxt} in {needed - received}" if nxt else "Max rank")
    await ctx.send(file=gif("profile", kicker=f"{ctx.guild.name} · Reputation", title=member.display_name,
                            fields=[("Rank", rank_for(received)), ("Vouches received", str(received))],
                            pills=[(f"Given {given}", False), (next_text, True)], accent="gold"))

@vouch.command(name="top")
async def vouch_top(ctx):
    counts = Counter(v["target"] for v in db()["vouches"])
    if not counts:
        return await ctx.send("No vouches yet.")
    lines = [f"**{i}.** <@{uid}>: {total} vouches ({rank_for(total)})"
             for i, (uid, total) in enumerate(counts.most_common(10), start=1)]
    await ctx.send(embed=gold(f"{ce(ctx.guild, 'sn_community')} Top Vouched Members", "\n".join(lines)))

@vouch.command(name="remove")
@commands.has_permissions(manage_guild=True)
async def vouch_remove(ctx, vouch_id: int):
    data = db()
    match = next((v for v in data["vouches"] if v["id"] == vouch_id), None)
    if not match:
        return await ctx.send(f"No vouch with ID {vouch_id}.")
    data["vouches"].remove(match)
    save(data)
    await ctx.send(file=gif("trash", kicker=f"{ctx.guild.name} · Vouches", title="Vouch removed",
                            fields=[("Vouch", f"#{vouch_id}"), ("Member", f"<@{match['target']}>")],
                            pills=[(f"By {ctx.author.display_name}", False)], accent="red"))

@vouch.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def vouch_setup(ctx, channel: discord.TextChannel = None, cooldown_hours: int = None, style: str = None,
                      animated: bool = None, emoji_title: str = None, emoji_by: str = None,
                      emoji_for: str = None, emoji_note: str = None, emoji_total: str = None,
                      emoji_divider: str = None):
    data = db()
    s = data["settings"]
    if channel:
        s["vouch_channel"] = channel.id
    if cooldown_hours is not None:
        s["cooldown"] = max(0, cooldown_hours) * 3600
    if style:
        if style.lower() not in STYLE_COLORS:
            return await ctx.send(f"Style must be one of: {', '.join(STYLE_COLORS)}.")
        s["style"] = style.lower()
    if animated is not None:
        s["animated"] = animated
    emojis = s.setdefault("emojis", {})
    for key, value in (("title", emoji_title), ("by", emoji_by), ("for", emoji_for),
                       ("note", emoji_note), ("total", emoji_total), ("divider", emoji_divider)):
        if value:
            emojis[key] = value
    save(data)
    where = f"<#{s['vouch_channel']}>" if s.get("vouch_channel") else "the channel where vouches are added"
    await ctx.send(f"Vouches post in {where}. Cooldown: {s.get('cooldown', DEFAULT_COOLDOWN) // 3600}h. "
                   f"Style: {s.get('style', 'gold')}.")

@vouch.group(name="reward", invoke_without_command=True)
async def vouch_reward(ctx):
    await ctx.send("Usage: ``vouch reward add <vouches> <role>``, ``vouch reward remove <role>``, ``vouch reward list``")

@vouch_reward.command(name="add")
@commands.has_permissions(manage_guild=True)
async def reward_add(ctx, vouches: int, role: discord.Role):
    data = db()
    data["rewards"][str(vouches)] = role.id
    save(data)
    await ctx.send(file=gif("star", kicker=f"{ctx.guild.name} · Vouch reward", title="Reward added",
                            fields=[("At vouches", str(vouches)), ("Role", role.name)],
                            pills=[(f"By {ctx.author.display_name}", False)], accent="gold"))

@vouch_reward.command(name="remove")
@commands.has_permissions(manage_guild=True)
async def reward_remove(ctx, role: discord.Role):
    data = db()
    removed = [k for k, v in data["rewards"].items() if v == role.id]
    for k in removed:
        del data["rewards"][k]
    save(data)
    if not removed:
        return await ctx.send("No reward uses that role.")
    await ctx.send(file=gif("trash", kicker=f"{ctx.guild.name} · Vouch reward", title="Reward removed",
                            fields=[("Role", role.name), ("Rewards removed", str(len(removed)))],
                            pills=[(f"By {ctx.author.display_name}", False)], accent="silver"))

@vouch_reward.command(name="list")
async def reward_list(ctx):
    rewards = db()["rewards"]
    if not rewards:
        return await ctx.send("No vouch rewards set.")
    lines = [f"**{k} vouches:** <@&{v}>" for k, v in sorted(rewards.items(), key=lambda x: int(x[0]))]
    await ctx.send(embed=gold("Vouch Rewards", "\n".join(lines)))

# ---------- leaderboard and stats ----------

@bot.hybrid_command(name="stats")
async def stats(ctx, role: discord.Role = None, track: bool = False):
    if not track:
        return await ctx.send(embed=stats_embed(ctx.guild, role))
    msg = await ctx.channel.send(embed=stats_embed(ctx.guild, role))
    data = db()
    data["stats"] = {"role": role.id if role else None, "channel": ctx.channel.id, "message": msg.id}
    save(data)
    await ctx.send("This stats card will update every 10 minutes in this channel.")

# ---------- messages ----------

@bot.hybrid_group(name="messages", invoke_without_command=True)
async def messages(ctx):
    # s!messages and s!m with no subcommand show your own stats
    await messages_stats.callback(ctx, None)

@messages.command(name="stats")
async def messages_stats(ctx, user: discord.Member = None):
    user = user or ctx.author
    data = db()
    embed = gold(f"{ce(ctx.guild, 'sn_community')} {user.display_name}'s messages")
    embed.set_thumbnail(url=user.display_avatar.url)
    embed.add_field(name="All time", value=str(messages_in(data, user.id)))
    embed.add_field(name="Last 30 days", value=str(messages_in(data, user.id, "month")))
    embed.add_field(name="Last 7 days", value=str(messages_in(data, user.id, "week")))
    embed.add_field(name="Today", value=str(messages_in(data, user.id, "day")))
    await ctx.send(embed=embed)

@messages.command(name="top")
async def messages_top(ctx, period: str = "all"):
    p = norm_period(period)
    if not p:
        return await ctx.send("Use ``day``, ``week``, ``month`` or ``all``.")
    top = period_counts(db(), p).most_common(10)
    if not top:
        return await ctx.send("No messages counted for that period.")
    titles = {"day": "Today", "week": "This week", "month": "This month", "all": "All time"}
    lines = [f"**{i}.** <@{uid}>: {n}" for i, (uid, n) in enumerate(top, start=1)]
    await ctx.send(embed=gold(f"{ce(ctx.guild, 'sn_community')} Most Active Members ({titles[p]})", "\n".join(lines)))

@messages.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def messages_setup(ctx, enabled: bool = None, minchars: int = None, cooldown: int = None,
                         skipspam: bool = None, skipemoji: bool = None):
    data = db()
    s = data["msg_settings"]
    if enabled is not None:
        s["enabled"] = enabled
    if minchars is not None:
        s["minchars"] = max(0, minchars)
    if cooldown is not None:
        s["cooldown"] = max(0, cooldown)
    if skipspam is not None:
        s["skipspam"] = skipspam
    if skipemoji is not None:
        s["skipemoji"] = skipemoji
    save(data)
    await ctx.send(f"Message counting: {'on' if s['enabled'] else 'off'}, minimum {s['minchars']} characters, "
                   f"{s['cooldown']}s between counted messages, skip spam: {s['skipspam']}, "
                   f"skip emoji-only: {s['skipemoji']}.")

@messages.command(name="ignore")
@commands.has_permissions(manage_guild=True)
async def messages_ignore(ctx, channel: discord.TextChannel):
    data = db()
    if channel.id not in data["msg_settings"]["ignore"]:
        data["msg_settings"]["ignore"].append(channel.id)
    save(data)
    await ctx.send(f"Messages in {channel.mention} won't be counted.")

@messages.command(name="unignore")
@commands.has_permissions(manage_guild=True)
async def messages_unignore(ctx, channel: discord.TextChannel):
    data = db()
    if channel.id in data["msg_settings"]["ignore"]:
        data["msg_settings"]["ignore"].remove(channel.id)
    save(data)
    await ctx.send(f"Messages in {channel.mention} are counted again.")

@messages.command(name="add")
@commands.has_permissions(manage_guild=True)
async def messages_add(ctx, user: discord.Member, amount: int):
    data = db()
    key = str(user.id)
    data["messages"][key] = max(0, data["messages"].get(key, 0) + amount)
    save(data)
    await ctx.send(f"{user.mention} now has {data['messages'][key]} messages.")

@messages.command(name="reset")
@commands.has_permissions(manage_guild=True)
async def messages_reset(ctx, user: discord.Member):
    data = db()
    data["messages"][str(user.id)] = 0
    for bucket in data["msg_daily"].values():
        bucket.pop(str(user.id), None)
    save(data)
    await ctx.send(f"Reset {user.mention}'s message count.")

@messages.command(name="resetall")
@commands.has_permissions(manage_guild=True)
async def messages_resetall(ctx, confirm: str):
    if ctx.author.id not in (ctx.guild.owner_id, OWNER_ID):
        return await ctx.send("Only the server owner can reset everyone's count.")
    if confirm.lower() != "confirm":
        return await ctx.send("This resets everyone's count. Run it again with ``confirm`` to proceed.")
    data = db()
    data["messages"] = {}
    data["msg_daily"] = {}
    save(data)
    await ctx.send("Every member's message count has been reset.")

# ---------- payment proofs ----------

@bot.hybrid_group(name="proof", invoke_without_command=True)
async def proof(ctx):
    await ctx.send("Usage: ``proof post``, ``proof stats``, ``proof setup``, ``proof allow``, ``proof remove``")

@proof.command(name="post")
async def proof_post(ctx, customer: discord.Member, item: str, method: str, handled_by: discord.Member = None,
                     amount: str = None, note: str = None, screenshot: discord.Attachment = None):
    data = db()
    if not can_post_proof(ctx.author, data):
        return await ctx.send("You can't post payment proofs.")
    if not screenshot and getattr(ctx, "message", None) and ctx.message.attachments:
        screenshot = ctx.message.attachments[0]
    if screenshot is not None and not isinstance(screenshot, str):
        screenshot = screenshot.url
    handler = handled_by or ctx.author
    entry = {"id": next_id(data["proofs"]), "customer": customer.id, "handled_by": handler.id,
             "item": item, "method": method, "amount": amount, "note": note or "None",
             "screenshot": screenshot, "time": int(time.time())}
    data["proofs"].append(entry)
    save(data)
    pills = [(f"Method: {method}", False)]
    if amount:
        pills.append((f"Amount: {amount}", True))
    channel = ctx.guild.get_channel(data["proof_channel"] or 0) or ctx.channel
    await channel.send(file=gif("receipt", kicker=f"Payment proof #{entry['id']}", title="Payment received",
                                fields=[("Customer", customer.display_name), ("Item", item)],
                                pills=pills, accent="green"))
    if channel.id != ctx.channel.id:
        await ctx.send(f"Proof posted in {channel.mention}.")
    else:
        await ctx.send(f"Proof #{entry['id']} posted.")

@proof.command(name="stats")
async def proof_stats(ctx, user: discord.Member = None):
    user = user or ctx.author
    count = sum(1 for p in db()["proofs"] if p["customer"] == user.id)
    await ctx.send(f"{user.mention} has **{count}** payment proof(s).")

@proof.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def proof_setup(ctx, channel: discord.TextChannel):
    data = db()
    data["proof_channel"] = channel.id
    save(data)
    await ctx.send(f"Payment proofs will be posted in {channel.mention}.")

@proof.command(name="allow")
@commands.has_permissions(manage_guild=True)
async def proof_allow(ctx, action: str, role: discord.Role):
    data = db()
    action = action.lower()
    if action == "add":
        if role.id not in data["proof_roles"]:
            data["proof_roles"].append(role.id)
        msg = f"{role.mention} can now post proofs."
    elif action == "remove":
        if role.id in data["proof_roles"]:
            data["proof_roles"].remove(role.id)
        msg = f"{role.mention} can no longer post proofs."
    else:
        return await ctx.send("Use ``add`` or ``remove``.")
    save(data)
    await ctx.send(msg)

@proof.command(name="remove")
@commands.has_permissions(manage_guild=True)
async def proof_remove(ctx, proof_id: int):
    data = db()
    match = next((p for p in data["proofs"] if p["id"] == proof_id), None)
    if not match:
        return await ctx.send(f"No proof with ID {proof_id}.")
    data["proofs"].remove(match)
    save(data)
    await ctx.send(f"Proof #{proof_id} removed.")

# ---------- panels and tickets ----------

def panel_embed(name, p):
    d = p.get("design", {})
    info = p.get("info", {})
    embed = discord.Embed(title=d.get("title") or name,
                          description=d.get("description") or "Pick a category below to open a ticket.",
                          color=d.get("color", GOLD))
    if d.get("image"):
        embed.set_image(url=d["image"])
    if d.get("footer"):
        embed.set_footer(text=d["footer"])
    if info.get("hours"):
        embed.add_field(name="Support hours", value=info["hours"], inline=False)
    lines = [info[k] for k in ("line1", "line2", "line3") if info.get(k)]
    if info.get("tip"):
        lines.append(f"Tip: {info['tip']}")
    if lines:
        embed.add_field(name="Good to know", value="\n".join(lines), inline=False)
    return embed

async def refresh_panel(guild, name, data):
    """Edits the message the panel was last posted as, so design and option changes show up straight away."""
    p = data["panels"].get(name)
    if not p or not p.get("posted"):
        return False
    channel = guild.get_channel(p["posted"]["channel"])
    if not channel:
        return False
    try:
        msg = await channel.fetch_message(p["posted"]["message"])
    except discord.HTTPException:
        return False
    await msg.edit(view=panel_box(name, p))
    return True

@bot.hybrid_group(name="panel", invoke_without_command=True)
async def panel(ctx):
    await ctx.send("Usage: ``panel create``, ``panel addoption``, ``panel design``, ``panel info``, ``panel post``, "
                   "``panel copyblock``, ``panel list``, ``panel delete``")

class PanelStyleView(discord.ui.View):
    """Asks whether a panel's categories show as buttons or a dropdown."""

    def __init__(self, author_id, keep_label=None):
        super().__init__(timeout=120)
        self.author_id = author_id
        self.answered = False
        self.choice = None
        self.add_item(self._option("Buttons", "buttons"))
        self.add_item(self._option("Dropdown", "dropdown"))
        if keep_label:
            self.add_item(self._option(keep_label, None, secondary=True))

    def _option(self, label, value, secondary=False):
        style = discord.ButtonStyle.secondary if secondary else discord.ButtonStyle.primary
        button = discord.ui.Button(label=label, style=style)

        async def pressed(interaction: discord.Interaction):
            if interaction.user.id != self.author_id:
                return await interaction.response.send_message(
                    "Only the person who ran this command can answer.", ephemeral=True)
            self.answered = True
            self.choice = value
            self.stop()
            text = f"Categories will show as **{value}**." if value else "Keeping the current look."
            await interaction.response.edit_message(content=text, view=None)

        button.callback = pressed
        return button

async def ask_panel_style(ctx, name, keep=False):
    """Returns 'buttons' or 'dropdown', or None to keep the current look (or if no answer came)."""
    view = PanelStyleView(ctx.author.id, keep_label="Keep current" if keep else None)
    await ctx.send(f"How should the categories on **{name}** look? Buttons, or a dropdown menu?", view=view)
    await view.wait()
    return view.choice if view.answered else None

@panel.command(name="create")
@commands.has_permissions(manage_guild=True)
async def panel_create(ctx, name: str):
    data = db()
    if name in data["panels"]:
        return await ctx.send("A panel with that name already exists.")
    data["panels"][name] = {"options": [], "design": {}, "info": {}, "style": "buttons"}
    save(data)
    choice = await ask_panel_style(ctx, name)
    if choice:
        data = db()
        data["panels"][name]["style"] = choice
        save(data)
    style = db()["panels"][name]["style"]
    await ctx.send(f"Panel ``{name}`` created, showing as **{style}**. Add categories with ``panel addoption``, then ``panel post``.")

@panel.command(name="addoption")
@commands.has_permissions(manage_guild=True)
async def panel_addoption(ctx, panel_name: str, label: str,
                          *, answer: str = "Thanks for opening a ticket. Staff will help you shortly."):
    p = db()["panels"].get(panel_name)
    if not p:
        return await ctx.send("No panel with that name.")
    if len(p["options"]) >= 20:
        return await ctx.send("A panel can have up to 20 categories.")
    choice = await ask_panel_style(ctx, panel_name, keep=True)
    data = db()
    p = data["panels"].get(panel_name)
    if not p:
        return await ctx.send("That panel was deleted while I was waiting.")
    if choice:
        p["style"] = choice
    p["options"].append({"label": label[:80], "answer": answer, "copy": False, "copy_title": None})
    save(data)
    updated = await refresh_panel(ctx.guild, panel_name, data)
    note = " The posted panel has been updated." if updated else f" Post it with ``panel post {panel_name}``."
    await ctx.send(f"Added **{label}** to ``{panel_name}``.{note}")

@panel.command(name="design")
@commands.has_permissions(manage_guild=True)
async def panel_design(ctx, panel_name: str, title: str = None, color: str = None, image: discord.Attachment = None,
                       footer: str = None, *, description: str = None):
    p = db()["panels"].get(panel_name)
    if not p:
        return await ctx.send("No panel with that name.")
    if color and parse_color(color) is None:
        return await ctx.send("Use a hex colour like ``#5865F2``.")
    choice = await ask_panel_style(ctx, panel_name, keep=True)
    data = db()
    p = data["panels"].get(panel_name)
    if not p:
        return await ctx.send("That panel was deleted while I was waiting.")
    if choice:
        p["style"] = choice
    design = p.setdefault("design", {})
    if title:
        design["title"] = title
    if color:
        design["color"] = parse_color(color)
    if image:
        design["image"] = image.url
    if footer:
        design["footer"] = footer
    if description:
        design["description"] = description
    save(data)
    updated = await refresh_panel(ctx.guild, panel_name, data)
    note = " The posted panel has been updated." if updated else f" Post it with ``panel post {panel_name}``."
    await ctx.send(f"Design saved for ``{panel_name}``.{note}")

@panel.command(name="info")
@commands.has_permissions(manage_guild=True)
async def panel_info(ctx, panel_name: str, hours: str = None, line1: str = None, line2: str = None,
                     line3: str = None, tip: str = None, reset: bool = False):
    data = db()
    p = data["panels"].get(panel_name)
    if not p:
        return await ctx.send("No panel with that name.")
    info = p.setdefault("info", {})
    if reset:
        info.clear()
    for key, value in (("hours", hours), ("line1", line1), ("line2", line2), ("line3", line3), ("tip", tip)):
        if value:
            info[key] = value
    save(data)
    updated = await refresh_panel(ctx.guild, panel_name, data)
    note = " The posted panel has been updated." if updated else f" Post it with ``panel post {panel_name}``."
    await ctx.send(f"Info saved for ``{panel_name}``.{note}")

@panel.command(name="post")
@commands.has_permissions(manage_guild=True)
async def panel_post(ctx, panel_name: str, channel: discord.TextChannel = None):
    data = db()
    p = data["panels"].get(panel_name)
    if not p or not p["options"]:
        return await ctx.send("That panel doesn't exist or has no categories yet.")
    channel = channel or ctx.channel
    msg = await channel.send(view=panel_box(panel_name, p))
    p["posted"] = {"channel": channel.id, "message": msg.id}
    save(data)
    if channel.id != ctx.channel.id:
        await ctx.send(f"Panel posted in {channel.mention}.")

@panel.command(name="copyblock")
@commands.has_permissions(manage_guild=True)
async def panel_copyblock(ctx, panel_name: str, option_number: int, enabled: bool = True, title: str = None):
    data = db()
    p = data["panels"].get(panel_name)
    if not p or not 1 <= option_number <= len(p["options"]):
        return await ctx.send("No panel or category with that number.")
    opt = p["options"][option_number - 1]
    opt["copy"] = enabled
    opt["copy_title"] = title or opt.get("copy_title")
    save(data)
    if not enabled:
        return await ctx.send("Copy block turned off for that category.")
    await ctx.send(f"**{opt['copy_title'] or 'Copy this'}**\n```\n{opt['answer']}\n```")

@panel.command(name="list")
async def panel_list(ctx):
    panels = db()["panels"]
    if not panels:
        return await ctx.send("No panels yet.")
    embed = gold(f"{ce(ctx.guild, 'sn_tickets')} Ticket Panels")
    for name, p in panels.items():
        cats = ", ".join(o["label"] for o in p["options"]) or "No categories"
        embed.add_field(name=name, value=cats, inline=False)
    await ctx.send(embed=embed)

@panel.command(name="delete")
@commands.has_permissions(manage_guild=True)
async def panel_delete(ctx, panel_name: str):
    data = db()
    if data["panels"].pop(panel_name, None) is None:
        return await ctx.send("No panel with that name.")
    save(data)
    await ctx.send(f"Panel ``{panel_name}`` deleted. Open tickets are not affected.")

def ticket_card(t):
    embed = gold(f"Ticket: {t['option']}", "Support will be with you shortly.")
    embed.add_field(name="Opened by", value=f"<@{t['owner']}>")
    embed.add_field(name="Claimed by", value=f"<@{t['claimed_by']}>" if t["claimed_by"] else "Unclaimed")
    return embed

def ticket_buttons():
    return buttons_view(("Claim", "ticket:claim", discord.ButtonStyle.success),
                        ("Close", "ticket:close", discord.ButtonStyle.danger))

def panel_view(name, p):
    """Buttons or a dropdown, depending on the style chosen for this panel."""
    options = p.get("options", [])
    if not options:
        return None
    if p.get("style") == "dropdown":
        select = discord.ui.Select(
            custom_id=f"panelsel:{name}", placeholder=(p.get("design") or {}).get("dropdown") or "Choose a category to open a ticket",
            options=[discord.SelectOption(label=o["label"][:100], value=str(i))
                     for i, o in enumerate(options[:25])])
        select.callback = _noop
        view = discord.ui.View(timeout=None)
        view.add_item(select)
        return view
    return buttons_view(*[(o["label"], f"panel:{name}:{i}", discord.ButtonStyle.primary)
                          for i, o in enumerate(options)])

def questions_for(p, label):
    """The questions a member answers for this category: the 'all' ones plus its own."""
    return [q for q in p.get("questions", []) if q["option"].lower() in ("all", label.lower())]

class TicketQuestionsModal(discord.ui.Modal):
    """The questions a member answers before their ticket is created. Discord allows up to 5."""

    def __init__(self, panel_name, option, questions):
        super().__init__(title=option["label"][:45] or "Ticket")
        self.panel_name = panel_name
        self.option = option
        self.inputs = []
        for q in questions[:5]:
            text_input = discord.ui.TextInput(
                label=q["text"][:45],
                placeholder=(q.get("hint") or q["text"])[:100],
                style=discord.TextStyle.paragraph if q.get("long") else discord.TextStyle.short,
                required=not q.get("optional", True),
                max_length=500)
            self.add_item(text_input)
            self.inputs.append((q["text"], text_input))

    async def on_submit(self, interaction: discord.Interaction):
        answers = [(text, ti.value.strip() or "No answer") for text, ti in self.inputs]
        await create_ticket(interaction, self.panel_name, self.option, answers)

async def create_ticket(interaction, panel_name, option, answers):
    """Makes the ticket channel once the member has answered any questions."""
    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True)
    guild, user = interaction.guild, interaction.user
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
    }
    channel = await guild.create_text_channel(f"ticket-{user.name}"[:100], overwrites=overwrites,
                                              reason="Ticket opened")
    data = db()
    data["tickets"][str(channel.id)] = {"owner": user.id, "option": option["label"], "claimed_by": None}
    save(data)
    await channel.send(content=user.mention,
                       file=gif("ticket", kicker=f"{guild.name} · Ticket #{channel.id % 10000:04d}",
                                title=option["label"], fields=[("Opened by", user.display_name)],
                                pills=[("Waiting for staff", True)]),
                       view=ticket_buttons())
    await channel.send(option["answer"])
    if answers:
        try:
            avatar = await user.display_avatar.read()
        except discord.HTTPException:
            avatar = None
        card = gifcards.render_ticket_gif(
            kicker=f"{guild.name} · Ticket #{channel.id % 10000:04d}",
            title=option["label"], user_name=user.display_name, avatar=avatar, sections=answers)
        await channel.send(file=discord.File(card, filename="ticket.gif"))
    if option.get("copy"):
        await channel.send(f"**{option.get('copy_title') or 'Copy this'}**\n```\n{option['answer']}\n```")
    await interaction.followup.send(f"Ticket created: {channel.mention}", ephemeral=True)

async def open_ticket_at(interaction, panel_name, idx):
    data = db()
    if not module_enabled(data, "Tickets"):
        return await interaction.response.send_message("Tickets are turned off in this server.", ephemeral=True)
    p = data["panels"].get(panel_name)
    try:
        option = p["options"][int(idx)]
    except (TypeError, ValueError, IndexError, KeyError):
        return await interaction.response.send_message("This panel no longer exists.", ephemeral=True)
    guild, user = interaction.guild, interaction.user
    for cid_, t in data["tickets"].items():
        if t["owner"] == user.id and guild.get_channel(int(cid_)):
            return await interaction.response.send_message(f"You already have a ticket: <#{cid_}>", ephemeral=True)
    qs = questions_for(p, option["label"])
    if qs:
        return await interaction.response.send_modal(TicketQuestionsModal(panel_name, option, qs))
    await create_ticket(interaction, panel_name, option, [])

async def open_ticket(interaction, cid):
    _, panel_name, idx = cid.split(":", 2)
    await open_ticket_at(interaction, panel_name, idx)

async def apply_claim_perms(channel, claimer):
    """After a claim: the claimer can type, everyone else in the ticket can only read."""
    for target in list(channel.overwrites.keys()):
        if not isinstance(target, discord.Member) or target.bot or target.id == claimer.id:
            continue
        await channel.set_permissions(target, view_channel=True, send_messages=False,
                                      read_message_history=True)
    await channel.set_permissions(claimer, view_channel=True, send_messages=True, read_message_history=True)

async def claim_ticket(channel, user):
    data = db()
    t = data["tickets"].get(str(channel.id))
    if not t:
        return "This isn't a ticket channel."
    if t["claimed_by"]:
        return f"Already claimed by <@{t['claimed_by']}>."
    t["claimed_by"] = user.id
    save(data)
    await apply_claim_perms(channel, user)
    await channel.send(file=gif("profile", kicker="Ticket", title="Claimed",
                                fields=[("Claimed by", user.display_name)],
                                pills=[("In progress", True)], accent="blue"))
    return f"{user.mention} claimed this ticket."

async def close_ticket(channel, closer, reason):
    data = db()
    t = data["tickets"].pop(str(channel.id), None)
    if not t:
        return False
    save(data)
    lines = []
    async for m in channel.history(limit=500, oldest_first=True):
        lines.append(f"[{m.created_at:%Y-%m-%d %H:%M}] {m.author}: {m.content}")
    log = channel.guild.get_channel(data["ticket_log"] or 0)
    if log:
        file = discord.File(io.BytesIO("\n".join(lines).encode()), filename=f"{channel.name}.txt")
        embed = discord.Embed(title=f"{sb(channel.guild, 'sb_lock', '🔒')} Ticket closed", description=f"Closed by {closer.mention}\nReason: {reason}",
                              color=RED)
        await log.send(embed=embed, file=file)
    await channel.send(file=gif("lock", kicker=f"{channel.guild.name} · Ticket #{channel.id % 10000:04d}",
                                title="Ticket closed", fields=[("Reason", reason)],
                                pills=[(f"Closed by {closer.display_name}", False)], progress=True))
    await asyncio.sleep(4)
    await channel.delete(reason=f"Ticket closed by {closer}")
    return True

def is_ticket(ctx):
    return str(ctx.channel.id) in db()["tickets"]

@bot.hybrid_group(name="ticket", invoke_without_command=True)
async def ticket(ctx):
    await ctx.send("Usage: ``ticket add``, ``ticket remove``, ``ticket rename``, ``ticket claim``, ``ticket close``, ``ticket card``")

@ticket.command(name="add")
async def ticket_add(ctx, member: discord.Member):
    if not is_ticket(ctx):
        return await ctx.send("This isn't a ticket channel.")
    claimed = db()["tickets"].get(str(ctx.channel.id), {}).get("claimed_by")
    await ctx.channel.set_permissions(member, view_channel=True, send_messages=not claimed,
                                      read_message_history=True)
    await ctx.send(file=gif("profile", kicker="Ticket", title="Member added",
                            fields=[("Member", member.display_name)], pills=[(f"By {ctx.author.display_name}", False)],
                            accent="blue"))

@ticket.command(name="remove")
async def ticket_remove(ctx, member: discord.Member):
    if not is_ticket(ctx):
        return await ctx.send("This isn't a ticket channel.")
    await ctx.channel.set_permissions(member, overwrite=None)
    await ctx.send(file=gif("profile", kicker="Ticket", title="Member removed",
                            fields=[("Member", member.display_name)], pills=[(f"By {ctx.author.display_name}", False)],
                            accent="silver"))

@ticket.command(name="rename")
async def ticket_rename(ctx, *, name: str):
    if not is_ticket(ctx):
        return await ctx.send("This isn't a ticket channel.")
    await ctx.channel.edit(name=name[:100])
    await ctx.send("Ticket renamed.")

@ticket.command(name="claim")
async def ticket_claim(ctx):
    await ctx.send(await claim_ticket(ctx.channel, ctx.author))

@ticket.command(name="close")
async def ticket_close(ctx, *, reason: str = "No reason given"):
    if not is_ticket(ctx):
        return await ctx.send("This isn't a ticket channel.")
    await ctx.send("Closing ticket...")
    await close_ticket(ctx.channel, ctx.author, reason)

@ticket.command(name="card")
async def ticket_card_cmd(ctx):
    t = db()["tickets"].get(str(ctx.channel.id))
    if not t:
        return await ctx.send("This isn't a ticket channel.")
    await ctx.send(embed=ticket_card(t), view=ticket_buttons())

@bot.hybrid_group(name="ticketconfig", invoke_without_command=True)
async def ticketconfig(ctx):
    await ctx.send("Usage: ``ticketconfig logchannel <channel>``")

@ticketconfig.command(name="logchannel")
@commands.has_permissions(manage_guild=True)
async def ticketconfig_logchannel(ctx, channel: discord.TextChannel):
    data = db()
    data["ticket_log"] = channel.id
    save(data)
    await ctx.send(f"Ticket logs will go to {channel.mention}.")

# ---------- giveaways and wheel ----------

def check_entry(member, g, data):
    if member.id in data["gw_blacklist"]:
        return ["you are blacklisted from giveaways"], 0
    req = g.get("req", {})
    reasons = []
    bypass = req.get("bypass_role") and has_role(member, req["bypass_role"])
    if not bypass:
        now = time.time()
        if req.get("role") and not has_role(member, req["role"]):
            reasons.append(f"you need <@&{req['role']}>")
        if req.get("blocked_role") and has_role(member, req["blocked_role"]):
            reasons.append("you have a blocked role")
        if req.get("min_account") and now - member.created_at.timestamp() < req["min_account"]:
            reasons.append("your account is too new")
        if req.get("min_server") and member.joined_at and now - member.joined_at.timestamp() < req["min_server"]:
            reasons.append("you haven't been in the server long enough")
        if req.get("min_invites") and data["invite_counts"].get(str(member.id), 0) < req["min_invites"]:
            reasons.append(f"you need {req['min_invites']} invites")
        if req.get("min_vouches") and count_received(data, member.id) < req["min_vouches"]:
            reasons.append(f"you need {req['min_vouches']} vouches")
        if req.get("min_messages") and messages_in(data, member.id) < req["min_messages"]:
            reasons.append(f"you need {req['min_messages']} messages")
        for p in PERIODS:
            n = req.get(f"min_messages_{p}")
            if n and messages_in(data, member.id, p) < n:
                reasons.append(f"you need {n} messages this {p}")
    extras = 0
    if req.get("extra_role") and req.get("extra_entries") and has_role(member, req["extra_role"]):
        extras = req["extra_entries"]
    return reasons, extras

def pick_winners(entries, n):
    pool = list(entries)
    random.shuffle(pool)
    winners = []
    for uid in pool:
        if uid not in winners:
            winners.append(uid)
            if len(winners) >= n:
                break
    return winners

def giveaway_embed(g):
    embed = gold(g["prize"])
    embed.description = g.get("description") or (
        "Spin the wheel by clicking the button." if g["kind"] == "wheel" else "Click the button below to enter.")
    if g.get("image"):
        embed.set_image(url=g["image"])
    elif g.get("auto_gif"):
        embed.set_image(url="attachment://giveaway.gif")
    if g["ended"]:
        ends = "Ended"
    elif g["cancelled"]:
        ends = "Cancelled"
    else:
        ends = f"<t:{int(g['ends'])}:R>"
    embed.add_field(name="Ends", value=ends)
    embed.add_field(name="Hosted by", value=f"<@{g['host']}>")
    embed.add_field(name="Entries", value=str(len(set(g["entries"]))))
    embed.add_field(name="Winners", value=str(g["winners"]))
    embed.add_field(name="How to enter", value="\n".join(requirement_text(g.get("req", {}))), inline=False)
    return embed

async def start_giveaway(ctx, prize, duration, winners, channel, description=None, image=None, color=None,
                         req=None, kind="giveaway", label="Join Giveaway", use_defaults=True):
    await ctx.defer()
    data = db()
    if not can_host(ctx.author, data):
        return await ctx.send("You don't have permission to host giveaways.")
    secs = parse_duration(duration)
    if not secs:
        return await ctx.send("Invalid duration. Use something like ``30m``, ``2h`` or ``1d``.")
    defaults = data["gw_defaults"] if use_defaults else {}
    merged = {k: v for k, v in defaults.items() if k in REQ_FIELDS}
    merged.update(req or {})
    channel = channel or ctx.channel
    winner_count = max(1, min(winners or 1, 25))
    g = {"prize": prize, "ends": time.time() + secs, "winners": winner_count,
         "host": ctx.author.id, "channel": channel.id, "entries": [], "picked": [],
         "ended": False, "cancelled": False, "kind": kind, "color": GOLD,
         "description": description, "image": image, "req": merged, "auto_gif": True}
    is_wheel = kind == "wheel"
    card = discord.File(
        gifcards.render_card_gif("wheel_spin" if is_wheel else "gift",
                                 kicker=f"{ctx.guild.name} · {'Wheel' if is_wheel else 'Giveaway'}",
                                 title=prize, fields=[("Winners", str(winner_count)), ("Ends", duration)],
                                 pills=[(label, True)], accent="gold"),
        filename="giveaway.gif")
    msg = await channel.send(embed=giveaway_embed(g), file=card, view=gw_buttons(label), classic=True)
    data = db()
    data["giveaways"][str(msg.id)] = g
    save(data)
    await ctx.send(f"Started in {channel.mention}. Message ID: ``{msg.id}``")

def gw_buttons(label):
    """Join and Participants buttons. They stay on the message after someone joins."""
    view = discord.ui.View(timeout=None)
    join = discord.ui.Button(label=label, style=discord.ButtonStyle.success, custom_id="gw:join")
    people = discord.ui.Button(label="Participants", style=discord.ButtonStyle.secondary, custom_id="gw:participants")
    join.callback = _noop
    people.callback = _noop
    view.add_item(join)
    view.add_item(people)
    return view

class GWLeaveView(discord.ui.View):
    def __init__(self, mid):
        super().__init__(timeout=120)
        self.mid = mid
        leave = discord.ui.Button(label="Leave Giveaway", style=discord.ButtonStyle.danger)
        leave.callback = self.leave
        self.add_item(leave)

    async def leave(self, interaction: discord.Interaction):
        data = db()
        g = data["giveaways"].get(self.mid)
        if not g or g["ended"] or g["cancelled"]:
            return await interaction.response.edit_message(content="This giveaway is no longer active.", view=None)
        before = len(g["entries"])
        g["entries"] = [u for u in g["entries"] if u != interaction.user.id]
        removed = before - len(g["entries"])
        save(data)
        await interaction.response.edit_message(
            content=f"You left the giveaway. {removed} entr{'y' if removed == 1 else 'ies'} removed.", view=None)
        await refresh_giveaway(g, self.mid)

async def show_participants(interaction):
    g = db()["giveaways"].get(str(interaction.message.id))
    if not g:
        return await interaction.response.send_message("This giveaway is no longer active.", ephemeral=True)
    counts = Counter(g["entries"])
    lines = [f"<@{uid}> · {n} {'entry' if n == 1 else 'entries'}" for uid, n in counts.most_common(25)]
    embed = gold(f"Participants · {g['prize']}", "\n".join(lines) or "No one has entered yet.")
    embed.set_footer(text=f"{len(counts)} people · {sum(counts.values())} entries")
    await interaction.response.send_message(embed=embed, ephemeral=True, classic=True)

async def join_giveaway(interaction):
    async def reply(text):
        await interaction.response.send_message(text, ephemeral=True)

    data = db()
    g = data["giveaways"].get(str(interaction.message.id))
    if not g or g["ended"] or g["cancelled"]:
        return await reply("This giveaway is no longer active.")
    member = interaction.user
    if member.id in g["entries"]:
        return await interaction.response.send_message(
            "Press the button to leave this giveaway.", view=GWLeaveView(str(interaction.message.id)),
            ephemeral=True, classic=True)
    reasons, extras = check_entry(member, g, data)
    if reasons:
        return await reply("You can't enter: " + "; ".join(reasons) + ".")
    g["entries"].extend([member.id] * (1 + extras))
    save(data)
    await reply("You're in. Good luck!")
    try:
        await interaction.message.edit(embed=giveaway_embed(g), classic=True)
    except discord.HTTPException:
        pass

def winner_names(guild, uids):
    names = []
    for uid in uids:
        member = guild.get_member(uid) if guild else None
        names.append(member.display_name if member else f"User {uid}")
    return ", ".join(names)[:60]

async def end_giveaway(mid):
    data = db()
    g = data["giveaways"].get(mid)
    if not g or g["ended"] or g["cancelled"]:
        return None
    winners = pick_winners(g["entries"], g["winners"])
    g["ended"] = True
    g["picked"] = winners
    save(data)
    channel = bot.get_channel(g["channel"])
    if channel:
        try:
            msg = await channel.fetch_message(int(mid))
            await msg.edit(embed=giveaway_embed(g), view=None, classic=True)
        except discord.HTTPException:
            pass
        if not winners:
            await channel.send("No valid entries, so there is no winner.", classic=True)
        else:
            noun = "wheel" if g["kind"] == "wheel" else "giveaway"
            embed = gold(f"You won this {noun}!",
                         f"{mentions(winners)}\nDM <@{g['host']}> to claim **{g['prize']}**, or open a ticket.")
            embed.add_field(name="Winners", value=winner_names(channel.guild, winners))
            embed.add_field(name="Entries", value=str(len(set(g["entries"]))))
            embed.set_image(url="attachment://winner.gif")
            card = discord.File(await asyncio.to_thread(
                gifcards.render_card_gif, "trophy", kicker=f"{channel.guild.name} · {noun.title()} won",
                title="Winner!", fields=[("Prize", g["prize"])],
                pills=[(f"Entries: {len(set(g['entries']))}", False)], accent="gold"), filename="winner.gif")
            await channel.send(content=mentions(winners), embed=embed, file=card, classic=True)
    return winners

def gw_tpl_lookup(data, kind, name):
    t = data["gw_templates"].get(f"{kind}:{name}")
    if t is None and kind == "giveaway":
        t = data["gw_templates"].get(name)  # templates saved before wheels existed
    return t

def register_gw(group, kind):
    """Adds the same commands and options to the giveaway group and the wheel group."""
    is_wheel = kind == "wheel"
    label = "Join the Wheel" if is_wheel else "Join Giveaway"
    noun = "wheel" if is_wheel else "giveaway"

    @group.command(name="create")
    async def gw_create(ctx, prize: str, duration: str, winners: int = 1, channel: discord.TextChannel = None,
                        description: str = None, role: discord.Role = None, blocked_role: discord.Role = None,
                        extra_role: discord.Role = None, extra_entries: int = None, min_account: str = None,
                        min_server: str = None, min_invites: int = None, min_vouches: int = None,
                        min_messages: int = None, min_messages_day: int = None, min_messages_week: int = None,
                        min_messages_month: int = None, bypass_role: discord.Role = None,
                        embed_color: str = None, image: discord.Attachment = None):
        try:
            req = build_req(role=role, blocked_role=blocked_role, extra_role=extra_role, extra_entries=extra_entries,
                            min_account=min_account, min_server=min_server, min_invites=min_invites,
                            min_vouches=min_vouches, min_messages=min_messages, min_messages_day=min_messages_day,
                            min_messages_week=min_messages_week, min_messages_month=min_messages_month,
                            bypass_role=bypass_role)
        except ValueError as e:
            return await ctx.send(str(e))
        if embed_color and parse_color(embed_color) is None:
            return await ctx.send("Use a hex colour like ``#5865F2``.")
        await start_giveaway(ctx, prize, duration, winners, channel, description=description,
                             image=image.url if image else None, req=req, kind=kind, label=label)

    @group.command(name="end")
    async def gw_end(ctx, message_id: str):
        if not can_host(ctx.author, db()):
            return await ctx.send(f"You don't have permission to end {noun}s.")
        await ctx.defer()
        prize = (db()["giveaways"].get(message_id) or {}).get("prize", "")
        winners = await end_giveaway(message_id)
        if winners is None:
            return await ctx.send(f"No active {noun} with that ID.")
        card = discord.File(await asyncio.to_thread(gifcards.render_end_early_card, ctx.guild.name,
                                                    noun.title(), prize, ctx.author.display_name), filename="ended.gif")
        await ctx.send(file=card)

    @group.command(name="cancel")
    async def gw_cancel(ctx, message_id: str):
        data = db()
        g = data["giveaways"].get(message_id)
        if not g or g["ended"]:
            return await ctx.send(f"No active {noun} with that ID.")
        g["cancelled"] = True
        save(data)
        await refresh_giveaway(g, message_id, view=None)
        await ctx.send(f"{noun.title()} cancelled. No winner was drawn.")

    @group.command(name="delete")
    async def gw_delete(ctx, message_id: str):
        data = db()
        g = data["giveaways"].pop(message_id, None)
        if not g:
            return await ctx.send(f"No {noun} with that ID.")
        save(data)
        channel = bot.get_channel(g["channel"])
        if channel:
            try:
                await (await channel.fetch_message(int(message_id))).delete()
            except discord.HTTPException:
                pass
        await ctx.send(f"{noun.title()} deleted.")

    @group.command(name="reroll")
    async def gw_reroll(ctx, message_id: str = None):
        data = db()
        if message_id is None:
            ended = [(mid, g) for mid, g in data["giveaways"].items()
                     if g["ended"] and g["kind"] == kind and g["channel"] == ctx.channel.id]
            if not ended:
                return await ctx.send(f"No ended {noun} in this channel. Give a message ID.")
            message_id = ended[-1][0]
        g = data["giveaways"].get(message_id)
        if not g or not g["ended"]:
            return await ctx.send(f"That {noun} hasn't ended yet, or doesn't exist.")
        pool = [u for u in dict.fromkeys(g["entries"]) if u not in g["picked"]]
        if not pool:
            return await ctx.send("No other entries to draw from.")
        new = random.choice(pool)
        g["picked"].append(new)
        save(data)
        card = discord.File(await asyncio.to_thread(gifcards.render_reroll_card, ctx.guild.name,
                                                    winner_names(ctx.guild, [new]), g["prize"],
                                                    ctx.author.display_name), filename="reroll.gif")
        await ctx.send(content=f"<@{new}>", file=card)

    @group.command(name="list")
    async def gw_list(ctx):
        data = db()
        active = [(mid, g) for mid, g in data["giveaways"].items()
                  if not g["ended"] and not g["cancelled"] and g["kind"] == kind]
        if not active:
            return await ctx.send(f"No active {noun}s.")
        lines = [f"**{g['prize']}** in <#{g['channel']}>: {len(set(g['entries']))} entries (ID ``{mid}``)"
                 for mid, g in active]
        await ctx.send(embed=gold(f"{ce(ctx.guild, 'sn_giveaways')} Active {noun.title()}s", "\n".join(lines)))

    @group.command(name="entries")
    async def gw_entries(ctx, message_id: str):
        g = db()["giveaways"].get(message_id)
        if not g:
            return await ctx.send(f"No {noun} with that ID.")
        unique = list(dict.fromkeys(g["entries"]))
        shown = unique[:50]
        extra = f"\n...and {len(unique) - 50} more" if len(unique) > 50 else ""
        await ctx.send(embed=gold(f"Entries: {g['prize']}", f"{len(unique)} total\n{mentions(shown)}{extra}"))

    @group.command(name="host")
    async def gw_host(ctx, user: discord.Member = None, top: bool = False):
        data = db()
        if top:
            counts = Counter(g["host"] for g in data["giveaways"].values())
            if not counts:
                return await ctx.send("No giveaways hosted yet.")
            lines = [f"**{i}.** <@{uid}>: {n}" for i, (uid, n) in enumerate(counts.most_common(10), start=1)]
            return await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_giftopen', '🎁')} Top Giveaway Hosts", "\n".join(lines)))
        user = user or ctx.author
        hosted = sum(1 for g in data["giveaways"].values() if g["host"] == user.id)
        await ctx.send(f"{user.mention} has hosted **{hosted}** giveaway(s).")

    @group.command(name="color")
    async def gw_color(ctx, message_id: str, hex_color: str):
        data = db()
        g = data["giveaways"].get(message_id)
        if not g:
            return await ctx.send(f"No {noun} with that ID.")
        parsed = parse_color(hex_color)
        if parsed is None:
            return await ctx.send("Use a hex colour like ``#5865F2``.")
        g["color"] = parsed
        save(data)
        await refresh_giveaway(g, message_id)
        await ctx.send("Colour updated.")

    @group.command(name="image")
    async def gw_image(ctx, message_id: str, image: discord.Attachment = None, remove: bool = False):
        data = db()
        g = data["giveaways"].get(message_id)
        if not g:
            return await ctx.send(f"No {noun} with that ID.")
        if remove:
            g["image"] = None
        elif image:
            g["image"] = image.url
        else:
            return await ctx.send("Attach an image, or set ``remove`` to true.")
        save(data)
        await refresh_giveaway(g, message_id)
        await ctx.send("Image removed." if remove else "Image updated.")

    @group.command(name="edit")
    async def gw_edit(ctx, message_id: str, prize: str = None, duration: str = None, winners: int = None,
                      role: discord.Role = None, blocked_role: discord.Role = None, min_account: str = None,
                      min_server: str = None, min_invites: int = None, min_vouches: int = None,
                      min_messages: int = None):
        data = db()
        g = data["giveaways"].get(message_id)
        if not g or g["ended"] or g["cancelled"]:
            return await ctx.send(f"No active {noun} with that ID.")
        if g["host"] != ctx.author.id and not can_host(ctx.author, data):
            return await ctx.send(f"You can only edit {noun}s you host.")
        try:
            new_req = build_req(role=role, blocked_role=blocked_role, min_account=min_account, min_server=min_server,
                                min_invites=min_invites, min_vouches=min_vouches, min_messages=min_messages)
        except ValueError as e:
            return await ctx.send(str(e))
        if prize:
            g["prize"] = prize
        if duration:
            secs = parse_duration(duration)
            if not secs:
                return await ctx.send("Invalid duration.")
            g["ends"] = time.time() + secs
        if winners:
            g["winners"] = max(1, min(winners, 25))
        g.setdefault("req", {}).update(new_req)
        save(data)
        await refresh_giveaway(g, message_id)
        await ctx.send(f"{noun.title()} updated.")

    @group.command(name="defaults")
    @commands.has_permissions(manage_guild=True)
    async def gw_defaults(ctx, min_account: str = None, min_server: str = None, min_invites: int = None,
                          min_vouches: int = None, min_messages: int = None, bypass_role: discord.Role = None,
                          blocked_role: discord.Role = None, embed_color: str = None):
        data = db()
        try:
            new = build_req(min_account=min_account, min_server=min_server, min_invites=min_invites,
                            min_vouches=min_vouches, min_messages=min_messages, bypass_role=bypass_role,
                            blocked_role=blocked_role)
        except ValueError as e:
            return await ctx.send(str(e))
        if embed_color:
            parsed = parse_color(embed_color)
            if parsed is None:
                return await ctx.send("Use a hex colour like ``#5865F2``.")
            data["gw_defaults"]["color"] = parsed
        data["gw_defaults"].update(new)
        save(data)
        lines = requirement_text({k: v for k, v in data["gw_defaults"].items() if k in REQ_FIELDS})
        await ctx.send(embed=gold(f"{noun.title()} defaults", "\n".join(lines)))

    @group.command(name="hostrole")
    @commands.has_permissions(manage_guild=True)
    async def gw_hostrole(ctx, action: str, role: discord.Role):
        data = db()
        if action.lower() == "add" and role.id not in data["gw_hostroles"]:
            data["gw_hostroles"].append(role.id)
        elif action.lower() == "remove" and role.id in data["gw_hostroles"]:
            data["gw_hostroles"].remove(role.id)
        elif action.lower() not in ("add", "remove"):
            return await ctx.send("Use ``add`` or ``remove``.")
        save(data)
        await ctx.send(f"Host role list updated for {role.mention}.")

    @group.group(name="template", invoke_without_command=True)
    async def gw_template(ctx):
        await ctx.send(f"Usage: ``{noun} template save``, ``{noun} template use``, ``{noun} template list``, "
                       f"``{noun} template delete``")

    @gw_template.command(name="save")
    @commands.has_permissions(manage_guild=True)
    async def gw_tpl_save(ctx, name: str, from_id: str = None, prize: str = None, duration: str = None,
                          winners: int = None, channel: discord.TextChannel = None, description: str = None,
                          embed_color: str = None, role: discord.Role = None, blocked_role: discord.Role = None,
                          extra_role: discord.Role = None, extra_entries: int = None, min_account: str = None,
                          min_server: str = None, min_invites: int = None, min_vouches: int = None,
                          min_messages: int = None, min_messages_day: int = None, min_messages_week: int = None,
                          min_messages_month: int = None, bypass_role: discord.Role = None,
                          image: discord.Attachment = None):
        data = db()
        base = {"kind": kind, "prize": None, "duration": "1d", "winners": 1, "channel": None,
                "description": None, "image": None, "req": {}}
        if from_id:
            g = data["giveaways"].get(from_id)
            if not g or g["kind"] != kind:
                return await ctx.send(f"No {noun} with that ID to copy from.")
            base.update({"prize": g["prize"], "winners": g["winners"], "channel": g["channel"],
                         "description": g.get("description"), "image": g.get("image"),
                         "req": dict(g.get("req", {}))})
        try:
            new_req = build_req(role=role, blocked_role=blocked_role, extra_role=extra_role,
                                extra_entries=extra_entries, min_account=min_account, min_server=min_server,
                                min_invites=min_invites, min_vouches=min_vouches, min_messages=min_messages,
                                min_messages_day=min_messages_day, min_messages_week=min_messages_week,
                                min_messages_month=min_messages_month, bypass_role=bypass_role)
        except ValueError as e:
            return await ctx.send(str(e))
        if prize:
            base["prize"] = prize
        if duration:
            base["duration"] = duration
        if winners:
            base["winners"] = winners
        if channel:
            base["channel"] = channel.id
        if description:
            base["description"] = description
        if image:
            base["image"] = image.url
        if embed_color and parse_color(embed_color) is None:
            return await ctx.send("Use a hex colour like ``#5865F2``.")
        base["req"].update(new_req)
        if not base["prize"]:
            return await ctx.send("Give a prize, or copy from one with ``from_id``.")
        if not parse_duration(base["duration"]):
            return await ctx.send("Invalid duration.")
        data["gw_templates"][f"{kind}:{name}"] = base
        save(data)
        await ctx.send(f"Template ``{name}`` saved.")

    @gw_template.command(name="use")
    async def gw_tpl_use(ctx, name: str, prize: str = None, duration: str = None, winners: int = None,
                         channel: discord.TextChannel = None):
        t = gw_tpl_lookup(db(), kind, name)
        if not t:
            return await ctx.send("No template with that name.")
        target = channel or (ctx.guild.get_channel(t["channel"]) if t.get("channel") else None)
        await start_giveaway(ctx, prize or t["prize"], duration or t["duration"], winners or t["winners"], target,
                             description=t.get("description"), image=t.get("image"),
                             req=t.get("req", {}), kind=kind, label=label, use_defaults=False)

    @gw_template.command(name="list")
    async def gw_tpl_list(ctx):
        templates = db()["gw_templates"]
        lines = []
        for key, t in templates.items():
            if key.startswith(f"{kind}:"):
                name = key[len(kind) + 1:]
            elif kind == "giveaway" and ":" not in key:
                name = key
            else:
                continue
            lines.append(f"**{name}:** {t['prize']} for {t['duration']}, {t['winners']} winner(s)")
        if not lines:
            return await ctx.send("No templates saved.")
        await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_glowgift', '🎁')} {noun.title()} Templates", "\n".join(lines)))

    @gw_template.command(name="delete")
    @commands.has_permissions(manage_guild=True)
    async def gw_tpl_delete(ctx, name: str):
        data = db()
        if data["gw_templates"].pop(f"{kind}:{name}", None) is None:
            if not (kind == "giveaway" and data["gw_templates"].pop(name, None) is not None):
                return await ctx.send("No template with that name.")
        save(data)
        await ctx.send(f"Template ``{name}`` deleted.")

    @group.group(name="blacklist", invoke_without_command=True)
    async def gw_blacklist(ctx):
        await ctx.send(f"Usage: ``{noun} blacklist add/remove/list``")

    @gw_blacklist.command(name="add")
    @commands.has_permissions(manage_guild=True)
    async def gw_bl_add(ctx, user: discord.Member):
        data = db()
        if user.id not in data["gw_blacklist"]:
            data["gw_blacklist"].append(user.id)
        save(data)
        await ctx.send(f"{user.mention} can no longer enter giveaways or wheels.")

    @gw_blacklist.command(name="remove")
    @commands.has_permissions(manage_guild=True)
    async def gw_bl_remove(ctx, user: discord.Member):
        data = db()
        if user.id in data["gw_blacklist"]:
            data["gw_blacklist"].remove(user.id)
        save(data)
        await ctx.send(f"{user.mention} removed from the giveaway blacklist.")

    @gw_blacklist.command(name="list")
    async def gw_bl_list(ctx):
        ids = db()["gw_blacklist"]
        await ctx.send(embed=gold("Giveaway blacklist", mentions(ids) if ids else "The giveaway blacklist is empty."))

@bot.hybrid_group(name="giveaway", invoke_without_command=True)
async def giveaway(ctx):
    await ctx.send("Usage: ``giveaway create``, ``giveaway end``, ``giveaway cancel``, ``giveaway delete``, ``giveaway reroll``, "
                   "``giveaway list``, ``giveaway entries``, ``giveaway host``, ``giveaway color``, ``giveaway image``, "
                   "``giveaway edit``, ``giveaway defaults``, ``giveaway template``, ``giveaway blacklist``, ``giveaway hostrole``")

register_gw(giveaway, "giveaway")

@bot.hybrid_group(name="wheel", invoke_without_command=True)
async def wheel(ctx):
    await ctx.send("Usage: ``wheel create``, ``wheel end``, ``wheel cancel``, ``wheel delete``, ``wheel reroll``, "
                   "``wheel list``, ``wheel entries``, ``wheel host``, ``wheel color``, ``wheel image``, "
                   "``wheel edit``, ``wheel defaults``, ``wheel template``, ``wheel blacklist``, ``wheel hostrole``")

register_gw(wheel, "wheel")

# ---------- roles and temporary roles ----------

@bot.hybrid_group(name="role", invoke_without_command=True)
@commands.has_permissions(manage_roles=True)
async def role(ctx, member: discord.Member = None, role: discord.Role = None, *, reason: str = None):
    if member is None or role is None:
        return await ctx.send("Usage: ``role <user> <role> [reason]``, ``role all``, ``role info``")
    if role in member.roles:
        await member.remove_roles(role, reason=reason)
        await ctx.send(file=gif("shield", kicker="Role removed", title=role.name,
                                fields=[("Member", member.display_name)],
                                pills=[(f"By {ctx.author.display_name}", False)], accent="silver"))
    else:
        await member.add_roles(role, reason=reason)
        await ctx.send(file=gif("shield", kicker="Role added", title=role.name,
                                fields=[("Member", member.display_name)],
                                pills=[(f"By {ctx.author.display_name}", False)], accent="blue"))

@role.command(name="all")
@commands.has_permissions(manage_roles=True)
async def role_all(ctx, action: str, role: discord.Role, with_role: discord.Role = None):
    action = action.lower()
    if action not in ("add", "remove"):
        return await ctx.send("Use ``add`` or ``remove``.")
    await ctx.defer()
    changed = 0
    for m in ctx.guild.members:
        if m.bot or (with_role and with_role not in m.roles):
            continue
        try:
            if action == "add" and role not in m.roles:
                await m.add_roles(role)
                changed += 1
            elif action == "remove" and role in m.roles:
                await m.remove_roles(role)
                changed += 1
        except discord.HTTPException:
            pass
    await ctx.send(f"{action.title()}ed {role.mention} for {changed} member(s).")

@role.command(name="info")
async def role_info(ctx, role: discord.Role):
    members = role.members
    shown = ", ".join(m.mention for m in members[:50]) or "Nobody"
    extra = f"\n...and {len(members) - 50} more" if len(members) > 50 else ""
    await ctx.send(embed=gold(f"{ce(ctx.guild, 'sn_roles')} Members with {role.name} ({len(members)})", shown + extra))

@bot.hybrid_group(name="temprole", invoke_without_command=True)
async def temprole(ctx):
    await ctx.send("Usage: ``temprole give``, ``temprole remove``, ``temprole extend``, ``temprole list``, ``temprole setup``")

@temprole.command(name="give")
@commands.has_permissions(manage_roles=True)
async def temprole_give(ctx, member: discord.Member, role: discord.Role, duration: str = "perm", *, reason: str = None):
    perm = duration.lower() in PERMANENT
    secs = None if perm else parse_duration(duration)
    if not perm and not secs:
        return await ctx.send("Invalid duration. Use ``30m``, ``2h``, ``7d``, or ``perm``.")
    data = db()
    data["temproles"] = [e for e in data["temproles"]
                         if not (e["user"] == member.id and e["role"] == role.id)]
    data["temproles"].append({"guild": ctx.guild.id, "user": member.id, "role": role.id,
                              "expires": None if perm else time.time() + secs})
    save(data)
    await member.add_roles(role, reason=reason or "Temporary role")
    await ctx.send(file=gif("hourglass", kicker="Temporary role", title="Role given",
                            fields=[("User", member.display_name), ("Role", role.name)],
                            pills=[("Permanent" if perm else f"Expires in {duration}", True)], accent="blue"))

@temprole.command(name="remove")
@commands.has_permissions(manage_roles=True)
async def temprole_remove(ctx, member: discord.Member, role: discord.Role):
    data = db()
    data["temproles"] = [e for e in data["temproles"]
                         if not (e["user"] == member.id and e["role"] == role.id)]
    save(data)
    await member.remove_roles(role)
    await ctx.send(f"Removed {role.mention} from {member.mention}.")

@temprole.command(name="extend")
@commands.has_permissions(manage_roles=True)
async def temprole_extend(ctx, member: discord.Member, role: discord.Role, duration: str):
    data = db()
    entry = next((e for e in data["temproles"] if e["user"] == member.id and e["role"] == role.id), None)
    if not entry:
        return await ctx.send("That member doesn't have this temporary role.")
    if duration.lower() in PERMANENT:
        entry["expires"] = None
        msg = "is now permanent"
    else:
        secs = parse_duration(duration)
        if not secs:
            return await ctx.send("Invalid duration.")
        base = max(entry["expires"] or time.time(), time.time())
        entry["expires"] = base + secs
        msg = f"extended by {duration}"
    save(data)
    await ctx.send(f"{role.mention} for {member.mention} {msg}.")

@temprole.command(name="list")
async def temprole_list(ctx, member: discord.Member = None):
    member = member or ctx.author
    entries = [e for e in db()["temproles"] if e["user"] == member.id]
    if not entries:
        return await ctx.send(f"{member.mention} has no temporary roles.")
    lines = []
    for e in entries:
        r = ctx.guild.get_role(e["role"])
        when = "Permanent" if not e["expires"] else f"<t:{int(e['expires'])}:R>"
        lines.append(f"{r.mention if r else e['role']}: {when}")
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_parachute', '🪂')} Temporary roles for {member.display_name}", "\n".join(lines)))

@temprole.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def temprole_setup(ctx, channel: discord.TextChannel):
    data = db()
    data["temprole_log"] = channel.id
    save(data)
    await ctx.send(f"Temporary role changes will be logged in {channel.mention}.")

# ---------- invites, joins, ghost pings, sticky ----------

@bot.hybrid_group(name="invites", invoke_without_command=True)
async def invites(ctx):
    await ctx.send("Usage: ``invites check``, ``invites info``, ``invites top``")

@invites.command(name="check")
async def invites_check(ctx, user: discord.Member = None):
    user = user or ctx.author
    count = db()["invite_counts"].get(str(user.id), 0)
    await ctx.send(f"{user.mention} has invited **{count}** member(s).")

@invites.command(name="info")
async def invites_info(ctx, user: discord.Member):
    data = db()
    inviter_id = data["invited_by"].get(str(user.id))
    inviter = f"<@{inviter_id}>" if inviter_id else "Unknown"
    embed = gold(f"Join info: {user.display_name}")
    embed.add_field(name="Invited by", value=inviter)
    embed.add_field(name="Joined", value=f"<t:{int(user.joined_at.timestamp())}:D>" if user.joined_at else "Unknown")
    embed.add_field(name="Account created", value=f"<t:{int(user.created_at.timestamp())}:D>")
    await ctx.send(embed=embed)

@invites.command(name="top")
async def invites_top(ctx):
    top = Counter({int(k): v for k, v in db()["invite_counts"].items()}).most_common(10)
    if not top:
        return await ctx.send("No invites tracked yet.")
    lines = [f"**{i}.** <@{uid}>: {n}" for i, (uid, n) in enumerate(top, start=1)]
    await ctx.send(embed=gold(f"{ce(ctx.guild, 'sn_community')} Top Inviters", "\n".join(lines)))

@bot.hybrid_group(name="joinping", invoke_without_command=True)
async def joinping(ctx):
    await ctx.send("Usage: ``joinping add``, ``joinping list``, ``joinping dm``, ``joinping dmadd``, "
                   "``joinping dmremove``, ``joinping dmstatus``, ``joinping dmtest``")

@joinping.command(name="add")
@commands.has_permissions(manage_guild=True)
async def joinping_add(ctx, channel: discord.TextChannel, message: str, deleteafter: int = 0):
    data = db()
    data["joinping"].append({"channel": channel.id, "message": message, "delete": max(0, deleteafter)})
    save(data)
    await ctx.send(f"New members will be pinged in {channel.mention}. Use ``{{user}}`` in the message for their mention.")

@joinping.command(name="list")
async def joinping_list(ctx):
    items = db()["joinping"]
    if not items:
        return await ctx.send("No join pings set.")
    lines = [f"<#{i['channel']}>: {i['message']}" for i in items]
    await ctx.send(embed=gold("Join Pings", "\n".join(lines)))

@joinping.command(name="dm")
@commands.has_permissions(manage_guild=True)
async def joinping_dm(ctx, enabled: bool = None, mode: str = None, start: int = None, end: int = None,
                      channel: discord.TextChannel = None, clearchannels: bool = False):
    data = db()
    cfg = data["joinping_dm"]
    if enabled is not None:
        cfg["enabled"] = enabled
    if mode:
        if mode.lower() not in ("random", "order"):
            return await ctx.send("Mode must be ``random`` or ``order``.")
        cfg["mode"] = mode.lower()
    if start is not None:
        cfg["start"] = start % 24
    if end is not None:
        cfg["end"] = end % 24
    if clearchannels:
        cfg["channels"] = []
    if channel and channel.id not in cfg["channels"]:
        cfg["channels"].append(channel.id)
    save(data)
    window = f"{cfg['start']}:00 to {cfg['end']}:00 UTC" if cfg["start"] is not None else "all day"
    await ctx.send(f"Welcome DMs are {'on' if cfg['enabled'] else 'off'}, mode ``{cfg['mode']}``, {window}. "
                   f"Extra channels: {len(cfg['channels'])}.")

@joinping.command(name="dmadd")
@commands.has_permissions(manage_guild=True)
async def joinping_dmadd(ctx, message: str, start: int = None, end: int = None):
    data = db()
    cfg = data["joinping_dm"]
    cfg["messages"].append({"text": message, "start": None if start is None else start % 24,
                            "end": None if end is None else end % 24})
    save(data)
    await ctx.send(f"Welcome DM #{len(cfg['messages'])} added. Use ``{{user}}`` for the mention.")

@joinping.command(name="dmremove")
@commands.has_permissions(manage_guild=True)
async def joinping_dmremove(ctx, number: int):
    data = db()
    msgs = data["joinping_dm"]["messages"]
    if not 1 <= number <= len(msgs):
        return await ctx.send("No welcome DM with that number.")
    msgs.pop(number - 1)
    save(data)
    await ctx.send(f"Welcome DM #{number} removed.")

@joinping.command(name="dmstatus")
async def joinping_dmstatus(ctx):
    cfg = db()["joinping_dm"]
    lines = [f"**#{i}:** {m['text']}" for i, m in enumerate(cfg["messages"], start=1)] or ["No messages set."]
    await ctx.send(embed=gold(f"Welcome DMs: {'On' if cfg['enabled'] else 'Off'} ({cfg['mode']})", "\n".join(lines)))

@joinping.command(name="dmtest")
async def joinping_dmtest(ctx, number: int = 1):
    msgs = db()["joinping_dm"]["messages"]
    if not 1 <= number <= len(msgs):
        return await ctx.send("No welcome DM with that number.")
    try:
        await ctx.author.send(msgs[number - 1]["text"].replace("{user}", ctx.author.mention))
        await ctx.send("Sent you a test DM.")
    except discord.HTTPException:
        await ctx.send("I can't DM you. Check your privacy settings.")

@bot.hybrid_group(name="ghostping", invoke_without_command=True)
async def ghostping(ctx):
    await ctx.send("Usage: ``ghostping add``, ``ghostping list``")

@ghostping.command(name="add")
@commands.has_permissions(manage_guild=True)
async def ghostping_add(ctx, channel: discord.TextChannel, role: discord.Role, every: str, days: int = 0,
                        message: str = "Ping", deleteafter: int = 0, startin: str = None):
    secs = parse_duration(every)
    if not secs:
        return await ctx.send("Invalid interval. Use something like ``1h`` or ``30m``.")
    delay = parse_duration(startin) if startin else 0
    if startin and delay is None:
        return await ctx.send("Invalid start delay.")
    now = time.time()
    data = db()
    data["ghostpings"].append({"id": next_id(data["ghostpings"]), "channel": channel.id, "role": role.id,
                               "every": secs, "message": message, "delete": max(0, deleteafter),
                               "next": now + delay, "until": now + days * 86400 if days else None})
    save(data)
    await ctx.send(f"Ghost ping for {role.mention} in {channel.mention} every {every}.")

@ghostping.command(name="list")
async def ghostping_list(ctx):
    items = db()["ghostpings"]
    if not items:
        return await ctx.send("No ghost pings set.")
    lines = [f"``#{g['id']}`` <#{g['channel']}> <@&{g['role']}> every {fmt_secs(g['every'])}" for g in items]
    await ctx.send(embed=gold("Ghost Pings", "\n".join(lines)))

@bot.hybrid_group(name="sticky", invoke_without_command=True)
async def sticky(ctx):
    await ctx.send("Usage: ``sticky set <channel> <animated> <text>``")

@sticky.command(name="set")
@commands.has_permissions(manage_messages=True)
async def sticky_set(ctx, channel: discord.TextChannel, animated: bool, *, text: str):
    data = db()
    data["sticky"][str(channel.id)] = {"text": text, "animated": animated, "last": None}
    save(data)
    if animated:
        msg = await channel.send(embed=discord.Embed(description=text, color=GOLD))
    else:
        msg = await channel.send(text)
    data = db()
    data["sticky"][str(channel.id)]["last"] = msg.id
    save(data)
    await ctx.send(f"Sticky message set in {channel.mention}.")

# ---------- moderation ----------

@bot.hybrid_command(name="ban")
@commands.has_permissions(ban_members=True)
async def ban(ctx, user: discord.User, reason: str = "No reason given", delete_days: int = 0, dm: bool = False):
    data = db()
    case = next_case(data)
    save(data)
    if dm:
        try:
            await user.send(f"You were banned from {ctx.guild.name}. Reason: {reason}")
        except discord.HTTPException:
            pass
    await ctx.guild.ban(user, reason=f"[Case {case}] {reason}",
                        delete_message_days=min(max(delete_days, 0), 7))
    await log_mod(ctx, "Ban", user.id, reason, case)
    await ctx.send(file=gif("ban", kicker=f"{ctx.guild.name} · Moderation", title="Banned",
                            fields=[("User", str(user)), ("Case", f"#{case}")],
                            pills=[(f"By {ctx.author.display_name}", False), (reason[:30], False)],
                            accent="red"))

@bot.hybrid_command(name="kick")
@commands.has_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, reason: str = "No reason given", dm: bool = False):
    data = db()
    case = next_case(data)
    save(data)
    if dm:
        try:
            await member.send(f"You were kicked from {ctx.guild.name}. Reason: {reason}")
        except discord.HTTPException:
            pass
    await member.kick(reason=f"[Case {case}] {reason}")
    await log_mod(ctx, "Kick", member.id, reason, case)
    await ctx.send(file=gif("kick", kicker=f"{ctx.guild.name} · Moderation", title="Kicked",
                            fields=[("User", str(member)), ("Case", f"#{case}")],
                            pills=[(f"By {ctx.author.display_name}", False), (reason[:30], False)],
                            accent="red"))

@bot.hybrid_command(name="mute")
@commands.has_permissions(moderate_members=True)
async def mute(ctx, member: discord.Member, duration: str, reason: str = "No reason given", dm: bool = False):
    secs = parse_duration(duration)
    if not secs or secs > 28 * 86400:
        return await ctx.send("Use a duration between 1 minute and 28 days, like ``10m`` or ``2d``.")
    data = db()
    case = next_case(data)
    save(data)
    if dm:
        try:
            await member.send(f"You were muted in {ctx.guild.name} for {duration}. Reason: {reason}")
        except discord.HTTPException:
            pass
    until = discord.utils.utcnow() + timedelta(seconds=secs)
    await member.timeout(until, reason=f"[Case {case}] {reason}")
    await log_mod(ctx, "Mute", member.id, reason, case)
    await ctx.send(file=gif("mute", kicker=f"{ctx.guild.name} · Moderation", title="Muted",
                            fields=[("Member", member.display_name), ("Reason", reason)],
                            pills=[(f"By {ctx.author.display_name}", False), (duration, True),
                                   (f"Case #{case}", False)],
                            accent="red"))

@bot.hybrid_command(name="unmute")
@commands.has_permissions(moderate_members=True)
async def unmute(ctx, member: discord.Member, reason: str = "No reason given", dm: bool = False):
    await member.timeout(None, reason=reason)
    if dm:
        try:
            await member.send(f"Your mute in {ctx.guild.name} was lifted.")
        except discord.HTTPException:
            pass
    await log_mod(ctx, "Unmute", member.id, reason)
    await ctx.send(file=gif("unmute", kicker=f"{ctx.guild.name} · Moderation", title="Unmuted",
                            fields=[("Member", member.display_name)],
                            pills=[(f"By {ctx.author.display_name}", False)], accent="green"))

@bot.hybrid_command(name="unban")
@commands.has_permissions(ban_members=True)
async def unban(ctx, user: discord.User, reason: str = "No reason given", dm: bool = False):
    await ctx.guild.unban(user, reason=reason)
    if dm:
        try:
            await user.send(f"You were unbanned from {ctx.guild.name}.")
        except discord.HTTPException:
            pass
    await log_mod(ctx, "Unban", user.id, reason)
    await ctx.send(file=gif("unlock", kicker=f"{ctx.guild.name} · Moderation", title="Unbanned",
                            fields=[("User", str(user))],
                            pills=[(f"By {ctx.author.display_name}", False)], accent="green"))

@bot.hybrid_command(name="warn", description="Adds a warning to a member with a case number")
@commands.has_permissions(kick_members=True)
async def warn_add(ctx, member: discord.Member, reason: str, dm: bool = False):
    data = db()
    case = next_case(data)
    data["warnings"].setdefault(str(member.id), []).append(
        {"case": case, "reason": reason, "mod": ctx.author.id, "time": int(time.time())})
    save(data)
    if dm:
        try:
            await member.send(f"You received a warning in {ctx.guild.name}. Reason: {reason}")
        except discord.HTTPException:
            pass
    await ctx.send(file=gif("warn", kicker=f"{ctx.guild.name} · Moderation", title="Warning",
                            fields=[("Member", member.display_name), ("Case", f"#{case}")],
                            pills=[(reason[:30], True)], accent="red"))

# ---------- embed builder and templates ----------

class EmbedModal(discord.ui.Modal, title="Embed Builder"):
    embed_title = discord.ui.TextInput(label="Title", required=False, max_length=256)
    description = discord.ui.TextInput(label="Description", style=discord.TextStyle.paragraph, max_length=4000)
    color = discord.ui.TextInput(label="Colour (hex, optional)", required=False, max_length=7)

    def __init__(self, channel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        col = parse_color(self.color.value) or GOLD
        embed = discord.Embed(title=self.embed_title.value or None,
                              description=self.description.value, color=col)
        await self.channel.send(embed=embed)
        await interaction.response.send_message("Embed sent.", ephemeral=True)

@bot.hybrid_group(name="embed", invoke_without_command=True)
async def embed_group(ctx):
    await ctx.send("Usage: ``embed send``, ``embed builder``, ``embed templates save/edit/send/delete/list``")

@embed_group.command(name="send")
@commands.has_permissions(manage_messages=True)
async def embed_send(ctx, channel: discord.TextChannel, title: str, *, text: str):
    await channel.send(embed=gold(title, text))
    if channel.id != ctx.channel.id:
        await ctx.send(f"Embed sent to {channel.mention}.")

@embed_group.command(name="builder")
@commands.has_permissions(manage_messages=True)
async def embed_builder(ctx):
    if ctx.interaction is None:
        return await ctx.send("The builder opens a form, so use ``/embed builder`` instead.")
    await ctx.interaction.response.send_modal(EmbedModal(ctx.channel))

@embed_group.group(name="templates", invoke_without_command=True)
async def embed_templates(ctx):
    await ctx.send("Usage: ``embed templates save/edit/send/delete/list``")

@embed_templates.command(name="save")
@commands.has_permissions(manage_messages=True)
async def tpl_save(ctx, name: str, title: str, *, text: str):
    data = db()
    data["embed_templates"][name] = {"title": title, "text": text}
    save(data)
    await ctx.send(f"Template ``{name}`` saved.")

@embed_templates.command(name="edit")
@commands.has_permissions(manage_messages=True)
async def tpl_edit(ctx, name: str, title: str, *, text: str):
    data = db()
    if name not in data["embed_templates"]:
        return await ctx.send("No template with that name.")
    data["embed_templates"][name] = {"title": title, "text": text}
    save(data)
    await ctx.send(f"Template ``{name}`` updated.")

@embed_templates.command(name="send")
@commands.has_permissions(manage_messages=True)
async def tpl_send(ctx, name: str, channel: discord.TextChannel = None):
    t = db()["embed_templates"].get(name)
    if not t:
        return await ctx.send("No template with that name.")
    channel = channel or ctx.channel
    await channel.send(embed=gold(t["title"], t["text"]))
    if channel.id != ctx.channel.id:
        await ctx.send(f"Sent to {channel.mention}.")

@embed_templates.command(name="delete")
@commands.has_permissions(manage_messages=True)
async def tpl_delete(ctx, name: str):
    data = db()
    if data["embed_templates"].pop(name, None) is None:
        return await ctx.send("No template with that name.")
    save(data)
    await ctx.send(f"Template ``{name}`` deleted.")

@embed_templates.command(name="list")
async def tpl_list(ctx):
    templates = db()["embed_templates"]
    if not templates:
        return await ctx.send("No embed templates saved.")
    lines = [f"**{n}:** {t['title']}" for n, t in templates.items()]
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_megaphone', '📣')} Embed Templates", "\n".join(lines)))

# ---------- LOA, paid tags, boost, anti-nuke, admin ----------

@bot.hybrid_group(name="loa", invoke_without_command=True, description="Leave of absence requests")
async def loa(ctx):
    await ctx.send("Usage: ``loa setup``, ``loa panel``, ``loa apply``")

@loa.command(name="setup", description="Sets the LOA channel, leave role, max days, nickname tag and approve role")
@commands.has_permissions(manage_guild=True)
async def loa_setup(ctx, channel: discord.TextChannel = None, role: discord.Role = None, create: bool = None,
                    maxdays: int = None, tag: str = None, approverole: discord.Role = None):
    data = db()
    cfg = loa_cfg(data)
    if channel is None and create:
        channel = await ctx.guild.create_text_channel("loa-requests", reason="LOA setup")
    if channel is not None:
        cfg["channel"] = channel.id
    if not cfg.get("channel"):
        return await ctx.send("Give a channel, or set ``create`` to true to make one.")
    if role is not None:
        cfg["role"] = role.id
    if create is not None:
        cfg["create"] = create
    if maxdays is not None:
        cfg["maxdays"] = max(1, maxdays)
    if tag is not None:
        cfg["tag"] = tag
    if approverole is not None:
        cfg["approverole"] = approverole.id
    save(data)
    await ctx.send(embed=loa_settings_embed(cfg))

@loa.command(name="panel", description="Posts the leave of absence panel with an LOA Apply button")
@commands.has_permissions(manage_guild=True)
async def loa_panel(ctx, channel: discord.TextChannel = None):
    cfg = loa_cfg(db())
    if not cfg.get("channel"):
        return await ctx.send("Run ``loa setup`` first.")
    channel = channel or ctx.channel
    embed = gold(f"{ce(ctx.guild, 'sn_staff')} Leave of absence",
                 "Staff can request leave here. Press **LOA Apply** and answer the questions in your DMs.\n"
                 f"Maximum length: {cfg.get('maxdays', 30)} day(s).")
    await channel.send(embed=embed, view=buttons_view(("LOA Apply", "loa:apply", discord.ButtonStyle.primary)))
    if channel.id != ctx.channel.id:
        await ctx.send(f"LOA panel posted in {channel.mention}.")

@loa.command(name="apply", description="Starts a leave of absence request. The questions are asked in your DMs")
async def loa_apply(ctx):
    if ctx.interaction:
        return await ctx.interaction.response.send_modal(LOAModal(ctx.guild))
    await quick_reply(ctx, "Press the LOA Apply button in the leave channel to fill in the form.")

@bot.hybrid_group(name="paidtag", invoke_without_command=True)
async def paidtag(ctx):
    await ctx.send("Usage: ``paidtag add <role> <label>``, ``paidtag remove <role>``, ``paidtag list``")

@paidtag.command(name="add")
@commands.has_permissions(manage_guild=True)
async def paidtag_add(ctx, role: discord.Role, *, label: str):
    data = db()
    data["paid_tags"] = [t for t in data["paid_tags"] if t["role"] != role.id]
    data["paid_tags"].append({"role": role.id, "label": label})
    save(data)
    await ctx.send(f"{role.mention} is now tagged as **{label}**.")

@paidtag.command(name="remove")
@commands.has_permissions(manage_guild=True)
async def paidtag_remove(ctx, role: discord.Role):
    data = db()
    before = len(data["paid_tags"])
    data["paid_tags"] = [t for t in data["paid_tags"] if t["role"] != role.id]
    save(data)
    await ctx.send("Tag removed." if len(data["paid_tags"]) < before else "That role has no tag.")

@paidtag.command(name="list")
async def paidtag_list(ctx):
    tags = db()["paid_tags"]
    if not tags:
        return await ctx.send("No paid role tags set.")
    lines = [f"<@&{t['role']}>: {t['label']}" for t in tags]
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_bag', '🛍️')} Paid Role Tags", "\n".join(lines)))

@bot.hybrid_group(name="boost", invoke_without_command=True)
async def boost(ctx):
    await ctx.send("Usage: ``boost channel <channel>``, ``boost message <text>``, ``boost test``")

@boost.command(name="channel")
@commands.has_permissions(manage_guild=True)
async def boost_channel(ctx, channel: discord.TextChannel):
    data = db()
    data["boost"]["channel"] = channel.id
    save(data)
    await ctx.send(f"Boost messages will be posted in {channel.mention}.")

@boost.command(name="message")
@commands.has_permissions(manage_guild=True)
async def boost_message_cmd(ctx, *, text: str):
    data = db()
    data["boost"]["message"] = text
    save(data)
    await ctx.send("Boost message updated. Use ``{user}`` for the mention.")

@boost.command(name="test")
@commands.has_permissions(manage_guild=True)
async def boost_test(ctx):
    cfg = db()["boost"]
    if not cfg["channel"]:
        return await ctx.send("Set a channel first with ``boost channel``.")
    channel = ctx.guild.get_channel(cfg["channel"])
    if channel:
        await channel.send(file=gif("diamond", kicker="Server boosted", title="Thank you!",
                                    fields=[("Booster", ctx.author.display_name)],
                                    pills=[(f"Level {ctx.guild.premium_tier}", True)], accent="blue"))
        await ctx.send("Test sent.")

@bot.hybrid_group(name="antinuke", invoke_without_command=True)
async def antinuke(ctx):
    await ctx.send("Usage: ``antinuke enable``, ``antinuke disable``, ``antinuke limit <count>``, "
                   "``antinuke log <channel>``, ``antinuke status``")

@antinuke.command(name="enable")
@commands.has_permissions(administrator=True)
async def antinuke_enable(ctx):
    data = db()
    nuke_cfg(data, ctx.guild.id)["enabled"] = True
    save(data)
    await ctx.send("Anti-nuke is on.")

@antinuke.command(name="disable")
@commands.has_permissions(administrator=True)
async def antinuke_disable(ctx):
    data = db()
    nuke_cfg(data, ctx.guild.id)["enabled"] = False
    save(data)
    await ctx.send("Anti-nuke is off.")

@antinuke.command(name="limit")
@commands.has_permissions(administrator=True)
async def antinuke_limit(ctx, count: int):
    if count < 2:
        return await ctx.send("The limit must be at least 2.")
    data = db()
    nuke_cfg(data, ctx.guild.id)["limit"] = count
    save(data)
    await ctx.send(f"Anti-nuke triggers when someone makes more than {count} channel deletes, channel creates "
                   f"or bans within 10 seconds.")

@antinuke.command(name="log")
@commands.has_permissions(administrator=True)
async def antinuke_log(ctx, channel: discord.TextChannel):
    data = db()
    nuke_cfg(data, ctx.guild.id)["log"] = channel.id
    save(data)
    await ctx.send(f"Anti-nuke alerts will go to {channel.mention}.")

@antinuke.command(name="status")
async def antinuke_status(ctx):
    cfg = nuke_cfg(db(), ctx.guild.id)
    state = "On" if cfg["enabled"] else "Off"
    await ctx.send(f"Anti-nuke: {state}, limit {cfg['limit']} in 10 seconds.")

@bot.hybrid_command(name="admin")
@commands.has_permissions(manage_guild=True)
async def admin(ctx):
    data = db()
    active_gw = sum(1 for g in data["giveaways"].values() if not g["ended"] and not g["cancelled"])
    embed = gold(f"{ce(ctx.guild, 'sn_staff')} Admin Panel")
    embed.add_field(name="LOA", value="Set up" if loa_cfg(data).get("channel") else "Not set up")
    embed.add_field(name="Paid role tags", value=str(len(data["paid_tags"])))
    embed.add_field(name="Anti-nuke", value="On" if nuke_cfg(data, ctx.guild.id)["enabled"] else "Off")
    embed.add_field(name="Boost messages", value="On" if data["boost"]["channel"] else "Off")
    embed.add_field(name="Giveaways running", value=str(active_gw))
    embed.add_field(name="Open tickets", value=str(len(data["tickets"])))
    embed.add_field(name="Message counting", value="On" if data["msg_settings"]["enabled"] else "Off")
    view = buttons_view(("LOA", "admin:loa", discord.ButtonStyle.primary),
                        ("Paid tags", "admin:paid", discord.ButtonStyle.primary),
                        ("Anti-nuke", "admin:antinuke", discord.ButtonStyle.primary),
                        ("Boost", "admin:boost", discord.ButtonStyle.primary),
                        ("Giveaways", "admin:giveaways", discord.ButtonStyle.primary))
    await ctx.send(embed=embed, view=view)

# ---------- applications ----------

def can_edit_panel_description(user, guild):
    """Only the bot owner and the owner of this server can write the application panel description."""
    return user.id == OWNER_ID or (guild is not None and user.id == guild.owner_id)

def apps_db():
    data = db()
    a = data["apps"]
    a.setdefault("settings", {})
    a.setdefault("positions", {})
    a.setdefault("applications", {})
    a.setdefault("denied", {})
    a.setdefault("next", 1)
    return data

def find_pos(data, name):
    for key, pos in data["apps"]["positions"].items():
        if key.lower() == name.lower():
            return key, pos
    return None, None

def is_reviewer(member, data):
    role_id = data["apps"]["settings"].get("reviewer")
    return is_staff(member) or bool(role_id and has_role(member, role_id))

def drop_draft(app_id):
    data = apps_db()
    app = data["apps"]["applications"].get(str(app_id))
    if app and app["status"] == "Draft":
        data["apps"]["applications"].pop(str(app_id), None)
        save(data)

@bot.hybrid_group(name="apps", invoke_without_command=True)
async def apps(ctx):
    """Opens the applications editor."""
    data = apps_db()
    await ctx.send(embed=apps_editor_embed(ctx.guild, data), view=AppsEditView(ctx.guild, ctx.author.id))

@apps.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def apps_setup(ctx, review: discord.TextChannel = None, log: discord.TextChannel = None,
                     reapply_days: int = None, reviewer: discord.Role = None):
    data = apps_db()
    s = data["apps"]["settings"]
    if review:
        s["review"] = review.id
    if log:
        s["log"] = log.id
    if reapply_days is not None:
        s["reapply"] = max(0, reapply_days)
    if reviewer:
        s["reviewer"] = reviewer.id
    save(data)
    embed = gold(f"{ce(ctx.guild, 'sn_staff')} Application settings")
    embed.add_field(name="Review channel", value=f"<#{s['review']}>" if s.get("review") else "Not set")
    embed.add_field(name="Log channel", value=f"<#{s['log']}>" if s.get("log") else "Not set")
    embed.add_field(name="Re-apply wait after a denial", value=f"{s.get('reapply', 1)} day(s)")
    embed.add_field(name="Reviewer roles", value=f"<@&{s['reviewer']}>" if s.get("reviewer") else "Administrators only")
    embed.add_field(name="Positions", value=str(len(data["apps"]["positions"])))
    embed.set_footer(text="Next: apps position add, then apps panel")
    await ctx.send(embed=embed)

def apps_panel_embed(guild, data):
    s = data["apps"]["settings"]
    design = s.get("design", {})
    open_pos = [(k, p) for k, p in data["apps"]["positions"].items() if p["open"] and not p.get("hidden") and p["questions"]]
    embed = discord.Embed(title=design.get("title", "Join the team"),
                          description=design.get("description"),
                          color=design.get("color", GOLD))
    for key, p in open_pos:
        embed.add_field(name=pos_label(key, p), value=p["description"], inline=False)
    embed.set_footer(text=design.get("footer", "Make sure your DMs are open"))
    return embed

def panel_design_missing(data):
    """What the panel still needs before it can be posted. Empty list means it is ready."""
    d = data["apps"]["settings"].get("design", {})
    missing = []
    if not d.get("title"):
        missing.append("a title")
    if not d.get("description"):
        missing.append("a description (only the bot owner can write this)")
    return missing

def post_blocker(data):
    """A reason the panel can't be posted yet, or None if it can."""
    s = data["apps"]["settings"]
    if not s.get("review"):
        return "Set the review channel first."
    if not [1 for p in data["apps"]["positions"].values() if p["open"]]:
        return "Add a position first (Add Position)."
    missing = panel_design_missing(data)
    if missing:
        return "Design the panel before you post it. It still needs " + " and ".join(missing) + "."
    return None

async def _post_apps_panel(ctx, channel=None):
    """Posts the designed application panel in a channel. Each post makes a new panel with its own design."""
    data = apps_db()
    if not data["apps"]["settings"].get("review"):
        return await ctx.send("Run ``apps setup`` first to set the review channel.")
    if not [1 for p in data["apps"]["positions"].values() if p["open"]]:
        return await ctx.send("Add a position first: ``apps position add``.")
    missing = panel_design_missing(data)
    if missing:
        return await ctx.send("Design the panel before you post it. It still needs " + " and ".join(missing)
                              + ". Run ``apps panel create`` to open the editor.")
    channel = channel or ctx.channel
    pid = await post_new_panel(ctx.guild, data, channel)
    if channel.id != ctx.channel.id:
        await ctx.send(f"Application panel #{pid} posted in {channel.mention}.")

@apps.group(name="panel", invoke_without_command=True)
@commands.has_permissions(manage_guild=True)
async def apps_panel(ctx, channel: discord.TextChannel = None):
    """Posts the application panel. Same as apps panel post."""
    await _post_apps_panel(ctx, channel)

@apps_panel.command(name="post")
@commands.has_permissions(manage_guild=True)
async def apps_panel_post(ctx, channel: discord.TextChannel = None):
    """Posts the application panel in this channel, or in the channel you pick."""
    await _post_apps_panel(ctx, channel)

@apps_panel.command(name="create")
@commands.has_permissions(manage_guild=True)
async def apps_panel_create(ctx):
    """Starts a blank design in the editor. Panels that are already posted are not changed."""
    data = apps_db()
    s = data["apps"]["settings"]
    kept = (s.get("design") or {}).get("description") if not can_edit_panel_description(ctx.author, ctx.guild) else None
    s["design"] = {"description": kept} if kept else {}
    save(data)
    await ctx.send(content="Design the new panel first. It needs a title and a description, then press Post Panel.",
                   embed=apps_panel_edit_embed(ctx.guild, data),
                   view=AppsPanelEditView(ctx.guild, ctx.author.id))

@apps_panel.command(name="delete")
@commands.has_permissions(manage_guild=True)
async def apps_panel_delete(ctx, panel_id: str = None):
    """Deletes one posted panel and its design. Use apps panel list to see the ids."""
    data = apps_db()
    s = data["apps"]["settings"]
    panels = apps_panels(data)
    if not panels:
        return await ctx.send("There is no posted application panel.")
    if panel_id is None:
        if len(panels) > 1:
            return await ctx.send("There are several panels. Pick one with ``apps panel delete <id>``, "
                                  "or see the ids with ``apps panel list``.")
        panel_id = next(iter(panels))
    panel = panels.get(str(panel_id))
    if panel is None:
        return await ctx.send("No panel has that id. See the ids with ``apps panel list``.")
    await delete_panel_message(ctx.guild, panel)
    panels.pop(str(panel_id))
    # The deleted design must not come back on the next create or post, so the editor's draft is cleared too.
    kept = (s.get("design") or {}).get("description") if not can_edit_panel_description(ctx.author, ctx.guild) else None
    s["design"] = {"description": kept} if kept else {}
    save(data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_trash', '🗑️')} Panel #{panel_id} deleted",
                              "Its design is deleted too. The next panel starts blank."))


@apps_panel.command(name="list")
@commands.has_permissions(manage_guild=True)
async def apps_panel_list(ctx):
    panels = apps_panels(apps_db())
    if not panels:
        return await ctx.send("No application panel is posted.")
    lines = [f"**#{pid}** in <#{p['channel']}> · {p.get('design', {}).get('title', 'Join the team')}"
             for pid, p in panels.items()]
    await ctx.send(embed=gold(f"Application panels ({len(panels)})", "\n".join(lines)))


APPS_PANEL_FIELDS = {
    "title": ("Title", 256, False),
    "description": ("Description", 2000, True),
    "footer": ("Footer", 256, False),
    "image": ("Image URL", 500, False),
    "color": ("Colour (hex, e.g. #5865F2)", 7, False),
}

def apps_panel_edit_embed(guild, data):
    s = data["apps"]["settings"]
    d = s.get("design", {})
    positions = data["apps"]["positions"]
    chan = lambda cid: f"<#{cid}>" if cid else "Not set"
    reviewer = f"<@&{s['reviewer']}>" if s.get("reviewer") else "Administrators only"
    lines = [f"{'🟢' if p['open'] else '⚫'} {key} · {len(p['questions'])} question(s)" for key, p in positions.items()]
    embed = gold("Edit panel: Applications",
                 "Use the buttons to change anything on this panel. The posted panel updates straight away.")
    embed.add_field(name="Title", value=(d.get("title") or "Join the team")[:1024])
    embed.add_field(name="Colour", value=f"#{d['color']:06X}" if d.get("color") else "Default gold")
    embed.add_field(name="Description", value=(d.get("description") or "Default text")[:1024], inline=False)
    embed.add_field(name="Footer", value=d.get("footer") or "Make sure your DMs are open")
    embed.add_field(name="Image", value="Set" if d.get("image") else "None")
    embed.add_field(name="Review channel", value=chan(s.get("review")))
    embed.add_field(name="Log channel", value=chan(s.get("log")))
    embed.add_field(name="Reviewer", value=reviewer)
    embed.add_field(name=f"Positions ({len(positions)})",
                    value=("\n".join(lines) or "None yet. Press Add Position.")[:1024], inline=False)
    embed.add_field(name="Posted", value="Yes" if (s.get("panels") or s.get("panel_msg")) else "No")
    return embed

class AppsPanelFieldModal(discord.ui.Modal):
    def __init__(self, field, current):
        label, max_len, paragraph = APPS_PANEL_FIELDS[field]
        super().__init__(title=label[:45])
        self.field = field
        self.box = discord.ui.TextInput(label=label[:45], required=False, default=current or None,
                                        max_length=max_len,
                                        style=discord.TextStyle.paragraph if paragraph else discord.TextStyle.short)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        if self.field == "description" and not can_edit_panel_description(interaction.user, interaction.guild):
            return await interaction.response.send_message(
                "Only the server owner or the bot owner can change the panel description.", ephemeral=True)
        data = apps_db()
        design = data["apps"]["settings"].setdefault("design", {})
        value = self.box.value.strip()
        if self.field == "color" and value:
            parsed = parse_color(value)
            if parsed is None:
                return await interaction.response.send_message("Use a hex colour like ``#5865F2``.", ephemeral=True)
            design["color"] = parsed
        elif value:
            design[self.field] = value
        else:
            design.pop(self.field, None)
        save(data)
        await refresh_apps_panel(interaction.guild, data)
        await interaction.response.send_message("Saved. The posted panel has been updated.", ephemeral=True)

async def _apv_check(view, interaction):
    if interaction.user.id != view.author_id:
        await interaction.response.send_message("Only the person who ran this command can use these buttons.", ephemeral=True)
        return False
    if not is_staff(interaction.user):
        await interaction.response.send_message("You need Manage Server to edit the panel.", ephemeral=True)
        return False
    return True

def _apv_button(view, label, row, handler, style=discord.ButtonStyle.primary):
    btn = discord.ui.Button(label=label, style=style, row=row)

    async def cb(interaction):
        if await _apv_check(view, interaction):
            await handler(view, interaction)

    btn.callback = cb
    view.add_item(btn)

async def _apv_field(view, interaction, key):
    if key == "description" and not can_edit_panel_description(interaction.user, interaction.guild):
        return await interaction.response.send_message(
            "Only the server owner or the bot owner can change the panel description.", ephemeral=True)
    design = apps_db()["apps"]["settings"].get("design", {})
    current = design.get(key, "")
    if key == "color" and current:
        current = f"#{current:06X}"
    await interaction.response.send_modal(AppsPanelFieldModal(key, str(current)))

def _apv_send(factory):
    async def handler(view, interaction):
        await interaction.response.send_message(view=factory(view), ephemeral=True)
    return handler

def _apv_pick(action):
    async def handler(view, interaction):
        positions = apps_db()["apps"]["positions"]
        if not positions:
            return await interaction.response.send_message("No positions yet. Press Add Position first.", ephemeral=True)
        await interaction.response.send_message(view=AppsPickView(view.guild, action, positions), ephemeral=True)
    return handler

async def _apv_add(view, interaction):
    await interaction.response.send_modal(AppsNewPosModal())

async def _apv_days(view, interaction):
    await interaction.response.send_modal(AppsDaysModal(apps_db()["apps"]["settings"].get("reapply", 1)))

async def _apv_post(view, interaction):
    blocker = post_blocker(apps_db())
    if blocker:
        return await interaction.response.send_message(blocker, ephemeral=True)
    await interaction.response.send_message(view=AppsPostPick(view.guild), ephemeral=True)

async def _apv_reset(view, interaction):
    data = apps_db()
    design = data["apps"]["settings"].setdefault("design", {})
    keys = ["title", "footer", "image", "color"]
    if can_edit_panel_description(interaction.user, interaction.guild):
        keys.append("description")
    for key in keys:
        design.pop(key, None)
    save(data)
    await refresh_apps_panel(view.guild, data)
    await interaction.response.edit_message(embed=apps_panel_edit_embed(view.guild, data),
                                            view=AppsPanelEditView(view.guild, view.author_id))

async def _apv_refresh(view, interaction):
    data = apps_db()
    await refresh_apps_panel(view.guild, data)
    await interaction.response.edit_message(embed=apps_panel_edit_embed(view.guild, data),
                                            view=AppsPanelEditView(view.guild, view.author_id))

class AppsPanelEditView(discord.ui.View):
    def __init__(self, guild, author_id):
        super().__init__(timeout=600)
        self.guild = guild
        self.author_id = author_id
        # Row 0: the panel design, same as panel edit
        _apv_button(self, "Title", 0, lambda v, i: _apv_field(v, i, "title"))
        _apv_button(self, "Description", 0, lambda v, i: _apv_field(v, i, "description"))
        _apv_button(self, "Footer", 0, lambda v, i: _apv_field(v, i, "footer"))
        _apv_button(self, "Image", 0, lambda v, i: _apv_field(v, i, "image"))
        _apv_button(self, "Colour", 0, lambda v, i: _apv_field(v, i, "color"))
        # Row 1: the settings
        _apv_button(self, "Review Channel", 1, _apv_send(lambda v: AppsChannelPick("review")), discord.ButtonStyle.secondary)
        _apv_button(self, "Log Channel", 1, _apv_send(lambda v: AppsChannelPick("log")), discord.ButtonStyle.secondary)
        _apv_button(self, "Reviewer", 1, _apv_send(lambda v: AppsReviewerPick()), discord.ButtonStyle.secondary)
        _apv_button(self, "Re-apply Wait", 1, _apv_days, discord.ButtonStyle.secondary)
        _apv_button(self, "Refresh", 1, _apv_refresh, discord.ButtonStyle.secondary)
        # Row 2: the positions
        _apv_button(self, "Add Position", 2, _apv_add, discord.ButtonStyle.success)
        _apv_button(self, "Edit Position", 2, _apv_pick("edit"), discord.ButtonStyle.secondary)
        _apv_button(self, "Toggle Open", 2, _apv_pick("toggle"), discord.ButtonStyle.secondary)
        _apv_button(self, "Position Role", 2, _apv_pick("role"), discord.ButtonStyle.secondary)
        _apv_button(self, "Remove Position", 2, _apv_pick("remove"), discord.ButtonStyle.danger)
        # Row 3: questions, posting and reset
        _apv_button(self, "Edit Questions", 3, _apv_pick("questions"))
        _apv_button(self, "Post Panel", 3, _apv_post, discord.ButtonStyle.success)
        _apv_button(self, "Reset all", 3, _apv_reset, discord.ButtonStyle.danger)

@apps_panel.command(name="edit")
@commands.has_permissions(manage_guild=True)
async def apps_panel_edit(ctx):
    """Opens the application panel editor."""
    data = apps_db()
    await ctx.send(embed=apps_panel_edit_embed(ctx.guild, data), view=AppsPanelEditView(ctx.guild, ctx.author.id))

# ---------- applications editor (s!apps) ----------

APPS_ACTION_TEXT = {
    "edit": "Pick a position to edit",
    "toggle": "Pick a position to open or close",
    "role": "Pick a position to set its role",
    "remove": "Pick a position to remove",
    "questions": "Pick a position to edit its questions",
}

def apps_editor_embed(guild, data):
    a = data["apps"]
    s = a["settings"]
    design = s.get("design", {})
    chan = lambda cid: f"<#{cid}>" if cid else "Not set"
    embed = gold(f"{ce(guild, 'sn_staff')} Applications · {guild.name}",
                 "Everything for staff applications is editable here. The live panel updates as you go.")
    embed.add_field(name=f"{sb(guild, 'sb_sparkle', '✨')} Panel",
                    value=(f"**Title:** {design.get('title', 'Join the team')}\n"
                           f"**Text:** {(design.get('description') or 'Default text')[:200]}\n"
                           f"**Footer:** {design.get('footer') or 'Make sure your DMs are open'}\n"
                           f"**Posted:** {'Yes' if (s.get('panels') or s.get('panel_msg')) else 'No'}")[:1024], inline=False)
    embed.add_field(name=f"{sb(guild, 'sb_gear', '⚙️')} Settings",
                    value=(f"**Review channel:** {chan(s.get('review'))}\n"
                           f"**Log channel:** {chan(s.get('log'))}\n"
                           f"**Re-apply wait:** {s.get('reapply', 1)} day(s)\n"
                           f"**Reviewer:** {('<@&%d>' % s['reviewer']) if s.get('reviewer') else 'Administrators only'}"),
                    inline=False)
    lines = []
    for key, p in a["positions"].items():
        role = f"<@&{p['role']}>" if p.get("role") else "no role"
        lines.append(f"{'🟢' if p['open'] else '⚫'} **{key}** · {len(p['questions'])} question(s) · {role}")
    embed.add_field(name=f"{sb(guild, 'sb_crown', '👑')} Positions ({len(a['positions'])})",
                    value=("\n".join(lines) or "None yet. Press Add Position.")[:1024], inline=False)
    embed.set_footer(text="Sniper · Applications")
    return embed

class AppsDesignModal(discord.ui.Modal, title="Panel text"):
    def __init__(self, design, owner=False):
        super().__init__()
        self.title_box = discord.ui.TextInput(label="Title", default=design.get("title", "Join the team")[:256],
                                              max_length=256)
        # Only the server owner and the bot owner get the description box.
        self.desc_box = None
        if owner:
            self.desc_box = discord.ui.TextInput(label="Text under the title", style=discord.TextStyle.paragraph,
                                                 required=False, default=(design.get("description") or None),
                                                 max_length=2000)
        self.footer_box = discord.ui.TextInput(label="Footer", required=False,
                                               default=design.get("footer") or None, max_length=256)
        self.add_item(self.title_box)
        if self.desc_box is not None:
            self.add_item(self.desc_box)
        self.add_item(self.footer_box)

    async def on_submit(self, interaction: discord.Interaction):
        data = apps_db()
        design = data["apps"]["settings"].setdefault("design", {})
        design["title"] = self.title_box.value.strip()[:256] or "Join the team"
        if self.desc_box is not None:
            if self.desc_box.value.strip():
                design["description"] = self.desc_box.value.strip()[:2000]
            else:
                design.pop("description", None)
        if self.footer_box.value.strip():
            design["footer"] = self.footer_box.value.strip()[:256]
        else:
            design.pop("footer", None)
        save(data)
        await refresh_apps_panel(interaction.guild, data)
        await interaction.response.send_message("Panel text updated. Press Refresh on the editor to see it.", ephemeral=True)

class AppsDaysModal(discord.ui.Modal, title="Re-apply wait"):
    def __init__(self, current):
        super().__init__()
        self.box = discord.ui.TextInput(label="Days before someone can re-apply (0-365)", default=str(current),
                                        max_length=3)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            days = int(self.box.value.strip())
        except ValueError:
            days = -1
        if not 0 <= days <= 365:
            return await interaction.response.send_message("Use a number from 0 to 365.", ephemeral=True)
        data = apps_db()
        data["apps"]["settings"]["reapply"] = days
        save(data)
        await interaction.response.send_message(f"Re-apply wait set to {days} day(s).", ephemeral=True)

class AppsNewPosModal(discord.ui.Modal, title="Add a position"):
    def __init__(self):
        super().__init__()
        self.name_box = discord.ui.TextInput(label="Position name", max_length=50)
        self.desc_box = discord.ui.TextInput(label="Short description", required=False, max_length=100)
        self.add_item(self.name_box)
        self.add_item(self.desc_box)

    async def on_submit(self, interaction: discord.Interaction):
        data = apps_db()
        name = self.name_box.value.strip()[:50]
        if not name:
            return await interaction.response.send_message("Give the position a name.", ephemeral=True)
        if find_pos(data, name)[0]:
            return await interaction.response.send_message("A position with that name already exists.", ephemeral=True)
        data["apps"]["positions"][name] = {"description": (self.desc_box.value.strip() or "Apply below")[:100],
                                           "open": True, "role": None, "questions": []}
        save(data)
        await interaction.response.send_message(
            f"**{name}** added. Use Edit Questions to add its questions, then Post Panel.", ephemeral=True)

class AppsPosModal(discord.ui.Modal, title="Edit position"):
    def __init__(self, key, description):
        super().__init__()
        self.key = key
        self.box = discord.ui.TextInput(label="Short description", default=description[:100] or None,
                                        required=False, max_length=100)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        data = apps_db()
        found, p = find_pos(data, self.key)
        if not found:
            return await interaction.response.send_message("That position no longer exists.", ephemeral=True)
        p["description"] = self.box.value.strip()[:100] or "Apply below"
        save(data)
        await refresh_apps_panel(interaction.guild, data)
        await interaction.response.send_message(f"**{found}** updated.", ephemeral=True)

class AppsPickView(discord.ui.View):
    def __init__(self, guild, action, positions):
        super().__init__(timeout=120)
        self.guild = guild
        self.action = action
        self.sel = discord.ui.Select(placeholder=APPS_ACTION_TEXT[action],
                                     options=[discord.SelectOption(label=k[:100], value=k) for k in list(positions)[:25]])
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        data = apps_db()
        found, p = find_pos(data, self.sel.values[0])
        if not found:
            return await interaction.response.edit_message(content="That position no longer exists.", view=None)
        if self.action == "edit":
            return await interaction.response.send_modal(AppsPosModal(found, p["description"]))
        if self.action == "questions":
            return await open_questions_modal(interaction, found)
        if self.action == "role":
            return await interaction.response.edit_message(content=f"Pick the role **{found}** gives when accepted.",
                                                           view=AppsRolePick(found))
        if self.action == "toggle":
            p["open"] = not p["open"]
            text = f"**{found}** is now {'open' if p['open'] else 'closed'}."
        else:
            del data["apps"]["positions"][found]
            text = f"**{found}** was removed."
        save(data)
        if not await refresh_apps_panel(self.guild, data):
            text += " The posted panel couldn't be updated. Post it again with Post Panel."
        await interaction.response.edit_message(content=text, view=None)

class AppsRolePick(discord.ui.View):
    def __init__(self, key):
        super().__init__(timeout=120)
        self.key = key
        self.sel = discord.ui.RoleSelect(placeholder="Pick the role to give on accept")
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        role = self.sel.values[0]
        data = apps_db()
        found, p = find_pos(data, self.key)
        if not found:
            return await interaction.response.edit_message(content="That position no longer exists.", view=None)
        p["role"] = role.id
        save(data)
        await interaction.response.edit_message(content=f"Accepted **{found}** applicants get {role.mention}.", view=None)

class AppsChannelPick(discord.ui.View):
    def __init__(self, kind):
        super().__init__(timeout=120)
        self.kind = kind
        self.sel = discord.ui.ChannelSelect(placeholder=f"Pick the {kind} channel",
                                            channel_types=[discord.ChannelType.text])
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        channel = self.sel.values[0]
        data = apps_db()
        data["apps"]["settings"][self.kind] = channel.id
        save(data)
        await interaction.response.edit_message(content=f"{self.kind.title()} channel set to {channel.mention}.", view=None)

class AppsReviewerPick(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.sel = discord.ui.RoleSelect(placeholder="Pick the reviewer role")
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        role = self.sel.values[0]
        data = apps_db()
        data["apps"]["settings"]["reviewer"] = role.id
        save(data)
        await interaction.response.edit_message(content=f"{role.mention} can now review applications.", view=None)

class AppsPostPick(discord.ui.View):
    def __init__(self, guild):
        super().__init__(timeout=120)
        self.guild = guild
        self.sel = discord.ui.ChannelSelect(placeholder="Pick the channel for the panel",
                                            channel_types=[discord.ChannelType.text])
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        channel = self.sel.values[0]
        data = apps_db()
        pid = await post_new_panel(self.guild, data, channel)
        await interaction.response.edit_message(content=f"Application panel #{pid} posted in {channel.mention}.",
                                                view=None)

async def _ae_check(view, interaction):
    if interaction.user.id != view.author_id:
        await interaction.response.send_message("Only the person who ran this command can use these buttons.", ephemeral=True)
        return False
    if not is_staff(interaction.user):
        await interaction.response.send_message("You need Manage Server to edit applications.", ephemeral=True)
        return False
    return True

def _ae_button(view, label, row, handler, style=discord.ButtonStyle.primary):
    btn = discord.ui.Button(label=label, style=style, row=row)

    async def cb(interaction):
        if await _ae_check(view, interaction):
            await handler(view, interaction)

    btn.callback = cb
    view.add_item(btn)

async def _ae_text(view, interaction):
    await interaction.response.send_modal(AppsDesignModal(apps_db()["apps"]["settings"].get("design", {}), owner=can_edit_panel_description(interaction.user, interaction.guild)))

async def _ae_days(view, interaction):
    await interaction.response.send_modal(AppsDaysModal(apps_db()["apps"]["settings"].get("reapply", 1)))

async def _ae_add(view, interaction):
    await interaction.response.send_modal(AppsNewPosModal())

async def _ae_reviewer(view, interaction):
    await interaction.response.send_message(view=AppsReviewerPick(), ephemeral=True)

def _ae_pick(action):
    async def handler(view, interaction):
        positions = apps_db()["apps"]["positions"]
        if not positions:
            return await interaction.response.send_message("No positions yet. Press Add Position first.", ephemeral=True)
        await interaction.response.send_message(view=AppsPickView(view.guild, action, positions), ephemeral=True)
    return handler

async def _ae_post(view, interaction):
    blocker = post_blocker(apps_db())
    if blocker:
        return await interaction.response.send_message(blocker, ephemeral=True)
    await interaction.response.send_message(view=AppsPostPick(view.guild), ephemeral=True)

async def _ae_refresh(view, interaction):
    data = apps_db()
    await refresh_apps_panel(view.guild, data)
    await interaction.response.edit_message(embed=apps_editor_embed(view.guild, data),
                                            view=AppsEditView(view.guild, view.author_id))

class AppsEditView(discord.ui.View):
    def __init__(self, guild, author_id):
        super().__init__(timeout=600)
        self.guild = guild
        self.author_id = author_id
        _ae_button(self, "Panel text", 0, _ae_text)
        _ae_button(self, "Re-apply wait", 0, _ae_days, discord.ButtonStyle.secondary)
        _ae_button(self, "Reviewer role", 0, _ae_reviewer, discord.ButtonStyle.secondary)
        _ae_button(self, "Review channel", 0, _ae_channel_button("review"), discord.ButtonStyle.secondary)
        _ae_button(self, "Log channel", 0, _ae_channel_button("log"), discord.ButtonStyle.secondary)
        _ae_button(self, "Add Position", 1, _ae_add, discord.ButtonStyle.success)
        _ae_button(self, "Edit Position", 1, _ae_pick("edit"))
        _ae_button(self, "Toggle Open", 1, _ae_pick("toggle"), discord.ButtonStyle.secondary)
        _ae_button(self, "Position Role", 1, _ae_pick("role"), discord.ButtonStyle.secondary)
        _ae_button(self, "Remove Position", 1, _ae_pick("remove"), discord.ButtonStyle.danger)
        _ae_button(self, "Edit Questions", 2, _ae_pick("questions"))
        _ae_button(self, "Post Panel", 2, _ae_post, discord.ButtonStyle.success)
        _ae_button(self, "Refresh", 2, _ae_refresh, discord.ButtonStyle.secondary)

def _ae_channel_button(kind):
    async def handler(view, interaction):
        await interaction.response.send_message(view=AppsChannelPick(kind), ephemeral=True)
    return handler

@apps.command(name="reset")
@commands.has_permissions(manage_guild=True)
async def apps_reset(ctx, confirm: str = None):
    """Clears every position, application and the panel text. Use ``apps reset confirm`` to run it."""
    if confirm != "confirm":
        return await ctx.send("This deletes every position, application and the panel text. "
                              "Run ``apps reset confirm`` to go ahead.")
    data = apps_db()
    await clear_all_panels(ctx.guild, data)
    a = data["apps"]
    a["positions"] = {}
    a["applications"] = {}
    a["denied"] = {}
    s = a["settings"]
    kept = (s.get("design") or {}).get("description") if not can_edit_panel_description(ctx.author, ctx.guild) else None
    s.pop("design", None)
    if kept:
        s["design"] = {"description": kept}
    s.pop("panel_msg", None)
    save(data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Applications reset",
                              "Positions, applications and panel text are cleared. Channels and roles are kept."))

@apps.command(name="list")
async def apps_list(ctx):
    data = apps_db()
    if not is_reviewer(ctx.author, data):
        return await ctx.send("Only reviewers can see the application list.")
    pending = [a for a in data["apps"]["applications"].values() if a["status"] == "Pending"]
    if not pending:
        return await ctx.send(embed=gold("Applications", "Nothing is waiting for a decision."))
    lines = [f"``#{a['id']}`` <@{a['user']}> for **{a['position']}** · <t:{a['time']}:R>" for a in pending[:25]]
    await ctx.send(embed=gold(f"{ce(ctx.guild, 'sn_staff')} Applications waiting for a decision", "\n".join(lines)))

@apps.group(name="position", invoke_without_command=True)
async def apps_position(ctx):
    await ctx.send("Usage: ``apps position add/remove/list/toggle/role/questions``")

@apps_position.command(name="add")
@commands.has_permissions(manage_guild=True)
async def pos_add(ctx, name: str, *, description: str = "Apply below"):
    data = apps_db()
    if find_pos(data, name)[0]:
        return await ctx.send("A position with that name already exists.")
    data["apps"]["positions"][name[:50]] = {"description": description[:100], "open": True,
                                            "role": None, "questions": []}
    save(data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Position added",
                              f"**{name}** is added. Next: ``apps position questions {name}``, then ``apps panel``."))

@apps_position.command(name="remove")
@commands.has_permissions(manage_guild=True)
async def pos_remove(ctx, name: str):
    data = apps_db()
    key, _ = find_pos(data, name)
    if not key:
        return await ctx.send("No position with that name.")
    del data["apps"]["positions"][key]
    save(data)
    await refresh_apps_panel(ctx.guild, data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_trash', '🗑️')} Position removed",
                              f"**{key}** was deleted. The panel has been updated."))

@apps_position.command(name="list")
async def pos_list(ctx):
    positions = apps_db()["apps"]["positions"]
    if not positions:
        return await ctx.send("No positions yet. Add one with ``apps position add``.")
    embed = gold(f"{ce(ctx.guild, 'sn_staff')} Positions")
    for key, p in positions.items():
        role = f"<@&{p['role']}>" if p.get("role") else "None"
        embed.add_field(name=f"{pos_label(key, p)} · {'Open' if p['open'] else 'Closed'}",
                        value=f"{p['description']}\n{len(p['questions'])} questions · role on accept: {role}",
                        inline=False)
    await ctx.send(embed=embed)

@apps_position.command(name="toggle")
@commands.has_permissions(manage_guild=True)
async def pos_toggle(ctx, name: str):
    data = apps_db()
    key, p = find_pos(data, name)
    if not key:
        return await ctx.send("No position with that name.")
    p["open"] = not p["open"]
    save(data)
    await refresh_apps_panel(ctx.guild, data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Position updated",
                              f"**{key}** is now {'open' if p['open'] else 'closed'}. The panel has been updated."))

@apps_position.command(name="hide")
@commands.has_permissions(manage_guild=True)
async def pos_hide(ctx, name: str):
    """Hides a position from the panel. The position is kept, and nobody can pick it from the panel."""
    data = apps_db()
    key, p = find_pos(data, name)
    if not key:
        return await ctx.send("No position with that name.")
    p["hidden"] = True
    save(data)
    await refresh_apps_panel(ctx.guild, data)
    await ctx.send(f"**{key}** is hidden from the panel. The position is kept. Use ``apps position show`` to bring it back.")

@apps_position.command(name="show")
@commands.has_permissions(manage_guild=True)
async def pos_show(ctx, name: str):
    data = apps_db()
    key, p = find_pos(data, name)
    if not key:
        return await ctx.send("No position with that name.")
    p["hidden"] = False
    save(data)
    await refresh_apps_panel(ctx.guild, data)
    await ctx.send(f"**{key}** is shown on the panel again.")

@apps_position.command(name="role")
@commands.has_permissions(manage_guild=True)
async def pos_role(ctx, name: str, role: discord.Role = None):
    data = apps_db()
    key, p = find_pos(data, name)
    if not key:
        return await ctx.send("No position with that name.")
    p["role"] = role.id if role else None
    save(data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Accept role updated",
                              f"Accepted **{key}** applicants will get {role.mention}." if role
                              else f"**{key}** no longer gives a role on accept."))

def pos_emoji(pos):
    """The position's optional emoji as a Discord emoji, or None if it has none."""
    raw = pos.get("emoji")
    if not raw:
        return None
    try:
        return discord.PartialEmoji.from_str(raw)
    except Exception:
        return None

def pos_label(key, pos):
    emoji = pos_emoji(pos)
    return f"{emoji} {key}" if emoji else key

@apps_position.command(name="emoji")
@commands.has_permissions(manage_guild=True)
async def pos_emoji_cmd(ctx, name: str, emoji: str = None):
    """Sets or clears the optional emoji shown next to a position."""
    data = apps_db()
    key, p = find_pos(data, name)
    if not key:
        return await ctx.send("No position with that name.")
    if emoji is None:
        p.pop("emoji", None)
        save(data)
        await refresh_apps_panel(ctx.guild, data)
        return await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Emoji removed",
                                         f"**{key}** has no emoji now."))
    if not emoji.strip() or len(emoji) > 64 or " " in emoji:
        return await ctx.send("That doesn't look like an emoji.")
    p["emoji"] = emoji
    save(data)
    await refresh_apps_panel(ctx.guild, data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Emoji set",
                              f"**{key}** now shows {pos_label(key, p)}."))

class QuestionsModal(discord.ui.Modal, title="Position questions"):
    """One big box. Each line is one question."""

    def __init__(self, pos_name, pos):
        super().__init__()
        self.pos_name = pos_name
        self.box = discord.ui.TextInput(
            label="Questions (one per line, max 10)",
            style=discord.TextStyle.paragraph,
            default="\n".join(pos["questions"]) or None,
            placeholder="Why do you want to join?\nHow active can you be?",
            required=False, max_length=4000)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        data = apps_db()
        key, p = find_pos(data, self.pos_name)
        if not key:
            return await interaction.response.send_message("That position no longer exists.", ephemeral=True)
        lines = [ln.strip()[:300] for ln in self.box.value.splitlines() if ln.strip()]
        p["questions"] = lines[:10]
        save(data)
        await refresh_apps_panel(interaction.guild, data)
        note = f"\n\nOnly the first 10 were kept ({len(lines)} given)." if len(lines) > 10 else ""
        listing = "\n".join(f"**{i}.** {q}" for i, q in enumerate(p["questions"], start=1)) or "No questions."
        await interaction.response.send_message(
            embed=gold(f"{sb(interaction.guild, 'sb_check', '✅')} Questions saved",
                       f"{len(p['questions'])} question(s) for **{key}**. The panel has been updated.\n\n{listing}{note}"),
            ephemeral=True)

@apps_position.command(name="questions")
@commands.has_permissions(manage_guild=True)
async def pos_questions(ctx, name: str, *, questions: str = None):
    data = apps_db()
    key, p = find_pos(data, name)
    if not key:
        return await ctx.send("No position with that name.")
    if questions is None:
        if ctx.interaction is None:
            current = "\n".join(f"**{i}.** {q}" for i, q in enumerate(p["questions"], start=1)) or "None yet."
            return await ctx.send(
                embed=gold(f"{ce(ctx.guild, 'sn_staff')} Questions for {key}",
                           f"Press the button to open the form, one question per line (max 10).\n\n{current}"),
                view=buttons_view(("Edit questions", f"apps:qedit:{key}", discord.ButtonStyle.primary)))
        return await ctx.interaction.response.send_modal(QuestionsModal(key, p))
    qs = [q.strip() for q in questions.split("|") if q.strip()][:10]
    p["questions"] = [q[:300] for q in qs]
    save(data)
    await refresh_apps_panel(ctx.guild, data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Questions saved",
                              f"{len(qs)} question(s) for **{key}**. The panel has been updated."))

async def open_questions_modal(interaction, name):
    if not is_staff(interaction.user):
        return await interaction.response.send_message("You need Manage Server to edit questions.", ephemeral=True)
    data = apps_db()
    key, p = find_pos(data, name)
    if not key:
        return await interaction.response.send_message("No position with that name.", ephemeral=True)
    await interaction.response.send_modal(QuestionsModal(key, p))

async def member_avatar(user):
    try:
        return await user.display_avatar.read()
    except (discord.HTTPException, AttributeError):
        return None


def _gif_file(raw, name):
    return discord.File(io.BytesIO(raw), filename=name)


async def app_card_bytes(status, **kw):
    try:
        buf = await asyncio.to_thread(render_application_gif, status, **kw)
        return buf.getvalue()
    except Exception as e:
        print(f"Application card failed ({status}): {e}")
        return None


async def question_card_bytes(**kw):
    try:
        buf = await asyncio.to_thread(render_question_gif, **kw)
        return buf.getvalue()
    except Exception as e:
        print(f"Question card failed: {e!r}")
        traceback.print_exc()
        return None


def apps_panel_view(data):
    open_pos = [(k, p) for k, p in data["apps"]["positions"].items() if p["open"] and p["questions"]]
    if not open_pos:
        return None
    options = [discord.SelectOption(label=k[:100], value=k, description=p["description"][:100],
                                    emoji=pos_emoji(p))
               for k, p in open_pos[:25]]
    view = discord.ui.View(timeout=None)
    select = discord.ui.Select(custom_id="apps:apply", placeholder="Choose a position to apply for",
                               options=options)
    select.callback = _noop
    view.add_item(select)
    return view


def apps_panels(data):
    """Every posted application panel, keyed by id. Each one keeps its own design."""
    s = data["apps"]["settings"]
    if "panel_msg" in s:  # data from before several panels: the single panel becomes panel 1
        pm = s.pop("panel_msg")
        s.setdefault("panels", {})["1"] = {"channel": pm["channel"], "message": pm["message"],
                                           "design": copy.deepcopy(s.get("design", {}))}
        s["panel_next"] = max(s.get("panel_next", 1), 2)
    return s.setdefault("panels", {})

def new_panel_id(data):
    s = data["apps"]["settings"]
    pid = s.get("panel_next", 1)
    s["panel_next"] = pid + 1
    return str(pid)

async def delete_panel_message(guild, panel):
    channel = guild.get_channel(panel["channel"]) if guild else None
    if channel is None:
        return
    try:
        msg = await channel.fetch_message(panel["message"])
        await msg.delete()
    except discord.HTTPException:
        pass

async def clear_all_panels(guild, data):
    panels = apps_panels(data)
    for panel in list(panels.values()):
        await delete_panel_message(guild, panel)
    panels.clear()

async def post_new_panel(guild, data, channel):
    """Posts the current design as a new panel that keeps its own copy of the design. Returns the panel id."""
    msg = await channel.send(view=apps_panel_box(guild, data))
    pid = new_panel_id(data)
    apps_panels(data)[pid] = {"channel": channel.id, "message": msg.id,
                              "design": copy.deepcopy(data["apps"]["settings"].get("design", {}))}
    save(data)
    return pid

async def refresh_apps_panel(guild, data):
    """Re-draws every posted panel so its positions and dropdown match the data. Each panel keeps its own text."""
    ok = False
    for panel in list(apps_panels(data).values()):
        channel = guild.get_channel(panel["channel"]) if guild else None
        if channel is None:
            continue
        try:
            msg = await channel.fetch_message(panel["message"])
            await msg.edit(view=apps_panel_box(guild, data, panel.get("design", {})))
            ok = True
        except discord.HTTPException:
            pass
    return ok


async def apps_pick(interaction):
    data = apps_db()
    s = data["apps"]["settings"]
    if not s.get("review"):
        return await interaction.response.send_message("Applications aren't set up yet.", ephemeral=True)
    key, pos = find_pos(data, interaction.data["values"][0])
    if not pos or not pos["open"] or not pos["questions"]:
        return await interaction.response.send_message("That position is closed right now.", ephemeral=True)
    user = interaction.user
    busy = any(a["user"] == user.id and (a["status"] == "Pending" or
               (a["status"] == "Draft" and time.time() - a["time"] < 3600))
               for a in data["apps"]["applications"].values())
    if busy:
        return await interaction.response.send_message(
            "You already have an application in progress or waiting for a decision.", ephemeral=True)
    last = data["apps"]["denied"].get(str(user.id))
    wait = s.get("reapply", 1) * 86400
    if last and time.time() - last < wait:
        return await interaction.response.send_message(
            f"You were denied recently. You can apply again <t:{int(last + wait)}:R>.", ephemeral=True)

    app_id = data["apps"]["next"]
    data["apps"]["next"] = app_id + 1
    data["apps"]["applications"][str(app_id)] = {"id": app_id, "user": user.id, "guild": interaction.guild.id,
                                                 "position": key, "answers": [], "status": "Draft",
                                                 "time": int(time.time())}
    save(data)
    try:
        dm = await user.create_dm()
        await dm.send(embed=gold(f"Application: {key}",
                                 f"{len(pos['questions'])} questions. Press Start to begin, or Cancel to stop. "
                                 "You have 15 minutes per question."),
                      view=buttons_view(("Start", f"apps:start:{app_id}", discord.ButtonStyle.success),
                                        ("Cancel", f"apps:cancel:{app_id}", discord.ButtonStyle.danger)))
    except discord.HTTPException:
        drop_draft(app_id)
        return await interaction.response.send_message("I can't DM you. Open your DMs and try again.", ephemeral=True)
    await interaction.response.send_message("Check your DMs and press Start there.", ephemeral=True)

async def apps_start(interaction, app_id):
    """The applicant pressed Start in their DMs. The questions begin now."""
    data = apps_db()
    app = data["apps"]["applications"].get(str(app_id))
    if not app or app["status"] != "Draft" or interaction.user.id != app["user"]:
        return await interaction.response.send_message("This application can't be started.", ephemeral=True)
    await interaction.response.edit_message(embed=gold("Application started", "Answer each question in this chat."),
                                            view=None)
    asyncio.create_task(run_questions(interaction.user, app_id, app["position"]))

async def run_questions(user, app_id, pos_name):
    data = apps_db()
    pos = data["apps"]["positions"].get(pos_name)
    questions = list(pos["questions"]) if pos else []
    if not questions:
        return drop_draft(app_id)
    dm = await user.create_dm()
    answers = []
    total = len(questions)
    for i, q in enumerate(questions, start=1):
        raw = await question_card_bytes(position=pos_name, number=i, total=total, question=q)
        if raw:
            await dm.send(file=_gif_file(raw, "question.gif"))
        else:
            await dm.send(embed=gold(f"Question {i} of {total}", q))
        try:
            msg = await bot.wait_for(
                "message", timeout=900,
                check=lambda m, uid=user.id: m.author.id == uid and isinstance(m.channel, discord.DMChannel))
        except asyncio.TimeoutError:
            drop_draft(app_id)
            await dm.send(embed=gold(f"{sb(None, 'sb_X', '❌')} Application cancelled",
                                     "No answer in time. Use the panel to apply again."))
            return
        answers.append({"q": q, "a": (msg.content or "(no text)")[:1000]})

    data = apps_db()
    app = data["apps"]["applications"].get(str(app_id))
    if not app:
        return
    app["answers"] = answers
    save(data)
    embed = gold(f"Check your application: {pos_name}", "Press Submit to send it to the staff, or Cancel to stop.")
    for a in answers:
        embed.add_field(name=a["q"][:256], value=a["a"][:1024], inline=False)
    view = buttons_view(("Submit", f"apps:submit:{app_id}", discord.ButtonStyle.success),
                        ("Cancel", f"apps:cancel:{app_id}", discord.ButtonStyle.danger))
    await dm.send(embed=embed, view=view)

async def apps_submit(interaction, app_id):
    data = apps_db()
    s = data["apps"]["settings"]
    app = data["apps"]["applications"].get(str(app_id))
    if not app or app["status"] != "Draft" or interaction.user.id != app["user"]:
        return await interaction.response.send_message("This application can't be submitted.", ephemeral=True)
    guild = bot.get_guild(app["guild"])
    channel = guild.get_channel(s.get("review") or 0) if guild else None
    if not channel:
        return await interaction.response.send_message(
            "The review channel is missing. Ask staff to run ``apps setup`` again.", ephemeral=True)
    embed = gold(f"Application #{app_id} · {app['position']}")
    embed.add_field(name="Applicant", value=f"<@{app['user']}>")
    embed.add_field(name="Position", value=app["position"])
    for a in app["answers"]:
        embed.add_field(name=a["q"][:256], value=a["a"][:1024], inline=False)
    embed.set_footer(text="Pending · staff only")
    ping = f"<@&{s['reviewer']}>" if s.get("reviewer") else None
    view = buttons_view(("Accept", f"apps:accept:{app_id}", discord.ButtonStyle.success),
                        ("Deny", f"apps:deny:{app_id}", discord.ButtonStyle.danger))
    msg = await channel.send(content=ping, embed=embed, view=view)
    app["status"] = "Pending"
    app["channel"] = channel.id
    app["message"] = msg.id
    save(data)
    raw = await app_card_bytes("pending", position=app["position"],
                               applicant=interaction.user.display_name, app_id=app_id,
                               avatar=await member_avatar(interaction.user))
    if raw:
        await interaction.response.edit_message(embed=None, view=None,
                                                attachments=[_gif_file(raw, "application.gif")])
    else:
        await interaction.response.edit_message(embed=gold("Application sent", "Staff will review it soon."),
                                                view=None, attachments=[])

async def apps_cancel(interaction, app_id):
    drop_draft(app_id)
    await interaction.response.edit_message(embed=gold(f"{sb(interaction.guild, 'sb_X', '❌')} Application cancelled"), view=None)

async def apps_decide(interaction, action, app_id):
    data = apps_db()
    member = interaction.user
    if not is_reviewer(member, data):
        return await interaction.response.send_message("Only reviewers can decide applications.", ephemeral=True)
    app = data["apps"]["applications"].get(str(app_id))
    if not app or app["status"] != "Pending":
        return await interaction.response.send_message("This application was already decided.", ephemeral=True)

    accepted = action == "accept"
    status = "accepted" if accepted else "denied"
    app["status"] = "Accepted" if accepted else "Denied"
    app["decided_by"] = member.id
    if not accepted:
        data["apps"]["denied"][str(app["user"])] = time.time()
    save(data)

    guild = interaction.guild
    _, pos = find_pos(data, app["position"])
    target = guild.get_member(app["user"])
    if accepted and pos and pos.get("role") and target:
        role = guild.get_role(pos["role"])
        if role:
            try:
                await target.add_roles(role, reason=f"Accepted for {app['position']}")
            except discord.HTTPException:
                pass

    try:
        applicant = await bot.fetch_user(app["user"])
    except discord.HTTPException:
        applicant = None
    who = target or applicant
    name = who.display_name if who else f"User {app['user']}"
    avatar = await member_avatar(who) if who else None
    days = data["apps"]["settings"].get("reapply", 1)
    subtitle = None if accepted else f"You can apply again in {days} day(s)."
    raw = await app_card_bytes(status, position=app["position"], applicant=name, app_id=app_id,
                               avatar=avatar, subtitle=subtitle)

    if raw:
        await interaction.response.edit_message(embed=None, view=None,
                                                attachments=[_gif_file(raw, "application.gif")])
    else:
        await interaction.response.edit_message(embed=gold(f"Application {app['status']}", name),
                                                view=None, attachments=[])
    if applicant:
        try:
            dm = await applicant.create_dm()
            if raw:
                await dm.send(file=_gif_file(raw, "application.gif"))
            else:
                await dm.send(embed=gold(f"Application {app['status']}", subtitle or "Welcome aboard."))
        except discord.HTTPException:
            pass

    log = guild.get_channel(data["apps"]["settings"].get("log") or 0)
    if log:
        await log.send(embed=gold(f"Application #{app_id} {app['status'].lower()}",
                                  f"<@{app['user']}> · {app['position']} · by {member.mention}"))

# ---------- sync and help ----------

@bot.hybrid_command(name="sync")
@commands.has_permissions(manage_guild=True)
async def sync_cmd(ctx):
    await ctx.defer()
    bot.tree.copy_global_to(guild=ctx.guild)
    synced = await bot.tree.sync(guild=ctx.guild)
    await ctx.send(embed=gold(f"{ce(ctx.guild, 'sn_fun')} Slash commands synced",
                              f"{len(synced)} commands are available in this server. "
                              "If they don't show, close and reopen the Discord app."))

_RAW_HELP_CATS = {
    "vouch": ("Vouching", "🤝", [
        ("vouch add <user> <reason> [item]", "Records a vouch and posts a gold card in the vouch channel. Updates the member's rank and gives any reward roles. The cooldown applies between the same two people."),
        ("vouch profile [user]", "Shows rank, vouches received and given, and how many more are needed for the next rank."),
        ("vouch top", "Lists the 10 most vouched members."),
        ("vouch remove <id>", "Staff only. Deletes one vouch by its number."),
        ("vouch setup [channel] [cooldown_hours] [style] [animated] [emoji_...]", "Staff only. Sets where vouches post, the cooldown, the card colour (gold, silver, blue, green, red) and the card emojis."),
        ("vouch reward add <vouches> <role>", "Gives a role automatically when someone reaches that many vouches."),
        ("vouch reward remove <role>", "Stops giving that role as a reward."),
        ("vouch reward list", "Lists every vouch reward."),
    ]),
    "stats": ("Leaderboards & Stats", "🏆", [
        ("leaderboard", "Explains the leaderboards, then a dropdown lets you pick one to see its top 10."),
        ("stats [role] [track]", "Shows member counts, online count and, if a role is given, how many have it. With track set to true it keeps a stats card updated every 10 minutes."),
    ]),
    "messages": ("Messages", "💬", [
        ("messages stats [user]", "Shows messages sent: all time, last 30 days, last 7 days and today."),
        ("messages top [day|week|month|all]", "Lists the most active members for the period."),
        ("messages setup [enabled] [minchars] [cooldown] [skipspam] [skipemoji]", "Staff only. Controls what counts as a message."),
        ("messages ignore <channel> / unignore <channel>", "Staff only. Stops or resumes counting in a channel."),
        ("messages add <user> <amount>", "Staff only. Adds messages, or removes them with a negative number."),
        ("messages reset <user>", "Staff only. Sets one member's count to zero."),
        ("messages resetall confirm", "Server owner only. Sets everyone's count to zero. This can't be undone."),
    ]),
    "proof": ("Payment Proofs", "🧾", [
        ("proof post <customer> <item> <method> [handled_by] [amount] [screenshot] [note]", "Posts a proof card in the proof channel. Attach an image to the message or give a link."),
        ("proof stats [user]", "Shows how many proofs a member has."),
        ("proof setup <channel>", "Staff only. Chooses where proofs are posted."),
        ("proof allow add/remove <role>", "Staff only. Lets a role post proofs. Staff can always post."),
        ("proof remove <id>", "Staff only. Deletes one proof by its number."),
    ]),
    "tickets": ("Tickets & Panels", "🎫", [
        ("panel create <name>", "Creates a ticket panel. Asks whether categories show as buttons or a dropdown."),
        ("panel addoption <panel> <label> [answer]", "Adds a category (up to 20). Asks buttons or dropdown first. The answer is sent inside each new ticket."),
        ("panel design <panel> [title] [color] [image] [footer] [description]", "Styles the panel embed. Asks buttons or dropdown first."),
        ("panel info <panel> [hours] [line1] [line2] [line3] [tip] [reset]", "Sets support hours and the Good to know lines."),
        ("panel post <panel> [channel]", "Posts the live panel with its category buttons."),
        ("panel copyblock <panel> <number> [enabled] [title]", "Adds a copy-ready answer block to that category's ticket."),
        ("panel addquestion <panel> <option|all> <question> [long] [optional] [hint]", "Adds a question the member answers in a form before their ticket opens. Up to 5 per category. The answers are shown on the ticket card."),
        ("panel questions <panel> / panel removequestion <panel> <number>", "Lists a panel's questions, or removes one by its number."),
        ("panel list / panel delete <panel>", "Lists panels, or deletes one. Open tickets are kept."),
        ("ticket add / remove <user>", "Inside a ticket: gives or removes a member's access."),
        ("ticket rename <name> / claim / card", "Inside a ticket: renames it, claims it, or brings back the claim and close buttons."),
        ("ticket close [reason]", "Inside a ticket: closes it, saves a transcript and sends it to the log channel."),
        ("panel edit <panel>", "Opens buttons to change a panel's title, description, footer, image, colour, hours, lines, tip, categories and questions."),
        ("panel tutorial", "Shows a step-by-step guide to building and posting a panel."),
        ("ticketconfig logchannel <channel>", "Staff only. Sets where ticket transcripts go."),
    ]),
    "giveaways": ("Giveaways & Wheel", "🎉", [
        ("giveaway create <prize> <duration> [winners] [channel] [description] [requirements...]", "Starts a giveaway. Durations look like 30m, 2h or 1d. Requirements include role, blocked_role, extra_role and extra_entries, min_account, min_server, min_invites, min_vouches, min_messages (or _day, _week, _month), bypass_role, embed_color and image."),
        ("giveaway end / cancel / delete <message_id>", "Ends now and draws winners, cancels with no winner, or deletes the giveaway."),
        ("giveaway reroll [message_id]", "Picks a new winner who hasn't already won."),
        ("giveaway list / entries <message_id> / host [user] [top]", "Lists active giveaways, shows entrants, or shows how many giveaways someone hosted."),
        ("giveaway color <message_id> <hex> / image <message_id> [image] [remove]", "Changes the card colour or picture."),
        ("giveaway edit <message_id> [prize] [duration] [winners] [requirements...]", "Changes a running giveaway. The host or a host role can edit it."),
        ("giveaway defaults [requirements...] [embed_color]", "Staff only. Sets requirements that apply to every new giveaway, except wheels."),
        ("giveaway hostrole add/remove <role>", "Staff only. Roles allowed to host giveaways."),
        ("giveaway template save <name> [from_id] [prize] [duration] ...", "Saves a giveaway setup under a name. from_id copies an existing giveaway."),
        ("giveaway template use / list / delete", "Starts a giveaway from a template, lists templates, or deletes one."),
        ("giveaway blacklist add/remove/list", "Staff only. Stops members from entering giveaways."),
        ("wheel create / end / cancel / reroll / list / template ...", "Same commands and options as giveaway, but the winner is picked as a wheel spin. The card shows an animated spinning wheel."),
    ]),
    "roles": ("Roles", "🛡️", [
        ("role <user> <role> [reason]", "Gives or removes a role depending on whether the user already has it."),
        ("role all add/remove <role> [with_role]", "Changes everyone's role, or only members who already have with_role."),
        ("role info <role>", "Lists who has the role."),
        ("temprole give <user> <role> [duration|perm]", "Gives a role that is removed automatically when the time runs out."),
        ("temprole remove / extend <user> <role> [duration|perm]", "Removes early, adds time, or makes it permanent."),
        ("temprole list [user] / setup <channel>", "Shows timed roles and when they end, or sets the log channel."),
    ]),
    "invites": ("Invites & Joins", "📨", [
        ("invites check / info / top", "Shows invite count, who invited someone and when they joined, or the top inviters."),
        ("joinping add <channel> <message> [deleteafter] / list", "Pings each new member in a channel. {user} is replaced with their mention."),
        ("joinping dm [enabled] [mode] [start] [end] [channel] [clearchannels]", "Turns welcome DMs on or off. Mode is random or order. Start and end are UTC hours. Extra channels also get the message."),
        ("joinping dmadd <message> [start] [end] / dmremove <number>", "Adds or removes a welcome DM. Start and end limit it to certain hours."),
        ("joinping dmstatus / dmtest [number]", "Shows welcome DM settings, or sends you a test copy."),
        ("ghostping add <channel> <role> <every> [days] [message] [deleteafter] [startin]", "Pings a role on a schedule, then deletes the ping so only the notification remains."),
        ("ghostping list", "Lists ghost pings."),
        ("sticky set <channel> <animated> <text>", "Keeps a message at the bottom of a channel. It is reposted whenever someone talks there."),
    ]),
    "mod": ("Moderation", "🔨", [
        ("ban <user> [reason] [delete_days] [dm]", "Bans with a case number. delete_days removes recent messages (0 to 7). dm sends the reason first."),
        ("kick <user> [reason] [dm]", "Removes a member, who can rejoin with an invite."),
        ("mute <user> <duration> [reason] [dm]", "Times a member out, from 1 minute up to 28 days."),
        ("unmute <user> / unban <user>", "Lifts a mute or a ban early."),
        ("warn <user> <reason> [dm]", "Adds a warning with a case number."),
        ("void <user> <case>", "Staff only. Removes a case from a user's modlogs and warnings, and from the stats of the staff member who issued it."),
    ]),
    "apps": ("Staff Applications", "📋", [
        ("apps setup [review] [log] [reapply_days] [reviewer]", "Staff only. Sets the review channel, log channel, wait after a denial and the reviewer role."),
        ("apps position add <name> <description>", "Adds a position people can apply for."),
        ("apps position questions <name>", "Opens a form where you type the questions, one per line (up to 10). Slash opens it straight away. Prefix shows an Edit questions button."),
        ("apps position hide / show <name>", "Staff only. Hides a position from the panel without removing it, or shows it again."),
        ("apps position toggle / role / list / remove", "Opens or closes a position, sets the role given on accept, lists positions, or deletes one."),
        ("apps panel create", "Opens the panel editor. The panel must have a title and a description before it can be posted. Only the server owner or the bot owner can write the description."),
        ("apps panel post [channel]", "Posts the Join the team panel with a dropdown of open positions. Needs a designed panel first."),
        ("apps panel delete", "Removes the posted application panel. Its design is kept, so it can be posted again."),
        ("apps panel edit [title] [footer] [description]", "Edits the text of the panel you posted last. The dropdown stays the same. Use ``-`` as the description to remove it."),
        ("apps design [title] [color] [description]", "Staff only. Styles the application panel. Post it again with apps panel to update it. Use ``-`` as the description to remove it."),
        ("apps list", "Reviewers only. Shows applications waiting for a decision."),
        ("How applying works", "Applicants pick a position, answer each question in their DMs, then press Submit. Reviewers press Accept or Deny. Accepted applicants get the position role. Denied applicants wait before they can apply again."),
    ]),
    "other": ("Embeds, LOA, Tags & Admin", "🧩", [
        ("embed send <channel> <title> <text>", "Sends a simple embed to a channel."),
        ("embed builder", "Slash only. Opens a form to write an embed."),
        ("embed templates save / edit / send / delete / list", "Saves embed text under a name and sends it again later."),
        ("loa setup [channel] [role] [create] [maxdays] [tag] [approverole]", "Staff only. Sets the LOA channel (or creates one with create), the leave role, the maximum days, the nickname tag and who can approve. Administrators can always approve."),
        ("loa panel [channel]", "Staff only. Posts the leave of absence panel with an LOA Apply button."),
        ("loa apply", "Starts a leave request. Answer the start date, end date and reason in your DMs, then press Submit. Your status shows Pending, Approved or Denied."),
        ("paidtag add / remove / list", "Adds a label to a role, or removes it."),
        ("boost channel / message / test", "Posts a message when someone boosts the server. Use {user} for the mention."),
        ("antinuke enable / disable / limit / log / status", "Per server. If someone makes more channel deletes or creates than the limit within 10 seconds, the bot restores the deleted channels, deletes the new ones and kicks them. Mass role deletes or bans remove their roles. Owners and whitelisted users are never punished."),
        ("admin", "Shows an overview of the server's bot settings, with buttons."),
        ("say [message] [type] [image] [appemojis]", "Makes the bot post a message here. type: Embed or No embed. image: attach a file. appemojis: true uses the bot's own emojis for :name:, false uses this server's. Text command: start with embed: for an embed, and write Title | text for a title. Staff only. @everyone and @here are blocked."),
        ("afk [reason]", "Marks you AFK. When someone pings you, the bot says you are AFK and adds [AFK] to your nickname. Talking again clears it."),
        ("interface <channel>", "Staff only. Posts the VoiceMaster panel in that channel and creates a Join to Create channel. Joining it makes you your own voice channel."),
        ("welcome setup", "Staff only. Opens the welcome panel: channel, message, placeholders, links and accent colour."),
        ("sync", "Refreshes slash commands in this server."),
        ("purge <amount>", "Deletes that many recent messages (1 to 500)."),
        ("clean [amount]", "Deletes the bot's own recent messages."),
        ("modstats [user]", "Shows bans, unbans, kicks, mutes, unmutes and warnings a staff member made with the bot. Shows nothing for actions done outside the bot."),
        ("modlogs <user>", "Shows a summary card of the moderation history a user has received from the bot."),
        ("serverinfo", "Shows information about this server."),
        ("botinfo", "Shows information about the bot."),
        ("ping", "Replies Pong with the bot's latency."),
        ("blacktea", "Starts a word game. React with ✅ within 15 seconds to join. Each player has 3 HP. Say an English word containing the shown letters within 15 seconds. A wrong word or a timeout costs 1 HP, and the last player with HP left wins."),
        ("prefix / prefix set <new> / prefix reset", "Staff only to change. Sets a different command prefix for this server only."),
        ("config", "Staff only. Opens the configuration menu with the banner, the support server link and sections for modules and the server prefix."),
        ("help [category]", "Shows this menu. Add a category name to jump straight to it."),
    ]),
}

# ---------- help categories and custom emoji ----------

# The eleven original groups are merged into seven. Every command entry is kept as it was.
HELP_LAYOUT = [
    ("community", "Community", "sn_community"),
    ("tickets", "Tickets & Payments", "sn_tickets"),
    ("giveaways", "Giveaways & Wheel", "sn_giveaways"),
    ("roles", "Roles & Invites", "sn_roles"),
    ("mod", "Moderation", "sn_mod"),
    ("staff", "Staff Tools", "sn_staff"),
    ("fun", "Fun & Info", "sn_fun"),
]
_RAW_TARGETS = {"vouch": "community", "stats": "community", "messages": "community",
                "proof": "tickets", "tickets": "tickets", "giveaways": "giveaways",
                "roles": "roles", "invites": "roles", "mod": "mod", "apps": "staff"}
_OTHER_TARGETS = {"afk": "community", "interface": "staff", "welcome": "staff", "purge": "mod", "clean": "mod", "modstats": "mod", "modlogs": "mod", "antinuke": "mod",
                  "embed": "staff", "loa": "staff", "paidtag": "staff", "boost": "staff", "admin": "staff",
                  "sync": "staff", "serverinfo": "fun", "botinfo": "fun", "ping": "fun", "blacktea": "fun",
                  "help": "fun", "say": "staff", "prefix": "staff", "config": "staff"}
_EXTRA_ENTRIES = {
    "staff": [
        ("emojis setup", "Staff only. Uploads the help icons to this server as custom emojis. "
                         "Run it once after inviting the bot, or again after an emoji is deleted."),
        ("alias <command> <alias>", "Staff only. Makes s!<alias> run s!<command>. Example: s!alias messages m."),
        ("unalias <alias> / aliases", "Staff only, removes an alias. Anyone can list them."),
    ],
    "fun": [
        ("colordice [1-4]", "Rolls that many colordice and shows the result. Default is 4 dice."),
        ("colordice history", "Shows your rolls. The history resets every 2 hours."),
        ("colordice rules", "Shows the Colordice rules, page by page."),
        ("tictactoe [user]", "Challenges someone to Tic-Tac-Toe. Leave the user out to let anyone accept."),
        ("leaderboard", "Explains the leaderboards and lets you pick one from a menu."),
    ],
}

def _build_help_cats():
    buckets = {key: [] for key, _, _ in HELP_LAYOUT}
    for raw_key, (_, _, entries) in _RAW_HELP_CATS.items():
        for cmd, how in entries:
            target = _OTHER_TARGETS[cmd.split()[0]] if raw_key == "other" else _RAW_TARGETS[raw_key]
            buckets[target].append((cmd, how))
    for target, extra in _EXTRA_ENTRIES.items():
        buckets[target].extend(extra)
    return {key: (label, emoji_name, buckets[key]) for key, label, emoji_name in HELP_LAYOUT}

HELP_CATS = _build_help_cats()

# name: (icon, motion, fallback shown when neither the sb_ emoji nor an uploaded emoji exists)
EMOJI_SPECS = {
    "sn_overview": ("help", "wobble", "⚙️"),
    "sn_community": ("star", "shine", "⭐"),
    "sn_tickets": ("ticket", "shine", "📩"),
    "sn_giveaways": ("gift", "bounce", "🎁"),
    "sn_roles": ("shield", "bounce", "🏅"),
    "sn_mod": ("ban", "pulse", "🔒"),
    "sn_staff": ("clipboard", "wobble", "📋"),
    "sn_fun": ("diamond", "shine", "🎮"),
    "sb_voice": ("bell", "shine", "🎙️"),
    "sb_unlock": ("unlock", "pulse", "🔓"),
    "sb_reveal": ("pin", "shine", "👁️"),
    "sb_ghost": ("hourglass", "bounce", "👻"),
    "sb_plus": ("stats", "pulse", "➕"),
    "sb_minus": ("receipt", "pulse", "➖"),
    "sb_disconnect": ("kick", "wobble", "🚪"),
    "sb_crown": ("trophy", "shine", "👑"),
    "sb_info": ("help", "bounce", "ℹ️"),
    "sb_pencil": ("pencil", "wobble", "✏️"),
    "sb_welcome": ("profile", "shine", "✦"),
    "sb_live": ("approve", "pulse", "🟢"),
    "sb_off": ("mute", "pulse", "⚫"),
    "sb_channel": ("command", "bounce", "📍"),
    "sb_palette": ("diamond", "shine", "🎨"),
    "sb_link": ("receipt", "bounce", "🔗"),
    "sb_unlink": ("trash", "wobble", "✂️"),
    "sb_sparkle": ("star", "shine", "✨"),
    "sb_brackets": ("wheel", "wobble", "🧩"),
    "sb_reset": ("hourglass", "spin", "♻️"),
    "sb_shield": ("shield", "pulse", "🛡️"),
}

EMOJI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "emojis")

def emoji_bytes(name, icon, motion):
    """Uses the file from the emojis/ folder if it's there, otherwise draws the icon."""
    for ext in (".gif", ".png"):
        path = os.path.join(EMOJI_DIR, name + ext)
        if os.path.exists(path):
            with open(path, "rb") as f:
                return f.read()
    return gifcards.render_emoji(icon, motion)

@bot.hybrid_command(name="emojis")
@commands.has_permissions(manage_emojis_and_stickers=True)
async def emojis_cmd(ctx):
    await ctx.defer()
    data = db()
    ids = data["emoji_ids"].setdefault(str(ctx.guild.id), {})
    existing = {e.name: e for e in ctx.guild.emojis}
    made, kept, failed = [], [], []
    for name, (icon, motion, _) in EMOJI_SPECS.items():
        if name in existing:
            e = existing[name]
            ids[name] = {"id": e.id, "animated": e.animated}
            kept.append(name)
            continue
        try:
            e = await ctx.guild.create_custom_emoji(name=name, image=emoji_bytes(name, icon, motion),
                                                    reason="Bot emoji setup")
            ids[name] = {"id": e.id, "animated": e.animated}
            made.append(name)
        except discord.HTTPException as exc:
            failed.append(f"{name} ({exc.text[:80]})")
    save(data)
    lines = [f"Created: {', '.join(made) or 'none'}", f"Already there: {', '.join(kept) or 'none'}"]
    if failed:
        lines.append("Failed: " + "; ".join(failed))
    await ctx.send(embed=gold(f"{ce(ctx.guild, 'sn_staff')} Bot emojis", "\n".join(lines)))

def help_card_file():
    """The animated help card shown on the overview page."""
    return discord.File(
        gifcards.render_card_gif("help", kicker="Bot commands", title="Help",
                                 fields=[("Categories", str(len(HELP_CATS)))],
                                 pills=[("Pick a category below", True)]),
        filename="help.gif")

def help_overview_items(guild):
    items = [discord.ui.TextDisplay(f"## {ce(guild, 'sn_overview')} Bot Commands"), discord.ui.Separator(),
             discord.ui.TextDisplay("Pick a category in the menu to see each command and how it works."),
             discord.ui.Separator()]
    lines = [f"{guild_emoji(guild, emoji_name)} **{label}** · {len(entries)} commands"
             for label, emoji_name, entries in HELP_CATS.values()]
    items.append(discord.ui.TextDisplay("\n".join(lines)))
    items.append(discord.ui.MediaGallery(discord.MediaGalleryItem(media="attachment://help.gif")))
    return items

def help_category_items(key, guild):
    label, emoji_name, entries = HELP_CATS[key]
    items = [discord.ui.TextDisplay(f"## {guild_emoji(guild, emoji_name)} {label}"),
             ]
    # Split the commands into chunks so no single text block gets too long.
    chunks, current = [], []
    for cmd, how in entries:
        # The command name is plain. The explanation goes in double backticks; inner markup is removed first,
        # because Discord can't nest code spans.
        line = f"**{cmd}**\n``{how.replace('``', '')}``"
        if current and sum(len(x) for x in current) + len(line) > 3000:
            chunks.append(current)
            current = []
        current.append(line)
    if current:
        chunks.append(current)
    for chunk in chunks:
        items.append(discord.ui.Separator())
        items.append(discord.ui.TextDisplay("\n\n".join(chunk)))
    return items

def help_view(guild, key=None):
    """The whole help menu as one gold box: the overview or one category, plus the dropdown."""
    options = [discord.SelectOption(label="Overview", value="overview", emoji=guild_emoji(guild, "sn_overview"))]
    options += [discord.SelectOption(label=label, value=k, emoji=guild_emoji(guild, emoji_name))
                for k, (label, emoji_name, _) in HELP_CATS.items()]
    select = discord.ui.Select(placeholder="Pick a category", options=options[:25], custom_id="help:pick")

    async def on_pick(interaction: discord.Interaction):
        choice = select.values[0]
        if choice == "overview":
            await interaction.response.edit_message(view=help_view(guild, None), attachments=[help_card_file()])
        else:
            await interaction.response.edit_message(view=help_view(guild, choice), attachments=[])

    select.callback = on_pick
    items = help_overview_items(guild) if key is None else help_category_items(key, guild)
    items += [discord.ui.Separator(), discord.ui.ActionRow(select)]
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_colour=CD_ACCENT))
    return view

@bot.hybrid_command(name="help")
async def help_cmd(ctx, category: str = None):
    if category and category.lower() in HELP_CATS:
        return await ctx.send(view=help_view(ctx.guild, category.lower()))
    await ctx.send(view=help_view(ctx.guild, None), file=help_card_file())


# ---------- utility, moderation logs, blacktea ----------

import platform

BOT_STARTED = time.time()
_blacktea_active = set()
_word_list = None
BLACKTEA_FRAGMENTS = ["ing", "tion", "ough", "ble", "ent", "ter", "ock", "ist", "ate", "ght",
                      "ous", "ery", "ism", "ure", "ana", "ly", "ed", "ck", "ook", "ial"]
MOD_ACTIONS = {discord.AuditLogAction.ban: "Ban",
               discord.AuditLogAction.unban: "Unban",
               discord.AuditLogAction.kick: "Kick"}
_MISSING = object()

async def quick_reply(ctx, text):
    if ctx.interaction:
        return await ctx.send(text, ephemeral=True)
    return await ctx.send(text, delete_after=5)

def timeout_change(entry):
    after = getattr(entry.changes.after, "timed_out_until", _MISSING)
    if after is _MISSING:
        return None
    return "Mute" if after else "Unmute"

def mod_action_name(entry):
    if entry.action in MOD_ACTIONS:
        return MOD_ACTIONS[entry.action]
    if entry.action == discord.AuditLogAction.member_update:
        return timeout_change(entry)
    return None

# ----- purge and clean -----

@bot.hybrid_command(name="purge")
@commands.has_permissions(manage_messages=True)
async def purge_cmd(ctx, amount: int):
    if not 1 <= amount <= 500:
        return await quick_reply(ctx, "Pick a number from 1 to 500.")
    if ctx.interaction:
        await ctx.defer(ephemeral=True)
        deleted = await ctx.channel.purge(limit=amount)
        return await ctx.send(f"Deleted {len(deleted)} message(s).", ephemeral=True)
    deleted = await ctx.channel.purge(limit=amount + 1)
    await ctx.send(f"Deleted {max(len(deleted) - 1, 0)} message(s).", delete_after=5)

@bot.hybrid_command(name="clean")
@commands.has_permissions(manage_messages=True)
async def clean_cmd(ctx, amount: int = 50):
    amount = max(1, min(amount, 300))
    if ctx.interaction:
        await ctx.defer(ephemeral=True)
    deleted = await ctx.channel.purge(limit=amount, check=lambda m: m.author.id == bot.user.id)
    if ctx.interaction:
        return await ctx.send(f"Cleaned {len(deleted)} bot message(s).", ephemeral=True)
    await ctx.send(f"Cleaned {len(deleted)} bot message(s).", delete_after=5)

# ----- moderation stats and logs -----

async def log_mod(ctx, action, target_id, reason, case=None):
    data = db()
    data.setdefault("modlog", []).append({"action": action, "target": target_id, "mod": ctx.author.id,
                                          "reason": reason or "No reason given", "time": int(time.time()), "case": case})
    save(data)

@bot.hybrid_command(name="modstats", description="Shows the moderation actions a staff member made with the bot")
@commands.has_permissions(kick_members=True)
async def modstats(ctx, user: discord.Member = None):
    user = user or ctx.author
    data = db()
    counts = Counter(e["action"] for e in data.get("modlog", []) if e["mod"] == user.id)
    counts["Warn"] = sum(1 for items in data["warnings"].values() for w in items if w["mod"] == user.id)
    if sum(counts.values()) == 0:
        return await ctx.send(f"{user.mention} has no moderation on record with the bot.")
    pills = [(f"Ban {counts.get('Ban', 0)}", True), (f"Kick {counts.get('Kick', 0)}", False),
             (f"Mute {counts.get('Mute', 0)}", False), (f"Warn {counts.get('Warn', 0)}", False)]
    await ctx.send(file=gif("stats", kicker=f"{ctx.guild.name} · Moderation stats", title=user.display_name,
                            fields=[("Total actions", str(sum(counts.values()))),
                                    ("Warnings", str(counts.get("Warn", 0)))],
                            pills=pills, accent="red"))

@bot.hybrid_command(name="modlogs", description="Shows the moderation history a user has received from the bot")
@commands.has_permissions(kick_members=True)
async def modlogs(ctx, user: discord.User):
    data = db()
    entries = [e for e in data.get("modlog", []) if e["target"] == user.id]
    warns = data["warnings"].get(str(user.id), [])
    counts = Counter(e["action"] for e in entries)
    counts["Warn"] = len(warns)
    total = sum(counts.values())
    timeline = entries + [{"action": "Warn", "time": w["time"]} for w in warns]
    latest = max(timeline, key=lambda e: e["time"], default=None)
    when = datetime.fromtimestamp(latest["time"], timezone.utc).strftime("%d %b %Y") if latest else "Never"
    pills = [(f"Ban {counts.get('Ban', 0)}", True), (f"Kick {counts.get('Kick', 0)}", False),
             (f"Mute {counts.get('Mute', 0)}", False), (f"Warn {counts.get('Warn', 0)}", False)]
    await ctx.send(file=gif("clipboard", kicker=f"{ctx.guild.name} · Moderation logs", title=user.name,
                            fields=[("Total entries", str(total)),
                                    ("Latest action", f"{latest['action']} · {when}" if latest else "None")],
                            pills=pills, accent="red"))

def fill_emojis(guild, text, use_app=False):
    """Turns :name: into an emoji. With use_app the bot's own emojis are tried first, then this server's.
    Unknown names are left as typed."""
    def swap(m):
        name = m.group(1)
        app = APP_EMOJI_CACHE.get(name) if use_app else None
        if app:
            return str(discord.PartialEmoji(name=name, id=app["id"], animated=app["animated"]))
        found = discord.utils.find(lambda e: e.name == name, guild.emojis) if guild else None
        if found:
            return str(found)
        if use_app:
            return m.group(0)
        app = APP_EMOJI_CACHE.get(name)
        if app:
            return str(discord.PartialEmoji(name=name, id=app["id"], animated=app["animated"]))
        return m.group(0)
    return re.sub(r":([A-Za-z0-9_]{2,32}):", swap, text)

SAY_MENTIONS = discord.AllowedMentions(everyone=False, roles=True, users=True)
EMBED_PREFIX = re.compile(r"^\s*embed\s*:\s*", re.IGNORECASE)

def _attached_image(ctx, image):
    """The image chosen in the slash option, or the first attachment on a text command."""
    if image is not None:
        return image
    if not ctx.interaction and ctx.message and ctx.message.attachments:
        return ctx.message.attachments[0]
    return None

async def _acknowledge_say(ctx):
    """Slash: a private 'Sent.'. Text: remove the command message so only the bot's post remains."""
    if ctx.interaction:
        await ctx.send("Sent.", ephemeral=True)
    else:
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass

@bot.hybrid_command(name="say", description="Makes the bot post a message here, as plain text or an embed")
@commands.has_permissions(manage_messages=True)
@app_commands.describe(message="What to say. Use :name: for emojis",
                       type="Post as an embed or as plain text",
                       image="An image to attach",
                       appemojis="true: use the bot's own emojis for :name:. false: use this server's")
@app_commands.choices(type=[app_commands.Choice(name="Embed", value="embed"),
                            app_commands.Choice(name="No embed", value="plain")])
async def say_cmd(ctx, *, message: str = "", type: str = "plain", image: discord.Attachment = None,
                  appemojis: bool = False):
    """Posts a message as the bot in this channel. Staff only.
    Text command: start with ``embed:`` for an embed, and write Title | text to set a title."""
    kind = type
    body = message.strip()
    if not ctx.interaction:
        match = EMBED_PREFIX.match(body)
        if match:
            kind = "embed"
            body = body[match.end():]
    image = _attached_image(ctx, image)
    file = await image.to_file() if image else None

    if kind == "embed":
        title = None
        if "|" in body:
            title, body = [part.strip() for part in body.split("|", 1)]
        body = fill_emojis(ctx.guild, body[:4000], appemojis)
        title = fill_emojis(ctx.guild, title[:256], appemojis) if title else None
        if not body and not title and file is None:
            return await quick_reply(ctx, "Give me some text, a title, or an image.")
        embed = discord.Embed(title=title or None, description=body or None, color=GOLD)
        if file:
            embed.set_image(url=f"attachment://{file.filename}")
        await _acknowledge_say(ctx)
        await ctx.channel.send(embed=embed, file=file, allowed_mentions=SAY_MENTIONS)
    else:
        content = fill_emojis(ctx.guild, body[:2000], appemojis)
        if not content and file is None:
            return await quick_reply(ctx, "Give me something to say, or attach an image.")
        await _acknowledge_say(ctx)
        await ctx.channel.send(content=content or None, file=file, allowed_mentions=SAY_MENTIONS)

# ----- server, bot, ping -----

@bot.hybrid_command(name="serverinfo")
async def serverinfo(ctx):
    g = ctx.guild
    embed = gold(f"{ce(g, 'sn_fun')} {g.name}")
    if g.icon:
        embed.set_thumbnail(url=g.icon.url)
    embed.add_field(name="Owner", value=f"<@{g.owner_id}>")
    embed.add_field(name="Created", value=f"<t:{int(g.created_at.timestamp())}:D>")
    embed.add_field(name="Members", value=str(g.member_count))
    embed.add_field(name="Channels", value=f"{len(g.text_channels)} text, {len(g.voice_channels)} voice")
    embed.add_field(name="Roles", value=str(len(g.roles) - 1))
    embed.add_field(name="Boosts", value=f"Level {g.premium_tier}, {g.premium_subscription_count} boost(s)")
    embed.add_field(name="Verification", value=str(g.verification_level).title())
    embed.set_footer(text=f"Server ID {g.id}")
    await ctx.send(embed=embed)

@bot.hybrid_command(name="botinfo")
async def botinfo(ctx):
    up = int(time.time() - BOT_STARTED)
    hours, rest = divmod(up, 3600)
    minutes, seconds = divmod(rest, 60)
    embed = gold(f"{ce(ctx.guild, 'sn_fun')} {bot.user.name}")
    embed.set_thumbnail(url=bot.user.display_avatar.url)
    embed.add_field(name="Servers", value=str(len(bot.guilds)))
    embed.add_field(name="Users", value=str(sum(g.member_count or 0 for g in bot.guilds)))
    embed.add_field(name="Latency", value=f"{round(bot.latency * 1000)} ms")
    embed.add_field(name="Uptime", value=f"{hours}h {minutes}m {seconds}s")
    embed.add_field(name="Commands", value=str(len(bot.commands)))
    embed.add_field(name="Library", value=f"discord.py {discord.__version__}")
    embed.add_field(name="Python", value=platform.python_version())
    await ctx.send(embed=embed)

@bot.hybrid_command(name="ping")
async def ping(ctx):
    await ctx.send(f"{ce(ctx.guild, 'sn_fun')} Pong! {round(bot.latency * 1000)} ms")

# ----- blacktea -----

WORDS_URL = "https://raw.githubusercontent.com/dwyl/english-words/master/words_alpha.txt"
WORDS_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "words_alpha.txt")
BLACKTEA_HP = 3

def _download_words():
    if not os.path.exists(WORDS_CACHE):
        urllib.request.urlretrieve(WORDS_URL, WORDS_CACHE)
    with open(WORDS_CACHE, encoding="utf-8") as f:
        return {w.strip().lower() for w in f if w.strip()}

async def get_words():
    global _word_list
    if _word_list is None:
        try:
            _word_list = await asyncio.to_thread(_download_words)
        except Exception as e:
            print(f"Blacktea word list failed: {e}")
            _word_list = set()
    return _word_list

def valid_word(word, fragment, used, words):
    if len(word) < 3 or not (word.isascii() and word.isalpha()):
        return False, "that isn't a single English word"
    if fragment not in word:
        return False, f"the word needs **{fragment}** in it"
    if word in used:
        return False, "that word was already used"
    if word not in words:
        return False, "that isn't in the dictionary"
    return True, ""

async def play_blacktea(channel):
    msg = await channel.send("**Blacktea** React with ✅ within 15 seconds to join. "
                             "At least 2 players are needed. Everyone starts with 3 HP.")
    await msg.add_reaction("✅")
    await asyncio.sleep(15)
    msg = await channel.fetch_message(msg.id)
    reaction = discord.utils.get(msg.reactions, emoji="✅")
    players = []
    if reaction:
        async for user in reaction.users():
            if not user.bot:
                players.append(user)
    if len(players) < 2:
        return await channel.send("Blacktea cancelled. Not enough players joined.")

    words = await get_words()
    if not words:
        return await channel.send("Blacktea can't start because the word list couldn't be loaded. "
                                  "Check the bot's internet access.")

    random.shuffle(players)
    alive = list(players)
    hp = {p.id: BLACKTEA_HP for p in players}
    used = set()
    await channel.send("Blacktea starts. Players: " + " ".join(p.mention for p in players)
                       + ". Each wrong answer or timeout costs 1 HP. At 0 HP you're out.")

    idx, rounds = 0, 0
    while len(alive) > 1 and rounds < 300:
        rounds += 1
        player = alive[idx % len(alive)]
        fragment = random.choice(BLACKTEA_FRAGMENTS)
        await channel.send(f"{player.mention} ({hp[player.id]} HP): say an English word containing "
                           f"**{fragment}** within 15 seconds. No repeats.")
        try:
            reply = await bot.wait_for("message", timeout=15,
                                       check=lambda m, p=player: m.channel.id == channel.id and m.author.id == p.id)
            word = reply.content.strip().lower()
            ok, why = valid_word(word, fragment, used, words)
            if ok:
                used.add(word)
                idx = (idx + 1) % len(alive)
                continue
            reason = why
        except asyncio.TimeoutError:
            reason = "ran out of time"

        hp[player.id] -= 1
        if hp[player.id] <= 0:
            alive.remove(player)
            await channel.send(f"{player.mention} {reason} and is out.")
            idx = idx % len(alive) if alive else 0
        else:
            await channel.send(f"{player.mention} {reason}. -1 HP, {hp[player.id]} left.")
            idx = (idx + 1) % len(alive)

    if len(alive) == 1:
        await channel.send(file=gif("trophy", kicker="Blacktea", title="Winner",
                                    fields=[("Winner", alive[0].display_name), ("Words", str(len(used)))],
                                    pills=[(f"{hp[alive[0].id]} HP left", True)]))
    else:
        await channel.send("Blacktea ended without a winner.")

@bot.hybrid_command(name="blacktea")
async def blacktea(ctx):
    if ctx.channel.id in _blacktea_active:
        return await quick_reply(ctx, "A Blacktea game is already running here.")
    _blacktea_active.add(ctx.channel.id)
    if ctx.interaction:
        await ctx.send("Blacktea started.", ephemeral=True)
    try:
        await play_blacktea(ctx.channel)
    finally:
        _blacktea_active.discard(ctx.channel.id)

# ----- panel questions and application design -----

@panel.command(name="addquestion")
@commands.has_permissions(manage_guild=True)
async def panel_addquestion(ctx, panel_name: str, option: str, question: str, long: bool = False,
                            optional: bool = True, hint: str = None):
    """Asks this question in a form before the ticket opens. Up to 5 per category."""
    data = db()
    p = data["panels"].get(panel_name)
    if not p:
        return await ctx.send("No panel with that name.")
    if option.lower() != "all" and not any(o["label"].lower() == option.lower() for o in p["options"]):
        return await ctx.send("No category with that name in this panel. Use ``all`` for every category.")
    targets = [o["label"] for o in p["options"]] if option.lower() == "all" else [option]
    if any(len(questions_for(p, t)) >= 5 for t in targets):
        return await ctx.send("A ticket form holds 5 questions at most. Remove one with ``panel removequestion`` first.")
    p.setdefault("questions", []).append({"option": option, "text": question[:300], "long": long,
                                          "optional": optional, "hint": hint})
    save(data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Question added",
                              f"Members of **{option}** answer this before their ticket opens. "
                              f"Post the panel again with ``panel post {panel_name}`` if needed."))

@panel.command(name="questions")
async def panel_questions(ctx, panel_name: str):
    p = db()["panels"].get(panel_name)
    if not p:
        return await ctx.send("No panel with that name.")
    qs = p.get("questions", [])
    if not qs:
        return await ctx.send("No questions on this panel yet. Add one with ``panel addquestion``.")
    lines = [f"**{i}.** [{q['option']}] {q['text']}{' (optional)' if q.get('optional') else ''}"
             for i, q in enumerate(qs, start=1)]
    await ctx.send(embed=gold(f"Questions for {panel_name}", "\n".join(lines)))

@panel.command(name="removequestion")
@commands.has_permissions(manage_guild=True)
async def panel_removequestion(ctx, panel_name: str, number: int):
    data = db()
    p = data["panels"].get(panel_name)
    if not p:
        return await ctx.send("No panel with that name.")
    qs = p.get("questions", [])
    if not 1 <= number <= len(qs):
        return await ctx.send("No question with that number. See ``panel questions``.")
    removed = qs.pop(number - 1)
    save(data)
    await ctx.send(f"Removed question {number}: {removed['text']}")


@apps.command(name="design")
@commands.has_permissions(manage_guild=True)
async def apps_design(ctx, title: str = None, color: str = None, *, description: str = None):
    if description and not can_edit_panel_description(ctx.author, ctx.guild):
        return await ctx.send("Only the server owner or the bot owner can change the panel description.")
    data = apps_db()
    d = data["apps"]["settings"].setdefault("design", {})
    if title:
        d["title"] = title[:256]
    if color:
        parsed = parse_color(color)
        if parsed is None:
            return await ctx.send("Use a hex colour like ``#5865F2``.")
        d["color"] = parsed
    if description == "-":
        d.pop("description", None)
    elif description:
        d["description"] = description[:2000]
    save(data)
    await refresh_apps_panel(ctx.guild, data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_check', '✅')} Application panel design saved",
                              "The posted panel has been updated."))

# ---------- custom aliases ----------

@bot.command(name="alias")
@commands.has_permissions(manage_guild=True)
async def alias_cmd(ctx, command: str, alias: str):
    """Makes s!<alias> run s!<command>. Example: s!alias messages m"""
    command, alias = command.lower(), alias.lower()
    if not bot.get_command(command):
        return await ctx.send(f"There is no command called ``{command}``.")
    if not alias.isalnum():
        return await ctx.send("An alias can only use letters and numbers.")
    if bot.get_command(alias) or alias in ("alias", "unalias", "aliases"):
        return await ctx.send(f"``{alias}`` is already a command, so it can't be an alias.")
    data = db()
    data.setdefault("aliases", {})[alias] = command
    save(data)
    await ctx.send(f"``s!{alias}`` now runs ``s!{command}``.")

@bot.command(name="unalias")
@commands.has_permissions(manage_guild=True)
async def unalias_cmd(ctx, alias: str):
    """Removes a custom alias."""
    data = db()
    if data.get("aliases", {}).pop(alias.lower(), None) is None:
        return await ctx.send(f"There is no alias called ``{alias}``.")
    save(data)
    await ctx.send(f"``s!{alias.lower()}`` was removed.")

@bot.command(name="aliases")
async def aliases_cmd(ctx):
    """Lists custom aliases."""
    items = db().get("aliases", {})
    if not items:
        return await ctx.send("No custom aliases yet. Add one with ``s!alias <command> <alias>``.")
    lines = [f"``s!{a}`` → ``s!{c}``" for a, c in sorted(items.items())]
    await ctx.send(embed=gold("Custom aliases", "\n".join(lines)))

@bot.listen("on_message")
async def run_alias(message):
    if message.author.bot or not message.guild:
        return
    p = guild_prefix(message.guild)
    if not message.content.startswith(p):
        return
    parts = message.content[len(p):].split(maxsplit=1)
    if not parts:
        return
    data = db()
    if not module_enabled(data, "Custom Commands"):
        return
    target = data.get("aliases", {}).get(parts[0].lower())
    if not target:
        return
    rest = parts[1] if len(parts) > 1 else ""
    message.content = f"{p}{target} {rest}".rstrip()
    await bot.process_commands(message)

# ---------- bot profile, prefix and config ----------

async def set_guild_avatar(guild_id, value):
    """Sets the bot's avatar for one server only. value is a data URI, or None to reset."""
    route = discord.http.Route("PATCH", "/guilds/{guild_id}/members/@me", guild_id=guild_id)
    await bot.http.request(route, json={"avatar": value})

IMAGE_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif"}

OWNER_ID = 1481977461053984845

def is_premium(guild, user=None):
    """Premium if the server has it, or the member has it. The bot owner always does."""
    if user is not None and (user.id == OWNER_ID or user.id in db().get("premium_users", [])):
        return True
    return guild is not None and guild.id in db().get("premium_guilds", [])

async def premium_gate(ctx):
    """Returns True if this server has premium. Otherwise sends the plans message and returns False."""
    if is_premium(ctx.guild, ctx.author):
        return True
    g = ctx.guild
    embed = discord.Embed(
        title=f"{ce(g, 'sn_community')}  Premium Feature",
        description=(
            "Unlock **Premium** to make me yours.\n\n"
            f"{ce(g, 'sn_staff')}  A custom bot avatar for this server only\n"
            f"{ce(g, 'sn_giveaways')}  More premium perks as they roll out\n\n"
            "*This command is locked to Premium servers.*\n\n"
            f"{ce(g, 'sn_overview')}  **See the plans in our support server**\n{SUPPORT_URL}"),
        color=GOLD)
    embed.set_author(name=f"{g.name} · Premium", icon_url=g.icon.url if g.icon else None)
    embed.set_thumbnail(url=g.me.display_avatar.url)
    embed.set_footer(text="Premium unlocks everything for this server")
    files = config_files()
    if files:
        embed.set_image(url="attachment://bot_banner.png")
    await ctx.send(embed=embed, files=files)
    return False

@bot.group(name="botprofile", invoke_without_command=True)
async def botprofile_group(ctx):
    """Attach an image to set the bot's avatar in this server only. Premium only."""
    if not await premium_gate(ctx):
        return
    if not is_staff(ctx.author):
        return await ctx.send("You need Manage Server to change my profile.")
    if not ctx.message.attachments:
        return await ctx.send("Attach a PNG, JPG or GIF to this command to change my avatar in this server. "
                              "Use ``botprofile reset`` to go back to my normal avatar.")
    att = ctx.message.attachments[0]
    ext = att.filename.lower().rsplit(".", 1)[-1] if "." in att.filename else ""
    mime = IMAGE_MIME.get(ext)
    if not mime:
        return await ctx.send("Use a PNG, JPG or GIF image.")
    if att.size > 10 * 1024 * 1024:
        return await ctx.send("That image is over 10 MB. Use a smaller one.")
    raw = await att.read()
    uri = f"data:{mime};base64,{base64.b64encode(raw).decode()}"
    try:
        await set_guild_avatar(ctx.guild.id, uri)
    except discord.HTTPException as e:
        return await ctx.send(f"Discord refused the new avatar: {e.text}")
    await ctx.send(file=gif("pencil", kicker=f"{ctx.guild.name} · Bot profile", title="Avatar updated",
                            fields=[("Changed by", ctx.author.display_name), ("Scope", "This server only")],
                            pills=[("Other servers unchanged", False)], accent="blue"))

@botprofile_group.command(name="reset")
async def botprofile_reset(ctx):
    if not await premium_gate(ctx):
        return
    if not is_staff(ctx.author):
        return await ctx.send("You need Manage Server to change my profile.")
    try:
        await set_guild_avatar(ctx.guild.id, None)
    except discord.HTTPException as e:
        return await ctx.send(f"Discord couldn't reset the avatar: {e.text}")
    await ctx.send(file=gif("pencil", kicker=f"{ctx.guild.name} · Bot profile", title="Avatar reset",
                            fields=[("Reset by", ctx.author.display_name)],
                            pills=[("Normal avatar restored", True)], accent="silver"))

@bot.group(name="prefix", invoke_without_command=True)
async def prefix_group(ctx):
    current = guild_prefix(ctx.guild)
    await ctx.send(f"The prefix in this server is ``{current}``. Change it with ``{current}prefix set <new prefix>``.")

@prefix_group.command(name="set")
@commands.has_permissions(manage_guild=True)
async def prefix_set(ctx, new_prefix: str):
    if not new_prefix or len(new_prefix) > 5 or " " in new_prefix:
        return await ctx.send("A prefix can be up to 5 characters with no spaces.")
    data = db()
    data.setdefault("prefixes", {})[str(ctx.guild.id)] = new_prefix
    save(data)
    await ctx.send(file=gif("command", kicker=f"{ctx.guild.name} · Prefix", title="Prefix set",
                            fields=[("New prefix", new_prefix), ("Changed by", ctx.author.display_name)],
                            pills=[("Mentioning me still works", False)], accent="blue"))

@prefix_group.command(name="reset")
@commands.has_permissions(manage_guild=True)
async def prefix_reset(ctx):
    data = db()
    data.get("prefixes", {}).pop(str(ctx.guild.id), None)
    save(data)
    await ctx.send(file=gif("command", kicker=f"{ctx.guild.name} · Prefix", title="Prefix reset",
                            fields=[("Prefix", DEFAULT_PREFIX), ("Changed by", ctx.author.display_name)],
                            pills=[("Default restored", True)], accent="blue"))

CONFIG_SECTIONS = ["Overview", "Modules", "Edit Profile"]

def config_banner_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_banner.png")

def config_files():
    """A fresh banner file for each message, since a discord.File can only be sent once."""
    path = config_banner_path()
    return [discord.File(path, filename="bot_banner.png")] if os.path.exists(path) else []

def config_embed(guild, section):
    data = db()
    embed = gold(f"{ce(guild, 'sn_overview')} Configuration · {section}")
    embed.set_thumbnail(url=guild.me.display_avatar.url)
    if os.path.exists(config_banner_path()):
        embed.set_image(url="attachment://bot_banner.png")
    if section == "Overview":
        embed.description = "Select an option to manage this server's bot configuration."
        embed.add_field(name="Support Server", value=SUPPORT_URL, inline=False)
    elif section == "Modules":
        embed.description = "\n".join(
            f"{sb(guild, 'sb_check', '✅') if module_on(data, n) else sb(guild, 'sb_X', '❌')} {n}"
            for n in MODULE_NAMES)
    elif section == "Edit Profile":
        embed.description = "Customize my profile in this server."
        embed.add_field(name="Prefix", value=f"``{guild_prefix(guild)}``")
        embed.add_field(name="Avatar", value="Attach an image to ``s!botprofile``. ``s!botprofile reset`` restores it.",
                        inline=False)
    return embed

MODULE_NAMES = [
    "Infractions", "Promotions", "Message Quota", "Forums", "Daily Questions", "Suspensions",
    "Suggestions", "Tickets", "Modmail", "Custom Commands", "Staff List", "Staff Feedback",
    "Staff Panel", "Auto Response", "Connection Roles",
]

MODULE_HELP = {
    "Tickets": (
        "Members open a ticket from a panel button, and every ticket gets its own channel. "
        "Staff can claim it, add people, rename it and close it. Closing saves a transcript to the log channel.\n\n"
        "**Set up in the panel:**\n"
        "``s!panel create <name>`` makes a panel.\n"
        "``s!panel addoption <name> <label> <answer>`` adds a category button.\n"
        "``s!panel post <name>`` posts it.\n"
        "``s!ticketconfig logchannel #channel`` sets where transcripts go."),
    "Custom Commands": (
        "Gives any command a shorter name. Example: ``s!alias messages m`` lets you type ``s!m``.\n\n"
        "**Set up:**\n"
        "``s!alias <command> <alias>`` adds one.\n"
        "``s!unalias <alias>`` removes one.\n"
        "``s!aliases`` lists them all."),
}

def module_enabled(data, name):
    mods = data.get("modules", {})
    if name == "Tickets":
        return mods.get("tickets", True)
    if name == "Custom Commands":
        return mods.get("custom_commands", True)
    return False

def module_on(data, name):
    return module_enabled(data, name)

class ModuleDetailView(discord.ui.View):
    def __init__(self, guild, author_id, name):
        super().__init__(timeout=600)
        self.guild = guild
        self.author_id = author_id
        self.name = name
        available = name in ("Tickets", "Custom Commands")

        on = module_enabled(db(), name) if available else False
        toggle = discord.ui.Button(
            label="Turn off" if on else "Turn on",
            style=discord.ButtonStyle.danger if on else discord.ButtonStyle.success,
            disabled=not available, row=0)
        toggle.callback = self.toggle
        self.add_item(toggle)

        if name == "Tickets":
            channel = discord.ui.ChannelSelect(placeholder="Set the ticket log channel",
                                               channel_types=[discord.ChannelType.text], row=1)
            channel.callback = self.set_log
            self.add_item(channel)

        back = discord.ui.Button(label="Back to modules", style=discord.ButtonStyle.secondary, row=2)
        back.callback = self.back
        self.add_item(back)

    def detail_embed(self):
        data = db()
        on = module_enabled(data, self.name) if self.name in ("Tickets", "Custom Commands") else False
        icon = sb(self.guild, "sb_check", "✅") if on else sb(self.guild, "sb_X", "❌")
        status = "On" if on else "Off"
        text = MODULE_HELP.get(self.name, "This module isn't in this bot yet.")
        embed = gold(f"{icon} {self.name}", f"**Status:** {status}\n\n{text}")
        if self.name == "Tickets":
            log = data.get("ticket_log")
            embed.add_field(name="Log channel", value=f"<#{log}>" if log else "Not set", inline=False)
        embed.set_thumbnail(url=self.guild.me.display_avatar.url)
        if os.path.exists(config_banner_path()):
            embed.set_image(url="attachment://bot_banner.png")
        return embed

    async def check(self, interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the person who ran this command can use this menu.", ephemeral=True)
            return False
        if not is_staff(interaction.user):
            await interaction.response.send_message("You need Manage Server to change modules.", ephemeral=True)
            return False
        return True

    async def toggle(self, interaction: discord.Interaction):
        if not await self.check(interaction):
            return
        data = db()
        mods = data.setdefault("modules", {})
        key = "tickets" if self.name == "Tickets" else "custom_commands"
        mods[key] = not module_enabled(data, self.name)
        save(data)
        await interaction.response.edit_message(embed=self.detail_embed(), attachments=config_files(),
                                                view=ModuleDetailView(self.guild, self.author_id, self.name))

    async def set_log(self, interaction: discord.Interaction):
        if not await self.check(interaction):
            return
        data = db()
        data["ticket_log"] = int(interaction.data["values"][0])
        save(data)
        await interaction.response.edit_message(embed=self.detail_embed(), attachments=config_files(),
                                                view=ModuleDetailView(self.guild, self.author_id, self.name))

    async def back(self, interaction: discord.Interaction):
        view = ConfigView(self.guild, self.author_id, section="Modules")
        await interaction.response.edit_message(embed=config_embed(self.guild, "Modules"),
                                                attachments=config_files(), view=view)

class ModuleSelect(discord.ui.Select):
    def __init__(self):
        options = [discord.SelectOption(label=n, value=n) for n in MODULE_NAMES]
        super().__init__(placeholder="Module details", options=options, row=1)

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        if interaction.user.id != view.author_id:
            return await interaction.response.send_message(
                "Only the person who ran this command can use this menu.", ephemeral=True)
        name = self.values[0]
        detail = ModuleDetailView(view.guild, view.author_id, name)
        await interaction.response.edit_message(embed=detail.detail_embed(), attachments=config_files(),
                                                view=detail)

class ConfigView(discord.ui.View):
    def __init__(self, guild, author_id, section="Overview"):
        super().__init__(timeout=600)
        self.guild = guild
        self.author_id = author_id
        self.section = section
        self.build()

    def build(self):
        self.clear_items()
        options = [discord.SelectOption(label=s, value=s) for s in CONFIG_SECTIONS]
        self.main_select = discord.ui.Select(placeholder="Config Menu", options=options, row=0)
        self.main_select.callback = self.on_pick
        self.add_item(self.main_select)
        if self.section == "Modules":
            self.add_item(ModuleSelect())

    async def on_pick(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message(
                "Only the person who ran this command can use this menu.", ephemeral=True)
        self.section = self.main_select.values[0]
        self.build()
        await interaction.response.edit_message(embed=config_embed(self.guild, self.section),
                                                attachments=config_files(), view=self)

@bot.hybrid_command(name="config")
@commands.has_permissions(manage_guild=True)
async def config_cmd(ctx):
    """Opens the server's bot configuration menu."""
    files = config_files()
    await ctx.send(embed=config_embed(ctx.guild, "Overview"), files=files,
                   view=ConfigView(ctx.guild, ctx.author.id))

OWNER_ONLY = "Only the bot owner can manage premium. Run ``premium help`` to see the premium commands."

# Commands that need Premium. These are listed only in ``premium help``, not in s!help.
PREMIUM_COMMANDS = [
    ("gif create <description> <motion>", "Makes an animated GIF from a description and how it should move. 60 seconds between uses."),
    ("botprofile [attach image]", "Changes my avatar in this server only."),
    ("botprofile reset", "Puts my normal avatar back in this server."),
]

def is_owner(user):
    return user.id == OWNER_ID

@bot.hybrid_group(name="premium", invoke_without_command=True)
async def premium_group(ctx):
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    await ctx.send("Usage: ``premium server add/remove/list``, ``premium user add/remove/list``, ``premium help``")

@premium_group.command(name="help")
async def premium_help(ctx):
    """Lists the commands that need Premium."""
    lines = [f"``s!{cmd}``: {how}" for cmd, how in PREMIUM_COMMANDS]
    embed = gold(f"{ce(ctx.guild, 'sn_community')} Premium commands", "\n".join(lines))
    embed.add_field(name="Who has Premium",
                    value="Servers and members the bot owner adds. The bot owner always has it.", inline=False)
    embed.add_field(name="How to get it", value=f"Ask in the support server: {SUPPORT_URL}", inline=False)
    await ctx.send(embed=embed)

@premium_group.group(name="server", invoke_without_command=True)
async def premium_server(ctx):
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    await ctx.send("Usage: ``premium server add <server id>``, ``premium server remove <server id>``, ``premium server list``")

@premium_server.command(name="add")
async def premium_server_add(ctx, server_id: str):
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    try:
        gid = int(server_id)
    except ValueError:
        return await ctx.send("That isn't a server ID.")
    data = db()
    ids = data.setdefault("premium_guilds", [])
    if gid not in ids:
        ids.append(gid)
    save(data)
    await ctx.send(f"Server ``{gid}`` now has Premium.")

@premium_server.command(name="remove")
async def premium_server_remove(ctx, server_id: str):
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    try:
        gid = int(server_id)
    except ValueError:
        return await ctx.send("That isn't a server ID.")
    data = db()
    ids = data.get("premium_guilds", [])
    if gid not in ids:
        return await ctx.send("That server doesn't have Premium.")
    ids.remove(gid)
    save(data)
    await ctx.send(f"Server ``{gid}`` no longer has Premium.")

@premium_server.command(name="list")
async def premium_server_list(ctx):
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    ids = db().get("premium_guilds", [])
    await ctx.send("Premium servers: " + (", ".join(f"``{i}``" for i in ids) if ids else "none"))

@premium_group.group(name="user", invoke_without_command=True)
async def premium_user(ctx):
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    await ctx.send("Usage: ``premium user add/remove/list``")

@premium_user.command(name="add")
async def premium_user_add(ctx, user: discord.User):
    """Gives one member Premium in every server where the bot is."""
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    data = db()
    ids = data.setdefault("premium_users", [])
    if user.id not in ids:
        ids.append(user.id)
    save(data)
    await ctx.send(f"{user.mention} now has Premium.")

@premium_user.command(name="remove")
async def premium_user_remove(ctx, user: discord.User):
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    data = db()
    ids = data.get("premium_users", [])
    if user.id not in ids:
        return await ctx.send(f"{user.mention} doesn't have Premium.")
    ids.remove(user.id)
    save(data)
    await ctx.send(f"{user.mention} no longer has Premium.")

@premium_user.command(name="list")
async def premium_user_list(ctx):
    if not is_owner(ctx.author):
        return await ctx.send(OWNER_ONLY)
    ids = db().get("premium_users", [])
    await ctx.send("Premium members: " + (", ".join(f"<@{i}>" for i in ids) if ids else "none"))

# ---------- gif maker (Premium) ----------

GIF_COOLDOWN_SECONDS = 60
_gif_last_used = {}

@bot.hybrid_group(name="gif", invoke_without_command=True)
async def gif_group(ctx):
    if not await premium_gate(ctx):
        return
    await ctx.send("Usage: ``gif create <description> <motion>``")

@gif_group.command(name="create")
@app_commands.describe(description="What the GIF shows, e.g. a blue planet with a small moon",
                       motion="How it moves, e.g. the moon orbits once and the planet slowly spins")
async def gif_create(ctx, description: str, motion: str):
    """Makes an animated GIF from a description and how it should move. Premium only."""
    if not await premium_gate(ctx):
        return
    now = time.time()
    wait = GIF_COOLDOWN_SECONDS - (now - _gif_last_used.get(ctx.author.id, 0))
    if wait > 0:
        return await quick_reply(ctx, f"Wait {int(wait) + 1}s before making another GIF.")
    _gif_last_used[ctx.author.id] = now
    await ctx.defer()
    try:
        raw = await asyncio.to_thread(gifmaker.make_gif, description, motion)
    except gifmaker.GifError as e:
        _gif_last_used.pop(ctx.author.id, None)
        return await ctx.send(f"Couldn't make that GIF. {e}")
    except Exception as e:
        _gif_last_used.pop(ctx.author.id, None)
        print(f"GIF creation failed: {e}")
        return await ctx.send("Something went wrong making that GIF. Try a simpler description.")
    await ctx.send(content=f"{ctx.author.mention} · {description[:150]}",
                   file=discord.File(io.BytesIO(raw), filename="creation.gif"))

async def load_app_emojis():
    """Reads the bot's application emojis from Discord, so they work in every server."""
    try:
        items = await app_emoji_list()
    except discord.HTTPException as e:
        print(f"Couldn't load application emojis: {e.text}")
        return
    APP_EMOJI_CACHE.clear()
    for item in items:
        APP_EMOJI_CACHE[item["name"]] = {"id": int(item["id"]), "animated": bool(item.get("animated"))}
    print(f"Loaded {len(APP_EMOJI_CACHE)} application emojis")

async def app_emoji_list():
    route = discord.http.Route("GET", "/applications/{application_id}/emojis",
                               application_id=bot.application_id)
    data = await bot.http.request(route)
    return data.get("items", [])

async def app_emoji_upload(name, image_bytes, animated):
    mime = "image/gif" if animated else "image/png"
    uri = f"data:{mime};base64,{base64.b64encode(image_bytes).decode()}"
    route = discord.http.Route("POST", "/applications/{application_id}/emojis",
                               application_id=bot.application_id)
    return await bot.http.request(route, json={"name": name, "image": uri})

@bot.listen("on_guild_join")
async def welcome_on_join(guild):
    """Posts a welcome embed in the first channel the bot can speak in."""
    me = guild.me
    channel = None
    if guild.system_channel and guild.system_channel.permissions_for(me).send_messages:
        channel = guild.system_channel
    else:
        channel = next((c for c in guild.text_channels if c.permissions_for(me).send_messages), None)
    if channel is None:
        return
    embed = discord.Embed(
        title=f"{sb(guild, 'sb_star', '⭐')}  Welcome to {bot.user.name}",
        description=(
            f"Thank you for bringing **{bot.user.name}** into **{guild.name}**.\n\n"
            "Tickets, vouches, giveaways, moderation and staff tools, all in one place, "
            "with a look that matches your server.\n\n"
            f"{sb(guild, 'sb_check', '✅')}  Get started with ``s!help`` or ``/help``\n"
            f"{sb(guild, 'sb_gamepad', '🎮')}  Set up the bot's emojis with ``s!emojis setup``"),
        color=GOLD)
    embed.set_author(name=guild.name, icon_url=guild.icon.url if guild.icon else None)
    embed.set_thumbnail(url=me.display_avatar.url)
    files = config_files()
    if files:
        embed.set_image(url="attachment://bot_banner.png")
    try:
        await channel.send(embed=embed, files=files)
    except discord.HTTPException:
        pass

async def make_owner_invite(guild):
    """A permanent invite to a server the bot is in, or None if the bot can't create one there."""
    try:
        me = guild.me
        channel = next((c for c in guild.text_channels if c.permissions_for(me).create_instant_invite), None)
        if channel is None:
            return None
        invite = await channel.create_invite(max_age=0, max_uses=0, reason="Owner access")
        return invite.url
    except Exception as e:
        print(f"Invite failed for {guild.name} ({guild.id}): {e}")
        return None

@bot.command(name="servers")
async def servers_cmd(ctx):
    """Owner only. Lists every server the bot is in, with an invite link for each."""
    if ctx.author.id != OWNER_ID:
        return await ctx.send("Only the bot owner can do that.")
    guilds = sorted(bot.guilds, key=lambda g: g.name.lower())
    if not guilds:
        return await ctx.send("I'm not in any servers.")
    pages = [guilds[i:i + 20] for i in range(0, len(guilds), 20)]
    for n, page in enumerate(pages, start=1):
        title = f"{ce(ctx.guild, 'sn_overview')} Servers ({len(guilds)} total)"
        if len(pages) > 1:
            title += f" · page {n}/{len(pages)}"
        embed = gold(title, "Permanent invite links to every server the bot is in." if n == 1 else None)
        for g in page:
            print(f"s!servers listing: {g.name} ({g.id})")
            url = await make_owner_invite(g)
            embed.add_field(name=g.name[:256],
                            value=f"ID ``{g.id}`` · {g.member_count} members\n{url or 'No invite permission'}",
                            inline=False)
        await ctx.send(embed=embed)


@bot.command(name="join")
async def join_cmd(ctx, guild_id: int):
    """Owner only. Gives you a permanent invite to one server the bot is in."""
    if ctx.author.id != OWNER_ID:
        return await ctx.send("Only the bot owner can do that.")
    guild = bot.get_guild(guild_id)
    if guild is None:
        return await ctx.send("I'm not in that server.")
    url = await make_owner_invite(guild)
    if url is None:
        return await ctx.send(f"I can't create an invite in **{guild.name}**. Give me Create Invite there.")
    await ctx.send(f"**{guild.name}**: {url}")

# ---------- shared look ----------

def cd_tokens(guild):
    """Your custom emoji for the rules and results. Falls back to the normal emoji if a name is missing."""
    return {
        "book": "📖",
        "div": DIVIDER,
        "win": sb(guild, "sb_medal", "🏆"),
        "loss": sb(guild, "sb_X", "❌"),
        "recolor": sb(guild, "sb_gear", "🎨"),
        "safe": sb(guild, "sb_check", "🟩"),
    }

def _box_rows(buttons):
    """Discord allows at most 5 buttons in one row, so split the buttons into rows."""
    return [discord.ui.ActionRow(*buttons[i:i + 5]) for i in range(0, len(buttons), 5)]

def _gold_box(accent, items):
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_colour=discord.Colour(accent)))
    return view

def panel_box(name, p):
    """A ticket panel as one gold box. Dropdown or buttons sit inside the box."""
    d = p.get("design", {})
    info = p.get("info", {})
    options = p.get("options", [])
    items = [discord.ui.TextDisplay(f"## {d.get('title') or name}"),
             discord.ui.TextDisplay(d.get("description") or "Pick a category below to open a ticket.")]
    if d.get("image"):
        items.append(discord.ui.MediaGallery(discord.MediaGalleryItem(media=d["image"])))
    info_parts = []
    if info.get("hours"):
        info_parts.append(f"**Support hours**\n{info['hours']}")
    lines = [info[k] for k in ("line1", "line2", "line3") if info.get(k)]
    if info.get("tip"):
        lines.append(f"Tip: {info['tip']}")
    if lines:
        info_parts.append("**Good to know**\n" + "\n".join(lines))
    for part in info_parts:
        items.append(discord.ui.Separator())
        items.append(discord.ui.TextDisplay(part))
    if options:
        items.append(discord.ui.Separator())
        if p.get("style") == "dropdown":
            select = discord.ui.Select(
                custom_id=f"panelsel:{name}", placeholder=d.get("dropdown") or "Choose a category to open a ticket",
                options=[discord.SelectOption(label=o["label"][:100], value=str(i))
                         for i, o in enumerate(options[:25])])
            select.callback = _noop
            items.append(discord.ui.ActionRow(select))
        else:
            buttons = [cd_button(o["label"][:80], discord.ButtonStyle.primary, f"panel:{name}:{i}")
                       for i, o in enumerate(options)]
            items.extend(_box_rows(buttons))
    if d.get("footer"):
        items.append(discord.ui.Separator())
        items.append(discord.ui.TextDisplay(f"-# {d['footer']}"))
    return _gold_box(d.get("color", GOLD), items)

def apps_panel_box(guild, data, design=None):
    """The staff application panel as one gold box. The position dropdown sits inside the box."""
    s = data["apps"]["settings"]
    if design is None:
        design = s.get("design", {})
    open_pos = [(k, p) for k, p in data["apps"]["positions"].items() if p["open"]]
    ready = [(k, p) for k, p in open_pos if p["questions"]]
    items = [discord.ui.TextDisplay(f"## {design.get('title', 'Join the team')}")]
    if design.get("description"):
        items.append(discord.ui.TextDisplay(design["description"]))
    if design.get("image"):
        items.append(discord.ui.MediaGallery(discord.MediaGalleryItem(media=design["image"])))
    for key, p in open_pos:
        if p.get("hidden"):
            continue  # hidden from the embed text only; the dropdown still lists it
        items.append(discord.ui.Separator())
        items.append(discord.ui.TextDisplay(f"**{pos_label(key, p)}**\n{p['description']}"))
    items.append(discord.ui.Separator())
    items.append(discord.ui.TextDisplay(f"-# {design.get('footer', 'Make sure your DMs are open')}"))
    if ready:
        options = [discord.SelectOption(label=k[:100], value=k, description=p["description"][:100],
                                        emoji=pos_emoji(p))
                   for k, p in ready[:25]]
        select = discord.ui.Select(custom_id="apps:apply", placeholder="Choose a position to apply for",
                                   options=options)
        select.callback = _noop
        items.append(discord.ui.ActionRow(select))
    return _gold_box(design.get("color", GOLD), items)



# ---------- colordice ----------

CD_COLORS = {
    "red": ("Red", 1574010450956255253),
    "orange": ("Orange", 1574010456975212674),
    "yellow": ("Yellow", 1574010463656616026),
    "green": ("Green", 1574010459160322059),
    "blue": ("Blue", 1574010453024182272),
    "purple": ("Purple", 1574010454953693234),
    "white": ("White", 1574010461266120775),
}
CD_FALLBACK_RGB = {"red": (224, 35, 30), "orange": (255, 122, 0), "yellow": (255, 206, 0),
                   "green": (30, 168, 42), "blue": (36, 112, 240), "purple": (136, 40, 220),
                   "white": (240, 240, 240)}
CD_ROLLABLE = [k for k in CD_COLORS if k != "white"]   # rolls never show white
CD_RESET_SECONDS = 2 * 3600
CD_ACCENT = discord.Colour(GOLD)                       # the bar on the left stays gold for every roll
CD_DIE = 180                                           # size of each die picture, in pixels
CD_GAP = 30                                            # space between dice, in pixels
CD_BG_RGB = (43, 45, 49)                               # Discord's dark background, used behind the animation
CD_GIF_FRAMES = 10                                     # shuffled frames in the roll animation
CD_GIF_FRAME_MS = 75                                   # time each frame stays on screen
CD_GIF_HOLD_SECONDS = 0.9                              # how long the animation plays before the result
_cd_sessions = {}                                      # user id -> {"start": time, "rolls": [(time, [colors])]}
_cd_emoji_cache = {}                                   # colour -> PNG bytes of the server emoji
_cd_tile_cache = {}                                    # colour -> resized die image

CD_RULE_PAGES = [
    ("{book} ColorDice Rules",
     "**Outcomes (4 dice)**\n"
     "{loss} 0x: Loss\n{win} 1x: Win\n{recolor} 2x: Recolor\n{recolor} 3x: Recolor\n{win} 4x: Win\n"
     "{div}"
     "**Additional rules**\n{loss} 2 recolors = Loss\n{loss} 2 double rejects = Loss"),
    ("{book} ColorDice Guide: Dice Outcomes",
     "**1 of 4 dice:** your color on one die → {win} Win\n"
     "**2 of 4 dice:** your color on two dice → {recolor} Recolor\n"
     "**3 of 4 dice:** your color on three dice → {recolor} Recolor\n"
     "**4 of 4 dice:** your color on all four → {win} Win\n"
     "{div}"
     "**Recolor:** choose a new color and keep playing. Two recolors = {loss} Loss.\n"
     "{div}"
     "**Double reject:** only 2 different colors show on the 4 dice. "
     "Two double rejects = {loss} Loss."),
    ("{book} Safe Dicing",
     "**Page 3: Use a middleman**\n"
     "{safe} Always use a trusted middleman.\n"
     "{div}"
     "A reliable middleman makes sure both players follow the agreed rules "
     "and that the outcome is handled fairly."),
    ("{book} Before You Dice",
     "**Page 4: Agree on the rules**\n"
     "⚠️ Settle the rules before starting. Both players should agree on:\n"
     "{div}"
     "• **Double recolors:** how multiple recolors are handled\n"
     "• **Rejects:** what counts as a reject and its outcome\n"
     "• **Win conditions:** which results count as a win or loss\n"
     "{div}"
     "Clear rules prevent misunderstandings. Agree on everything before the first roll."),
]

def cd_die(color):
    return f"<:colordice_{color}:{CD_COLORS[color][1]}>"

def cd_names_text(colors):
    return "🎯 " + ", ".join(CD_COLORS[c][0] for c in colors)

def cd_roll_colors(n):
    return [random.choice(CD_ROLLABLE) for _ in range(n)]

def cd_record(uid, colors):
    """Adds a roll to the player's history. The history starts over 2 hours after its first roll."""
    now = time.time()
    s = _cd_sessions.get(uid)
    if s is None or now - s["start"] >= CD_RESET_SECONDS:
        s = {"start": now, "rolls": []}
        _cd_sessions[uid] = s
    s["rolls"].append((now, colors))

def cd_current(uid):
    s = _cd_sessions.get(uid)
    if s and time.time() - s["start"] < CD_RESET_SECONDS:
        return s
    return None

def _cd_emoji_bytes(color):
    """The server emoji as a PNG. Fetched once, then kept in memory. Sends a browser-like header,
    because Discord's CDN refuses the default Python one with a 403."""
    if color not in _cd_emoji_cache:
        url = f"https://cdn.discordapp.com/emojis/{CD_COLORS[color][1]}.png?size=256"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Sniper Bot)"})
        with urllib.request.urlopen(req, timeout=10) as r:
            _cd_emoji_cache[color] = r.read()
    return _cd_emoji_cache[color]

def _cd_drawn_die(color):
    """A plain coloured die, used only if the server emoji can't be downloaded."""
    img = Image.new("RGBA", (CD_DIE, CD_DIE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([8, 8, CD_DIE - 8, CD_DIE - 8], radius=36, fill=CD_FALLBACK_RGB[color] + (255,))
    r = CD_DIE // 10
    c = CD_DIE // 2
    draw.ellipse([c - r, c - r, c + r, c + r], fill=(255, 255, 255, 255))
    return img

def cd_tile(color):
    if color not in _cd_tile_cache:
        try:
            raw = _cd_emoji_bytes(color)
            tile = Image.open(io.BytesIO(raw)).convert("RGBA").resize((CD_DIE, CD_DIE), Image.LANCZOS)
        except Exception as e:
            print(f"Colordice: could not download the {color} emoji, drawing it instead: {e}")
            tile = _cd_drawn_die(color)
        _cd_tile_cache[color] = tile
    return _cd_tile_cache[color]

def cd_row_width():
    return 4 * CD_DIE + 3 * CD_GAP

def cd_strip(colors):
    """The dice side by side on a transparent row that always fits four dice."""
    row_width = cd_row_width()
    img = Image.new("RGBA", (row_width, CD_DIE), (0, 0, 0, 0))
    total = len(colors) * CD_DIE + (len(colors) - 1) * CD_GAP
    x = (row_width - total) // 2
    for c in colors:
        img.alpha_composite(cd_tile(c), dest=(x, 0))
        x += CD_DIE + CD_GAP
    return img

def cd_picture(colors):
    buf = io.BytesIO()
    cd_strip(colors).save(buf, format="PNG")
    return buf.getvalue()

def cd_roll_gif(n, final_colors):
    """A quick animation of shuffling colours. The last frame is the real result, so nothing jumps."""
    frames = []
    for i in range(CD_GIF_FRAMES):
        colors = final_colors if i == CD_GIF_FRAMES - 1 else cd_roll_colors(n)
        bg = Image.new("RGBA", (cd_row_width(), CD_DIE), CD_BG_RGB + (255,))
        bg.alpha_composite(cd_strip(colors))
        frames.append(bg.convert("RGB"))
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:],
                   duration=CD_GIF_FRAME_MS, loop=0)
    return buf.getvalue()

_cd_white_cache = {}

def cd_white_bytes(n):
    if n not in _cd_white_cache:
        _cd_white_cache[n] = cd_picture(["white"] * n)
    return _cd_white_cache[n]

async def cd_white_file(n):
    raw = await asyncio.to_thread(cd_white_bytes, n)
    return discord.File(io.BytesIO(raw), filename="colordice.png")

async def cd_file(colors):
    """A fresh picture file for one message. A discord.File can only be sent once."""
    data = await asyncio.to_thread(cd_picture, colors)
    return discord.File(io.BytesIO(data), filename="colordice.png")

def cd_button(label, style, custom_id, disabled=False):
    button = discord.ui.Button(label=label, style=style, custom_id=custom_id, disabled=disabled)
    button.callback = _noop
    return button

def cd_box(guild, body, buttons=(), picture=None):
    """One gold container: title, optional dice picture (a file name), body text, and optional buttons."""
    items = [discord.ui.TextDisplay(f"## {sb(guild, 'sb_gamepad', '🎲')} Colordice"), discord.ui.Separator()]
    if picture:
        items.append(discord.ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{picture}")))
    items += [discord.ui.TextDisplay(text) for text in body]
    if buttons:
        items.append(discord.ui.Separator())
        items.append(discord.ui.ActionRow(*buttons))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_colour=CD_ACCENT))
    return view

def cd_count_box(guild, owner):
    """The first step: pick how many dice, 1 to 4."""
    return cd_box(guild,
                  ["How many dice would you like to roll?"],
                  [cd_button(str(n), discord.ButtonStyle.secondary, f"colordice:count:{owner}:{n}")
                   for n in (1, 2, 3, 4)])

def cd_roll_box(guild, owner, n):
    """The white dice, waiting for a roll."""
    return cd_box(guild,
                  ["Press **Roll** to roll them."],
                  [cd_button("Roll", discord.ButtonStyle.primary, f"colordice:roll:{owner}:{n}")],
                  picture="colordice.png")

def cd_animating_box(guild):
    """While the dice are rolling. No buttons, so the Roll button is gone straight away."""
    return cd_box(guild, [], picture="colordice.gif")

def cd_result_box(guild, owner, n, colors):
    """The real result, with Roll Again inside the box."""
    return cd_box(guild,
                  [cd_names_text(colors)],
                  [cd_button("Roll Again", discord.ButtonStyle.primary, f"colordice:roll:{owner}:{n}")],
                  picture="colordice.png")

def cd_rules_box(guild, i):
    """One page of the rules. Each {div} in the text becomes a real separator line."""
    tok = cd_tokens(guild)
    tok["div"] = "\x00"
    title, body = CD_RULE_PAGES[i]
    last = len(CD_RULE_PAGES) - 1
    items = [discord.ui.TextDisplay(f"## {title.format(**tok).replace(chr(0), '')}"), discord.ui.Separator()]
    for k, segment in enumerate(body.format(**tok).split("\x00")):
        if k > 0:
            items.append(discord.ui.Separator())
        if segment.strip():
            items.append(discord.ui.TextDisplay(segment.strip()))
    items.append(discord.ui.Separator())
    items.append(discord.ui.TextDisplay(f"-# Page {i + 1} of {len(CD_RULE_PAGES)}"))
    items.append(discord.ui.ActionRow(
        cd_button("◀", discord.ButtonStyle.secondary, f"colordice:page:0:{i - 1}", disabled=i == 0),
        cd_button("▶", discord.ButtonStyle.secondary, f"colordice:page:0:{i + 1}", disabled=i == last)))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_colour=CD_ACCENT))
    return view

async def colordice_interact(interaction, cid):
    parts = cid.split(":")
    action = parts[1]
    if action == "page":
        index = int(parts[3]) % len(CD_RULE_PAGES)
        return await interaction.response.edit_message(view=cd_rules_box(interaction.guild, index))
    owner = int(parts[2])
    if interaction.user.id != owner:
        return await interaction.response.send_message(
            "This isn't your roll. Run ``s!colordice`` to start your own.", ephemeral=True)
    n = int(parts[3])
    guild = interaction.guild

    if action == "count":
        # Making the picture can take a moment, so acknowledge the click first.
        await interaction.response.defer()
        file = await cd_white_file(n)
        return await interaction.edit_original_response(view=cd_roll_box(guild, owner, n), attachments=[file])

    if action == "roll":
        colors = cd_roll_colors(n)
        await interaction.response.defer()
        # One edit: the Roll button goes, and the animation starts.
        gif_bytes = await asyncio.to_thread(cd_roll_gif, n, colors)
        await interaction.edit_original_response(
            view=cd_animating_box(guild),
            attachments=[discord.File(io.BytesIO(gif_bytes), filename="colordice.gif")])
        await asyncio.sleep(CD_GIF_HOLD_SECONDS)
        cd_record(owner, colors)
        # One edit more: the still picture of the real result, with Roll Again.
        file = await cd_file(colors)
        await interaction.edit_original_response(view=cd_result_box(guild, owner, n, colors), attachments=[file])

@bot.hybrid_group(name="colordice", invoke_without_command=True)
async def colordice(ctx, dice: int = 0):
    """Rolls colordice. Plain s!colordice asks how many dice. s!colordice 1 to 4 skips the question."""
    if dice == 0:
        return await ctx.send(view=cd_count_box(ctx.guild, ctx.author.id))
    if not 1 <= dice <= 4:
        return await quick_reply(ctx, "Pick 1 to 4 dice, for example ``s!colordice 3``.")
    file = await cd_white_file(dice)
    await ctx.send(view=cd_roll_box(ctx.guild, ctx.author.id, dice), file=file)

@colordice.command(name="history")
async def colordice_history(ctx):
    """Shows your rolls. The history resets every 2 hours."""
    s = cd_current(ctx.author.id)
    title = f"{sb(ctx.guild, 'sb_clipboard', '📋')} Colordice history"
    if not s or not s["rolls"]:
        return await ctx.send(embed=gold(title, f"{sb(ctx.guild, 'sb_sleepy', '💬')} No rolls yet.\n"
                                                "History resets every 2 hours."))
    shown = s["rolls"][-20:]
    first_no = len(s["rolls"]) - len(shown) + 1
    lines = [f"**{first_no + i}.** " + " ".join(cd_die(c) for c in colors) + f" <t:{int(t)}:t>"
             for i, (t, colors) in enumerate(shown)]
    desc = "\n".join(lines) + f"\nResets <t:{int(s['start'] + CD_RESET_SECONDS)}:R>"
    await ctx.send(embed=gold(title, desc))

@colordice.command(name="rules")
async def colordice_rules(ctx):
    """Shows the Colordice rules, page by page."""
    await ctx.send(view=cd_rules_box(ctx.guild, 0))

# ---------- leaderboard ----------

LB_BOARDS = {
    "vouches": ("Vouches", "sb_medal", "🏅", "Most vouches received"),
    "invites": ("Invites", "sb_envelope", "📨", "Most members invited"),
    "messages": ("Messages", "sb_megaphone", "📣", "Most messages sent"),
    "buyers": ("Buyers", "sb_cart", "🛒", "Most payment proofs"),
}

def leaderboard_counts(data, board):
    if board == "vouches":
        return Counter(v["target"] for v in data["vouches"])
    if board == "invites":
        return Counter({int(k): v for k, v in data["invite_counts"].items()})
    if board == "messages":
        return Counter({int(k): v for k, v in data["messages"].items() if v})
    return Counter(p["customer"] for p in data["proofs"])

def leaderboard_intro(guild):
    lines = [f"**{label}:** {blurb}" for label, _, _, blurb in LB_BOARDS.values()]
    desc = ("Pick a board from the menu below to see the top 10.\n\n"
            + "\n".join(lines))
    return gold(f"{sb(guild, 'sb_star', '⭐')} Leaderboards", desc)

def leaderboard_embed(guild, board):
    label, icon_name, icon_fallback, _ = LB_BOARDS[board]
    top = leaderboard_counts(db(), board).most_common(10)
    title = f"{sb(guild, icon_name, icon_fallback)} Leaderboard: {label}"
    if not top:
        return gold(title, f"{sb(guild, 'sb_sleepy', '💬')} Nobody on this board yet.")
    lines = [f"**{i}.** <@{uid}>: {n}" for i, (uid, n) in enumerate(top, start=1)]
    return gold(title, "\n".join(lines))

def leaderboard_view(guild):
    options = [discord.SelectOption(label=label, value=key, description=blurb,
                                    emoji=sb(guild, icon_name, icon_fallback))
               for key, (label, icon_name, icon_fallback, blurb) in LB_BOARDS.items()]
    view = discord.ui.View(timeout=None)
    select = discord.ui.Select(custom_id="lb:pick", placeholder="Choose a leaderboard", options=options)
    select.callback = _noop
    view.add_item(select)
    return view

async def leaderboard_pick(interaction):
    board = interaction.data["values"][0]
    await interaction.response.edit_message(embed=leaderboard_embed(interaction.guild, board),
                                            view=leaderboard_view(interaction.guild))

@bot.hybrid_command(name="leaderboard")
async def leaderboard(ctx):
    """Explains the leaderboards and lets you pick one from a menu."""
    await ctx.send(embed=leaderboard_intro(ctx.guild), view=leaderboard_view(ctx.guild))

# ---------- tic-tac-toe ----------

TTT_GAMES = {}   # message id -> game, kept in memory
TTT_LINES = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6)]

def ttt_winner(board):
    for a, b, c in TTT_LINES:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    return None

def ttt_status(game, guild):
    """Plain text under the board. No embed."""
    if game["o"] is None:
        target = f"<@{game['target']}>" if game["target"] else "anyone"
        return f"{sb(guild, 'sb_gamepad', '🎮')} <@{game['x']}> challenged {target}. Press **Accept** to play."
    players = f"❌ <@{game['x']}> vs ⭕ <@{game['o']}>"
    if game["winner"]:
        who = game["x"] if game["winner"] == "X" else game["o"]
        return f"{players}\n{sb(guild, 'sb_medal', '🏆')} <@{who}> wins!"
    if game["draw"]:
        return f"{players}\n{sb(guild, 'sb_gear', '🤝')} It's a draw."
    who = game["x"] if game["turn"] == "X" else game["o"]
    return f"{players}\nTurn: {'❌' if game['turn'] == 'X' else '⭕'} <@{who}>"

def ttt_challenge_view(mid):
    view = discord.ui.View(timeout=None)
    accept = discord.ui.Button(label="Accept", style=discord.ButtonStyle.success, custom_id=f"ttt:accept:{mid}")
    decline = discord.ui.Button(label="Decline", style=discord.ButtonStyle.secondary, custom_id=f"ttt:decline:{mid}")
    for b in (accept, decline):
        b.callback = _noop
        view.add_item(b)
    return view

def ttt_board_view(mid, game):
    """Each cell is a button: X is red, O is blue, empty cells are grey."""
    view = discord.ui.View(timeout=None)
    over = bool(game["winner"] or game["draw"])
    for idx in range(9):
        mark = game["board"][idx]
        if mark == "X":
            style, label = discord.ButtonStyle.danger, "X"
        elif mark == "O":
            style, label = discord.ButtonStyle.primary, "O"
        else:
            style, label = discord.ButtonStyle.secondary, "·"
        button = discord.ui.Button(label=label, style=style, row=idx // 3,
                                   disabled=bool(mark) or over, custom_id=f"ttt:cell:{mid}:{idx}")
        button.callback = _noop
        view.add_item(button)
    return view

async def ttt_interact(interaction, cid):
    parts = cid.split(":")
    action, mid = parts[1], int(parts[2])
    game = TTT_GAMES.get(mid)
    user = interaction.user
    guild = interaction.guild
    if game is None:
        return await interaction.response.send_message("This game has ended.", ephemeral=True)

    if action == "accept":
        if game["o"] is not None:
            return await interaction.response.send_message("This game already has two players.", ephemeral=True)
        if user.id == game["x"]:
            return await interaction.response.send_message("You can't accept your own challenge.", ephemeral=True)
        if game["target"] and user.id != game["target"]:
            return await interaction.response.send_message("This challenge is for someone else.", ephemeral=True)
        game["o"] = user.id
        game["target"] = None
        return await interaction.response.edit_message(content=ttt_status(game, guild),
                                                       view=ttt_board_view(mid, game))

    if action == "decline":
        if user.id not in (game["x"], game["target"]):
            return await interaction.response.send_message(
                "Only the challenged player or the challenger can do that.", ephemeral=True)
        TTT_GAMES.pop(mid, None)
        text = "Challenge declined." if user.id != game["x"] else "Challenge cancelled."
        return await interaction.response.edit_message(content=f"{sb(guild, 'sb_X', '❌')} {text}",
                                                       view=None, attachments=[])

    if action == "cell":
        if game["o"] is None:
            return await interaction.response.send_message("Waiting for someone to accept.", ephemeral=True)
        if user.id == game["x"]:
            mark = "X"
        elif user.id == game["o"]:
            mark = "O"
        else:
            return await interaction.response.send_message("You're not in this game.", ephemeral=True)
        if mark != game["turn"]:
            return await interaction.response.send_message("It's not your turn.", ephemeral=True)
        idx = int(parts[3])
        if game["board"][idx]:
            return await interaction.response.defer()
        game["board"][idx] = mark
        win = ttt_winner(game["board"])
        if win:
            game["winner"] = win
            TTT_GAMES.pop(mid, None)
            winner_id = game["x"] if win == "X" else game["o"]
            member = guild.get_member(winner_id) if guild else None
            name = member.display_name if member else "Winner"
            board_names = [m if m else None for m in game["board"]]
            win_line = next(l for l in TTT_LINES if board_names[l[0]] and board_names[l[0]] == board_names[l[1]] == board_names[l[2]])
            file = discord.File(gifcards.render_tictactoe_win_gif(board_names, win_line, win, name),
                                filename="ttt_win.gif")
            return await interaction.response.edit_message(content=ttt_status(game, guild), view=None,
                                                           attachments=[file])
        if all(game["board"]):
            game["draw"] = True
            TTT_GAMES.pop(mid, None)
            return await interaction.response.edit_message(content=ttt_status(game, guild), view=None,
                                                           attachments=[])
        game["turn"] = "O" if mark == "X" else "X"
        await interaction.response.edit_message(content=ttt_status(game, guild),
                                                view=ttt_board_view(mid, game))

@bot.hybrid_command(name="tictactoe")
async def tictactoe_cmd(ctx, opponent: discord.Member = None):
    """Challenge someone to Tic-Tac-Toe, or leave it open for anyone to accept."""
    if opponent and (opponent.bot or opponent.id == ctx.author.id):
        return await quick_reply(ctx, "Pick someone other than yourself or a bot.")
    game = {"x": ctx.author.id, "o": None, "target": opponent.id if opponent else None,
            "board": [None] * 9, "turn": "X", "winner": None, "draw": False}
    msg = await ctx.send(content=ttt_status(game, ctx.guild))
    TTT_GAMES[msg.id] = game
    await msg.edit(view=ttt_challenge_view(msg.id))

# ---------- credits (phase 1: earning, balances, transfers, daily) ----------

CR_DEFAULTS = {"name": "credits", "emoji": "🪙", "daily": 100, "reward": [1, 5], "cooldown": 60}

def cr_cfg(data):
    c = data.setdefault("credits", {})
    for key, value in CR_DEFAULTS.items():
        c.setdefault(key, value)
    for key in ("balances", "last_msg", "last_daily"):
        c.setdefault(key, {})
    return c

def cr_balance(c, uid):
    return int(c["balances"].get(str(uid), 0))

def cr_add(c, uid, amount):
    c["balances"][str(uid)] = max(0, cr_balance(c, uid) + amount)

def cr_fmt(c, amount):
    return f"{c['emoji']} **{amount:,}** {c['name']}"

@bot.listen("on_message")
async def credits_earn(message):
    if message.author.bot or message.guild is None:
        return
    if message.content.startswith(guild_prefix(message.guild)):
        return
    data = db()
    c = cr_cfg(data)
    key = str(message.author.id)
    now = time.time()
    if now - c["last_msg"].get(key, 0) < c["cooldown"]:
        return
    c["last_msg"][key] = now
    cr_add(c, message.author.id, random.randint(*c["reward"]))
    save(data)

@bot.hybrid_group(name="credits", invoke_without_command=True)
async def credits_group(ctx, user: discord.Member = None):
    """Shows a credits balance. Use ``credits @user`` to check someone else."""
    member = user or ctx.author
    c = cr_cfg(db())
    await ctx.send(embed=gold(f"{c['emoji']} {c['name'].title()}",
                              f"{member.mention} has {cr_fmt(c, cr_balance(c, member.id))}."))

@credits_group.command(name="balance")
async def credits_balance_cmd(ctx, user: discord.Member = None):
    await credits_group.callback(ctx, user)

@credits_group.command(name="settings")
@commands.has_permissions(manage_guild=True)
async def credits_settings(ctx, name: str = None, emoji: str = None):
    """Shows or changes the currency name and emoji. Example: credits settings Gems 💎"""
    data = db()
    c = cr_cfg(data)
    if name:
        c["name"] = name.strip()[:24]
    if emoji:
        c["emoji"] = emoji.strip()[:32]
    save(data)
    await ctx.send(embed=gold(f"{c['emoji']} Currency settings",
                              f"Name: **{c['name']}**\nEmoji: {c['emoji']}\n"
                              f"Message rewards: {c['reward'][0]}-{c['reward'][1]} per message, "
                              f"every {c['cooldown']} seconds."))

@credits_group.command(name="reset")
@commands.has_permissions(manage_guild=True)
async def credits_reset(ctx, confirm: str = None):
    """Sets everyone's balance back to 0. Run ``credits reset confirm`` to go ahead."""
    if confirm != "confirm":
        return await ctx.send("This sets **everyone's** credits to 0. Run ``credits reset confirm`` to go ahead.")
    data = db()
    c = cr_cfg(data)
    c["balances"] = {}
    c["last_daily"] = {}
    save(data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_reset', '♻️')} Credits reset", "Everyone's balance is now 0."))

@credits_group.command(name="add")
@commands.has_permissions(manage_guild=True)
async def credits_add(ctx, user: discord.Member, amount: commands.Range[int, 1, 1_000_000_000]):
    data = db()
    c = cr_cfg(data)
    cr_add(c, user.id, amount)
    save(data)
    await ctx.send(embed=gold("Credits added",
                              f"{user.mention} received {cr_fmt(c, amount)}. They now have {cr_fmt(c, cr_balance(c, user.id))}."))

@credits_group.command(name="remove")
@commands.has_permissions(manage_guild=True)
async def credits_remove(ctx, user: discord.Member, amount: commands.Range[int, 1, 1_000_000_000]):
    data = db()
    c = cr_cfg(data)
    cr_add(c, user.id, -amount)
    save(data)
    await ctx.send(embed=gold("Credits removed",
                              f"{cr_fmt(c, amount)} taken from {user.mention}. They now have {cr_fmt(c, cr_balance(c, user.id))}."))

@credits_group.command(name="transfer")
async def credits_transfer(ctx, user: discord.Member, amount: commands.Range[int, 1, 1_000_000_000]):
    if user.bot or user.id == ctx.author.id:
        return await ctx.send("Pick a real member who isn't you or a bot.")
    data = db()
    c = cr_cfg(data)
    if cr_balance(c, ctx.author.id) < amount:
        return await ctx.send(f"You only have {cr_fmt(c, cr_balance(c, ctx.author.id))}.")
    cr_add(c, ctx.author.id, -amount)
    cr_add(c, user.id, amount)
    save(data)
    await ctx.send(embed=gold("Transfer sent",
                              f"{ctx.author.mention} sent {cr_fmt(c, amount)} to {user.mention}."))

@bot.hybrid_group(name="daily", invoke_without_command=True)
async def daily_group(ctx):
    """Claims your daily credits once per day."""
    data = db()
    c = cr_cfg(data)
    key = str(ctx.author.id)
    today = datetime.now(timezone.utc).date().isoformat()
    if c["last_daily"].get(key) == today:
        return await ctx.send("You already claimed today. Come back tomorrow.")
    c["last_daily"][key] = today
    cr_add(c, ctx.author.id, c["daily"])
    save(data)
    await ctx.send(embed=gold("Daily claimed", f"You got {cr_fmt(c, c['daily'])}. You now have "
                                              f"{cr_fmt(c, cr_balance(c, ctx.author.id))}."))

@daily_group.command(name="limit")
@commands.has_permissions(manage_guild=True)
async def daily_limit(ctx, amount: commands.Range[int, 0, 1_000_000_000]):
    """Sets how many credits the daily claim gives."""
    data = db()
    c = cr_cfg(data)
    c["daily"] = amount
    save(data)
    await ctx.send(embed=gold("Daily credits", f"Daily claim is now {cr_fmt(c, amount)}."))

# ---------- afk ----------

@bot.hybrid_command(name="afk", description="Marks you as AFK. The bot tells people who ping you")
async def afk_cmd(ctx, *, reason: str = "AFK"):
    if ctx.guild is None:
        return
    data = db()
    member = ctx.author
    data.setdefault("afk", {})[str(member.id)] = {"reason": reason[:150], "nick": member.nick,
                                                  "time": int(time.time())}
    save(data)
    note = ""
    try:
        if not member.display_name.startswith("[AFK]"):
            await member.edit(nick=f"[AFK] {member.display_name}"[:32], reason="Went AFK")
    except discord.HTTPException:
        note = ("\nI couldn't add [AFK] to your nickname. Discord doesn't let bots rename the server owner or "
                "anyone with a role above the bot's. Give the bot Manage Nicknames and move its role above yours.")
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_sleepy', '💬')} AFK",
                              f"{member.mention} is now AFK: {reason[:150]}{note}"))

@bot.listen("on_message")
async def afk_listener(message):
    if message.author.bot or not message.guild:
        return
    if message.content.startswith(guild_prefix(message.guild)):
        return  # a command (e.g. s!afk) must not clear the AFK it just set
    data = db()
    entries = data.get("afk", {})
    if not entries:
        return
    key = str(message.author.id)
    if key in entries:
        entry = entries.pop(key)
        save(data)
        try:
            await message.author.edit(nick=entry.get("nick"), reason="Back from AFK")
        except discord.HTTPException:
            pass
        try:
            await message.channel.send(f"Welcome back {message.author.mention}, your AFK is cleared.",
                                       delete_after=10)
        except discord.HTTPException:
            pass
        return
    for user in message.mentions:
        entry = entries.get(str(user.id))
        if entry:
            try:
                await message.channel.send(
                    f"{user.display_name} is AFK: {entry['reason']} (since <t:{entry['time']}:R>)",
                    allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

# ---------- void ----------

@bot.hybrid_command(name="void", description="Removes a moderation case from a user's record and from the staff member's stats")
@commands.has_permissions(manage_guild=True)
async def void_cmd(ctx, user: discord.User, case: int):
    data = db()
    modlog = data.get("modlog", [])
    kept_log = [e for e in modlog if not (e["target"] == user.id and e.get("case") == case)]
    removed_log = len(modlog) - len(kept_log)
    data["modlog"] = kept_log
    warns = data["warnings"].get(str(user.id), [])
    kept_warns = [w for w in warns if w["case"] != case]
    removed_warn = len(warns) - len(kept_warns)
    if removed_warn:
        data["warnings"][str(user.id)] = kept_warns
    if removed_log + removed_warn == 0:
        return await ctx.send(f"No case #{case} on {user.mention}'s record.")
    save(data)
    await ctx.send(embed=gold(f"{sb(ctx.guild, 'sb_trash', '🗑️')} Case #{case} voided",
                              f"Removed from {user.mention}'s record. It no longer counts in the stats of the "
                              f"staff member who issued it."))

# ---------- VoiceMaster / interface ----------

VM_BUTTONS = [("Lock", "lock"), ("Unlock", "unlock"), ("Reveal", "reveal"), ("Ghost", "ghost"),
              ("Increase", "inc"), ("Decrease", "dec"), ("Disconnect", "disconnect"),
              ("Claim", "claim"), ("Info", "info"), ("Rename", "rename")]
VM_ICONS = {"lock": ("sb_lock", "🔒"), "unlock": ("sb_unlock", "🔓"), "reveal": ("sb_reveal", "👁️"),
            "ghost": ("sb_ghost", "👻"), "inc": ("sb_plus", "➕"), "dec": ("sb_minus", "➖"),
            "disconnect": ("sb_disconnect", "🚪"), "claim": ("sb_crown", "👑"),
            "info": ("sb_info", "ℹ️"), "rename": ("sb_pencil", "✏️")}
VM_GROUPS = [
    ("Access", [("Lock", "lock", "Block new connections"), ("Unlock", "unlock", "Restore access, clear permits"),
                ("Reveal", "reveal", "Make the room visible"), ("Ghost", "ghost", "Hide the room from everyone")]),
    ("Members", [("Increase", "inc", "Raise the member limit by 1"), ("Decrease", "dec", "Lower the member limit by 1"),
                 ("Disconnect", "disconnect", "Remove someone from your room")]),
    ("Channel", [("Claim", "claim", "Take over if the owner left"), ("Info", "info", "See the current status"),
                 ("Rename", "rename", "Give your room a new name")]),
]

def styled_view(items, guild=None):
    """Buttons with custom emoji: (label, custom_id, style, emoji_name, fallback)."""
    view = discord.ui.View(timeout=None)
    for label, custom_id, style, emoji_name, fallback in items:
        button = discord.ui.Button(label=label, custom_id=custom_id, style=style,
                                   emoji=sb(guild, emoji_name, fallback))
        button.callback = _noop
        view.add_item(button)
    return view

def vm_cfg(data):
    cfg = data.setdefault("vm", {})
    cfg.setdefault("jtc", [])
    cfg.setdefault("owned", {})
    return cfg

VM_STYLES = {"lock": discord.ButtonStyle.primary, "unlock": discord.ButtonStyle.primary,
             "disconnect": discord.ButtonStyle.danger, "claim": discord.ButtonStyle.success}

def vm_view(guild=None):
    items = []
    for _label, key in VM_BUTTONS:
        name, fallback = VM_ICONS[key]
        items.append((None, f"vm:{key}", discord.ButtonStyle.secondary, name, fallback))
    return styled_view(items, guild)

def vm_panel_embed(guild):
    embed = gold(f"{sb(guild, 'sb_voice', '🎙️')} VoiceMaster",
                 "Your own voice channel, on demand. Join **➕ Join to Create** and a private room is made "
                 "for you. Shape it with the controls below.")
    for title, rows in VM_GROUPS:
        lines = [f"{sb(guild, VM_ICONS[key][0], VM_ICONS[key][1])} **{label}**  ·  {text}"
                 for label, key, text in rows]
        embed.add_field(name=title, value="\n".join(lines), inline=False)
    embed.set_footer(text="Only the owner of a room can use these controls")
    return embed

class VMKickView(discord.ui.View):
    def __init__(self, channel):
        super().__init__(timeout=120)
        self.channel = channel
        self.sel = discord.ui.UserSelect(placeholder="Pick a member to disconnect", min_values=1, max_values=1)
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        target = self.sel.values[0]
        if not isinstance(target, discord.Member) or target.voice is None or target.voice.channel != self.channel:
            return await interaction.response.edit_message(content="That member isn't in your channel.", view=None)
        try:
            await target.move_to(None, reason="Disconnected by channel owner")
        except discord.HTTPException:
            return await interaction.response.edit_message(content="I couldn't disconnect them.", view=None)
        await interaction.response.edit_message(content=f"Disconnected {target.display_name}.", view=None)

class VMRenameModal(discord.ui.Modal, title="Rename your channel"):
    def __init__(self, channel):
        super().__init__()
        self.channel = channel
        self.name_box = discord.ui.TextInput(label="New channel name", default=channel.name[:100], max_length=100)
        self.add_item(self.name_box)

    async def on_submit(self, interaction: discord.Interaction):
        new = self.name_box.value.strip()[:100]
        if not new:
            return await interaction.response.send_message("Give the channel a name.", ephemeral=True)
        await self.channel.edit(name=new, reason="VoiceMaster rename")
        await interaction.response.send_message(f"Renamed to **{new}**.", ephemeral=True)

@bot.hybrid_command(name="interface", description="Posts the VoiceMaster panel and creates a Join to Create channel")
@commands.has_permissions(manage_guild=True)
async def interface_cmd(ctx, channel: discord.TextChannel):
    data = db()
    cfg = vm_cfg(data)
    jtc = await ctx.guild.create_voice_channel("➕ Join to Create", category=channel.category,
                                               reason="VoiceMaster setup")
    cfg["jtc"].append(jtc.id)
    save(data)
    await channel.send(embed=vm_panel_embed(ctx.guild), view=vm_view(ctx.guild))
    if channel.id != ctx.channel.id:
        await ctx.send(f"VoiceMaster posted in {channel.mention}. Join {jtc.mention} to get your own channel.")
    else:
        await ctx.send(f"VoiceMaster posted. Join {jtc.mention} to get your own channel.")

@bot.listen("on_voice_state_update")
async def vm_voice_update(member, before, after):
    if member.bot:
        return
    data = db()
    cfg = vm_cfg(data)
    guild = member.guild
    if after.channel and after.channel.id in cfg["jtc"] and (before.channel is None or before.channel.id != after.channel.id):
        jtc = after.channel
        try:
            temp = await guild.create_voice_channel(f"{member.display_name}'s channel"[:100],
                                                    category=jtc.category, reason="Join to create")
            await member.move_to(temp, reason="Join to create")
        except discord.HTTPException:
            return
        cfg["owned"][str(temp.id)] = member.id
        save(data)
    if before.channel and before.channel.id != (after.channel.id if after.channel else None):
        key = str(before.channel.id)
        if key in cfg["owned"] and len(before.channel.members) == 0:
            try:
                await before.channel.delete(reason="VoiceMaster channel empty")
            except discord.HTTPException:
                pass
            cfg["owned"].pop(key, None)
            save(data)

async def vm_interact(interaction, cid):
    action = cid.split(":", 1)[1]
    member = interaction.user
    guild = interaction.guild
    data = db()
    cfg = vm_cfg(data)
    vc = member.voice.channel if member.voice else None

    async def say(text):
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    if vc is None:
        return await say("Join a voice channel first.")
    owner = cfg["owned"].get(str(vc.id))
    if owner is None:
        return await say("This voice channel isn't one I made.")

    if action == "claim":
        if owner == member.id:
            return await say("You already own this channel.")
        if any(m.id == owner for m in vc.members):
            return await say("The owner is still in the channel.")
        cfg["owned"][str(vc.id)] = member.id
        save(data)
        return await say("You now own this channel.")

    if owner != member.id:
        return await say("Only the owner can do that. Press Claim if the owner left.")

    if action == "rename":
        return await interaction.response.send_modal(VMRenameModal(vc))
    if action == "disconnect":
        return await interaction.response.send_message("Who should I disconnect?", view=VMKickView(vc),
                                                       ephemeral=True)

    await interaction.response.defer(ephemeral=True)
    everyone = guild.default_role
    base = vc.user_limit or len(vc.members)
    if action == "lock":
        await vc.set_permissions(everyone, connect=False, reason="VoiceMaster lock")
        return await say("Locked. New people can't connect.")
    if action == "unlock":
        for target in list(vc.overwrites):
            if target in (everyone, guild.me):
                continue
            await vc.set_permissions(target, overwrite=None, reason="VoiceMaster unlock")
        await vc.set_permissions(everyone, overwrite=None, reason="VoiceMaster unlock")
        return await say("Unlocked. Access restored and permits cleared.")
    if action == "reveal":
        await vc.set_permissions(everyone, view_channel=True, reason="VoiceMaster reveal")
        return await say("Your channel is visible to everyone.")
    if action == "ghost":
        await vc.set_permissions(everyone, view_channel=False, reason="VoiceMaster ghost")
        return await say("Your channel is hidden from everyone.")
    if action == "inc":
        new = min(99, base + 1)
        await vc.edit(user_limit=new, reason="VoiceMaster limit")
        return await say(f"Member limit is now {new}.")
    if action == "dec":
        new = max(1, base - 1)
        await vc.edit(user_limit=new, reason="VoiceMaster limit")
        return await say(f"Member limit is now {new}.")
    if action == "info":
        ow = vc.overwrites_for(everyone)
        embed = gold(f"Channel info: {vc.name}")
        embed.add_field(name="Owner", value=f"<@{owner}>")
        embed.add_field(name="Members", value=f"{len(vc.members)}/{vc.user_limit or 'unlimited'}")
        embed.add_field(name="Access", value="Locked" if ow.connect is False else "Open")
        embed.add_field(name="Visibility", value="Hidden" if ow.view_channel is False else "Visible")
        return await interaction.followup.send(embed=embed, ephemeral=True)
    return await say("Unknown action.")

# ---------- welcome setup ----------

WEL_DEFAULTS = {"enabled": False, "channel": None, "title": "Welcome to {server_name}!",
                "message": "Hey {user_mention}! You're member #{member_count}. Joined on {join_date}",
                "color": GOLD, "links": [], "mode": "both"}
WEL_BUTTONS = [("Set Channel", "setchannel", discord.ButtonStyle.success, "sb_channel", "📍"),
               ("Enable / Disable", "toggle", discord.ButtonStyle.success, "sb_live", "🟢"),
               ("Edit Message", "edit", discord.ButtonStyle.primary, "sb_pencil", "✏️"),
               ("Accent Color", "accent", discord.ButtonStyle.primary, "sb_palette", "🎨"),
               ("View Placeholders", "placeholders", discord.ButtonStyle.secondary, "sb_brackets", "🧩"),
               ("Test Welcome", "test", discord.ButtonStyle.secondary, "sb_sparkle", "✨"),
               ("View Config", "config", discord.ButtonStyle.secondary, "sb_gear", "⚙️"),
               ("Add Link", "addlink", discord.ButtonStyle.success, "sb_link", "🔗"),
               ("Remove Link", "removelink", discord.ButtonStyle.danger, "sb_unlink", "✂️"),
               ("View Links", "links", discord.ButtonStyle.secondary, "sb_clipboard", "📋"),
               ("Reset All", "reset", discord.ButtonStyle.danger, "sb_reset", "♻️")]
WEL_PLACEHOLDERS = [("{user_mention}", "Mentions the new member"), ("{user_name}", "Their display name"),
                    ("{server_name}", "This server's name"), ("{member_count}", "Total members"),
                    ("{join_date}", "The date they joined")]

def welcome_cfg(data):
    cfg = data.setdefault("welcome", {})
    for k, v in WEL_DEFAULTS.items():
        cfg.setdefault(k, copy.deepcopy(v))
    return cfg

def wel_format(text, member):
    joined = member.joined_at.strftime("%d %b %Y") if member.joined_at else "unknown"
    repl = {"{user_mention}": member.mention, "{user_name}": member.display_name,
            "{server_name}": member.guild.name, "{member_count}": str(member.guild.member_count),
            "{join_date}": joined}
    for k, v in repl.items():
        text = text.replace(k, v)
    return text

async def wel_send(member, channel):
    cfg = welcome_cfg(db())
    embed = discord.Embed(title=wel_format(cfg["title"], member)[:256],
                          description=wel_format(cfg["message"], member)[:4000], color=cfg["color"])
    if cfg.get("mode") == "both":
        embed.set_thumbnail(url=member.display_avatar.url)
    view = None
    if cfg["links"]:
        view = discord.ui.View()
        for link in cfg["links"][:5]:
            view.add_item(discord.ui.Button(label=link["label"][:80], url=link["url"]))
    await channel.send(embed=embed, view=view)

@bot.listen("on_member_join")
async def wel_on_join(member):
    if member.bot:
        return
    cfg = welcome_cfg(db())
    if not cfg["enabled"] or not cfg["channel"]:
        return
    channel = member.guild.get_channel(cfg["channel"])
    if channel:
        try:
            await wel_send(member, channel)
        except discord.HTTPException:
            pass

class WelChannelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.sel = discord.ui.ChannelSelect(placeholder="Select a channel for welcome messages",
                                            channel_types=[discord.ChannelType.text])
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        channel = self.sel.values[0]
        data = db()
        welcome_cfg(data)["channel"] = channel.id
        save(data)
        await interaction.response.edit_message(content=f"Welcome channel set to {channel.mention}.", view=None)

class WelMessageModal(discord.ui.Modal, title="Edit Welcome Message"):
    def __init__(self, cfg):
        super().__init__()
        self.title_box = discord.ui.TextInput(label="Welcome Title", default=cfg["title"], max_length=256)
        self.message_box = discord.ui.TextInput(label="Welcome Message", style=discord.TextStyle.paragraph,
                                                default=cfg["message"], max_length=1000)
        self.add_item(self.title_box)
        self.add_item(self.message_box)

    async def on_submit(self, interaction: discord.Interaction):
        data = db()
        cfg = welcome_cfg(data)
        cfg["title"] = self.title_box.value.strip() or cfg["title"]
        cfg["message"] = self.message_box.value.strip() or cfg["message"]
        save(data)
        await interaction.response.send_message("Welcome message saved. Use Test Welcome to preview it.", ephemeral=True)

class WelAccentModal(discord.ui.Modal, title="Accent colour"):
    def __init__(self, cfg):
        super().__init__()
        self.hex_box = discord.ui.TextInput(label="Hex colour, e.g. #5865F2", default=f"#{cfg['color']:06X}",
                                            max_length=7)
        self.add_item(self.hex_box)

    async def on_submit(self, interaction: discord.Interaction):
        parsed = parse_color(self.hex_box.value)
        if parsed is None:
            return await interaction.response.send_message("Use a hex colour like ``#5865F2``.", ephemeral=True)
        data = db()
        welcome_cfg(data)["color"] = parsed
        save(data)
        await interaction.response.send_message("Accent colour saved.", ephemeral=True)

def wel_panel_view(guild=None):
    view = styled_view([(label, f"wel:{key}", style, name, fb) for label, key, style, name, fb in WEL_BUTTONS], guild)
    view.add_item(discord.ui.Button(label="Support Server", url=SUPPORT_URL))
    return view

async def wel_interact(interaction, cid):
    action = cid.split(":", 1)[1]
    if not is_staff(interaction.user):
        return await interaction.response.send_message("You need Manage Server to change this.", ephemeral=True)
    data = db()
    cfg = welcome_cfg(data)
    if action == "setchannel":
        return await interaction.response.send_message(view=WelChannelView(), ephemeral=True)
    if action == "toggle":
        cfg["enabled"] = not cfg["enabled"]
        save(data)
        return await interaction.response.send_message(
            f"Welcome messages are now {'on' if cfg['enabled'] else 'off'}.", ephemeral=True)
    if action == "test":
        channel = interaction.guild.get_channel(cfg["channel"]) if cfg["channel"] else None
        if not channel:
            return await interaction.response.send_message("Set a welcome channel first.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        await wel_send(interaction.user, channel)
        return await interaction.followup.send(f"Sent a test to {channel.mention}.", ephemeral=True)
    if action == "config":
        ch = f"<#{cfg['channel']}>" if cfg["channel"] else "Not set"
        embed = gold("Welcome config")
        embed.add_field(name="Enabled", value="On" if cfg["enabled"] else "Off")
        embed.add_field(name="Channel", value=ch)
        embed.add_field(name="Title", value=cfg["title"][:1024], inline=False)
        embed.add_field(name="Message", value=cfg["message"][:1024], inline=False)
        embed.add_field(name="Links", value=str(len(cfg["links"])))
        embed.add_field(name="Accent", value=f"#{cfg['color']:06X}")
        return await interaction.response.send_message(embed=embed, ephemeral=True)
    if action == "edit":
        return await interaction.response.send_modal(WelMessageModal(cfg))
    if action == "placeholders":
        lines = "\n".join(f"``{k}``: {v}" for k, v in WEL_PLACEHOLDERS)
        return await interaction.response.send_message(embed=gold("Placeholders", lines), ephemeral=True)
    if action == "reset":
        data["welcome"] = copy.deepcopy(WEL_DEFAULTS)
        save(data)
        return await interaction.response.send_message("Welcome setup reset to defaults.", ephemeral=True)
    if action == "addlink":
        if not any(l["url"] == SUPPORT_URL for l in cfg["links"]):
            cfg["links"].append({"label": "Support Server", "url": SUPPORT_URL})
            save(data)
        return await interaction.response.send_message("Support server link added to the welcome message.", ephemeral=True)
    if action == "removelink":
        cfg["links"] = []
        save(data)
        return await interaction.response.send_message("All links removed.", ephemeral=True)
    if action == "links":
        lines = "\n".join(f"[{l['label']}]({l['url']})" for l in cfg["links"]) or "No links set."
        return await interaction.response.send_message(embed=gold("Welcome links", lines), ephemeral=True)
    if action == "accent":
        return await interaction.response.send_modal(WelAccentModal(cfg))
    return await interaction.response.send_message("Unknown option.", ephemeral=True)

@bot.hybrid_group(name="welcome", invoke_without_command=True)
async def wel_group(ctx):
    await ctx.send("Usage: ``welcome setup``")

@wel_group.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def wel_setup(ctx):
    cfg = welcome_cfg(db())
    on = cfg["enabled"]
    g = ctx.guild
    embed = gold(f"{sb(g, 'sb_welcome', '✦')} Welcome Suite",
                 "Greet every new arrival with a refined, personal welcome. Shape the message below, "
                 "then press **Enable / Disable**.")
    embed.add_field(name=f"{sb(g, 'sb_live', '🟢') if on else sb(g, 'sb_off', '⚫')} Status",
                    value="Live" if on else "Off", inline=True)
    embed.add_field(name=f"{sb(g, 'sb_channel', '📍')} Channel",
                    value=f"<#{cfg['channel']}>" if cfg["channel"] else "Not set", inline=True)
    embed.add_field(name=f"{sb(g, 'sb_palette', '🎨')} Accent", value=f"``#{cfg['color']:06X}``", inline=True)
    embed.add_field(name=f"{sb(g, 'sb_link', '🔗')} Links", value=str(len(cfg["links"])), inline=True)
    embed.add_field(name=f"{sb(g, 'sb_sparkle', '✨')} Preview",
                    value=wel_format(cfg["message"], ctx.author)[:1000], inline=False)
    embed.set_footer(text="Sniper · Welcome Suite")
    await ctx.send(embed=embed, view=wel_panel_view(ctx.guild))

# ---------- panel edit and tutorial ----------

PANEL_FIELDS = {
    "dropdown": ("design", "Dropdown description", False, 150),
    "title": ("design", "Panel title", False, 256),
    "description": ("design", "Panel description", True, 2000),
    "footer": ("design", "Footer text", False, 256),
    "image": ("design", "Image URL", False, 500),
    "color": ("design", "Colour (hex, e.g. #5865F2)", False, 7),
    "hours": ("info", "Support hours", False, 200),
    "line1": ("info", "Good to know: line 1", False, 200),
    "line2": ("info", "Good to know: line 2", False, 200),
    "line3": ("info", "Good to know: line 3", False, 200),
    "tip": ("info", "Tip", False, 200),
}

class PanelFieldModal(discord.ui.Modal):
    def __init__(self, panel_name, key):
        section, label, paragraph, max_len = PANEL_FIELDS[key]
        super().__init__(title=label[:45])
        self.panel_name = panel_name
        self.key = key
        current = db()["panels"].get(panel_name, {}).get(section, {}).get(key)
        if key == "color" and current is not None:
            current = f"#{current:06X}"
        self.box = discord.ui.TextInput(label=label[:45], required=False, max_length=max_len,
                                        default=str(current) if current else None,
                                        style=discord.TextStyle.paragraph if paragraph else discord.TextStyle.short)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        data = db()
        p = data["panels"].get(self.panel_name)
        if not p:
            return await interaction.response.send_message("That panel no longer exists.", ephemeral=True)
        section = PANEL_FIELDS[self.key][0]
        value = self.box.value.strip()
        if self.key == "color" and value and parse_color(value) is None:
            return await interaction.response.send_message("Use a hex colour like ``#5865F2``.", ephemeral=True)
        target = p.setdefault(section, {})
        if not value:
            target.pop(self.key, None)
        elif self.key == "color":
            target[self.key] = parse_color(value)
        else:
            target[self.key] = value
        save(data)
        await refresh_panel(interaction.guild, self.panel_name, data)
        await interaction.response.send_message("Saved. The posted panel has been updated.", ephemeral=True)

class PanelAddCategoryModal(discord.ui.Modal, title="Add a category"):
    def __init__(self, panel_name):
        super().__init__()
        self.panel_name = panel_name
        self.label_box = discord.ui.TextInput(label="Button name", max_length=80)
        self.answer_box = discord.ui.TextInput(label="Message sent inside the ticket",
                                               style=discord.TextStyle.paragraph, required=False, max_length=1000)
        self.add_item(self.label_box)
        self.add_item(self.answer_box)

    async def on_submit(self, interaction: discord.Interaction):
        data = db()
        p = data["panels"].get(self.panel_name)
        if not p:
            return await interaction.response.send_message("That panel no longer exists.", ephemeral=True)
        if len(p["options"]) >= 20:
            return await interaction.response.send_message("A panel can have up to 20 categories.", ephemeral=True)
        label = self.label_box.value.strip()[:80]
        if not label:
            return await interaction.response.send_message("Give the category a name.", ephemeral=True)
        p["options"].append({"label": label,
                             "answer": self.answer_box.value.strip() or "Thanks for opening a ticket. Staff will help you shortly.",
                             "copy": False, "copy_title": None})
        save(data)
        await refresh_panel(interaction.guild, self.panel_name, data)
        await interaction.response.send_message(f"Added **{label}**. The posted panel has been updated.", ephemeral=True)

class PanelAddQuestionModal(discord.ui.Modal, title="Add a ticket question"):
    def __init__(self, panel_name):
        super().__init__()
        self.panel_name = panel_name
        self.text_box = discord.ui.TextInput(label="Question", max_length=300)
        self.add_item(self.text_box)

    async def on_submit(self, interaction: discord.Interaction):
        data = db()
        p = data["panels"].get(self.panel_name)
        if not p:
            return await interaction.response.send_message("That panel no longer exists.", ephemeral=True)
        qs = p.setdefault("questions", [])
        if sum(1 for q in qs if q["option"] == "all") >= 5:
            return await interaction.response.send_message("A ticket form holds 5 questions at most.", ephemeral=True)
        qs.append({"option": "all", "text": self.text_box.value.strip(), "long": False,
                   "optional": True, "hint": None})
        save(data)
        await interaction.response.send_message("Question added to every category.", ephemeral=True)

class PanelRemoveCategoryView(discord.ui.View):
    def __init__(self, panel_name, options):
        super().__init__(timeout=120)
        self.panel_name = panel_name
        self.sel = discord.ui.Select(placeholder="Pick a category to remove",
                                     options=[discord.SelectOption(label=o["label"][:100], value=str(i))
                                              for i, o in enumerate(options[:25])])
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        idx = int(self.sel.values[0])
        data = db()
        p = data["panels"].get(self.panel_name)
        if not p or idx >= len(p["options"]):
            return await interaction.response.edit_message(content="That category no longer exists.", view=None)
        removed = p["options"].pop(idx)
        save(data)
        await refresh_panel(interaction.guild, self.panel_name, data)
        await interaction.response.edit_message(
            content=f"Removed **{removed['label']}**. The posted panel has been updated.", view=None)

class PanelEditCategoryModal(discord.ui.Modal, title="Edit category"):
    def __init__(self, panel_name, idx):
        super().__init__()
        self.panel_name = panel_name
        self.idx = idx
        current = db()["panels"][panel_name]["options"][idx]
        self.label_box = discord.ui.TextInput(label="Button name", default=current["label"][:80], max_length=80)
        self.answer_box = discord.ui.TextInput(label="Message sent inside the ticket",
                                               style=discord.TextStyle.paragraph, required=False,
                                               default=current.get("answer", "")[:1000] or None, max_length=1000)
        self.add_item(self.label_box)
        self.add_item(self.answer_box)

    async def on_submit(self, interaction: discord.Interaction):
        data = db()
        p = data["panels"].get(self.panel_name)
        if not p or self.idx >= len(p["options"]):
            return await interaction.response.send_message("That category no longer exists.", ephemeral=True)
        label = self.label_box.value.strip()[:80]
        if not label:
            return await interaction.response.send_message("Give the category a name.", ephemeral=True)
        cat = p["options"][self.idx]
        cat["label"] = label
        cat["answer"] = self.answer_box.value.strip() or "Thanks for opening a ticket. Staff will help you shortly."
        save(data)
        await refresh_panel(interaction.guild, self.panel_name, data)
        await interaction.response.send_message(f"Updated **{label}**. The posted panel has been updated.", ephemeral=True)

class PanelEditCategoryPick(discord.ui.View):
    def __init__(self, panel_name, options):
        super().__init__(timeout=120)
        self.panel_name = panel_name
        self.sel = discord.ui.Select(placeholder="Pick a category to edit",
                                     options=[discord.SelectOption(label=o["label"][:100], value=str(i))
                                              for i, o in enumerate(options[:25])])
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        await interaction.response.send_modal(PanelEditCategoryModal(self.panel_name, int(self.sel.values[0])))

class PanelRemoveQuestionView(discord.ui.View):
    def __init__(self, panel_name, questions):
        super().__init__(timeout=120)
        self.panel_name = panel_name
        self.sel = discord.ui.Select(placeholder="Pick a question to remove",
                                     options=[discord.SelectOption(label=f"{i + 1}. {q['text']}"[:100], value=str(i))
                                              for i, q in enumerate(questions[:25])])
        self.sel.callback = self.picked
        self.add_item(self.sel)

    async def picked(self, interaction: discord.Interaction):
        idx = int(self.sel.values[0])
        data = db()
        p = data["panels"].get(self.panel_name)
        qs = (p or {}).get("questions", [])
        if idx >= len(qs):
            return await interaction.response.edit_message(content="That question no longer exists.", view=None)
        removed = qs.pop(idx)
        save(data)
        await interaction.response.edit_message(content=f"Removed the question **{removed['text'][:150]}**.", view=None)

async def _pe_check(view, interaction):
    if interaction.user.id != view.author_id:
        await interaction.response.send_message("Only the person who ran this command can use these buttons.", ephemeral=True)
        return False
    if not is_staff(interaction.user):
        await interaction.response.send_message("You need Manage Server to edit panels.", ephemeral=True)
        return False
    return True

async def _pe_field(view, interaction, key):
    if await _pe_check(view, interaction):
        await interaction.response.send_modal(PanelFieldModal(view.panel_name, key))

async def _pe_style(view, interaction):
    if not await _pe_check(view, interaction):
        return
    data = db()
    p = data["panels"].get(view.panel_name)
    if not p:
        return await interaction.response.send_message("That panel no longer exists.", ephemeral=True)
    p["style"] = "buttons" if p.get("style") == "dropdown" else "dropdown"
    save(data)
    await refresh_panel(interaction.guild, view.panel_name, data)
    await interaction.response.send_message(f"Categories now show as **{p['style']}**.", ephemeral=True)

async def _pe_add_cat(view, interaction):
    if await _pe_check(view, interaction):
        await interaction.response.send_modal(PanelAddCategoryModal(view.panel_name))

async def _pe_remove_cat(view, interaction):
    if not await _pe_check(view, interaction):
        return
    p = db()["panels"].get(view.panel_name)
    if not p or not p["options"]:
        return await interaction.response.send_message("This panel has no categories to remove.", ephemeral=True)
    await interaction.response.send_message("Which category should go?",
                                            view=PanelRemoveCategoryView(view.panel_name, p["options"]),
                                            ephemeral=True)

async def _pe_edit_cat(view, interaction):
    if not await _pe_check(view, interaction):
        return
    p = db()["panels"].get(view.panel_name)
    if not p or not p.get("options"):
        return await interaction.response.send_message("This panel has no categories to edit yet.", ephemeral=True)
    await interaction.response.send_message("Which category should I edit?",
                                            view=PanelEditCategoryPick(view.panel_name, p["options"]), ephemeral=True)

async def _pe_remove_q(view, interaction):
    if not await _pe_check(view, interaction):
        return
    p = db()["panels"].get(view.panel_name)
    if not p or not p.get("questions"):
        return await interaction.response.send_message("This panel has no questions to remove.", ephemeral=True)
    await interaction.response.send_message("Which question should go?",
                                            view=PanelRemoveQuestionView(view.panel_name, p["questions"]),
                                            ephemeral=True)

async def _pe_add_q(view, interaction):
    if await _pe_check(view, interaction):
        await interaction.response.send_modal(PanelAddQuestionModal(view.panel_name))

def _pe_button(view, label, row, handler, style=discord.ButtonStyle.primary):
    btn = discord.ui.Button(label=label, style=style, row=row)

    async def cb(interaction):
        await handler(view, interaction)

    btn.callback = cb
    view.add_item(btn)

class PanelEditView(discord.ui.View):
    def __init__(self, panel_name, author_id):
        super().__init__(timeout=600)
        self.panel_name = panel_name
        self.author_id = author_id
        fields = [("Title", "title", 0), ("Description", "description", 0), ("Footer", "footer", 0),
                  ("Image", "image", 0), ("Colour", "color", 0), ("Hours", "hours", 1),
                  ("Line 1", "line1", 1), ("Line 2", "line2", 1), ("Line 3", "line3", 1), ("Tip", "tip", 1)]
        for label, key, row in fields:
            _pe_button(self, label, row, lambda v, i, k=key: _pe_field(v, i, k))
        _pe_button(self, "Style", 2, _pe_style, discord.ButtonStyle.secondary)
        _pe_button(self, "Add Category", 2, _pe_add_cat, discord.ButtonStyle.success)
        _pe_button(self, "Remove Category", 2, _pe_remove_cat, discord.ButtonStyle.danger)
        _pe_button(self, "Add Question", 2, _pe_add_q, discord.ButtonStyle.success)
        _pe_button(self, "Dropdown description", 2, lambda v, i: _pe_field(v, i, "dropdown"),
                   discord.ButtonStyle.secondary)
        _pe_button(self, "Edit Category", 3, _pe_edit_cat, discord.ButtonStyle.primary)
        _pe_button(self, "Remove Question", 3, _pe_remove_q, discord.ButtonStyle.danger)

def panel_edit_embed(name, p, guild=None):
    d = p.get("design", {})
    info = p.get("info", {})
    options = p.get("options", [])
    cats = "\n".join(f"``{i}`` {o['label']}" for i, o in enumerate(options, start=1)) or "None yet"
    good = [info[k] for k in ("line1", "line2", "line3") if info.get(k)]
    embed = gold(f"{sb(guild, 'sb_pencil', '✏️')} Panel editor · {name}",
                 "Every part of this panel is editable below. The posted panel updates straight away.")
    embed.add_field(name=f"{sb(guild, 'sb_sparkle', '✨')} Design",
                    value=(f"**Title:** {d.get('title') or name}\n"
                           f"**Colour:** {'#%06X' % d['color'] if d.get('color') else 'Default gold'}\n"
                           f"**Footer:** {d.get('footer') or 'None'}\n"
                           f"**Image:** {'Set' if d.get('image') else 'None'}")[:1024], inline=False)
    embed.add_field(name=f"{sb(guild, 'sb_brackets', '🧩')} Description",
                    value=(d.get("description") or "Default text")[:1024], inline=False)
    embed.add_field(name=f"{sb(guild, 'sb_channel', '📍')} Dropdown",
                    value=(f"**Shows as:** {p.get('style', 'buttons')}\n"
                           f"**Text:** {d.get('dropdown') or 'Default placeholder'}")[:1024], inline=False)
    embed.add_field(name=f"{sb(guild, 'sb_info', 'ℹ️')} Info",
                    value=(f"**Hours:** {info.get('hours') or 'None'}\n"
                           f"**Good to know:** {len(good)} line(s)"
                           + (f"\n**Tip:** {info['tip']}" if info.get("tip") else "")), inline=False)
    embed.add_field(name=f"{sb(guild, 'sb_crown', '👑')} Categories ({len(options)})", value=cats[:1024], inline=False)
    questions = p.get("questions", [])
    embed.add_field(name=f"{sb(guild, 'sb_pencil', '✏️')} Ticket questions ({len(questions)})",
                    value=("\n".join(f"``{i}`` {q['text']}" for i, q in enumerate(questions, start=1))[:1024]
                           or "None. Add one with ``panel addquestion``."), inline=False)
    embed.set_footer(text=f"Sniper · Panel editor · {name}")
    return embed

@panel.command(name="edit")
@commands.has_permissions(manage_guild=True)
async def panel_edit(ctx, panel_name: str):
    p = db()["panels"].get(panel_name)
    if not p:
        return await ctx.send("No panel with that name.")
    await ctx.send(embed=panel_edit_embed(panel_name, p, ctx.guild), view=PanelEditView(panel_name, ctx.author.id))

@panel.command(name="tutorial")
async def panel_tutorial(ctx):
    steps = [
        ("1. Create", "``panel create <name>`` makes a panel. It asks if categories show as buttons or a dropdown."),
        ("2. Add categories", "``panel addoption <name> <label> <answer>`` adds a category. The answer is posted inside each new ticket. You can add up to 20."),
        ("3. Design it", "``panel design <name>`` sets the title, colour, image, footer and description. ``panel edit <name>`` does all of this with buttons."),
        ("4. Add info", "``panel info <name>`` sets support hours and up to three Good to know lines plus a tip."),
        ("5. Questions", "``panel addquestion <name> all <question>`` asks members a question in a form before their ticket opens. Up to 5."),
        ("6. Copy blocks", "``panel copyblock <name> <number>`` adds a copy-ready answer block to a category's ticket."),
        ("7. Post it", "``panel post <name> [channel]`` posts the live panel. Members press a button to open a ticket."),
        ("8. Manage", "``panel list`` shows panels. ``panel delete <name>`` removes one. Open tickets are not affected."),
    ]
    embed = gold(f"{ce(ctx.guild, 'sn_tickets')} Panel tutorial", "Follow these steps to build a ticket panel.")
    for name, text in steps:
        embed.add_field(name=name, value=text, inline=False)
    embed.set_footer(text="Need the buttons instead? Run panel edit <name> on an existing panel.")
    await ctx.send(embed=embed)

# ---------- custom aliases ----------


async def card_file(icon, kicker, title, fields=(), accent="gold"):
    """Animated GIF card drawn in gifcards.py, rendered off the event loop so the bot stays responsive."""
    card = await asyncio.to_thread(gifcards.render_module_card, icon, kicker=kicker, title=title,
                                   fields=fields, accent=accent)
    return discord.File(card, filename=f"{icon}.gif")

# ---------- AutoMod dashboard (Discord's own AutoMod rules) ----------

AM_MODULES = {
    "words": ("Blocked Words", "Blocks every word you list. Words are separated by commas.",
              "keyword", "Sniper: blocked words"),
    "spam": ("Spam", "Blocks spam-like messages before anyone sees them.", "spam", "Sniper: spam"),
    "mentions": ("Mention Spam", "Blocks messages that mention too many people at once.",
                 "mention_spam", "Sniper: mention spam"),
    "presets": ("Harmful Content", "Blocks profanity, sexual content and slurs using Discord's presets.",
                "keyword_preset", "Sniper: harmful content"),
}

async def am_rules(guild):
    return {r.name: r for r in await guild.fetch_automod_rules()}

def am_trigger(key, value=None):
    ttype = getattr(discord.AutoModRuleTriggerType, AM_MODULES[key][2])
    if key == "words":
        return discord.AutoModTrigger(type=ttype, keyword_filter=value)
    if key == "mentions":
        return discord.AutoModTrigger(type=ttype, mention_limit=value or 5)
    if key == "presets":
        return discord.AutoModTrigger(type=ttype, presets=discord.AutoModPresets(
            profanity=True, sexual_content=True, slurs=True))
    return discord.AutoModTrigger(type=ttype)

async def am_card(guild, title, fields=(), accent="gold"):
    card = await asyncio.to_thread(gifcards.render_automod_card, guild.name, title, fields, accent)
    return discord.File(card, filename="shield.gif")

async def am_save(guild, key, value, author):
    """Creates the module's rule, or updates its words or limit when it already exists."""
    rules = await am_rules(guild)
    name = AM_MODULES[key][3]
    trigger = am_trigger(key, value)
    reason = f"AutoMod set by {author}"
    if name in rules:
        return await rules[name].edit(trigger=trigger, reason=reason)
    return await guild.create_automod_rule(
        name=name, event_type=discord.AutoModRuleEventType.message_send, trigger=trigger,
        actions=[discord.AutoModRuleAction(custom_message="Blocked by AutoMod.")],
        enabled=True, reason=reason)

def am_state(rules, key):
    rule = rules.get(AM_MODULES[key][3])
    if rule is None:
        return "Not set up"
    return "On" if rule.enabled else "Off"

def am_embed(guild, rules, module=None):
    icon = sb(guild, "sb_shield", "🛡️")
    if module is None:
        embed = gold(f"{icon} AutoMod", "Pick a module from the menu to turn it on, change its settings or remove it.")
        for key, (label, desc, _, _) in AM_MODULES.items():
            state = am_state(rules, key)
            mark = {"On": "🟢", "Off": "⚫"}.get(state, "◻️")
            embed.add_field(name=f"{mark} {label}", value=f"**{state}**\n{desc}", inline=False)
    else:
        label, desc, _, name = AM_MODULES[module]
        rule = rules.get(name)
        embed = gold(f"{icon} {label}", f"**Status:** {am_state(rules, module)}\n\n{desc}")
        if rule and module == "words":
            words = ", ".join(rule.trigger.keyword_filter or []) or "None yet"
            embed.add_field(name="Blocked words", value=words[:1024], inline=False)
        if rule and module == "mentions":
            embed.add_field(name="Mention limit", value=str(rule.trigger.mention_limit), inline=False)
    embed.set_footer(text="Changes apply right away")
    return embed

class AMWordsModal(discord.ui.Modal, title="Blocked words"):
    def __init__(self, guild, current):
        super().__init__()
        self.guild = guild
        self.box = discord.ui.TextInput(label="Words, separated by commas", style=discord.TextStyle.paragraph,
                                        default=current[:4000] or None, required=False, max_length=4000)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        words = [w.strip() for w in self.box.value.split(",") if w.strip()][:1000]
        if not words:
            return await interaction.response.send_message("Add at least one word.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            await am_save(self.guild, "words", words, interaction.user)
        except discord.HTTPException as e:
            return await interaction.followup.send(f"Discord refused: {e.text[:200]}", ephemeral=True)
        await interaction.followup.send(file=await am_card(self.guild, "Blocked words saved",
                                                           [("Words", len(words))]), ephemeral=True)

class AMLimitModal(discord.ui.Modal, title="Mention limit"):
    def __init__(self, guild, current):
        super().__init__()
        self.guild = guild
        self.box = discord.ui.TextInput(label="Most mentions allowed in one message (1-50)", default=str(current),
                                        max_length=2)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            limit = int(self.box.value.strip())
        except ValueError:
            limit = 0
        if not 1 <= limit <= 50:
            return await interaction.response.send_message("Use a number from 1 to 50.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            await am_save(self.guild, "mentions", limit, interaction.user)
        except discord.HTTPException as e:
            return await interaction.followup.send(f"Discord refused: {e.text[:200]}", ephemeral=True)
        await interaction.followup.send(file=await am_card(self.guild, "Mention limit saved",
                                                           [("Limit", limit)]), ephemeral=True)

class AutoModView(discord.ui.View):
    def __init__(self, guild, author_id, module=None, rules=None):
        super().__init__(timeout=600)
        self.guild = guild
        self.author_id = author_id
        self.module = module
        self.rules = rules or {}
        self.build()

    def build(self):
        self.clear_items()
        options = [discord.SelectOption(label=label, value=key, description=am_state(self.rules, key),
                                        default=(key == self.module))
                   for key, (label, _, _, _) in AM_MODULES.items()]
        pick = discord.ui.Select(placeholder="Pick a module", options=options, row=0)
        pick.callback = self.on_pick
        self.add_item(pick)
        if self.module is None:
            return
        rule = self.rules.get(AM_MODULES[self.module][3])
        if rule is None:
            button = discord.ui.Button(label="Set up", style=discord.ButtonStyle.success, row=1)
            button.callback = self.setup
            self.add_item(button)
            return
        toggle = discord.ui.Button(label="Turn off" if rule.enabled else "Turn on",
                                   style=discord.ButtonStyle.danger if rule.enabled else discord.ButtonStyle.success,
                                   row=1)
        toggle.callback = self.toggle
        self.add_item(toggle)
        if self.module in ("words", "mentions"):
            edit = discord.ui.Button(label="Edit words" if self.module == "words" else "Change limit",
                                     style=discord.ButtonStyle.primary, row=1)
            edit.callback = self.edit
            self.add_item(edit)
        remove = discord.ui.Button(label="Remove", style=discord.ButtonStyle.danger, row=1)
        remove.callback = self.remove
        self.add_item(remove)

    async def _check(self, interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the person who ran this command can use this menu.", ephemeral=True)
            return False
        if not is_staff(interaction.user):
            await interaction.response.send_message("You need Manage Server to change AutoMod.", ephemeral=True)
            return False
        return True

    async def _show(self, interaction, title=None, accent="gold"):
        rules = await am_rules(self.guild)
        view = AutoModView(self.guild, self.author_id, self.module, rules)
        await interaction.edit_original_response(embed=am_embed(self.guild, rules, self.module), view=view)
        if title:
            state = am_state(rules, self.module)
            card = await am_card(self.guild, title, [(AM_MODULES[self.module][0], state)], accent)
            await interaction.followup.send(file=card, ephemeral=True)

    async def on_pick(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        await interaction.response.defer()
        key = interaction.data["values"][0]
        rules = await am_rules(self.guild)
        view = AutoModView(self.guild, self.author_id, key, rules)
        await interaction.edit_original_response(embed=am_embed(self.guild, rules, key), view=view)

    async def setup(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        if self.module == "words":
            return await interaction.response.send_modal(AMWordsModal(self.guild, ""))
        if self.module == "mentions":
            return await interaction.response.send_modal(AMLimitModal(self.guild, 5))
        await interaction.response.defer()
        try:
            await am_save(self.guild, self.module, None, interaction.user)
        except discord.HTTPException as e:
            return await interaction.followup.send(f"Discord refused: {e.text[:200]}", ephemeral=True)
        await self._show(interaction, "Module set up", "green")

    async def toggle(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        await interaction.response.defer()
        rules = await am_rules(self.guild)
        rule = rules.get(AM_MODULES[self.module][3])
        if rule:
            await rule.edit(enabled=not rule.enabled, reason=f"AutoMod toggled by {interaction.user}")
            turned_on = not rule.enabled
            await self._show(interaction, "Rule turned on" if turned_on else "Rule turned off",
                             "green" if turned_on else "red")
            return
        await self._show(interaction)

    async def edit(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        rule = self.rules.get(AM_MODULES[self.module][3])
        if rule is None:
            return await interaction.response.send_message("Set this module up first.", ephemeral=True)
        if self.module == "words":
            current = ", ".join(rule.trigger.keyword_filter or [])
            return await interaction.response.send_modal(AMWordsModal(self.guild, current))
        return await interaction.response.send_modal(AMLimitModal(self.guild, rule.trigger.mention_limit or 5))

    async def remove(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        await interaction.response.defer()
        rules = await am_rules(self.guild)
        rule = rules.get(AM_MODULES[self.module][3])
        if rule:
            await rule.delete(reason=f"AutoMod removed by {interaction.user}")
        await self._show(interaction, "Module removed", "red")

@bot.hybrid_group(name="automod", invoke_without_command=True)
@commands.has_permissions(manage_guild=True)
async def automod_group(ctx):
    """Opens the AutoMod dashboard."""
    rules = await am_rules(ctx.guild)
    active = sum(1 for key in AM_MODULES if am_state(rules, key) == "On")
    header = await card_file("shield", f"{ctx.guild.name} · AutoMod", "AutoMod",
                             [("Active modules", f"{active} of {len(AM_MODULES)}")])
    await ctx.send(file=header, embed=am_embed(ctx.guild, rules, None),
                   view=AutoModView(ctx.guild, ctx.author.id, None, rules))

@automod_group.command(name="keyword")
@commands.has_permissions(manage_guild=True)
async def automod_keyword(ctx, *, words: str):
    items = [w.strip() for w in words.split(",") if w.strip()][:1000]
    if not items:
        return await ctx.send("Give me words separated by commas, e.g. ``automod keyword word1, word2``.")
    await am_save(ctx.guild, "words", items, ctx.author)
    await ctx.send(file=await am_card(ctx.guild, "Blocked words saved", [("Words", len(items))]))

@automod_group.command(name="spam")
@commands.has_permissions(manage_guild=True)
async def automod_spam(ctx):
    await am_save(ctx.guild, "spam", None, ctx.author)
    await ctx.send(file=await am_card(ctx.guild, "Spam rule saved", [("Module", "Spam")]))

@automod_group.command(name="mentions")
@commands.has_permissions(manage_guild=True)
async def automod_mentions(ctx, limit: commands.Range[int, 1, 50] = 5):
    await am_save(ctx.guild, "mentions", limit, ctx.author)
    await ctx.send(file=await am_card(ctx.guild, "Mention rule saved", [("Limit", limit)]))

@automod_group.command(name="list")
@commands.has_permissions(manage_guild=True)
async def automod_list(ctx):
    rules = await am_rules(ctx.guild)
    lines = [f"{'🟢' if r.enabled else '⚫'} **{r.name}**" for r in rules.values()] or ["No AutoMod rules yet."]
    await ctx.send(embed=gold("AutoMod rules", "\n".join(lines)))

# ---------- Logs: one channel per category ----------

LOG_CATEGORIES = {
    "messages": ("Messages", "Edited and deleted messages"),
    "invites": ("Invites", "Invites created and deleted"),
    "members": ("Members", "Joins, leaves, bans, nicknames and roles"),
    "channels": ("Channels", "Channels created and deleted"),
    "roles": ("Roles", "Roles created and deleted"),
    "voice": ("Voice", "Voice channels joined, left and moved"),
    "commands": ("Commands", "Every command someone runs"),
}

def logs_cfg(data):
    cfg = data.setdefault("logs", {})
    channels = cfg.setdefault("channels", {})
    on = cfg.setdefault("on", {})
    old = cfg.get("channel")  # set by the earlier single-channel setup
    for key in LOG_CATEGORIES:
        if old:
            channels.setdefault(key, old)
        on.setdefault(key, True)
    cfg.setdefault("style", "gif")  # "embed" = words only, "gif" = embed + GIF card
    return cfg

async def log_event(guild, category, title, fields=None):
    cfg = logs_cfg(db())
    channel_id = cfg["channels"].get(category)
    if not channel_id or not cfg["on"].get(category):
        return
    channel = guild.get_channel(channel_id)
    if channel is None:
        return
    label = LOG_CATEGORIES[category][0]
    try:
        embed = gold(title)
        for name, value in fields or []:
            embed.add_field(name=name, value=str(value)[:1024] or "-", inline=False)
        embed.set_footer(text=f"{label} log")
        if cfg.get("style") == "embed":
            await channel.send(embed=embed, classic=True, allowed_mentions=discord.AllowedMentions.none())
        else:
            card = discord.File(await asyncio.to_thread(gifcards.render_log_card, category, guild.name, label,
                                                        title, fields or []), filename="log.gif")
            embed.set_image(url="attachment://log.gif")
            await channel.send(embed=embed, file=card, classic=True, allowed_mentions=discord.AllowedMentions.none())
    except Exception as e:
        print(f"Log failed: {e}")

def logs_embed(guild):
    cfg = logs_cfg(db())
    embed = gold(f"{sb(guild, 'sb_clipboard', '📋')} Logs",
                 "Each category posts to its own channel. Turn categories on or off with the first menu, "
                 "then pick one in the second menu to set its channel.")
    for key, (label, desc) in LOG_CATEGORIES.items():
        mark = "🟢" if cfg["on"].get(key) else "⚫"
        where = f"<#{cfg['channels'][key]}>" if cfg["channels"].get(key) else "No channel set"
        embed.add_field(name=f"{mark} {label}", value=f"{where}\n{desc}", inline=False)
    embed.add_field(name="Log style", value="Embed + GIF" if cfg.get("style") != "embed" else "Embed only",
                    inline=False)
    return embed

class LogsView(discord.ui.View):
    def __init__(self, guild, author_id, focus=None):
        super().__init__(timeout=600)
        self.guild = guild
        self.author_id = author_id
        self.focus = focus
        cfg = logs_cfg(db())
        on_options = [discord.SelectOption(label=label, value=key, description=desc[:100],
                                           default=bool(cfg["on"].get(key)))
                      for key, (label, desc) in LOG_CATEGORIES.items()]
        self.categories = discord.ui.Select(placeholder="Turn categories on or off", options=on_options,
                                            min_values=0, max_values=len(on_options), row=0)
        self.categories.callback = self.on_categories
        self.add_item(self.categories)
        focus_options = [discord.SelectOption(label=label, value=key, default=(key == focus))
                         for key, (label, _) in LOG_CATEGORIES.items()]
        pick = discord.ui.Select(placeholder="Pick a category to set its channel", options=focus_options, row=1)
        pick.callback = self.on_focus
        self.add_item(pick)
        style = discord.ui.Select(placeholder="Log style", row=3, options=[
            discord.SelectOption(label="Embed only", value="embed", description="Logs as words in an embed",
                                 default=cfg.get("style") == "embed"),
            discord.SelectOption(label="Embed + GIF", value="gif", description="Embed with a GIF card",
                                 default=cfg.get("style") != "embed")])
        style.callback = self.on_style
        self.add_item(style)
        if focus:
            self.channel = discord.ui.ChannelSelect(placeholder=f"Channel for {LOG_CATEGORIES[focus][0]}",
                                                    channel_types=[discord.ChannelType.text], row=2)
            self.channel.callback = self.on_channel
            self.add_item(self.channel)

    async def _check(self, interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the person who ran this command can use this menu.", ephemeral=True)
            return False
        if not is_staff(interaction.user):
            await interaction.response.send_message("You need Manage Server to change logs.", ephemeral=True)
            return False
        return True

    async def _redraw(self, interaction, focus):
        await interaction.response.edit_message(embed=logs_embed(self.guild),
                                                view=LogsView(self.guild, self.author_id, focus))

    async def on_categories(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        data = db()
        cfg = logs_cfg(data)
        chosen = set(self.categories.values)
        for key in LOG_CATEGORIES:
            cfg["on"][key] = key in chosen
        save(data)
        await self._redraw(interaction, self.focus)

    async def on_style(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        data = db()
        logs_cfg(data)["style"] = interaction.data["values"][0]
        save(data)
        await self._redraw(interaction, self.focus)

    async def on_focus(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        await self._redraw(interaction, interaction.data["values"][0])

    async def on_channel(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        data = db()
        logs_cfg(data)["channels"][self.focus] = self.channel.values[0].id
        save(data)
        await self._redraw(interaction, self.focus)

@bot.hybrid_group(name="logs", invoke_without_command=True)
@commands.has_permissions(manage_guild=True)
async def logs_group(ctx):
    """Opens the logs menu."""
    cfg = logs_cfg(db())
    on = sum(1 for key in LOG_CATEGORIES if cfg["on"].get(key))
    header = await card_file("clipboard", f"{ctx.guild.name} · Logs", "Logs",
                             [("Categories on", f"{on} of {len(LOG_CATEGORIES)}")])
    await ctx.send(file=header, embed=logs_embed(ctx.guild), view=LogsView(ctx.guild, ctx.author.id))

@logs_group.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def logs_setup(ctx, channel: discord.TextChannel):
    """Sends every log category to one channel. Use the logs menu to split them up."""
    data = db()
    cfg = logs_cfg(data)
    for key in LOG_CATEGORIES:
        cfg["channels"][key] = channel.id
    save(data)
    await ctx.send(file=await card_file("clipboard", f"{ctx.guild.name} · Logs", "Logs set up",
                                        [("Channel", f"#{channel.name}")], "green"))

@bot.listen("on_message_edit")
async def log_message_edit(before, after):
    if after.guild is None or after.author.bot or before.content == after.content:
        return
    await log_event(after.guild, "messages", "Message edited", [
        ("Before", before.content or "*empty*"), ("After", after.content or "*empty*"),
        ("Author", f"{after.author} · {after.author.mention}"), ("Channel", after.channel.mention)])

@bot.listen("on_message_delete")
async def log_message_delete(message):
    if message.guild is None or message.author.bot:
        return
    content = message.content or ("*attachment only*" if message.attachments else "*no text*")
    await log_event(message.guild, "messages", "Message deleted", [
        ("Message", content), ("Author", f"{message.author} · {message.author.mention}"),
        ("Channel", message.channel.mention)])

@bot.listen("on_invite_create")
async def log_invite_create(invite):
    await log_event(invite.guild, "invites", "Invite created", [
        ("Code", f"discord.gg/{invite.code}"),
        ("Created by", str(invite.inviter) if invite.inviter else "Unknown"),
        ("Channel", invite.channel.mention if invite.channel else "-"),
        ("Max uses", invite.max_uses or "Unlimited"),
        ("Expires", f"{invite.max_age // 3600} hour(s)" if invite.max_age else "Never")])

@bot.listen("on_invite_delete")
async def log_invite_delete(invite):
    await log_event(invite.guild, "invites", "Invite deleted", [
        ("Code", f"discord.gg/{invite.code}"),
        ("Channel", invite.channel.mention if invite.channel else "-")])

@bot.listen("on_member_join")
async def log_member_join(member):
    await log_event(member.guild, "members", "Member joined", [
        ("Member", f"{member.mention} · {member}"),
        ("Account created", discord.utils.format_dt(member.created_at, "R")),
        ("Member count", member.guild.member_count)])

@bot.listen("on_member_remove")
async def log_member_remove(member):
    roles = [r.mention for r in member.roles if not r.is_default()]
    await log_event(member.guild, "members", "Member left", [
        ("Member", f"{member} ({member.id})"), ("Roles", " ".join(roles) or "None")])

@bot.listen("on_member_ban")
async def log_member_ban(guild, user):
    await log_event(guild, "members", "Member banned", [("Member", f"{user} ({user.id})")])

@bot.listen("on_member_unban")
async def log_member_unban(guild, user):
    await log_event(guild, "members", "Member unbanned", [("Member", f"{user} ({user.id})")])

@bot.listen("on_member_update")
async def log_member_update(before, after):
    if before.nick != after.nick:
        await log_event(after.guild, "members", "Nickname changed", [
            ("Member", after.mention), ("Before", before.nick or before.name), ("After", after.nick or after.name)])
    added = [r.mention for r in set(after.roles) - set(before.roles) if not r.is_default()]
    removed = [r.mention for r in set(before.roles) - set(after.roles) if not r.is_default()]
    if added or removed:
        await log_event(after.guild, "members", "Roles updated", [
            ("Member", after.mention), ("Added", " ".join(added) or "None"),
            ("Removed", " ".join(removed) or "None")])

@bot.listen("on_guild_channel_create")
async def log_channel_create(channel):
    await log_event(channel.guild, "channels", "Channel created", [("Channel", f"#{channel.name}")])

@bot.listen("on_guild_channel_delete")
async def log_channel_delete(channel):
    await log_event(channel.guild, "channels", "Channel deleted", [("Channel", f"#{channel.name}")])

@bot.listen("on_guild_role_create")
async def log_role_create(role):
    await log_event(role.guild, "roles", "Role created", [("Role", role.name)])

@bot.listen("on_guild_role_delete")
async def log_role_delete(role):
    await log_event(role.guild, "roles", "Role deleted", [("Role", role.name)])

@bot.listen("on_voice_state_update")
async def log_voice(member, before, after):
    if member.bot or before.channel == after.channel:
        return
    if before.channel is None and after.channel is not None:
        title, where = "Joined voice", after.channel
    elif before.channel is not None and after.channel is None:
        title, where = "Left voice", before.channel
    else:
        title, where = "Moved voice", after.channel
    await log_event(member.guild, "voice", title, [("Member", member.mention), ("Channel", where.name)])

@bot.listen("on_command")
async def log_prefix_command(ctx):
    if ctx.guild is None:
        return
    await log_event(ctx.guild, "commands", f"Command used: {ctx.command.qualified_name}", [
        ("User", f"{ctx.author} · {ctx.author.mention}"), ("Channel", ctx.channel.mention),
        ("Command", ctx.message.content[:120])])

@bot.listen("on_app_command_completion")
async def log_slash_command(interaction, command):
    if interaction.guild is None:
        return
    channel = interaction.channel.mention if interaction.channel else "-"
    await log_event(interaction.guild, "commands", f"Command used: /{command.qualified_name}", [
        ("User", f"{interaction.user} · {interaction.user.mention}"), ("Channel", channel)])

# ---------- every embed drawn as a container with thin separators ----------

def _embed_blocks(embed):
    blocks = []
    head = []
    if embed.author and embed.author.name:
        head.append(discord.ui.TextDisplay(f"-# {embed.author.name}"))
    if embed.title:
        head.append(discord.ui.TextDisplay(f"## {embed.title}"))
    if embed.description:
        head.append(discord.ui.TextDisplay(embed.description))
    if head:
        if embed.thumbnail and embed.thumbnail.url:
            blocks.append([discord.ui.Section(*head[:3], accessory=discord.ui.Thumbnail(embed.thumbnail.url))])
        else:
            blocks.append(head)
    if embed.image and embed.image.url:
        blocks.append([discord.ui.MediaGallery(discord.MediaGalleryItem(media=embed.image.url))])
    for f in embed.fields:
        text = f"**{f.name}**\n{f.value}" if f.name else f.value
        blocks.append([discord.ui.TextDisplay(text)])
    if embed.footer and embed.footer.text:
        blocks.append([discord.ui.TextDisplay(f"-# {embed.footer.text}")])
    return blocks

def _embed_to_view(embed, content=None, view=None):
    blocks = _embed_blocks(embed)
    if content:
        blocks.insert(0, [discord.ui.TextDisplay(content)])
    items = []
    for block in blocks:
        if items:
            items.append(discord.ui.Separator())
        items.extend(block)
    if view is not None and view.children:
        clones = [_clone_item(c) for c in view.children]
        if any(c is None for c in clones):
            raise ValueError("unsupported component")
        items.append(discord.ui.Separator())
        plain = [c for c in clones if isinstance(c, discord.ui.Button)]
        for i in range(0, len(plain), 5):
            items.append(discord.ui.ActionRow(*plain[i:i + 5]))
        for c in clones:
            if isinstance(c, discord.ui.Select):
                items.append(discord.ui.ActionRow(c))
    if not items:
        raise ValueError("nothing to draw")
    layout = discord.ui.LayoutView(timeout=None)
    if embed.colour is not None:
        layout.add_item(discord.ui.Container(*items, accent_colour=discord.Colour(embed.colour.value)))
    else:
        layout.add_item(discord.ui.Container(*items))
    return layout

def _clone_item(b):
    """Copies a button or dropdown so it can sit in the new layout. Returns None for anything else."""
    if isinstance(b, discord.ui.Button):
        return _clone_button(b)
    if isinstance(b, discord.ui.Select):
        n = discord.ui.Select(placeholder=b.placeholder, min_values=b.min_values, max_values=b.max_values,
                              options=list(b.options), disabled=b.disabled, custom_id=b.custom_id)
        n.callback = b.callback
        return n
    return None

def _clone_button(b):
    n = discord.ui.Button(label=b.label, style=b.style, custom_id=b.custom_id, url=b.url,
                          disabled=b.disabled, emoji=b.emoji)
    n.callback = b.callback
    return n

def _layout_kwargs(kwargs):
    embed = kwargs.get("embed")
    if not isinstance(embed, discord.Embed):
        return kwargs
    view = kwargs.get("view")
    if not isinstance(view, discord.ui.View):
        view = None  # discord.py passes its MISSING sentinel when no view is given
    content = kwargs.get("content")
    if not isinstance(content, str):
        content = None
    try:
        new_view = _embed_to_view(embed, content, view)
    except Exception as e:
        print(f"Embed layout fallback: {e}")
        return kwargs
    out = dict(kwargs)
    out.pop("content", None)
    out["embed"] = None
    out["view"] = new_view
    return out

def _strip_colour(kwargs):
    """Embeds go out with no colour. Every embed the bot sends passes through here."""
    embed = kwargs.get("embed")
    if isinstance(embed, discord.Embed):
        embed.colour = None
    embeds = kwargs.get("embeds")
    if isinstance(embeds, (list, tuple)):
        for e in embeds:
            if isinstance(e, discord.Embed):
                e.colour = None

def _patch_send(cls, name):
    original = getattr(cls, name)

    async def wrapper(self, *args, **kwargs):
        _strip_colour(kwargs)
        kwargs.pop("classic", None)  # every embed is drawn as a layout, so no gray bar is left
        return await original(self, *args, **_layout_kwargs(kwargs))

    setattr(cls, name, wrapper)

for _cls, _name in ((discord.abc.Messageable, "send"), (discord.InteractionResponse, "send_message"),
                    (discord.InteractionResponse, "edit_message"), (discord.Message, "edit"),
                    (discord.InteractionMessage, "edit"), (discord.Webhook, "send"),
                    (discord.WebhookMessage, "edit")):
    try:
        _patch_send(_cls, _name)
    except AttributeError as e:
        print(f"Could not patch {_cls.__name__}.{_name}: {e}")

# No coloured bar on any box the bot builds: containers ignore accent colours everywhere.
_container_init = discord.ui.Container.__init__

def _container_no_accent(self, *children, **kwargs):
    kwargs.pop("accent_colour", None)
    kwargs.pop("accent_color", None)
    _container_init(self, *children, **kwargs)

discord.ui.Container.__init__ = _container_no_accent

import extras
import features
import sniper_extras2
import auralius_bridge
import leveling
bot.run(TOKEN)
