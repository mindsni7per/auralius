"""Animated GIF cards for every bot action.

Pillow only. Optional: put Poppins-Bold.ttf and Poppins-Medium.ttf in a
`fonts/` folder next to the bot for the closest match to the example cards.

Custom emoji: a card icon uses an image from the `emojis/` folder when one
exists for it (see CUSTOM_ICON_FILES). Export your server emoji as PNG and save
it there under the name listed, e.g. emojis/sb_medal.png. Otherwise the icon is
drawn with Pillow.

Every card shares one animation: a breathing glow, a ring that pulses outward
from the icon, and dots that orbit it. Each card name gets its own dot count,
orbit direction and look, so cards match without being identical.

Usage:
    buf = render_card_gif("ban", kicker="Mutual Studios · Moderation",
                          title="Banned", fields=[("User", "Minecart"), ("Case", "#4")],
                          pills=[("By Sniper", False)], accent="red")

    buf = render_welcome_gif(member_name="Minecart", server_name="Mutual Studios",
                             member_number=1204, joined="02 Dec 2026",
                             avatar=avatar_bytes, accent="gold")
"""
import io
import math
import os
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFont, ImageFilter

# ---------- layout and colours ----------

W, H = 700, 260
FRAMES = 36
FRAME_MS = 45
HOLD_MS = 1600
RADIUS = 22
ICON_CX, ICON_CY, ICON_R = 120, 130, 62
TEXT_X = 230
TEXT_W = W - TEXT_X - 36

TK_W = 700
TK_MIN_H = 308
TK_AV_CX, TK_AV_CY, TK_AV_R = 105, 105, 54
TK_X = 203
TK_INNER_W = 672 - TK_X
TK_MAX_SECTIONS = 3

EMOJI_SIZE = 128
EMOJI_FRAMES = 30
EMOJI_GOLD = (0xF0, 0xB9, 0x2B, 255)
EMOJI_WHITE = (255, 250, 230, 255)
EMOJI_CLEAR = (0, 0, 0, 0)
EMOJI_TRANSPARENT_INDEX = 255  # palette slot reserved for transparency

MASCOT_SIZE = 100

ACCENTS = {
    "gold": (0xF0, 0xB9, 0x2B),
    "red": (0xED, 0x42, 0x45),
    "green": (0x57, 0xF2, 0x87),
    "blue": (0x58, 0x65, 0xF2),
    "silver": (0xBD, 0xC3, 0xC7),
}
GOLD = ACCENTS["gold"]
GREEN = ACCENTS["green"]
RED = ACCENTS["red"]
WHITE = (240, 238, 232)
MUTED = (150, 154, 168)
PILL_BG = (48, 50, 56)
PILL_EDGE = (90, 92, 100)
CARD_TOP = (24, 25, 30)
CARD_BOT = (12, 13, 16)
OUTSIDE = (43, 45, 49)
RING_FILL = (22, 23, 28)
DARK_TEXT = (22, 19, 12, 255)
INPUT_BG = (30, 31, 38, 255)
INPUT_EDGE = (60, 62, 70, 255)
DIM = (50, 52, 58, 255)

EMOJI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "emojis")

# Card icon name -> the custom emoji file (without extension) to use instead of the drawn icon.
# Export the emoji from Discord as PNG and save it in the emojis/ folder with this name.
CUSTOM_ICON_FILES = {
    "trophy": "sb_medal",
    "gift": "sb_gift",
    "trash": "sb_trash",
    "lock": "sb_lock",
    "clipboard": "sb_clipboard",
    "star": "sb_star",
    "approve": "sb_check",
    "deny": "sb_X",
    "warn": "sb_sleepy",
    "receipt": "sb_bag",
    "hourglass": "sb_parachute",
    "stats": "sb_gear",
}

FONT_BOLD = ["fonts/Poppins-Bold.ttf", "DejaVuSans-Bold.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
FONT_REG = ["fonts/Poppins-Medium.ttf", "DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]

_MEASURE = ImageDraw.Draw(Image.new("L", (1, 1)))


def _mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


@lru_cache(maxsize=None)
def font(size, bold=True):
    for path in (FONT_BOLD if bold else FONT_REG):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_size(text, f):
    x0, y0, x1, y1 = _MEASURE.textbbox((0, 0), text, font=f)
    return x1 - x0, y1 - y0


def _fit_font(text, start, max_w, bold=True):
    size = start
    while size > 10:
        f = font(size, bold)
        if _text_size(text, f)[0] <= max_w:
            return f
        size -= 2
    return font(10, bold)


def _ease_out(t):
    return 1 - (1 - t) ** 3


@lru_cache(maxsize=16)
def _rounded(w, h):
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], radius=RADIUS, fill=255)
    return m


# ---------- icons: each draws centred on (cx, cy) in colour c, with bg as the cut-out colour ----------

def _ic_ticket(d, cx, cy, c, bg):
    d.rounded_rectangle([cx - 30, cy - 18, cx + 30, cy + 18], radius=7, fill=c)
    for x in (cx - 30, cx + 30):
        d.ellipse([x - 6, cy - 6, x + 6, cy + 6], fill=bg)
    for y in range(cy - 12, cy + 13, 6):
        d.line([(cx + 8, y), (cx + 8, y + 3)], fill=bg, width=2)


def _ic_lock(d, cx, cy, c, bg):
    d.arc([cx - 16, cy - 36, cx + 16, cy + 2], 180, 360, fill=c, width=7)
    d.rounded_rectangle([cx - 24, cy - 6, cx + 24, cy + 30], radius=6, fill=c)
    d.ellipse([cx - 5, cy + 4, cx + 5, cy + 14], fill=bg)
    d.rectangle([cx - 2, cy + 10, cx + 2, cy + 20], fill=bg)


def _ic_unlock(d, cx, cy, c, bg):
    d.arc([cx - 6, cy - 36, cx + 26, cy + 2], 180, 360, fill=c, width=7)
    d.rounded_rectangle([cx - 24, cy - 6, cx + 24, cy + 30], radius=6, fill=c)
    d.ellipse([cx - 5, cy + 4, cx + 5, cy + 14], fill=bg)
    d.rectangle([cx - 2, cy + 10, cx + 2, cy + 20], fill=bg)


def _ic_mute(d, cx, cy, c, bg):
    d.polygon([(cx - 26, cy - 9), (cx - 14, cy - 9), (cx + 2, cy - 22),
               (cx + 2, cy + 22), (cx - 14, cy + 9), (cx - 26, cy + 9)], fill=c)
    d.line([(cx + 12, cy - 10), (cx + 28, cy + 10)], fill=c, width=4)
    d.line([(cx + 12, cy + 10), (cx + 28, cy - 10)], fill=c, width=4)


def _ic_unmute(d, cx, cy, c, bg):
    d.polygon([(cx - 26, cy - 9), (cx - 14, cy - 9), (cx + 2, cy - 22),
               (cx + 2, cy + 22), (cx - 14, cy + 9), (cx - 26, cy + 9)], fill=c)
    d.arc([cx + 4, cy - 14, cx + 22, cy + 14], -55, 55, fill=c, width=4)
    d.arc([cx + 8, cy - 24, cx + 34, cy + 24], -55, 55, fill=c, width=4)


def _ic_ban(d, cx, cy, c, bg):
    d.ellipse([cx - 28, cy - 28, cx + 28, cy + 28], outline=c, width=7)
    d.line([(cx - 20, cy + 20), (cx + 20, cy - 20)], fill=c, width=7)


def _ic_kick(d, cx, cy, c, bg):
    d.rectangle([cx - 30, cy - 28, cx - 2, cy + 28], outline=c, width=5)
    d.line([(cx - 8, cy), (cx + 26, cy)], fill=c, width=6)
    d.polygon([(cx + 30, cy), (cx + 16, cy - 12), (cx + 16, cy + 12)], fill=c)


def _ic_warn(d, cx, cy, c, bg):
    d.polygon([(cx, cy - 30), (cx + 30, cy + 24), (cx - 30, cy + 24)], fill=c)
    d.rounded_rectangle([cx - 3, cy - 12, cx + 3, cy + 8], radius=2, fill=bg)
    d.ellipse([cx - 3, cy + 12, cx + 3, cy + 18], fill=bg)


def _ic_help(d, cx, cy, c, bg):
    d.ellipse([cx - 30, cy - 30, cx + 30, cy + 30], outline=c, width=5)
    f = font(40)
    w, h = _text_size("?", f)
    d.text((cx - w / 2, cy - h / 2 - 6), "?", font=f, fill=c)


def _ic_calendar(d, cx, cy, c, bg):
    d.rounded_rectangle([cx - 28, cy - 22, cx + 28, cy + 28], radius=6, outline=c, width=4)
    d.rectangle([cx - 28, cy - 22, cx + 28, cy - 8], fill=c)
    d.rectangle([cx - 16, cy - 30, cx - 11, cy - 16], fill=c)
    d.rectangle([cx + 11, cy - 30, cx + 16, cy - 16], fill=c)
    for row in range(2):
        for col in range(3):
            x = cx - 16 + col * 13
            y = cy + row * 13
            d.rectangle([x, y, x + 6, y + 6], fill=c)


