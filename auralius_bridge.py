"""Bridge between the running bot and the dashboard process.

Runs a small FastAPI app on 127.0.0.1:8765 inside the bot's event loop.
Every write goes through the bot's db()/save(), so no file races.

Load from main.py:
    import auralius_bridge
"""
import os
import secrets
import sys
import time

import discord
from aiohttp import web

M = sys.modules["__main__"]
bot = M.bot
db, save = M.db, M.save

BRIDGE_HOST = os.environ.get("BRIDGE_HOST", "127.0.0.1")
BRIDGE_PORT = int(os.environ.get("BRIDGE_PORT", "8765"))


def _token(data):
    meta = data.setdefault("meta", {})
    tok = meta.get("bridge_token")
    if not tok:
        tok = secrets.token_urlsafe(32)
        meta["bridge_token"] = tok
        save(data)
        print(f"[bridge] generated BRIDGE_TOKEN={tok} — put this in dashboard .env")
    return tok


def _guild_list():
    return {
        str(g.id): {
            "id": str(g.id),
            "name": g.name,
            "icon": str(g.icon.url) if g.icon else None,
            "owner_id": str(g.owner_id),
            "top_role_id": str(g.me.top_role.id) if g.me else None,
            "member_count": g.member_count,
        }
        for g in bot.guilds
    }


def _refresh_guilds():
    data = db()
    data.setdefault("meta", {})["guilds"] = _guild_list()
    save(data)


routes = web.RouteTableDef()


@web.middleware
async def _auth(request, handler):
    data = db()
    if request.headers.get("X-Bridge-Token") != _token(data):
        return web.json_response({"error": "bad token"}, status=401)
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Exception as e:
        print(f"[bridge] error {request.method} {request.path}: {e!r}")
        return web.json_response({"error": str(e)}, status=500)


@routes.get("/health")
async def health(request):
    return web.json_response({
        "ok": True,
        "user": str(bot.user) if bot.user else None,
        "guilds": len(bot.guilds),
    })


@routes.get("/guilds")
async def guilds(request):
    data = db()
    if "guilds" not in data.setdefault("meta", {}):
        data["meta"]["guilds"] = _guild_list()
        save(data)
    return web.json_response(data["meta"]["guilds"])


@routes.get("/guilds/{gid}/roles")
async def roles(request):
    g = bot.get_guild(int(request.match_info["gid"]))
    if not g:
        return web.json_response({"error": "guild not found"}, status=404)
    return web.json_response([
        {"id": str(r.id), "name": r.name, "color": r.color.value,
         "position": r.position, "managed": r.managed,
         "above_bot": g.me.top_role <= r if g.me else False}
        for r in g.roles if not r.is_default()
    ])


@routes.get("/guilds/{gid}/channels")
async def channels(request):
    g = bot.get_guild(int(request.match_info["gid"]))
    if not g:
        return web.json_response({"error": "guild not found"}, status=404)
    return web.json_response([
        {"id": str(c.id), "name": c.name, "type": str(c.type)}
        for c in g.channels if isinstance(c, (discord.TextChannel, discord.VoiceChannel))
    ])


@routes.get("/guilds/{gid}/members/{uid}")
async def member(request):
    g = bot.get_guild(int(request.match_info["gid"]))
    if not g:
        return web.json_response({"error": "guild not found"}, status=404)
    m = g.get_member(int(request.match_info["uid"]))
    if not m:
        return web.json_response({"error": "member not found"}, status=404)
    return web.json_response({
        "id": str(m.id), "name": m.display_name,
        "avatar": str(m.display_avatar.url),
        "roles": [str(r.id) for r in m.roles if not r.is_default()],
    })


@routes.get("/guilds/{gid}/data/{section}")
async def get_section(request):
    data = db()
    gid, section = request.match_info["gid"], request.match_info["section"]
    return web.json_response(data.get(section, {}).get(gid, {}))


@routes.put("/guilds/{gid}/data/{section}")
async def put_section(request):
    data = db()
    gid, section = request.match_info["gid"], request.match_info["section"]
    payload = await request.json()
    actor = request.headers.get("X-Actor-Id", "system")
    old = data.setdefault(section, {}).get(gid, {})
    data[section][gid] = payload
    _audit(data, gid, actor, section, old, payload)
    save(data)
    return web.json_response({"ok": True})


def _audit(data, gid, actor, field, old, new):
    log = data.setdefault("audit", [])
    log.append({"ts": int(time.time()), "guild": gid, "actor": actor,
                "field": field, "old": old, "new": new})
    del log[:-5000]


@routes.get("/audit/{gid}")
async def audit(request):
    data = db()
    gid = request.match_info["gid"]
    return web.json_response([a for a in data.get("audit", []) if a["guild"] == gid][-200:])


@routes.post("/announce")
async def announce(request):
    body = await request.json()
    g = bot.get_guild(int(body["guild"]))
    if not g:
        return web.json_response({"error": "guild not found"}, status=404)
    ch = g.get_channel(int(body["channel"]))
    if not ch:
        return web.json_response({"error": "channel not found"}, status=404)
    embed = discord.Embed(**body["embed"]) if body.get("embed") else None
    await ch.send(content=body.get("content") or None, embed=embed)
    return web.json_response({"ok": True})


@routes.post("/guilds/{gid}/apply_rewards/{uid}")
async def apply_rewards(request):
    import leveling
    g = bot.get_guild(int(request.match_info["gid"]))
    m = g.get_member(int(request.match_info["uid"])) if g else None
    if not g or not m:
        return web.json_response({"error": "not found"}, status=404)
    data = db()
    c = leveling.cfg(data, g.id)
    xp = c["users"].get(str(m.id), {"xp": 0})["xp"]
    await leveling.apply_rewards(g, m, c, leveling.level_of(xp))
    return web.json_response({"ok": True})


@bot.listen("on_ready")
async def _bridge_start():
    data = db()
    _token(data)
    _refresh_guilds()
    if getattr(bot, "_bridge_runner", None) is not None:
        return
    app = web.Application(middlewares=[_auth])
    app.add_routes(routes)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, BRIDGE_HOST, BRIDGE_PORT)
    await site.start()
    bot._bridge_runner = runner
    print(f"[bridge] listening on http://{BRIDGE_HOST}:{BRIDGE_PORT}")


@bot.listen("on_guild_join")
async def _bridge_join(guild):
    _refresh_guilds()


@bot.listen("on_guild_remove")
async def _bridge_leave(guild):
    _refresh_guilds()