"""Makes animated GIFs from a description and a motion. Local only: no API, no cost.

Words in the description pick the subject, colours and background.
Words in the motion pick how things move. Everything is drawn with Pillow from
fixed shapes and the icons in gifcards.py, so the output matches the other cards.
Nothing from user text is ever run as code.
"""

import io
import math
import re
from functools import lru_cache

from PIL import Image, ImageDraw

import gifcards

WIDTH = HEIGHT = 360
FRAMES = 36
FRAME_MS = 50
MIN_FRAMES, MAX_FRAMES = 6, 48
MAX_ELEMENTS = 30
MAX_BYTES = 8 * 1024 * 1024
SHAPES = {"circle", "ellipse", "rect", "polygon", "line", "text", "icon", "ring", "sparkle"}
EASES = {"linear", "loop"}
PROP_RANGES = {"x": (-0.5, 1.5), "y": (-0.5, 1.5), "scale": (0.05, 4.0),
               "rotation": (-3600.0, 3600.0), "opacity": (0.0, 1.0)}


class GifError(Exception):
    """A problem the person can understand. The message is shown to them."""


COLOURS = {
    "gold": (240, 185, 43), "silver": (192, 198, 204), "red": (237, 66, 69),
    "green": (87, 242, 135), "blue": (88, 101, 242), "purple": (155, 89, 182),
    "pink": (255, 122, 181), "orange": (255, 140, 40), "cyan": (60, 220, 230),
    "white": (245, 245, 245), "black": (30, 30, 36), "yellow": (250, 220, 60),
    "brown": (140, 96, 60), "teal": (0, 150, 140), "mint": (170, 240, 200),
    "peach": (255, 200, 170), "lilac": (200, 170, 240),
}
ALIASES = {"grey": "silver", "gray": "silver", "violet": "purple", "magenta": "pink",
           "aqua": "cyan", "turquoise": "teal", "lime": "green", "navy": "blue"}
GOLD = COLOURS["gold"]
SILVER = COLOURS["silver"]
SPARKLE = (255, 246, 220)
NAVY = (12, 16, 34)
LIGHT = (236, 238, 244)
CREAM = (255, 246, 232)

ICON_WORDS = {"star": "star", "diamond": "diamond", "shield": "shield", "trophy": "trophy",
              "gift": "gift", "bell": "bell", "gear": "gear", "ticket": "ticket", "lock": "lock",
              "receipt": "receipt", "calendar": "calendar", "pin": "pin", "pencil": "pencil"}
SHAPE_WORDS = {"orb": "circle", "ball": "circle", "planet": "circle", "moon": "circle",
               "sun": "circle", "circle": "circle", "triangle": "triangle",
               "square": "square", "box": "square", "heart": "heart", "hearts": "heart",
               "drop": "drop", "raindrop": "drop", "cloud": "cloud", "flower": "flower"}
RING_WORDS = {"ring", "rings", "halo", "hoop", "hoops"}
TWO_RING_WORDS = {"rings", "hoops", "two"}
SPARKLE_WORDS = {"sparkle", "sparkles", "sparkling", "twinkle", "twinkles", "glitter", "shimmer", "stars"}
DARK_WORDS = {"dark", "night", "navy", "midnight", "black"}
LIGHT_WORDS = {"light", "cream", "pastel", "soft"}

SPIN_WORDS = {"spin", "spins", "spinning", "rotate", "rotates", "rotating", "turn", "turns",
              "twirl", "twirls", "rotation"}
PULSE_WORDS = {"pulse", "pulses", "pulsing", "pulsate", "grow", "grows", "growing", "breathe",
               "breathes", "breathing", "beat", "beats", "size", "bigger", "smaller"}
BOUNCE_WORDS = {"bounce", "bounces", "bouncing", "hop", "hops", "jump", "jumps", "float",
                "floats", "floating", "bob", "bobs"}
SWING_WORDS = {"wobble", "wobbles", "wobbling", "shake", "shakes", "shaking", "sway", "sways",
               "swing", "swings", "swinging", "tilt", "tilts", "rock", "rocks", "wiggle", "wiggles"}
