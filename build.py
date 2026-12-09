import os, re, shutil, zipfile

SRC, OUT = "bot_files", "auralius"
shutil.rmtree(OUT, ignore_errors=True)
shutil.copytree(SRC, OUT)

def load(name):
    return open(os.path.join(OUT, name), encoding="utf-8").read()

def save(name, text):
    open(os.path.join(OUT, name), "w", encoding="utf-8").write(text)

def replace(text, old, new, name, required=True):
    if old not in text:
        if required:
            raise SystemExit(f"NOT FOUND in {name}: {old[:70]!r}")
        return text
    return text.replace(old, new)

# ---------- 1. Rename Sniper / Snipet -> AURALIUS ----------
for name in os.listdir(OUT):
    if name.endswith(".py"):
        t = load(name)
        t = t.replace("Sniper Bot", "AURALIUS").replace("Sniper", "AURALIUS").replace("Snipet Bot", "AURALIUS").replace("Snipet", "AURALIUS")
        save(name, t)

# ---------- 2. Remove the botuser command (features.py) ----------
t = load("features.py")
t, n = re.subn(r'@bot\.hybrid_command\(name="botuser"\).*?(?=@bot\.command\(name="botbanner"\))',
               "", t, flags=re.S)
if n != 1:
    raise SystemExit("botuser block not found in features.py")
t = replace(t, '    ("botuser <name>", "Premium, staff only. Sets the bot\'s name in this server only."),\n',
            "", "features.py", required=False)
save("features.py", t)

# ---------- 3. Remove catfish references ----------
for name in ("features.py", "leveling.py"):
    t = load(name)
    t = replace(t, "Like extras.py and catfish.py, it reads", "Like extras.py, it reads", name, required=False)
    t = replace(t, "Example: disable fish.", "Example: disable ping.", name, required=False)
    save(name, t)

t = load("gifcards.py")
marker = "# ---------- Cats & Fishing"
if marker in t:
    t = t.split(marker)[0].rstrip() + "\n"

# ---------- 4. Remove blur from glows (gifcards.py) ----------
HALO = '''

def _halo(w, h, box, rgb, max_alpha, steps=20):
    """A glow made of stacked hard-edged rings, so nothing is blurred."""
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    rx, ry = (x1 - x0) / 2, (y1 - y0) / 2
    for i in range(steps):
        k = 1 - i / steps
        d.ellipse([cx - rx * k, cy - ry * k, cx + rx * k, cy + ry * k],
                  fill=(*rgb, int(max_alpha * (i + 1) / steps)))
    return layer
'''
t = replace(t, "def _mix(a, b, t):\n    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))\n",
            "def _mix(a, b, t):\n    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))\n" + HALO,
            "gifcards.py")

t = replace(t, '''    g = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(g).ellipse([cx - 150, cy - 150, cx + 150, cy + 150], fill=(*accent, 255))
    return g.filter(ImageFilter.GaussianBlur(50))''',
'''    return _halo(w, h, (cx - 150, cy - 150, cx + 150, cy + 150), accent, 255, 24)''', "gifcards.py")

t = replace(t, '''    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([ICON_CX - 170, ICON_CY - 170, ICON_CX + 170, ICON_CY + 170],
                                 fill=(*accent, 60))
    glow = glow.filter(ImageFilter.GaussianBlur(55))''',
'''    glow = _halo(W, H, (ICON_CX - 170, ICON_CY - 170, ICON_CX + 170, ICON_CY + 170), accent, 60)''', "gifcards.py")

t = replace(t, '''    glow = Image.new("RGBA", (TK_W, h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([TK_AV_CX - 170, TK_AV_CY - 170, TK_AV_CX + 170, TK_AV_CY + 170],
                                 fill=(*accent, 60))
    glow = glow.filter(ImageFilter.GaussianBlur(55))''',
'''    glow = _halo(TK_W, h, (TK_AV_CX - 170, TK_AV_CY - 170, TK_AV_CX + 170, TK_AV_CY + 170), accent, 60)''', "gifcards.py")

t = replace(t, '''    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([W - 260, -140, W + 140, 200], fill=(*accent, 50))
    glow = glow.filter(ImageFilter.GaussianBlur(60))''',
'''    glow = _halo(W, H, (W - 260, -140, W + 140, 200), accent, 50)''', "gifcards.py")
save("gifcards.py", t)

# ---------- 5. LOA setup button panel (bot.py) ----------
LOA_PANEL = open(__file__.replace("build.py", "loa_panel.txt"), encoding="utf-8").read() if os.path.exists(__file__.replace("build.py", "loa_panel.txt")) else None
if LOA_PANEL is None:
    raise SystemExit("Save the LOA panel code from my previous message as loa_panel.txt next to build.py, then run again.")

t = load("bot.py")
t = replace(t, '@loa.command(name="setup"', LOA_PANEL + '\n@loa.command(name="setup"', "bot.py")
t = replace(t, "    cfg = loa_cfg(data)\n    if channel is None and create:",
            "    cfg = loa_cfg(data)\n    if all(v is None for v in (channel, role, create, maxdays, tag, approverole)):\n"
            "        return await ctx.send(embed=loa_setup_embed(ctx.guild, cfg), view=LOASetupView(ctx.author.id))\n"
            "    if channel is None and create:", "bot.py")
t = replace(t, '    mascot_path = os.path.join(EMOJI_DIR, "sb_approve.gif" if approved else "sb_denied.gif")',
            '    log = guild.get_channel(cfg.get("log") or 0)\n'
            '    if log:\n'
            '        try:\n'
            '            await log.send(embed=gold(f"LOA {req[\'status\']}",\n'
            '                                      f"<@{uid}> · {req[\'start\']} to {req[\'end\']}\\nBy {approver.mention}"))\n'
            '        except discord.HTTPException:\n'
            '            pass\n'
            '    mascot_path = os.path.join(EMOJI_DIR, "sb_approve.gif" if approved else "sb_denied.gif")', "bot.py")
save("bot.py", t)

# ---------- zip ----------
zip_name = "auralius.zip"
with zipfile.ZipFile(zip_name, "w", zipfile.ZIP_DEFLATED) as z:
    for root, _, files in os.walk(OUT):
        for f in files:
            path = os.path.join(root, f)
            z.write(path, os.path.relpath(path, OUT))
print(f"Done: {zip_name}")