def _ic_approve(d, cx, cy, c, bg):
    d.ellipse([cx - 30, cy - 30, cx + 30, cy + 30], fill=c)
    d.line([(cx - 13, cy), (cx - 3, cy + 10), (cx + 14, cy - 10)], fill=bg, width=7, joint="curve")


def _ic_deny(d, cx, cy, c, bg):
    d.ellipse([cx - 30, cy - 30, cx + 30, cy + 30], fill=c)
    d.line([(cx - 11, cy - 11), (cx + 11, cy + 11)], fill=bg, width=7)
    d.line([(cx + 11, cy - 11), (cx - 11, cy + 11)], fill=bg, width=7)


def _ic_star(d, cx, cy, c, bg):
    pts = []
    for i in range(10):
        r = 30 if i % 2 == 0 else 13
        a = math.radians(-90 + i * 36)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    d.polygon(pts, fill=c)


def _ic_receipt(d, cx, cy, c, bg):
    d.rectangle([cx - 22, cy - 28, cx + 22, cy + 22], fill=c)
    zig = [(cx - 22, cy + 22)]
    for i in range(5):
        zig.append((cx - 22 + 9 * i + 4.5, cy + 28))
        zig.append((cx - 22 + 9 * (i + 1), cy + 22))
    d.polygon(zig, fill=c)
    for y in (cy - 14, cy - 4, cy + 6):
        d.line([(cx - 13, y), (cx + 13, y)], fill=bg, width=3)


def _ic_gift(d, cx, cy, c, bg):
    d.rectangle([cx - 26, cy - 6, cx + 26, cy + 28], fill=c)
    d.rectangle([cx - 30, cy - 18, cx + 30, cy - 6], fill=c)
    d.rectangle([cx - 3, cy - 18, cx + 3, cy + 28], fill=bg)
    d.ellipse([cx - 16, cy - 30, cx - 2, cy - 14], outline=c, width=4)
    d.ellipse([cx + 2, cy - 30, cx + 16, cy - 14], outline=c, width=4)


def _ic_trophy(d, cx, cy, c, bg):
    d.polygon([(cx - 24, cy - 26), (cx + 24, cy - 26), (cx + 16, cy + 4), (cx - 16, cy + 4)], fill=c)
    d.arc([cx - 36, cy - 22, cx - 14, cy + 2], 90, 270, fill=c, width=4)
    d.arc([cx + 14, cy - 22, cx + 36, cy + 2], -90, 90, fill=c, width=4)
    d.rectangle([cx - 4, cy + 4, cx + 4, cy + 14], fill=c)
    d.rectangle([cx - 16, cy + 14, cx + 16, cy + 22], fill=c)


def _ic_wheel(d, cx, cy, c, bg):
    d.ellipse([cx - 28, cy - 28, cx + 28, cy + 28], outline=c, width=4)
    for i in range(6):
        a = math.radians(i * 60)
        d.line([(cx, cy), (cx + 26 * math.cos(a), cy + 26 * math.sin(a))], fill=c, width=3)
    d.polygon([(cx + 22, cy - 34), (cx + 36, cy - 34), (cx + 29, cy - 20)], fill=c)


def _ic_stats(d, cx, cy, c, bg):
    for i, h in enumerate((22, 38, 56)):
        x = cx - 24 + i * 18
        d.rounded_rectangle([x, cy + 28 - h, x + 12, cy + 28], radius=2, fill=c)


def _ic_profile(d, cx, cy, c, bg):
    d.ellipse([cx - 12, cy - 28, cx + 12, cy - 4], fill=c)
    d.pieslice([cx - 24, cy + 2, cx + 24, cy + 50], 180, 360, fill=c)


def _ic_clipboard(d, cx, cy, c, bg):
    d.rounded_rectangle([cx - 22, cy - 24, cx + 22, cy + 28], radius=4, outline=c, width=4)
    d.rounded_rectangle([cx - 10, cy - 31, cx + 10, cy - 18], radius=3, fill=c)
    for y in (cy - 6, cy + 6, cy + 18):
        d.line([(cx - 12, y), (cx + 12, y)], fill=c, width=3)


def _ic_hourglass(d, cx, cy, c, bg):
    d.polygon([(cx - 20, cy - 28), (cx + 20, cy - 28), (cx, cy)], fill=c)
    d.polygon([(cx - 20, cy + 28), (cx + 20, cy + 28), (cx, cy)], fill=c)
    d.rectangle([cx - 24, cy - 32, cx + 24, cy - 25], fill=c)
    d.rectangle([cx - 24, cy + 25, cx + 24, cy + 32], fill=c)


def _ic_trash(d, cx, cy, c, bg):
    d.rectangle([cx - 8, cy - 26, cx + 8, cy - 19], fill=c)
    d.rectangle([cx - 22, cy - 18, cx + 22, cy - 12], fill=c)
    d.polygon([(cx - 18, cy - 8), (cx + 18, cy - 8), (cx + 14, cy + 26), (cx - 14, cy + 26)], fill=c)


def _ic_shield(d, cx, cy, c, bg):
    d.polygon([(cx, cy - 30), (cx + 26, cy - 20), (cx + 22, cy + 8), (cx, cy + 30),
               (cx - 22, cy + 8), (cx - 26, cy - 20)], fill=c)
    d.line([(cx - 10, cy), (cx - 2, cy + 8), (cx + 11, cy - 8)], fill=bg, width=5)


def _ic_diamond(d, cx, cy, c, bg):
    d.polygon([(cx, cy - 28), (cx + 26, cy), (cx, cy + 28), (cx - 26, cy)], fill=c)
    d.line([(cx - 26, cy), (cx + 26, cy)], fill=bg, width=3)


def _ic_bell(d, cx, cy, c, bg):
    d.pieslice([cx - 22, cy - 26, cx + 22, cy + 18], 180, 360, fill=c)
    d.rectangle([cx - 22, cy - 4, cx + 22, cy + 12], fill=c)
    d.ellipse([cx - 6, cy + 12, cx + 6, cy + 24], fill=c)


def _ic_pin(d, cx, cy, c, bg):
    d.rounded_rectangle([cx - 22, cy - 30, cx + 22, cy - 12], radius=4, fill=c)
    d.polygon([(cx - 14, cy - 12), (cx + 14, cy - 12), (cx, cy + 28)], fill=c)


def _ic_command(d, cx, cy, c, bg):
    d.rounded_rectangle([cx - 10, cy - 10, cx + 10, cy + 10], radius=2, outline=c, width=5)
    for x, y in ((cx - 22, cy - 22), (cx + 22, cy - 22), (cx - 22, cy + 22), (cx + 22, cy + 22)):
        d.ellipse([x - 8, y - 8, x + 8, y + 8], outline=c, width=5)


def _ic_pencil(d, cx, cy, c, bg):
    d.polygon([(cx - 24, cy + 24), (cx - 20, cy + 8), (cx + 16, cy - 28),
               (cx + 26, cy - 18), (cx - 8, cy + 20)], fill=c)
    d.line([(cx - 20, cy + 8), (cx - 8, cy + 20)], fill=bg, width=3)


def _ic_gear(d, cx, cy, c, bg):
    for i in range(8):
        a = math.radians(i * 45)
        x, y = cx + 26 * math.cos(a), cy + 26 * math.sin(a)
        d.ellipse([x - 6, y - 6, x + 6, y + 6], fill=c)
    d.ellipse([cx - 22, cy - 22, cx + 22, cy + 22], fill=c)
    d.ellipse([cx - 9, cy - 9, cx + 9, cy + 9], fill=bg)


ICONS = {
    "ticket": _ic_ticket, "lock": _ic_lock, "unlock": _ic_unlock, "mute": _ic_mute,
    "unmute": _ic_unmute, "ban": _ic_ban, "kick": _ic_kick, "warn": _ic_warn, "help": _ic_help,
    "calendar": _ic_calendar, "approve": _ic_approve, "deny": _ic_deny, "star": _ic_star,
    "receipt": _ic_receipt, "gift": _ic_gift, "trophy": _ic_trophy, "wheel": _ic_wheel,
    "stats": _ic_stats, "profile": _ic_profile, "clipboard": _ic_clipboard,
    "hourglass": _ic_hourglass, "trash": _ic_trash, "shield": _ic_shield,
    "diamond": _ic_diamond, "bell": _ic_bell, "pin": _ic_pin,
    "command": _ic_command, "pencil": _ic_pencil, "gear": _ic_gear,
}


@lru_cache(maxsize=64)
def _custom_icon(name, size):
    """The custom emoji image for an icon, resized to size, or None if there is no file for it."""
    base = CUSTOM_ICON_FILES.get(name)
    if not base:
        return None
    for ext in (".png", ".gif", ".webp"):
        path = os.path.join(EMOJI_DIR, base + ext)
        if os.path.exists(path):
            try:
                im = Image.open(path).convert("RGBA")
                return im.resize((size, size), Image.LANCZOS)
            except OSError:
                return None
    return None


def _icon_layer(icon, accent):
    """The 140px icon: the custom emoji image if one is saved, otherwise the drawn icon."""
    custom = _custom_icon(icon, 140)
    if custom is not None:
        return custom.copy()
    layer = Image.new("RGBA", (140, 140), (0, 0, 0, 0))
    if icon in ICONS:
        ICONS[icon](ImageDraw.Draw(layer), 70, 70, (*accent, 255), (0, 0, 0, 0))
    return layer


