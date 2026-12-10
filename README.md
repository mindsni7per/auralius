# Auralius Dashboard

## 1. Install on the VPS (inside the bot folder)

    python3 -m venv venv
    . venv/bin/activate
    pip install fastapi uvicorn httpx jinja2 itsdangerous aiohttp

## 2. Edit main.py

Right after `import sniper_extras2`, add:

    import auralius_bridge

## 3. Start the bot once

The console prints:

    [bridge] generated BRIDGE_TOKEN=...

Copy that value into `.env` as `BRIDGE_TOKEN`.

## 4. Run the dashboard

    uvicorn dashboard:app --host 127.0.0.1 --port 8000

Run this from the bot folder (so `templates/` and `static/` resolve).

## 5. Cloudflare tunnel

    cloudflared tunnel --url http://127.0.0.1:8000

The tunnel prints an HTTPS URL. Add it to `.env` as `OAUTH_REDIRECT_URI=<url>/callback`.
Also add `<url>/callback` under **OAuth2 → Redirects** in the Discord developer portal.

Restart the dashboard once so it picks up the new env.

## 6. systemd

`/etc/systemd/system/auralius-dashboard.service`:

    [Unit]
    Description=Auralius Dashboard
    After=network.target

    [Service]
    WorkingDirectory=/opt/auralius
    EnvironmentFile=/opt/auralius/.env
    ExecStart=/opt/auralius/venv/bin/uvicorn dashboard:app --host 127.0.0.1 --port 8000
    Restart=always

    [Install]
    WantedBy=multi-user.target

    systemctl daemon-reload
    systemctl enable --now auralius-dashboard