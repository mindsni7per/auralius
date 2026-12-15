"""Auralius Dashboard — FastAPI, single file, no build step.

Reads the bot's JSON through auralius_bridge on 127.0.0.1:8765.
Every write goes through the bridge, so the bot's save() is the only writer.
"""
import json
import os
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

def _load_dotenv(path):
    """Load KEY=VALUE lines from a .env file into os.environ. Real environment variables win."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

REQUIRED_ENV = [
    "DISCORD_BOT_TOKEN", "DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET",
    "OAUTH_REDIRECT_URI", "SESSION_SECRET", "BRIDGE_TOKEN",
]
_missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
if _missing:
    raise SystemExit(
        "Dashboard cannot start. Missing environment variables: "
        + ", ".join(_missing)
        + ". Set them in the server's startup/environment settings and restart."
    )

BOT_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
CLIENT_ID = os.environ["DISCORD_CLIENT_ID"]
CLIENT_SECRET = os.environ["DISCORD_CLIENT_SECRET"]
REDIRECT_URI = os.environ["OAUTH_REDIRECT_URI"]
SESSION_SECRET = os.environ["SESSION_SECRET"]
OWNER_ID = os.environ.get("OWNER_ID", "")
BRIDGE = os.environ.get("BRIDGE_URL", "http://127.0.0.1:8765")
BRIDGE_TOKEN = os.environ["BRIDGE_TOKEN"]

OAUTH = "https://discord.com/api/oauth2/authorize?" + urlencode({
    "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
    "response_type": "code", "scope": "identify guilds",
})
API = "https://discord.com/api/v10"

app = FastAPI()
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET, same_site="lax", https_only=False)
app.mount("/static", StaticFiles(directory="static"), name="static")
t = Jinja2Templates(directory="templates")

_bridge = httpx.AsyncClient(base_url=BRIDGE, headers={"X-Bridge-Token": BRIDGE_TOKEN}, timeout=10)


async def _get(path, **kw):
    r = await _bridge.get(path, **kw)
    if r.status_code == 404:
        raise HTTPException(404, r.text)
    r.raise_for_status()
    return r.json()


async def _put(path, body, actor):
    r = await _bridge.put(path, json=body, headers={"X-Actor-Id": actor})
    r.raise_for_status()
    return r.json()


async def _post(path, body, actor):
    r = await _bridge.post(path, json=body, headers={"X-Actor-Id": actor})
    r.raise_for_status()
    return r.json()


def _me(request):
    u = request.session.get("user")
    if not u:
        raise HTTPException(401, "login required")
    return u


def _admin_guilds(request, guilds):
    mine = {int(g["id"]) for g in request.session.get("guilds", [])
            if (int(g.get("permissions", "0")) & 0x8)}
    return {gid: g for gid, g in guilds.items() if int(gid) in mine}


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    user = request.session.get("user")
    return t.TemplateResponse(request, "index.html", {"user": user, "login": OAUTH})


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _page(request, name, **extra):
    return t.TemplateResponse(request, name, {"user": request.session.get("user"), "login": OAUTH, **extra})


@app.get("/commands", response_class=HTMLResponse)
async def commands_page(request: Request):
    with open(os.path.join(BASE_DIR, "static", "commands.json"), encoding="utf-8") as f:
        cats = json.load(f)
    return _page(request, "commands.html", active="commands", cats=cats)


@app.get("/privacy", response_class=HTMLResponse)
async def privacy_page(request: Request):
    return _page(request, "privacy.html", active="privacy")


@app.get("/terms", response_class=HTMLResponse)
async def terms_page(request: Request):
    return _page(request, "terms.html", active="terms")


@app.get("/login")
async def login():
    return RedirectResponse(OAUTH)


@app.get("/callback")
async def callback(request: Request, code: str):
    async with httpx.AsyncClient() as c:
        r = await c.post(f"{API}/oauth2/token", data={
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
        }, headers={"Content-Type": "application/x-www-form-urlencoded"})
        r.raise_for_status()
        tok = r.json()
        me = (await c.get(f"{API}/users/@me",
                          headers={"Authorization": f"Bearer {tok['access_token']}"})).json()
        gs = (await c.get(f"{API}/users/@me/guilds",
                          headers={"Authorization": f"Bearer {tok['access_token']}"})).json()
    request.session["user"] = {
        "id": me["id"], "name": me.get("global_name") or me["username"], "avatar": me["avatar"],
    }
    request.session["guilds"] = [
        {"id": g["id"], "name": g["name"], "permissions": g["permissions"]} for g in gs
    ]
    return RedirectResponse("/")


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/")


@app.get("/api/servers")
async def api_servers(request: Request):
    _me(request)
    bot_guilds = await _get("/guilds")
    return list(_admin_guilds(request, bot_guilds).values())


@app.get("/api/guilds/{gid}/audit")
async def api_audit(request: Request, gid: str):
    _me(request)
    return await _get(f"/audit/{gid}")


@app.get("/api/guilds/{gid}/export")
async def api_export(request: Request, gid: str):
    _me(request)
    levels = await _get(f"/guilds/{gid}/data/levels")
    return StreamingResponse(iter([json.dumps(levels, indent=2).encode()]),
                             media_type="application/json",
                             headers={"Content-Disposition": f'attachment; filename="{gid}-levels.json"'})


@app.get("/api/guilds/{gid}/{section}")
async def api_get(request: Request, gid: str, section: str):
    _me(request)
    g = (await _get("/guilds")).get(gid)
    if not g or gid not in {str(x) for x in _admin_guilds(request, {int(g["id"]): g})}:
        raise HTTPException(403, "not an admin of that server")
    if section in ("roles", "channels"):
        return await _get(f"/guilds/{gid}/{section}")
    return await _get(f"/guilds/{gid}/data/{section}")


@app.put("/api/guilds/{gid}/{section}")
async def api_put(request: Request, gid: str, section: str):
    me = _me(request)
    g = (await _get("/guilds")).get(gid)
    if not g or gid not in {str(x) for x in _admin_guilds(request, {int(g["id"]): g})}:
        raise HTTPException(403, "not an admin of that server")
    body = await request.json()
    if body.get("channel"):
        ids = {c["id"] for c in await _get(f"/guilds/{gid}/channels")}
        if str(body["channel"]) not in ids:
            raise HTTPException(400, "channel not in guild")
    if body.get("log_channel"):
        ids = {c["id"] for c in await _get(f"/guilds/{gid}/channels")}
        if str(body["log_channel"]) not in ids:
            raise HTTPException(400, "log_channel not in guild")
    if body.get("rewards"):
        ids = {r["id"] for r in await _get(f"/guilds/{gid}/roles")}
        for v in body["rewards"].values():
            if str(v) not in ids:
                raise HTTPException(400, "reward role not in guild")
    return await _put(f"/guilds/{gid}/data/{section}", body, me["id"])


@app.post("/api/guilds/{gid}/apply_rewards/{uid}")
async def api_apply(request: Request, gid: str, uid: str):
    me = _me(request)
    return await _post(f"/guilds/{gid}/apply_rewards/{uid}", {}, me["id"])


@app.get("/api/health")
async def api_health():
    try:
        return await _get("/health")
    except Exception:
        return {"ok": False, "user": None, "guilds": 0}