# ---------- shared animation ----------

def _card_style(name):
    """Small per-card differences: how many dots orbit, which way, and where in the loop the pulse starts."""
    rnd = random.Random(str(name))
    return {"dots": rnd.choice((4, 5, 6, 7)), "spin": rnd.choice((-1, 1)), "phase": rnd.random()}


@lru_cache(maxsize=32)
def _glow_layer(accent, w, h, cx, cy):
    """The soft coloured glow behind the icon, pre-blurred once and reused every frame."""
    g = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(g).ellipse([cx - 150, cy - 150, cx + 150, cy + 150], fill=(*accent, 255))
    return g.filter(ImageFilter.GaussianBlur(50))


@lru_cache(maxsize=16)
def _glow_mask(w, h, cx=None, cy=None, r=0):
    """Where the glow may show: inside the rounded card, and outside the icon circle."""
    m = _rounded(w, h).copy()
    if cx is not None:
        ImageDraw.Draw(m).ellipse([cx - r, cy - r, cx + r, cy + r], fill=0)
    return m


def _frame_glow(f, glow, style, mask):
    """A faint glow that breathes gently. Clipped to the card and kept off the icon."""
    k = 0.75 + 0.25 * math.sin(2 * math.pi * (f / FRAMES + style["phase"]))
    a = glow.getchannel("A").point(lambda v: int(v * 0.22 * k))
    out = glow.copy()
    out.putalpha(ImageChops.multiply(a, mask))
    return out


def _frame_pulse(f, accent, style, cx=ICON_CX, cy=ICON_CY, r0=ICON_R, size=(W, H)):
    """The ring stays put and a faint echo drifts outward and fades."""
    ov = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    t = (f / FRAMES + style["phase"]) % 1.0
    r = r0 + 2 + 14 * t
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(*accent, int(70 * (1 - t) ** 2)), width=1)
    return ov


def _frame_icon(layer, f):
    # the icon starts almost full size and settles with a small pop, no rocking
    scale = 0.85 + 0.15 * _ease_out(min(1.0, f / 10))
    im = layer
    if scale != 1:
        n = max(1, round(140 * scale))
        im = im.resize((n, n), Image.LANCZOS)
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    canvas.alpha_composite(im, dest=(ICON_CX - im.width // 2, ICON_CY - im.height // 2))
    return canvas


DOT_ANGLES = [-90 + 45 * i for i in range(8)]  # eight fixed points, starting at the top


def _frame_sparkles(f, accent, style=None, cx=ICON_CX, cy=ICON_CY, r0=ICON_R, size=(W, H)):
    """Small dim dots at fixed points around the icon. Each twinkles at its own point in the loop."""
    phase = style["phase"] if style else 0.0
    ov = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    dot_col = _mix(accent, (200, 200, 205), 0.55)
    r = r0 + 18
    for i, deg in enumerate(DOT_ANGLES):
        ang = math.radians(deg)
        x = cx + r * math.cos(ang)
        y = cy + r * math.sin(ang)
        tw = 0.5 + 0.5 * math.sin(2 * math.pi * (f / FRAMES + phase + i / 8))
        dot = 2 if tw < 0.7 else 3
        d.ellipse([x - dot, y - dot, x + dot, y + dot], fill=(*dot_col, int(40 + 150 * tw)))
    return ov


def _frame_shine(f, mask):
    # one diagonal light sweep across the whole card
    if f < 8 or f > 26:
        return None
    s = (f - 8) / 18
    x = -220 + (W + 440) * s
    band = Image.new("L", (W, H), 0)
    ImageDraw.Draw(band).polygon([(x, 0), (x + 70, 0), (x + 20, H), (x - 50, H)], fill=255)
    sweep = ImageChops.multiply(band, mask)
    white = Image.new("RGBA", (W, H), (255, 255, 255, 30))
    return Image.composite(white, Image.new("RGBA", (W, H), (0, 0, 0, 0)), sweep)


def _build(f, start, end):
    """0 to 1 while the frames run from start to end, eased so the typing slows as it finishes."""
    return _ease_out(min(1.0, max(0.0, (f - start) / max(1, end - start))))


def _typed(d, xy, text, f, fnt, fill, start, end, anchor="la"):
    """Types text in across frames start..end, one letter at a time, with a caret while it types."""
    text = str(text)
    n = round(len(text) * _build(f, start, end))
    if n <= 0 or not text:
        return
    shown = text[:n]
    d.text(xy, shown, font=fnt, fill=fill, anchor=anchor)
    if n < len(text):
        cw = _text_size(shown, fnt)[0]
        ch = _text_size("Ag", fnt)[1]
        y0 = xy[1] - (ch // 2 if anchor == "lm" else 0)
        x = xy[0] + cw + 2
        d.rectangle([x, y0, x + 2, y0 + ch], fill=fill)


def _text_layer(kicker, title, fields, pills, accent, f=FRAMES):
    """The card's words, built up letter by letter across the first frames."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    k = kicker.upper()
    _typed(d, (TEXT_X, 28), k, f, _fit_font(k, 15, TEXT_W), (*accent, 255), 0, 10)

    t = title.upper()
    _typed(d, (TEXT_X, 50), t, f, _fit_font(t, 46, TEXT_W), (*WHITE, 255), 4, 18)

    fields = list(fields)[:2]
    col_w = TEXT_W if len(fields) <= 1 else (TEXT_W - 16) // 2
    for i, (label, value) in enumerate(fields):
        x = TEXT_X + i * (col_w + 16)
        start = 14 + i * 4
        _typed(d, (x, 122), label.upper(), f, font(12), (*MUTED, 255), start, start + 6)
        value = str(value)
        limit = 60 if len(fields) == 1 else 26
        if len(value) > limit:
            value = value[:limit - 1] + "…"
        _typed(d, (x, 139), value, f, _fit_font(value, 20, col_w), (*WHITE, 255), start + 4, start + 14)

    x = TEXT_X
    pf = font(13)
    for j, (text, accent_pill) in enumerate(pills):
        text = text.upper()
        tw, th = _text_size(text, pf)
        pw = tw + 28
        if x + pw > W - 24:
            break
        start = 22 + j * 4
        if f >= start:  # the pill appears, then its words type in
            box = [x, 186, x + pw, 216]
            if accent_pill:
                d.rounded_rectangle(box, radius=15, fill=(*accent, 255))
                color = (25, 22, 12, 255)
            else:
                d.rounded_rectangle(box, radius=15, fill=(*PILL_BG, 255), outline=(*PILL_EDGE, 255), width=1)
                color = (*WHITE, 255)
            _typed(d, (x + 14, 201 - th // 2 - 2), text, f, pf, color, start + 1, start + 8)
        x += pw + 10
    return layer


def _fade(layer, k, dx):
    a = layer.getchannel("A").point(lambda v: int(v * k))
    tmp = layer.copy()
    tmp.putalpha(a)
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    out.paste(tmp, (int(dx), 0), tmp)
    return out


def _overlay(t, f, progress, accent, spin=False):
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    if spin:
        # Six segments that alternate colour, so one colour cycle is 120 degrees.
        # The wheel turns 240 degrees per loop (two full cycles), which makes the loop seamless.
        r = 46
        offset = t * 240
        for i in range(6):
            start = offset + i * 60
            fill = accent if i % 2 == 0 else (235, 235, 238)
            d.pieslice([ICON_CX - r, ICON_CY - r, ICON_CX + r, ICON_CY + r], start, start + 60,
                       fill=(*fill, 255), outline=(*RING_FILL, 255), width=2)
        d.ellipse([ICON_CX - 9, ICON_CY - 9, ICON_CX + 9, ICON_CY + 9], fill=(*RING_FILL, 255),
                  outline=(*accent, 255), width=3)

    if progress:
        frac = min(1.0, f / (FRAMES - 6))
        d.rounded_rectangle([TEXT_X, 232, TEXT_X + TEXT_W, 240], radius=4, fill=(50, 52, 58, 255))
        bar = int(TEXT_W * frac)
        if bar > 8:
            d.rounded_rectangle([TEXT_X, 232, TEXT_X + bar, 240], radius=4, fill=(*WHITE, 255))
    return ov


def _quantize(frames):
    """One palette shared by every frame, built from a wide sample so colours don't smear between frames."""
    w, h = frames[0].size
    step = max(1, len(frames) // 8)
    picks = list(range(0, len(frames), step))
    sample = Image.new("RGB", (w, h * len(picks)))
    for i, idx in enumerate(picks):
        sample.paste(frames[idx], (0, i * h))
    palette = sample.quantize(colors=256, method=Image.Quantize.MEDIANCUT)
    return [f.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG) for f in frames]


def _card_base(accent, pointer=False):
    card = Image.new("RGB", (W, H))
    cd = ImageDraw.Draw(card)
    for y in range(H):
        cd.line([(0, y), (W, y)], fill=_mix(CARD_TOP, CARD_BOT, y / H))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([ICON_CX - 170, ICON_CY - 170, ICON_CX + 170, ICON_CY + 170],
                                 fill=(*accent, 60))
    glow = glow.filter(ImageFilter.GaussianBlur(55))
    card = Image.alpha_composite(card.convert("RGBA"), glow).convert("RGB")

    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, W - 1, H - 1], radius=RADIUS, fill=255)
    img = Image.new("RGB", (W, H), OUTSIDE)
    img.paste(card, (0, 0), mask)

    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, W - 3, H - 3], radius=RADIUS, outline=_mix(accent, (0, 0, 0), 0.5), width=2)
    cx, cy = ICON_CX, ICON_CY
    d.ellipse([cx - ICON_R - 3, cy - ICON_R - 3, cx + ICON_R + 3, cy + ICON_R + 3], outline=accent, width=3)
    d.ellipse([cx - ICON_R + 6, cy - ICON_R + 6, cx + ICON_R - 6, cy + ICON_R - 6], fill=RING_FILL)
    if pointer:
        d.polygon([(cx - 9, cy - 58), (cx + 9, cy - 58), (cx, cy - 44)], fill=accent)
    return img