SWEEP_WORDS = {"sweep", "sweeps", "shine", "shines", "shining", "glint", "glints", "glimmer",
               "flash", "flashes", "glow", "glows", "light"}
BLINK_WORDS = {"blink", "blinks", "blinking", "fade", "fades", "fading", "twinkle", "flicker"}
ORBIT_WORDS = {"orbit", "orbits", "orbiting", "circle", "circles", "around"}


@lru_cache(maxsize=64)
def icon_image(name, colour):
    """A 140px icon from gifcards.py, drawn in one colour on a transparent background."""
    return gifcards._icon_layer(name, colour)


# ---------- checking a spec (every shape and number passes through here) ----------

def clamp(value, lo, hi, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(number):
        return default
    return max(lo, min(hi, number))


def to_rgb(value, default):
    if isinstance(value, (tuple, list)) and len(value) == 3:
        try:
            return tuple(max(0, min(255, int(v))) for v in value)
        except (TypeError, ValueError):
            return default
    if isinstance(value, str):
        h = value.strip().lstrip("#")
        if len(h) == 6:
            try:
                return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
            except ValueError:
                return default
    return default


def clean_points(raw):
    if not isinstance(raw, list):
        return []
    points = []
    for p in raw[:24]:
        if isinstance(p, (list, tuple)) and len(p) == 2:
            points.append((clamp(p[0], -1, 1, 0.0), clamp(p[1], -1, 1, 0.0)))
    return points


def clean_animate(raw):
    out = {}
    if not isinstance(raw, dict):
        return out
    for prop, spec in raw.items():
        if prop not in PROP_RANGES or not isinstance(spec, dict):
            continue
        if "from" not in spec or "to" not in spec:
            continue
        lo, hi = PROP_RANGES[prop]
        ease = spec.get("ease") if spec.get("ease") in EASES else "loop"
        out[prop] = (clamp(spec["from"], lo, hi, lo), clamp(spec["to"], lo, hi, hi), ease)
    return out


def clean_element(raw):
    shape = raw.get("shape")
    if shape not in SHAPES:
        return None
    name = raw.get("name")
    if shape == "icon" and name not in gifcards.ICONS:
        return None
    el = {
        "shape": shape,
        "name": name if shape == "icon" else None,
        "x": clamp(raw.get("x"), -0.5, 1.5, 0.5),
        "y": clamp(raw.get("y"), -0.5, 1.5, 0.5),
        "w": clamp(raw.get("w"), 0.01, 2.0, 0.2),
        "h": clamp(raw.get("h"), 0.01, 2.0, 0.2),
        "x2": clamp(raw.get("x2"), -0.5, 1.5, 0.8),
        "y2": clamp(raw.get("y2"), -0.5, 1.5, 0.8),
        "color": to_rgb(raw.get("color"), (255, 255, 255)),
        "outline": to_rgb(raw.get("outline"), None),
        "width": clamp(raw.get("width"), 0.0, 0.2, 0.0),
        "text": str(raw.get("text", ""))[:40],
        "size": clamp(raw.get("size"), 0.02, 0.5, 0.1),
        "points": clean_points(raw.get("points")),
        "rotation": clamp(raw.get("rotation"), -3600.0, 3600.0, 0.0),
        "opacity": clamp(raw.get("opacity"), 0.0, 1.0, 1.0),
        "phase": clamp(raw.get("phase"), 0.0, 1.0, 0.0),
        "animate": clean_animate(raw.get("animate")),
    }
    if shape == "polygon" and len(el["points"]) < 3:
        return None
    if shape == "text" and not el["text"]:
        return None
    return el


def clean_spec(raw):
    if not isinstance(raw, dict):
        raise GifError("Something went wrong planning that GIF. Try again.")
    items = raw.get("elements")
    if not isinstance(items, list):
        items = []
    elements = []
    for item in items[:MAX_ELEMENTS]:
        if isinstance(item, dict):
            el = clean_element(item)
            if el:
                elements.append(el)
    if not elements:
        raise GifError("I couldn't work out anything to draw. Describe the subject a little more.")
    return {
        "background": to_rgb(raw.get("background"), NAVY),
        "frames": int(clamp(raw.get("frames"), MIN_FRAMES, MAX_FRAMES, FRAMES)),
        "duration": int(clamp(raw.get("duration_ms"), 20, 200, FRAME_MS)),
        "elements": elements,
    }


# ---------- subject outlines (canvas units, centred on 0,0) ----------

def _heart_points():
    pts = []
    for i in range(36):
        t = 2 * math.pi * i / 36
        x = 16 * math.sin(t) ** 3
        y = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
        pts.append((x / 50 * 1.0, (y + 2) / 50 * 1.0))
    return pts


def _star_points(points=5, outer=0.26, inner=0.11):
    pts = []
    for i in range(points * 2):
        r = outer if i % 2 == 0 else inner
        a = math.radians(-90 + i * 180 / points)
        pts.append((r * math.cos(a), r * math.sin(a)))
    return pts


def _drop_points():
    pts = [(0.0, -0.28)]
    for i in range(1, 24):
        t = math.radians(-60 + i * 300 / 24)
        pts.append((0.16 * math.cos(t), 0.08 + 0.16 * math.sin(t)))
    return pts


def _flower_points():
    pts = []
    for i in range(48):
        a = 2 * math.pi * i / 48
        r = 0.12 + 0.12 * abs(math.cos(2.5 * a))
        pts.append((r * math.cos(a), r * math.sin(a)))
    return pts


# ---------- planning from words ----------

def _colours_in(words):
    out = []
    for w in words:
        w = ALIASES.get(w, w)
        if w in COLOURS:
            out.append(COLOURS[w])
    return out


def plan(description, motion):
    """Turns the two descriptions into a spec. Unknown words are ignored; there is always a fallback."""
    dwords = re.findall(r"[a-z]+", (description or "").lower())
    dset = set(dwords)
    mwords = set(re.findall(r"[a-z]+", (motion or "").lower()))
    if not dset:
        raise GifError("Describe what the GIF should show, for example: a gold star that spins.")

    colours = _colours_in(dwords)
    main = colours[0] if colours else GOLD
    accent = colours[1] if len(colours) > 1 else SILVER
    light = bool(dset & LIGHT_WORDS) or ("background" in dset and "white" in dset)
    bg = CREAM if light and not (dset & DARK_WORDS) else NAVY
    if "background" in dset:
        bg_words = [w for w in dwords]
        bg_c = _colours_in(bg_words[bg_words.index("background") + 1:][:1])
        if bg_c:
            bg = bg_c[0]

    icon = next((ICON_WORDS[w] for w in dwords if w in ICON_WORDS), None)
    shape = next((SHAPE_WORDS[w] for w in dwords if w in SHAPE_WORDS), None)
    has_rings = bool(dset & RING_WORDS)
    has_sparkles = bool(dset & SPARKLE_WORDS)

    elements = []

    if has_rings:
        swing = bool(mwords & SWING_WORDS)
        count = 2 if (dset & TWO_RING_WORDS) else 1
        tilts = [20, -40]
        for i in range(count):
            base = tilts[i]
            if swing:
                anim = {"rotation": {"from": base - 25, "to": base + 25, "ease": "loop"}}
                phase = 0.5 * i
            else:
                direction = 360 if i == 0 else -360
                anim = {"rotation": {"from": base, "to": base + direction, "ease": "linear"}}
                phase = 0.0
            elements.append({"shape": "ring", "x": 0.5, "y": 0.5, "w": 0.78, "h": 0.26,
                             "rotation": base, "color": accent, "width": 0.018,
                             "phase": phase, "animate": anim})

    if icon:
        subject = {"shape": "icon", "name": icon, "x": 0.5, "y": 0.5, "w": 0.5, "color": main}
    elif shape == "triangle":
        subject = {"shape": "polygon", "x": 0.5, "y": 0.5,
                   "points": [[0, -0.22], [0.2, 0.16], [-0.2, 0.16]], "color": main}
    elif shape == "square":
        subject = {"shape": "rect", "x": 0.5, "y": 0.5, "w": 0.4, "h": 0.4, "color": main}
    elif shape == "heart":
        subject = {"shape": "polygon", "x": 0.5, "y": 0.5, "points": _heart_points(),
                   "color": main, "outline": tuple(max(0, c - 60) for c in main), "width": 0.01}
    elif shape == "drop":
        subject = {"shape": "polygon", "x": 0.5, "y": 0.5, "points": _drop_points(), "color": main}
    elif shape == "flower":
        subject = {"shape": "polygon", "x": 0.5, "y": 0.5, "points": _flower_points(), "color": main}
    elif shape == "cloud":
        subject = {"shape": "ellipse", "x": 0.5, "y": 0.5, "w": 0.46, "h": 0.26, "color": (250, 250, 252)}
    elif shape == "circle":
        subject = {"shape": "circle", "x": 0.5, "y": 0.5, "w": 0.42, "color": main}
    else:
        subject = {"shape": "polygon", "x": 0.5, "y": 0.5, "points": _star_points(), "color": main}

    anim = {}
    if mwords & SPIN_WORDS:
        anim["rotation"] = {"from": 0, "to": 360, "ease": "linear"}
    elif mwords & SWING_WORDS:
        anim["rotation"] = {"from": -12, "to": 12, "ease": "loop"}
    if mwords & PULSE_WORDS:
        anim["scale"] = {"from": 0.9, "to": 1.08, "ease": "loop"}
    if mwords & BOUNCE_WORDS:
        anim["y"] = {"from": 0.46, "to": 0.54, "ease": "loop"}
    if mwords & BLINK_WORDS:
        anim["opacity"] = {"from": 0.35, "to": 1.0, "ease": "loop"}
    if not anim and not has_rings:
        anim["rotation"] = {"from": 0, "to": 360, "ease": "linear"}  # no motion given: slow spin
    subject["animate"] = anim
    elements.append(subject)

    if has_sparkles or (mwords & ORBIT_WORDS):
        count = 6
        for i in range(count):
            ang = 2 * math.pi * i / count
            elements.append({"shape": "sparkle",
                             "x": round(0.5 + 0.36 * math.cos(ang), 3),
                             "y": round(0.5 + 0.36 * math.sin(ang), 3),
                             "w": 0.09, "color": SPARKLE, "phase": i / count,
                             "animate": {"opacity": {"from": 0.15, "to": 1.0, "ease": "loop"}}})

    if mwords & SWEEP_WORDS:
        elements.append({"shape": "rect", "x": -0.3, "y": 0.5, "w": 0.22, "h": 1.8,
                         "rotation": 20, "color": (255, 255, 255), "opacity": 0.22,
                         "animate": {"x": {"from": -0.3, "to": 1.3, "ease": "linear"}}})

    return clean_spec({"background": bg, "frames": FRAMES, "duration_ms": FRAME_MS,
                       "elements": elements})


# ---------- drawing ----------

def local_points(el):
    """Outline of a shape, as offsets from its centre in canvas units."""
    shape = el["shape"]
    if shape == "circle":
        r = el["w"] / 2
        return [(r * math.cos(a), r * math.sin(a)) for a in (2 * math.pi * i / 48 for i in range(48))]
    if shape in ("ellipse", "ring"):
        rx, ry = el["w"] / 2, el["h"] / 2
        return [(rx * math.cos(a), ry * math.sin(a)) for a in (2 * math.pi * i / 48 for i in range(48))]
    if shape == "rect":
        hw, hh = el["w"] / 2, el["h"] / 2
        return [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    if shape == "sparkle":
        r = el["w"] / 2
        star = [(0, -1), (0.22, -0.22), (1, 0), (0.22, 0.22), (0, 1), (-0.22, 0.22), (-1, 0), (-0.22, -0.22)]
        return [(x * r, y * r) for x, y in star]
    return el["points"]


def to_pixels(points, cx, cy, scale, rotation):
    a = math.radians(rotation)
    c, s = math.cos(a), math.sin(a)
    out = []
    for px, py in points:
        px, py = px * scale, py * scale
        out.append(((cx + px * c - py * s) * WIDTH, (cy + px * s + py * c) * HEIGHT))
    return out


def props_at(el, t):
    """Property values for one element at time t, where t runs 0 to 1 over the whole loop."""
    t = (t + el["phase"]) % 1.0
    p = {"x": el["x"], "y": el["y"], "scale": 1.0,
         "rotation": el["rotation"], "opacity": el["opacity"]}
    for prop, (a, b, ease) in el["animate"].items():
        k = t if ease == "linear" else (1 - math.cos(2 * math.pi * t)) / 2
        p[prop] = a + (b - a) * k
    return p


@lru_cache(maxsize=64)
def font_for(pixels):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=pixels)
    except TypeError:
        return ImageFont.load_default()


def draw_element(img, el, p):
    alpha = int(255 * max(0.0, min(1.0, p["opacity"])))
    if alpha == 0:
        return img
    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    fill = el["color"] + (alpha,)
    outline = (el["outline"] + (alpha,)) if el["outline"] else None
    line_w = max(1, round(el["width"] * WIDTH)) if el["width"] else 2

    if el["shape"] == "icon":
        n = max(4, round(140 * el["w"] / 0.3 * p["scale"]))
        im = icon_image(el["name"], el["color"]).resize((n, n), Image.LANCZOS)
        if p["rotation"]:
            im = im.rotate(p["rotation"], resample=Image.BICUBIC)
        im.putalpha(im.getchannel("A").point(lambda v: int(v * alpha / 255)))
        layer.paste(im, (round(p["x"] * WIDTH - im.width / 2), round(p["y"] * HEIGHT - im.height / 2)), im)
    elif el["shape"] == "line":
        dx, dy = p["x"] - el["x"], p["y"] - el["y"]
        d.line([((el["x"] + dx) * WIDTH, (el["y"] + dy) * HEIGHT),
                ((el["x2"] + dx) * WIDTH, (el["y2"] + dy) * HEIGHT)], fill=fill, width=line_w)
    elif el["shape"] == "text":
        font = font_for(max(6, int(el["size"] * HEIGHT * p["scale"])))
        left, top, right, bottom = d.textbbox((0, 0), el["text"], font=font)
        tw, th = right - left, bottom - top
        d.text((p["x"] * WIDTH - tw / 2 - left, p["y"] * HEIGHT - th / 2 - top),
               el["text"], font=font, fill=fill)
    elif el["shape"] == "ring":
        pts = to_pixels(local_points(el), p["x"], p["y"], p["scale"], p["rotation"])
        d.line(pts + [pts[0]], fill=fill, width=line_w, joint="curve")
    else:
        pts = to_pixels(local_points(el), p["x"], p["y"], p["scale"], p["rotation"])
        d.polygon(pts, fill=fill)
        if outline:
            d.line(pts + [pts[0]], fill=outline, width=line_w, joint="curve")

    return Image.alpha_composite(img, layer)


def render(spec):
    frames = []
    n = spec["frames"]
    for i in range(n):
        t = i / n
        img = Image.new("RGBA", (WIDTH, HEIGHT), spec["background"] + (255,))
        for el in spec["elements"]:
            img = draw_element(img, el, props_at(el, t))
        frames.append(img.convert("RGB").quantize(colors=128))
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:],
                   duration=spec["duration"], loop=0, disposal=2)
    data = buf.getvalue()
    if len(data) > MAX_BYTES:
        raise GifError("That GIF came out too big. Ask for something simpler.")
    return data


def make_gif(description, motion):
    """Returns GIF bytes or raises GifError. Blocking, so call it from a thread (asyncio.to_thread)."""
    return render(plan(description, motion))