def _to_gif(frames, durations=None):
    durations = list(durations or [FRAME_MS] * len(frames))
    durations[-1] = HOLD_MS
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:],
                   duration=durations, loop=0, optimize=False)
    buf.seek(0)
    return buf


# ---------- card styles: one look per card name, the same every time ----------

STYLES = ("classic", "cute", "pixel", "neon")


def _style_for(name):
    """Every card uses the classic look unless a style is passed in explicitly.
    Random per-card styles made some cards look soft or pixelated compared with others."""
    return "classic"


def _restyle(buf, style):
    """Applies a look to every frame of a finished GIF. Classic is returned untouched."""
    if style == "classic":
        return buf
    im = Image.open(buf)
    frames, durations = [], []
    for i in range(im.n_frames):
        im.seek(i)
        durations.append(im.info.get("duration", FRAME_MS))
        fr = im.convert("RGB")
        if style == "pixel":
            w, h = fr.size
            fr = fr.resize((w // 3, h // 3), Image.BOX).resize((w, h), Image.NEAREST)
        elif style == "neon":
            fr = ImageEnhance.Color(fr).enhance(1.8)
            fr = ImageEnhance.Contrast(fr).enhance(1.25)
        elif style == "cute":
            blush = Image.new("RGB", fr.size, (255, 214, 232))
            fr = Image.blend(fr, blush, 0.12)
            fr = ImageEnhance.Brightness(fr).enhance(1.08)
        frames.append(fr)
    palette = frames[len(frames) // 2].quantize(colors=256, method=Image.Quantize.MEDIANCUT)
    out_frames = [fr.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG) for fr in frames]
    out = io.BytesIO()
    out_frames[0].save(out, format="GIF", save_all=True, append_images=out_frames[1:],
                       duration=durations, loop=0)
    out.seek(0)
    return out


# ---------- mascot support ----------

@lru_cache(maxsize=None)
def _load_mascot(path):
    """All frames of a mascot GIF, resized to fit inside the icon ring."""
    im = Image.open(path)
    frames = []
    for i in range(im.n_frames):
        im.seek(i)
        frames.append(im.convert("RGBA").resize((MASCOT_SIZE, MASCOT_SIZE), Image.LANCZOS))
    return frames


# ---------- the main card ----------

def _render_card_core(icon, *, kicker, title, fields=(), pills=(), accent="gold", progress=False, mascot=None):
    col = ACCENTS.get(accent, ACCENTS["gold"]) if isinstance(accent, str) else accent
    spin = icon == "wheel_spin"
    masc = _load_mascot(mascot) if mascot else None
    base = _card_base(col, pointer=spin).convert("RGBA")
    mask = _rounded(W, H)
    glow_mask = _glow_mask(W, H, ICON_CX, ICON_CY, ICON_R + 2)
    icon_layer = None if (spin or masc) else _icon_layer(icon, col)
    style = _card_style(icon)
    glow = _glow_layer(col, W, H, ICON_CX, ICON_CY)

    frames = []
    for f in range(FRAMES):
        t = f / FRAMES
        frame = Image.alpha_composite(base, _frame_glow(f, glow, style, glow_mask))
        frame = Image.alpha_composite(frame, _frame_sparkles(f, col, style))
        frame = Image.alpha_composite(frame, _frame_pulse(f, col, style))
        if icon_layer is not None:
            frame = Image.alpha_composite(frame, _frame_icon(icon_layer, f))
        if masc:
            mf = masc[int(t * len(masc)) % len(masc)]
            frame.alpha_composite(mf, dest=(ICON_CX - mf.width // 2, ICON_CY - mf.height // 2))
        shine = _frame_shine(f, mask)
        if shine is not None:
            frame = Image.alpha_composite(frame, shine)
        frame = Image.alpha_composite(frame, _overlay(t, f, progress, col, spin))
        frame = Image.alpha_composite(frame, _text_layer(kicker, title, fields, pills, col, f))
        frames.append(frame.convert("RGB"))

    return _to_gif(_quantize(frames), [FRAME_MS] * FRAMES)


def render_card_gif(icon, *, kicker, title, fields=(), pills=(), accent="gold", progress=False,
                    mascot=None, style=None):
    """Return a BytesIO holding an animated GIF.

    icon:     key in ICONS, or "wheel_spin" for an animated spinning wheel
    kicker:   small line above the title
    title:    big title
    fields:   up to two (label, value) pairs
    pills:    list of (text, highlight_bool)
    accent:   "gold", "red", "green", "blue" or "silver"
    progress: draw a fill bar that completes during the animation
    mascot:   path to a GIF drawn inside the icon ring instead of the icon
    style:    "classic", "cute", "pixel" or "neon". Default: classic.
    """
    buf = _render_card_core(icon, kicker=kicker, title=title, fields=fields, pills=pills,
                            accent=accent, progress=progress, mascot=mascot)
    return _restyle(buf, style or _style_for(icon))


# ---------- welcome card: member's avatar in the ring ----------

def _avatar_layer(data):
    if not data:
        return None
    try:
        pic = Image.open(io.BytesIO(data)).convert("RGBA")
    except OSError:
        return None
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    r = ICON_R - 6
    pic = pic.resize((2 * r, 2 * r), Image.LANCZOS)
    circle = Image.new("L", (2 * r, 2 * r), 0)
    ImageDraw.Draw(circle).ellipse([0, 0, 2 * r - 1, 2 * r - 1], fill=255)
    layer.paste(pic, (ICON_CX - r, ICON_CY - r), circle)
    return layer


def render_welcome_gif(*, member_name, server_name, member_number, joined, avatar=None,
                       accent="gold", style=None):
    """Animated welcome card for a new member.

    member_name:   the member's display name (shown as "Welcome <name>")
    server_name:   the server name, shown as the small line above
    member_number: the member count when they joined
    joined:        join date text, e.g. "02 Dec 2026"
    avatar:        raw image bytes of the member's avatar, or None to show the profile icon
    accent:        "gold", "red", "green", "blue" or "silver"
    """
    col = ACCENTS.get(accent, GOLD) if isinstance(accent, str) else accent
    base = _card_base(col).convert("RGBA")
    av = _avatar_layer(avatar)
    icon_layer = None if av is not None else _icon_layer("profile", col)
    mask = _rounded(W, H)
    glow_mask = _glow_mask(W, H, ICON_CX, ICON_CY, ICON_R + 2)
    style_name = _card_style("welcome")
    glow = _glow_layer(col, W, H, ICON_CX, ICON_CY)
    fields = [("Member", f"#{member_number}"), ("Joined", str(joined))]
    kicker = f"{server_name} · Welcome"
    title = f"Welcome {member_name}"

    frames = []
    for f in range(FRAMES):
        frame = Image.alpha_composite(base, _frame_glow(f, glow, style_name, glow_mask))
        frame = Image.alpha_composite(frame, _frame_sparkles(f, col, style_name))
        frame = Image.alpha_composite(frame, _frame_pulse(f, col, style_name))
        if av is not None:
            frame = Image.alpha_composite(frame, av)
        elif icon_layer is not None:
            frame = Image.alpha_composite(frame, _frame_icon(icon_layer, f))
        shine = _frame_shine(f, mask)
        if shine is not None:
            frame = Image.alpha_composite(frame, shine)
        frame = Image.alpha_composite(frame, _text_layer(kicker, title, fields, [("Say hi!", True)], col, f))
        frames.append(frame.convert("RGB"))

    return _restyle(_to_gif(_quantize(frames)), style or _style_for("welcome"))


# ---------- custom server emoji ----------

def _emoji_icon_layer(icon):
    # drawn on a transparent layer, so cut-outs stay transparent
    layer = Image.new("RGBA", (96, 96), EMOJI_CLEAR)
    ICONS[icon](ImageDraw.Draw(layer), 48, 48, EMOJI_GOLD, EMOJI_CLEAR)
    return layer


def _emoji_shine(layer, t):
    band = Image.new("L", layer.size, 0)
    x = -60 + 200 * t
    ImageDraw.Draw(band).polygon([(x, -10), (x + 16, -10), (x - 16, 106), (x - 32, 106)], fill=255)
    mask = ImageChops.multiply(band, layer.getchannel("A"))
    return Image.composite(Image.new("RGBA", layer.size, EMOJI_WHITE), layer, mask)


def _emoji_frame(layer, motion, t):
    dx, dy, scale, rot = 0, 0.0, 1.0, 0.0
    if motion == "bounce":
        dy = -7 * abs(math.sin(math.pi * t))
    elif motion == "pulse":
        scale = 1 + 0.08 * math.sin(2 * math.pi * t)
    elif motion == "wobble":
        rot = 12 * math.sin(2 * math.pi * t)
    elif motion == "spin":
        rot = -360 * t
    elif motion == "shine":
        layer = _emoji_shine(layer, t)
    if scale != 1:
        n = round(96 * scale)
        layer = layer.resize((n, n), Image.LANCZOS)
    if rot:
        layer = layer.rotate(rot, resample=Image.BICUBIC)
    canvas = Image.new("RGBA", (EMOJI_SIZE, EMOJI_SIZE), EMOJI_CLEAR)
    canvas.alpha_composite(layer, dest=((EMOJI_SIZE - layer.width) // 2 + dx,
                                        (EMOJI_SIZE - layer.height) // 2 + round(dy)))
    return canvas


def render_emoji(icon, motion=None):
    """Server emoji bytes: a PNG when motion is None, otherwise an animated GIF with a clean transparent background."""
    layer = _emoji_icon_layer(icon)
    if motion is None:
        buf = io.BytesIO()
        _emoji_frame(layer, None, 0).save(buf, format="PNG")
        return buf.getvalue()

    frames = [_emoji_frame(layer, motion, f / EMOJI_FRAMES) for f in range(EMOJI_FRAMES)]
    opaque = Image.new("RGB", (EMOJI_SIZE * EMOJI_FRAMES, EMOJI_SIZE))
    for i, fr in enumerate(frames):
        opaque.paste(fr.convert("RGB"), (i * EMOJI_SIZE, 0))
    palette_img = opaque.quantize(colors=255)
    # Pad the palette to 256 entries. Without padding, a short palette shifts every colour after it.
    palette = (palette_img.getpalette() or [])[:255 * 3]
    palette += [0] * (255 * 3 - len(palette))
    palette += [255, 0, 255]  # index 255 is the transparent slot

    out = []
    for fr in frames:
        rgb = fr.convert("RGB").quantize(palette=palette_img, dither=Image.Dither.NONE)
        hard = fr.getchannel("A").point(lambda v: 255 if v < 128 else 0)
        rgb.paste(EMOJI_TRANSPARENT_INDEX, mask=hard)
        rgb.putpalette(palette)
        out.append(rgb)

    buf = io.BytesIO()
    out[0].save(buf, format="GIF", save_all=True, append_images=out[1:],
                duration=40, loop=0, transparency=EMOJI_TRANSPARENT_INDEX, disposal=2)
    return buf.getvalue()


# ---------- ticket intake card ----------

def _wrap(text, f, max_w, max_lines=2):
    words = str(text).split()
    lines, cur = [], ""
    for w in words:
        test = f"{cur} {w}".strip()
        if _text_size(test, f)[0] <= max_w:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:-1] + "…"
    return lines or [""]


def _ticket_height(n):
    return max(TK_MIN_H, 100 + n * 84 + 30)


def _ticket_base(h, avatar, accent):
    card = Image.new("RGB", (TK_W, h))
    cd = ImageDraw.Draw(card)
    for y in range(h):
        cd.line([(0, y), (TK_W, y)], fill=_mix(CARD_TOP, CARD_BOT, y / h))
    glow = Image.new("RGBA", (TK_W, h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([TK_AV_CX - 170, TK_AV_CY - 170, TK_AV_CX + 170, TK_AV_CY + 170],
                                 fill=(*accent, 60))
    glow = glow.filter(ImageFilter.GaussianBlur(55))
    card = Image.alpha_composite(card.convert("RGBA"), glow).convert("RGB")

    mask = Image.new("L", (TK_W, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, TK_W - 1, h - 1], radius=RADIUS, fill=255)
    img = Image.new("RGB", (TK_W, h), OUTSIDE)
    img.paste(card, (0, 0), mask)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, TK_W - 3, h - 3], radius=RADIUS, outline=_mix(accent, (0, 0, 0), 0.5), width=2)

    cx, cy, r = TK_AV_CX, TK_AV_CY, TK_AV_R
    d.ellipse([cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3], outline=accent, width=3)
    if avatar is not None:
        pic = avatar.resize((2 * r, 2 * r), Image.LANCZOS).convert("RGB")
        circle = Image.new("L", (2 * r, 2 * r), 0)
        ImageDraw.Draw(circle).ellipse([0, 0, 2 * r - 1, 2 * r - 1], fill=255)
        img.paste(pic, (cx - r, cy - r), circle)
    else:
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=RING_FILL)
        ICONS["ticket"](d, cx, cy, accent, RING_FILL)
    return img


def _ticket_text(h, kicker, title, user_name, status, sections, accent, f=FRAMES):
    layer = Image.new("RGBA", (TK_W, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    k = kicker.upper()
    _typed(d, (TK_X, 28), k, f, _fit_font(k, 15, TK_INNER_W), (*accent, 255), 0, 10)
    t = title.upper()
    _typed(d, (TK_X, 50), t, f, _fit_font(t, 46, TK_INNER_W), (*WHITE, 255), 4, 18)

    name = user_name[:24]
    nf = _fit_font(name, 13, 180, bold=False)
    nw, _ = _text_size(name, nf)
    _typed(d, (TK_AV_CX - nw / 2, 178), name, f, nf, (*WHITE, 255), 8, 16, anchor="lm")

    pf = font(12)
    status_text = status.upper()
    sw, _ = _text_size(status_text, pf)
    pw = sw + 40
    px = TK_AV_CX - pw // 2
    if f >= 12:
        d.rounded_rectangle([px, 200, px + pw, 224], radius=12, fill=(*PILL_BG, 255),
                            outline=(*accent, 255), width=1)
        d.ellipse([px + 12, 209, px + 18, 215], fill=(*accent, 255))
        _typed(d, (px + 26, 212), status_text, f, pf, (*accent, 255), 13, 20, anchor="lm")

    for i, (label, answer) in enumerate(sections):
        ly = 100 + i * 84
        start = 10 + i * 8
        _typed(d, (TK_X, ly + 8), label.upper()[:48], f, font(12), (*accent, 255), start, start + 6, anchor="lm")
        by0, by1 = ly + 20, ly + 78
        if f >= start + 4:  # the answer box appears, then the answer types in
            if i == 0:
                d.rounded_rectangle([TK_X, by0, 672, by1], radius=12, fill=(40, 34, 26, 255),
                                    outline=(*accent, 255), width=3)
                d.rounded_rectangle([TK_X, by0 + 4, TK_X + 6, by1 - 4], radius=3, fill=(*accent, 255))
            else:
                d.rounded_rectangle([TK_X, by0, 672, by1], radius=12, fill=(38, 36, 54, 255))
            af = font(20, False)
            lines = _wrap(answer, af, TK_INNER_W - 40)
            line_h = 26
            y = (by0 + by1) / 2 - len(lines) * line_h / 2 + line_h / 2
            n = round(sum(len(line) for line in lines) * _build(f, start + 4, start + 18))
            for line in lines:
                take = min(len(line), max(0, n))
                n -= take
                if take:
                    d.text((TK_X + 18, y), line[:take], font=af, fill=(*WHITE, 255), anchor="lm")
                y += line_h

    footer = "Staff have been notified"
    ff = font(13, False)
    _typed(d, (TK_X, h - 30), footer, f, ff, (*MUTED, 255), 24, 32, anchor="lm")
    return layer


def _ticket_dots(h, f, accent, x0):
    ov = Image.new("RGBA", (TK_W, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for i in range(3):
        phase = ((f + i * 4) % 12) / 12
        a = int(80 + 175 * (0.5 - 0.5 * math.cos(2 * math.pi * phase)))
        cx, cy = x0 + i * 14, h - 30
        d.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=(*accent, a))
    return ov


def render_ticket_gif(*, kicker, title, user_name, avatar=None, sections=(),
                      status="Waiting for staff", accent="gold", style=None):
    """Animated ticket card.
    avatar:   raw image bytes, e.g. await user.display_avatar.read(). None draws the ticket icon.
    sections: (question, answer) pairs, top to bottom. The first one gets the highlighted box.
    """
    col = ACCENTS.get(accent, ACCENTS["gold"]) if isinstance(accent, str) else accent
    sections = [(str(q), str(a)) for q, a in list(sections)[:TK_MAX_SECTIONS]]
    h = _ticket_height(len(sections))
    av = None
    if avatar:
        try:
            av = Image.open(io.BytesIO(avatar)).convert("RGBA")
        except OSError:
            av = None
    base = _ticket_base(h, av, col).convert("RGBA")
    footer_w = _text_size("Staff have been notified", font(13, False))[0]
    style_name = _card_style(title)
    glow = _glow_layer(col, TK_W, h, TK_AV_CX, TK_AV_CY)
    glow_mask = _glow_mask(TK_W, h, TK_AV_CX, TK_AV_CY, TK_AV_R + 2)

    frames = []
    for f in range(FRAMES):
        frame = Image.alpha_composite(base, _frame_glow(f, glow, style_name, glow_mask))
        frame = Image.alpha_composite(frame, _frame_sparkles(
            f, col, style_name, cx=TK_AV_CX, cy=TK_AV_CY, r0=TK_AV_R, size=(TK_W, h)))
        frame = Image.alpha_composite(frame, _frame_pulse(
            f, col, style_name, cx=TK_AV_CX, cy=TK_AV_CY, r0=TK_AV_R, size=(TK_W, h)))
        frame = Image.alpha_composite(frame, _ticket_text(h, kicker, title, user_name, status, sections, col, f))
        frame = Image.alpha_composite(frame, _ticket_dots(h, f, col, TK_X + footer_w + 14))
        frames.append(frame.convert("RGB"))

    return _restyle(_to_gif(_quantize(frames)), style or _style_for(title))


# ---------- application and question cards ----------

STATUS = {
    "accepted": dict(accent=GREEN, icon="approve", word="Accepted", title="Welcome to the team",
                     subtitle="Welcome aboard. Check the team channels to get started."),
    "denied": dict(accent=RED, icon="deny", word="Denied", title="Not this time",
                   subtitle="Thanks for applying. You can apply again later."),
    "pending": dict(accent=GOLD, icon="hourglass", word="Pending", title="Under review",
                    subtitle="Staff are reviewing your answers."),
}


def _brackets(img, accent):
    # gold corner brackets, like the reference cards
    d = ImageDraw.Draw(img)
    m, n = 14, 26
    for x, y, sx, sy in ((m, m, 1, 1), (W - m, m, -1, 1), (m, H - m, 1, -1), (W - m, H - m, -1, -1)):
        d.line([(x, y), (x + sx * n, y)], fill=accent, width=3)
        d.line([(x, y), (x, y + sy * n)], fill=accent, width=3)


@lru_cache(maxsize=8)
def _status_base(accent):
    img = _card_base(accent).convert("RGB")
    _brackets(img, accent)
    return img


@lru_cache(maxsize=8)
def _plain_base(accent):
    card = Image.new("RGB", (W, H))
    cd = ImageDraw.Draw(card)
    for y in range(H):
        cd.line([(0, y), (W, y)], fill=_mix(CARD_TOP, CARD_BOT, y / H))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([W - 260, -140, W + 140, 200], fill=(*accent, 50))
    glow = glow.filter(ImageFilter.GaussianBlur(60))
    card = Image.alpha_composite(card.convert("RGBA"), glow)
    img = Image.new("RGBA", (W, H), (*OUTSIDE, 255))
    img.paste(card, (0, 0), _rounded(W, H))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, W - 3, H - 3], radius=RADIUS, outline=_mix(accent, (0, 0, 0), 0.5), width=2)
    rgb = img.convert("RGB")
    _brackets(rgb, accent)
    return rgb


def _pill(d, x, y, text, font, fill, text_fill, outline=None):
    tw, _ = _text_size(text, font)
    w = tw + 30
    box = [x, y, x + w, y + 28]
    if outline:
        d.rounded_rectangle(box, radius=14, fill=fill, outline=outline, width=1)
    else:
        d.rounded_rectangle(box, radius=14, fill=fill)
    d.text((x + 15, y + 14), text, font=font, fill=text_fill, anchor="lm")
    return x + w + 10


def _badge_layer(status, accent):
    # small status badge on the bottom-right of the big circle
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy, r = ICON_CX + 44, ICON_CY + 44, 19
    d.ellipse([cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3], fill=(*RING_FILL, 255))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*accent, 255))
    ink = (*RING_FILL, 255)
    if status == "accepted":
        d.line([(cx - 8, cy), (cx - 2, cy + 6), (cx + 9, cy - 7)], fill=ink, width=4, joint="curve")
    elif status == "denied":
        d.line([(cx - 7, cy - 7), (cx + 7, cy + 7)], fill=ink, width=4)
        d.line([(cx + 7, cy - 7), (cx - 7, cy + 7)], fill=ink, width=4)
    else:
        d.ellipse([cx - 8, cy - 8, cx + 8, cy + 8], outline=ink, width=3)
        d.line([(cx, cy), (cx, cy - 5)], fill=ink, width=3)
        d.line([(cx, cy), (cx + 4, cy + 2)], fill=ink, width=3)
    return layer


def _status_text(st, position, applicant, app_id, subtitle, f=FRAMES):
    accent = st["accent"]
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    pf = font(13)
    _pill(d, TEXT_X, 22, st["word"].upper(), pf, (*accent, 255), DARK_TEXT)
    _typed(d, (TEXT_X, 58), st["title"], f, _fit_font(st["title"], 44, TEXT_W), (*WHITE, 255), 4, 18)
    _typed(d, (TEXT_X, 110), subtitle, f, font(15, False), (*MUTED, 255), 10, 24)
    _typed(d, (TEXT_X, 138), "APPLICANT", f, font(12), (*MUTED, 255), 12, 16)
    name = str(applicant)[:40]
    _typed(d, (TEXT_X, 154), name, f, _fit_font(name, 20, TEXT_W), (*WHITE, 255), 14, 24)
    if f >= 24:
        x = _pill(d, TEXT_X, 196, str(position)[:30].upper(), pf, (*accent, 255), DARK_TEXT)
        _pill(d, x, 196, f"APPLICATION #{app_id}", pf, (*PILL_BG, 255), (*WHITE, 255),
              outline=(*PILL_EDGE, 255))
    return layer


def render_application_gif(status, *, position, applicant, app_id, avatar=None, subtitle=None, style=None):
    """Card for an application that is pending, accepted or denied.
    avatar: raw image bytes of the applicant's avatar, or None to show the status icon.
    """
    st = STATUS.get(status, STATUS["pending"])
    accent = st["accent"]
    base = _status_base(accent).convert("RGBA")
    av = _avatar_layer(avatar)
    icon_layer = None if av is not None else _icon_layer(st["icon"], accent)
    sub = subtitle or st["subtitle"]
    badge = _badge_layer(status, accent)
    mask = _rounded(W, H)
    glow_mask = _glow_mask(W, H, ICON_CX, ICON_CY, ICON_R + 2)
    style_name = _card_style(status)
    glow = _glow_layer(accent, W, H, ICON_CX, ICON_CY)
    frames = []
    for f in range(FRAMES):
        frame = Image.alpha_composite(base, _frame_glow(f, glow, style_name, glow_mask))
        frame = Image.alpha_composite(frame, _frame_sparkles(f, accent, style_name))
        frame = Image.alpha_composite(frame, _frame_pulse(f, accent, style_name))
        if av is not None:
            frame = Image.alpha_composite(frame, av)
        elif icon_layer is not None:
            frame = Image.alpha_composite(frame, _frame_icon(icon_layer, f))
        if f >= 14:
            frame = Image.alpha_composite(frame, _fade(badge, _ease_out(min(1.0, (f - 14) / 8)), 0))
        shine = _frame_shine(f, mask)
        if shine is not None:
            frame = Image.alpha_composite(frame, shine)
        frame = Image.alpha_composite(frame, _status_text(st, position, applicant, app_id, sub, f))
        frames.append(frame.convert("RGB"))
    return _restyle(_to_gif(_quantize(frames)), style or _style_for(status))


def _question_layer(f, position, number, total, col, qlines, qf, hint, hf):
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    pf = font(13)
    nx = _pill(d, 24, 22, f"QUESTION {number} / {total}", pf, (*col, 255), DARK_TEXT)
    _typed(d, (nx + 4, 36), str(position)[:40], f, font(15, False), (*MUTED, 255), 2, 10, anchor="lm")
    pct = f"{round((number - 1) / total * 100)}%"
    pctf = font(26)
    pw, _ = _text_size(pct, pctf)
    _typed(d, (W - 28 - pw, 36), pct, f, pctf, (*WHITE, 255), 4, 14, anchor="lm")

    gap = 8
    seg_w = (W - 48 - gap * (total - 1)) / total
    pulse = 0.5 - 0.5 * math.cos(2 * math.pi * f / FRAMES)
    for i in range(total):
        x0 = 24 + i * (seg_w + gap)
        x1 = x0 + seg_w
        if i < number - 1:
            d.rounded_rectangle([x0, 64, x1, 70], radius=3, fill=(*col, 255))
        elif i == number - 1:
            d.rounded_rectangle([x0, 64, x1, 70], radius=3, fill=(*col, int(110 + 145 * pulse)))
        else:
            d.rounded_rectangle([x0, 64, x1, 70], radius=3, fill=DIM)

    # the question types in line by line
    total_chars = sum(len(line) for line in qlines)
    typed_chars = round(total_chars * _build(f, 6, 24))
    n = typed_chars
    y = 100
    caret = None
    for line in qlines:
        take = min(len(line), max(0, n))
        n -= take
        if take:
            d.text((36, y), line[:take], font=qf, fill=(*WHITE, 255), anchor="lt")
            caret = (36 + _text_size(line[:take], qf)[0] + 2, y)
        y += 40
    if 0 < typed_chars < total_chars and caret:
        ch = _text_size("Ag", qf)[1]
        d.rectangle([caret[0], caret[1], caret[0] + 2, caret[1] + ch], fill=(*WHITE, 255))

    d.rounded_rectangle([24, 204, W - 24, 240], radius=18, fill=INPUT_BG, outline=INPUT_EDGE, width=1)
    _typed(d, (42, 222), hint, f, hf, (*MUTED, 255), 14, 26, anchor="lm")
    if f >= 26 and (f // 9) % 2 == 0:
        caret_x = 42 + _text_size(hint, hf)[0] + 8
        d.rectangle([caret_x, 212, caret_x + 2, 232], fill=(*col, 255))
    return layer


def render_question_gif(*, position, number, total, question, accent="gold",
                        hint="Type your answer in this chat · up to 500 characters", style=None):
    """Card shown in the applicant's DMs for one question, e.g. QUESTION 1 / 5."""
    col = ACCENTS.get(accent, GOLD) if isinstance(accent, str) else accent
    total = max(1, int(total))
    number = min(max(1, int(number)), total)
    base = _plain_base(col).convert("RGBA")
    mask = _rounded(W, H)
    glow_mask = _glow_mask(W, H)
    style_name = _card_style(position)
    glow = _glow_layer(col, W, H, W - 60, 30)
    qsize = 32
    while qsize > 22 and len(_wrap(question, font(qsize), W - 72, max_lines=99)) > 2:
        qsize -= 2
    qf = font(qsize)
    qlines = _wrap(question, qf, W - 72, max_lines=2)
    hf = font(15, False)

    frames = []
    for f in range(FRAMES):
        frame = Image.alpha_composite(base, _frame_glow(f, glow, style_name, glow_mask))
        frame = Image.alpha_composite(frame, _question_layer(f, position, number, total, col, qlines, qf, hint, hf))
        shine = _frame_shine(f, mask)
        if shine is not None:
            frame = Image.alpha_composite(frame, shine)
        frames.append(frame.convert("RGB"))
    return _restyle(_to_gif(_quantize(frames)), style or _style_for(position))


# ---------- tic-tac-toe win card ----------

TTT_CELL = 31  # size of one board square, in pixels


def _ttt_origin():
    """Top-left corner of the 3x3 board, centred on the icon ring."""
    return ICON_CX - TTT_CELL * 1.5, ICON_CY - TTT_CELL * 1.5


def _ttt_cell_center(idx):
    left, top = _ttt_origin()
    c, r = idx % 3, idx // 3
    return left + (c + 0.5) * TTT_CELL, top + (r + 0.5) * TTT_CELL


def _ttt_board_layer(board, line, col, p, f):
    """The board: grid, X and O marks, and the winning line drawn across it up to progress p."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    left, top = _ttt_origin()
    grid = (*MUTED, 120)
    for k in (1, 2):
        x = left + k * TTT_CELL
        y = top + k * TTT_CELL
        d.line([(x, top), (x, top + 3 * TTT_CELL)], fill=grid, width=2)
        d.line([(left, y), (left + 3 * TTT_CELL, y)], fill=grid, width=2)

    arm = TTT_CELL * 0.3
    rad = TTT_CELL * 0.32
    for idx, mark in enumerate(board):
        if not mark:
            continue
        cx, cy = _ttt_cell_center(idx)
        if mark == "X":
            d.line([(cx - arm, cy - arm), (cx + arm, cy + arm)], fill=(*col, 255), width=4)
            d.line([(cx + arm, cy - arm), (cx - arm, cy + arm)], fill=(*col, 255), width=4)
        else:
            d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(*col, 255), width=4)

    if line and p > 0:
        x0, y0 = _ttt_cell_center(line[0])
        x1, y1 = _ttt_cell_center(line[2])
        ex, ey = x0 + (x1 - x0) * p, y0 + (y1 - y0) * p
        # once the line is complete it gently pulses, so the win stays visible
        pulse = 0.75 + 0.25 * math.sin(2 * math.pi * f / FRAMES) if p >= 1 else 1.0
        bright = _mix(col, (255, 255, 255), 0.45)
        d.line([(x0, y0), (ex, ey)], fill=(*bright, int(255 * pulse)), width=5)
    return ov


def render_tictactoe_win_gif(board, line, winner, name, style=None):
    """Animated win card for Tic-Tac-Toe.

    board:  the nine squares, each "X", "O" or None
    line:   the three square indexes of the winning line, e.g. (0, 4, 8)
    winner: "X" (red) or "O" (blue)
    name:   the winner's display name
    """
    col = ACCENTS["red"] if winner == "X" else ACCENTS["blue"]
    base = _card_base(col).convert("RGBA")
    style_name = _card_style(f"ttt-{winner}")
    glow = _glow_layer(col, W, H, ICON_CX, ICON_CY)
    glow_mask = _glow_mask(W, H, ICON_CX, ICON_CY, ICON_R + 2)
    mask = _rounded(W, H)

    frames = []
    for f in range(FRAMES):
        p = _build(f, 2, 20)  # the winning line is drawn in the first half of the loop
        frame = Image.alpha_composite(base, _frame_glow(f, glow, style_name, glow_mask))
        frame = Image.alpha_composite(frame, _frame_sparkles(f, col, style_name))
        frame = Image.alpha_composite(frame, _ttt_board_layer(board, line, col, p, f))
        shine = _frame_shine(f, mask)
        if shine is not None:
            frame = Image.alpha_composite(frame, shine)
        frame = Image.alpha_composite(frame, _text_layer(
            "Tic-Tac-Toe", "Winner!", [("Winner", name)], [("Well played", True)], col, f))
        frames.append(frame.convert("RGB"))
    return _restyle(_to_gif(_quantize(frames), [FRAME_MS] * FRAMES), style or _style_for(f"ttt-{winner}"))


# ---------- module cards: AutoMod, logs and other bot menus ----------

LOG_CARDS = {
    "messages": ("clipboard", "silver"),
    "invites": ("star", "blue"),
    "members": ("profile", "green"),
    "channels": ("command", "gold"),
    "roles": ("shield", "gold"),
    "voice": ("bell", "blue"),
    "commands": ("gear", "gold"),
}


def render_module_card(icon, *, kicker, title, fields=(), accent="gold", style=None):
    """Any bot module card. Fields are trimmed so the text always fits on the card."""
    shown = [(str(name)[:40], str(value)[:120] or "-") for name, value in list(fields)[:4]]
    return render_card_gif(icon, kicker=str(kicker)[:60], title=str(title)[:60], fields=shown,
                           accent=accent, style=style)


def render_log_card(category, guild_name, label, title, fields=()):
    """A log event card. Each log category has its own icon and colour in LOG_CARDS."""
    icon, accent = LOG_CARDS.get(category, ("clipboard", "gold"))
    return render_module_card(icon, kicker=f"{guild_name} · {label} log", title=title, fields=fields, accent=accent)


def render_automod_card(guild_name, title, fields=(), accent="gold"):
    return render_module_card("shield", kicker=f"{guild_name} · AutoMod", title=title, fields=fields, accent=accent)


def render_logs_card(guild_name, title, fields=(), accent="gold"):
    return render_module_card("clipboard", kicker=f"{guild_name} · Logs", title=title, fields=fields, accent=accent)


# ---------- Cats & Fishing: blocky Minecraft world, Steve, catch card and cat command cards ----------

STEVE_FRAMES = 28
STEVE_MS = 90
STEVE_P = 4                 # pixels per Minecraft "pixel" on Steve
MC_BLOCK = 12               # size of one world block in pixels
SX, SY = 200, 62            # Steve's head position
HORIZON = 172
TARGET = (430, 200)         # where the bobber lands
SKIN, HAIR, SHIRT, PANTS = (232, 183, 147), (92, 58, 36), (0, 178, 178), (50, 62, 150)
EYE, IRIS, MOUTH = (245, 245, 245), (63, 100, 190), (150, 90, 70)
WOOD, WOOD_D, ROD_C = (160, 120, 70), (108, 78, 40), (118, 78, 40)
_WATER = [(44, 96, 210), (52, 108, 222), (38, 86, 196)]
_WATER_DEEP = [(28, 70, 170), (32, 76, 180)]
_SAND = [(222, 208, 150), (212, 198, 140)]
_GRASS_TOP = [(96, 168, 60), (88, 158, 54), (104, 176, 66)]
_DIRT = [(134, 96, 67), (122, 86, 60)]
RARITY_ACCENT = {"common": "silver", "uncommon": "green", "rare": "blue", "epic": "red", "legendary": "gold"}
CAT_CARD_STYLE = {
    "health": ("hourglass", "blue"), "leaderboard": ("trophy", "gold"), "rarity": ("stats", "gold"),
    "collection": ("clipboard", "green"), "fish_rarity": ("diamond", "blue"),
    "inventory": ("receipt", "gold"), "spawn": ("star", "red"),
}


def _a(c):
    return tuple(c) if len(c) == 4 else tuple(c) + (255,)


def _block(d, x, y, u, v, w, h, c):
    """A Steve body part: a block with a darker bottom and right edge so it reads as 3D."""
    P = STEVE_P
    x0, y0 = x + u * P, y + v * P
    x1, y1 = x + (u + w) * P - 1, y + (v + h) * P - 1
    d.rectangle([x0, y0, x1, y1], fill=_a(c))
    edge = tuple(max(0, int(k * 0.72)) for k in c[:3]) + (255,)
    d.line([(x0, y1), (x1, y1)], fill=edge, width=1)
    d.line([(x1, y0), (x1, y1)], fill=edge, width=1)


def _steve_boat(d, x, y):
    """Blocky Steve sitting in an oak boat, with both arms and a hair fringe."""
    P = STEVE_P
    d.polygon([(x - 8 * P, y + 20 * P), (x + 16 * P, y + 20 * P),
               (x + 12 * P, y + 27 * P), (x - 4 * P, y + 27 * P)], fill=_a(WOOD))
    d.line([(x - 7 * P, y + 23 * P), (x + 15 * P, y + 23 * P)], fill=_a(WOOD_D), width=2)
    _block(d, x, y, 0, 20, 8, 4, PANTS)
    _block(d, x, y, 8, 20, 6, 4, PANTS)
    _block(d, x, y, 0, 8, 8, 12, SHIRT)
    _block(d, x, y, -2, 8, 2, 8, SHIRT)      # left arm
    _block(d, x, y, -2, 16, 2, 4, SKIN)
    _block(d, x, y, 8, 8, 2, 8, SHIRT)       # right arm
    _block(d, x, y, 8, 16, 2, 4, SKIN)
    _block(d, x, y, 0, 0, 8, 8, SKIN)        # head
    _block(d, x, y, 0, 0, 8, 2, HAIR)        # hair
    _block(d, x, y, 0, 2, 1, 2, HAIR)        # fringe
    _block(d, x, y, 1, 4, 2, 2, EYE)
    _block(d, x, y, 5, 4, 2, 2, EYE)
    _block(d, x, y, 2, 4, 1, 2, IRIS)
    _block(d, x, y, 5, 4, 1, 2, IRIS)
    _block(d, x, y, 3, 6, 2, 1, MOUTH)


def _hand():
    return (SX + 9 * STEVE_P + 2, SY + 18 * STEVE_P)


def _tip(a):
    hx, hy = _hand()
    r = math.radians(a)
    return (hx + 130 * math.cos(r), hy + 130 * math.sin(r))


def _bobber(d, x, y):
    d.rectangle([x - 4, y - 4, x + 4, y + 4], fill=(220, 40, 40, 255))


def _ripple(d, x, y, r):
    d.ellipse([x - r, y - r / 3, x + r, y + r / 3], outline=(220, 240, 255, 200), width=2)


def _mc_row_colour(bx, by, f):
    """One world block colour. Water blocks shimmer by swapping shades over time."""
    h = (bx * 73856093 ^ by * 19349663) & 0xFFFF
    if by < 3:
        return _GRASS_TOP[h % len(_GRASS_TOP)]
    if by == 3:
        return _DIRT[h % len(_DIRT)]
    if by == 4:
        return _SAND[h % len(_SAND)]
    shade = _WATER if by < 8 else _WATER_DEEP
    return shade[(f // 3 + (h % 3)) % len(shade)]


@lru_cache(maxsize=4)
def _mc_world(shimmer):
    """The blocky world for one shimmer step: sky, grass shore, sand, then water blocks."""
    cols, rows = W // MC_BLOCK + 1, H // MC_BLOCK + 1
    im = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    d = ImageDraw.Draw(im)
    horizon_rows = HORIZON // MC_BLOCK
    for by in range(rows):
        for bx in range(cols):
            if by < horizon_rows - 2:
                col = (120, 180, 255)
            elif by < horizon_rows:
                col = _mc_row_colour(bx, 0, 0)
            else:
                col = _mc_row_colour(bx, by - horizon_rows + 4, shimmer)
            d.rectangle([bx * MC_BLOCK, by * MC_BLOCK, bx * MC_BLOCK + MC_BLOCK - 1,
                         by * MC_BLOCK + MC_BLOCK - 1], fill=col + (255,))
    d.rectangle([600, 12, 660, 60], fill=(255, 236, 120, 255))  # blocky sun
    return im


def _sea_frame(f):
    """A blocky Minecraft water scene, with light sparkles drifting across the water."""
    fr = _mc_world((f // 3) % 3).copy()
    d = ImageDraw.Draw(fr)
    for row in range(HORIZON // MC_BLOCK + 1, H // MC_BLOCK):
        for bx in range(0, W // MC_BLOCK + 1):
            if (bx + row + f // 4) % 9 == 0:
                x0, y0 = bx * MC_BLOCK, row * MC_BLOCK
                d.rectangle([x0 + 2, y0 + 2, x0 + 5, y0 + 4], fill=(150, 200, 255, 255))
    return fr


def _fish_img(path, size):
    if not path:
        return None
    try:
        im = Image.open(path).convert("RGBA")
        im.thumbnail((size, size), Image.LANCZOS)
        return im
    except OSError:
        return None


def render_steve_fishing(fish_path, label, rarity):
    """Steve casts, waits, gets a bite, reels in. Lasts about 4 seconds."""
    fish = _fish_img(fish_path, 64)
    hand = _hand()
    frames = []
    for f in range(STEVE_FRAMES):
        fr = _sea_frame(f)
        d = ImageDraw.Draw(fr)
        dip = 12 if 18 <= f < 20 else 0
        if f < 6:
            a = -110 + 85 * _ease_out(f / 6)
            bobber = _tip(a)
        elif f < 12:
            a = -25
            x0, y0 = _tip(a)
            t = _ease_out((f - 6) / 6)
            bobber = (x0 + (TARGET[0] - x0) * t, y0 + (TARGET[1] - y0) * t - 60 * math.sin(math.pi * t))
        else:
            a = -25 if f < 20 else -25 - 35 * _ease_out((f - 20) / 8)
            bobber = (TARGET[0], TARGET[1] + 3 * math.sin(f * 0.9) + dip)
        tip = _tip(a)
        if f >= 20:  # reeling in: the bobber drifts toward the rod
            t = _ease_out((f - 20) / 8)
            bobber = (TARGET[0] + (tip[0] - TARGET[0]) * t * 0.5, TARGET[1] + (tip[1] - TARGET[1]) * t * 0.5)
        if 12 <= f < 20:
            _ripple(d, TARGET[0], TARGET[1] + 6, 8 + (f % 6) * 3)
        _steve_boat(d, SX, SY)
        d.line([hand, tip], fill=_a(ROD_C), width=4)
        d.line([tip, bobber], fill=(235, 235, 235, 255), width=1)
        _bobber(d, *bobber)
        if 18 <= f < 22:
            d.text((SX + 70, SY - 14), "!", font=font(34), fill=(255, 220, 40, 255))
        if fish is not None and f >= 20:
            fp = (bobber[0], bobber[1] + 18)
            if f >= 24:
                t = _ease_out((f - 24) / 4)
                fp = (fp[0] + (tip[0] - fp[0]) * t, fp[1] + (tip[1] - fp[1]) * t)
            fr.alpha_composite(fish, (int(fp[0] - fish.width / 2), int(fp[1] - fish.height / 2)))
        d.text((20, 18), "Steve is fishing..." if f < 18 else "Got a bite!", font=font(20), fill=(255, 255, 255, 255))
        if f >= 24:
            d.text((W / 2, H - 28), f"{label} · {rarity}", font=font(20), fill=(255, 255, 255, 255), anchor="mm")
        frames.append(fr.convert("RGB"))
    return _to_gif(_quantize(frames), [STEVE_MS] * STEVE_FRAMES)


@lru_cache(maxsize=1)
def _steve_idle():
    frames = []
    for f in range(24):
        fr = _sea_frame(f // 2)
        d = ImageDraw.Draw(fr)
        bob = round(2 * math.sin(2 * math.pi * f / 24))
        tip = _tip(-25)
        _steve_boat(d, SX, SY + bob)
        d.line([_hand(), tip], fill=_a(ROD_C), width=4)
        d.line([tip, TARGET], fill=(235, 235, 235, 255), width=1)
        _bobber(d, TARGET[0], TARGET[1] + bob / 2)
        d.text((20, 18), "Steve is waiting for a bite", font=font(20), fill=(255, 255, 255, 255))
        frames.append(fr.convert("RGB"))
    return _to_gif(_quantize(frames), [90] * 24).getvalue()


def render_steve_idle():
    """Steve sitting in the boat, waiting. Returns a BytesIO. Cached after the first call."""
    return io.BytesIO(_steve_idle())


def render_catch_card(fish_path, label, rarity):
    """The catch result: the fish in the ring, coloured by rarity."""
    return render_card_gif("star", kicker="Steve's catch", title=label,
                           fields=[("Rarity", rarity.title())], pills=[("Caught in the sea", True)],
                           accent=RARITY_ACCENT.get(rarity, "gold"), mascot=fish_path, style="classic")


def render_cat_command_card(kind, title, fields=(), mascot=None):
    """One card for any cat or fish command. kind picks the icon and colour; mascot is an image path."""
    icon, accent = CAT_CARD_STYLE.get(kind, ("star", "gold"))
    shown = [(str(n)[:40], str(v)[:60] or "-") for n, v in list(fields)[:2]]
    return render_card_gif(icon, kicker=f"Cats & Fishing · {kind.replace('_', ' ').title()}",
                           title=str(title)[:40], fields=shown, pills=[("Sniper", False)],
                           accent=accent, mascot=mascot)
