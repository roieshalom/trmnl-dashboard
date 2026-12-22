#!/usr/bin/env python3
"""
Layout-driven renderer for the TRMNL 7.5" OG dashboard (800x480, 1-bit).

Reads layout.json (produced by the local editor), draws each widget into its
grid rectangle, and writes:
    public/images/trmnl-<hash>.png   the dashboard image
    public/api/display               JSON the device polls (refresh_rate 1800)
    public/api/setup                 first-boot registration JSON

The GitHub Action runs this and deploys public/ to Cloudflare with wrangler.
"""

import glob
import hashlib
import io
import json
import math
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

# ---------------------------------------------------------------------------
# Paths / config
# ---------------------------------------------------------------------------
HERE        = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR  = os.path.join(HERE, "public")
IMAGES_DIR  = os.path.join(PUBLIC_DIR, "images")
API_DIR     = os.path.join(PUBLIC_DIR, "api")
LAYOUT_PATH = os.environ.get("LAYOUT_PATH", os.path.join(HERE, "layout.json"))

BASE_URL = os.environ.get(
    "BASE_URL", "https://trmnl-dashboard.roiesh.workers.dev"
).rstrip("/")

MAX_PNG_BYTES = 90_000

DEFAULT_LAYOUT = {
    "canvas": {"width": 800, "height": 480},
    "grid": {"cols": 6, "rows": 4},
    "location": {"label": "Berlin", "latitude": 52.52, "longitude": 13.405,
                 "timezone": "Europe/Berlin"},
    "refresh_rate": 1800,
    "show_borders": True,
    "widgets": [
        {"id": "w1", "type": "date",             "col": 0, "row": 0, "cols": 6, "rows": 1, "options": {}},
        {"id": "w2", "type": "weather_now",      "col": 0, "row": 1, "cols": 3, "rows": 3, "options": {}},
        {"id": "w3", "type": "weather_forecast", "col": 3, "row": 1, "cols": 3, "rows": 3, "options": {}},
    ],
}


def load_layout():
    try:
        with open(LAYOUT_PATH) as fh:
            return json.load(fh)
    except Exception as exc:
        print(f"layout.json not loaded ({exc}); using default.")
        return DEFAULT_LAYOUT


# ---------------------------------------------------------------------------
# Fonts (DejaVu on the Ubuntu CI runner; Arial fallback on macOS)
# ---------------------------------------------------------------------------
FONT_CANDIDATES = {
    "regular": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ],
    "bold": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ],
}
_FONT_CACHE = {}


def load_font(style, size):
    size = max(8, int(size))
    key = (style, size)
    if key not in _FONT_CACHE:
        for path in FONT_CANDIDATES[style]:
            if os.path.exists(path):
                _FONT_CACHE[key] = ImageFont.truetype(path, size)
                break
        else:
            _FONT_CACHE[key] = ImageFont.load_default()
    return _FONT_CACHE[key]


def text_wh(draw, text, font):
    b = draw.textbbox((0, 0), text, font=font)
    return b[2] - b[0], b[3] - b[1]


def fit_font(draw, text, max_w, max_h, style="regular", start=48, mn=11):
    """Largest font (<= start) whose text fits in max_w x max_h."""
    size = int(start)
    while size > mn:
        f = load_font(style, size)
        w, h = text_wh(draw, text, f)
        if w <= max_w and h <= max_h:
            return f
        size -= 2
    return load_font(style, mn)


def wrap_text(draw, text, font, max_w):
    lines, cur = [], ""
    for word in text.split():
        test = (cur + " " + word).strip()
        if text_wh(draw, test, font)[0] <= max_w or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def fit_wrapped(draw, text, max_w, max_h, style="regular", start=40, mn=11, lh_mult=1.15):
    """Largest font whose word-wrapped text fits the box; returns (font, lines, line_h).
    Both dimensions are enforced: a single word that can't be broken (e.g. the
    quote-marked „Ich") must still fit max_w, or the font shrinks. Otherwise a
    tall-but-narrow tile would pick a big font to fill the height and let a long
    word spill sideways into the next tile -- worse with the device's wider
    DejaVu font than with Arial in the Mac preview."""
    size = int(start)
    while size >= mn:
        f = load_font(style, size)
        line_h = text_wh(draw, "Ag", f)[1] * lh_mult
        lines = wrap_text(draw, text, f, max_w)
        widest = max((text_wh(draw, ln, f)[0] for ln in lines), default=0)
        if len(lines) * line_h <= max_h and widest <= max_w:
            return f, lines, line_h
        size -= 2
    f = load_font(style, mn)
    return f, wrap_text(draw, text, f, max_w), text_wh(draw, "Ag", f)[1] * lh_mult


def draw_block(d, lines, x, y, w, h, font, line_h, align="left", valign="top"):
    """Stack lines in (x,y,w,h) with a given line height and vertical alignment."""
    total = len(lines) * line_h
    if valign == "middle":
        cy = y + max(0, (h - total) / 2)
    elif valign == "bottom":
        cy = y + max(0, h - total)
    else:
        cy = y
    for ln in lines:
        draw_line(d, ln, x, cy, w, font, align)
        cy += line_h


# ---------------------------------------------------------------------------
# Weather (Open-Meteo, free, no key) -- fetched once, shared by all widgets
# ---------------------------------------------------------------------------
WMO = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain",
    65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain", 71: "Light snow",
    73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Rain showers",
    81: "Rain showers", 82: "Violent showers", 85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "Thunderstorm", 99: "Thunderstorm + hail",
}

WMO_DE = {
    0: "Klarer Himmel", 1: "Meist klar", 2: "Teils bewölkt", 3: "Bedeckt",
    45: "Nebel", 48: "Reifnebel", 51: "Leichter Niesel", 53: "Niesel",
    55: "Starker Niesel", 56: "Gefrierender Niesel", 57: "Gefrierender Niesel",
    61: "Leichter Regen", 63: "Regen", 65: "Starker Regen", 66: "Gefrierender Regen",
    67: "Gefrierender Regen", 71: "Leichter Schnee", 73: "Schnee", 75: "Starker Schnee",
    77: "Schneegriesel", 80: "Regenschauer", 81: "Regenschauer", 82: "Heftige Schauer",
    85: "Schneeschauer", 86: "Schneeschauer", 95: "Gewitter", 96: "Gewitter",
    99: "Gewitter + Hagel",
}

# --- i18n -------------------------------------------------------------------
import re as _re

WD = {
    "en": ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"],
    "de": ["MONTAG", "DIENSTAG", "MITTWOCH", "DONNERSTAG", "FREITAG", "SAMSTAG", "SONNTAG"],
}
I18N = {
    "WEATHER": {"en": "WEATHER", "de": "WETTER"},
    "FORECAST": {"en": "FORECAST", "de": "VORHERSAGE"},
    "High": {"en": "High", "de": "Hoch"}, "Low": {"en": "Low", "de": "Tief"},
    "Rain": {"en": "Rain", "de": "Regen"},
    "TODAY": {"en": "TODAY", "de": "HEUTE"},
    "THISWEEK": {"en": "THIS WEEK", "de": "DIESE WOCHE"},
    "JOKE": {"en": "JOKE OF THE DAY", "de": "WITZ DES TAGES"},
    "QUOTE": {"en": "QUOTE OF THE DAY", "de": "SPRICHWORT"},
    "no_today": {"en": "No events today", "de": "Keine Termine heute"},
    "no_week": {"en": "No events this week", "de": "Keine Termine diese Woche"},
    "cal_off": {"en": "Calendar not connected", "de": "Kalender nicht verbunden"},
    "wx_na": {"en": "Weather unavailable", "de": "Wetter nicht verfügbar"},
}
_DE_NAMES = {
    "Monday": "Montag", "Tuesday": "Dienstag", "Wednesday": "Mittwoch",
    "Thursday": "Donnerstag", "Friday": "Freitag", "Saturday": "Samstag", "Sunday": "Sonntag",
    "Mon": "Mo", "Tue": "Di", "Wed": "Mi", "Thu": "Do", "Fri": "Fr", "Sat": "Sa", "Sun": "So",
    "January": "Januar", "February": "Februar", "March": "März", "April": "April",
    "May": "Mai", "June": "Juni", "July": "Juli", "August": "August",
    "September": "September", "October": "Oktober", "November": "November", "December": "Dezember",
    "Jan": "Jan", "Feb": "Feb", "Mar": "Mär", "Apr": "Apr", "Jun": "Jun", "Jul": "Jul",
    "Aug": "Aug", "Sep": "Sep", "Oct": "Okt", "Nov": "Nov", "Dec": "Dez",
}


def L(key, lang):
    return I18N[key].get(lang, I18N[key]["en"])


def fmt_date(now, fmt, lang):
    s = now.strftime(fmt)
    if lang == "de":
        s = _re.sub(r"[A-Za-z]+", lambda m: _DE_NAMES.get(m.group(0), m.group(0)), s)
    return s


def get_weather(loc):
    import time
    for attempt in range(3):
        try:
            r = requests.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": loc["latitude"], "longitude": loc["longitude"],
                    "current": "temperature_2m,weather_code",
                    "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                    "timezone": loc["timezone"], "forecast_days": 1,
                },
                timeout=20,
            )
            r.raise_for_status()
            d = r.json()
            rain = d["daily"]["precipitation_probability_max"][0]
            return {
                "temp": round(d["current"]["temperature_2m"]),
                "code": int(d["current"]["weather_code"]),
                "desc": WMO.get(int(d["current"]["weather_code"]), "Unknown"),
                "high": round(d["daily"]["temperature_2m_max"][0]),
                "low": round(d["daily"]["temperature_2m_min"][0]),
                "rain": None if rain is None else int(rain),
            }
        except Exception as exc:
            print(f"Weather fetch failed (attempt {attempt + 1}): {exc}")
            time.sleep(2)
    return None


# ---------------------------------------------------------------------------
# Widget renderers -- each draws inside a padded rect (x, y, w, h).
# `style` (per widget): align left/center/right, weight bold/regular,
# size (fixed px, 0 = auto-fit), pad, border.
# ---------------------------------------------------------------------------
def draw_line(d, text, x, y, w, font, align="left"):
    tw = text_wh(d, text, font)[0]
    if align == "center":
        tx = x + max(0, (w - tw) // 2)
    elif align == "right":
        tx = x + max(0, w - tw)
    else:
        tx = x
    d.text((tx, y), text, font=font, fill=0)


def _simple(d, rect, txt, style, default_weight):
    """Shared renderer for single-string widgets (date, text)."""
    x, y, w, h = rect
    weight = style.get("weight", default_weight)
    size = int(style.get("size") or 0)
    f = load_font(weight, size) if size else fit_font(d, txt, w, h, weight, start=h)
    th = text_wh(d, txt, f)[1]
    valign = style.get("valign", "top")
    ty = y + (h - th) // 2 if valign == "middle" else (y + h - th if valign == "bottom" else y)
    draw_line(d, txt, x, ty, w, f, style.get("align", "left"))


def draw_date(d, rect, opts, ctx, style):
    txt = fmt_date(ctx["now"], opts.get("format", "%a %d.%m.%Y"),
                   style.get("lang", "en")).upper()
    _simple(d, rect, txt, style, "bold")


def draw_text(d, rect, opts, ctx, style):
    _simple(d, rect, opts.get("content", "Text"), style, "regular")


# Curated, kid-friendly English jokes. One per day, chosen by day-of-year,
# so it rotates on its own and works offline.
KID_PUNS = [
    "Why did the scarecrow win an award? He was outstanding in his field!",
    "What do you call cheese that isn't yours? Nacho cheese!",
    "Why can't you give Elsa a balloon? She will let it go!",
    "What do you call a fish with no eyes? A fsh!",
    "Why did the bicycle fall over? It was two-tired!",
    "What do you call a bear with no teeth? A gummy bear!",
    "Why did the math book look sad? It had too many problems!",
    "What's orange and sounds like a parrot? A carrot!",
    "Why did the banana go to the doctor? It wasn't peeling well!",
    "What do you call a sleeping dinosaur? A dino-snore!",
    "Why can't a nose be 12 inches long? Then it would be a foot!",
    "What did one wall say to the other? Meet you at the corner!",
    "Why are ghosts bad at lying? You can see right through them!",
    "What do you call a magic dog? A labracadabrador!",
    "Why did the cookie go to the hospital? It felt crummy!",
    "What has ears but cannot hear? A cornfield!",
    "Why did the student eat his homework? It was a piece of cake!",
    "What do you call a boomerang that won't come back? A stick!",
    "Why do bees have sticky hair? They use honeycombs!",
    "What's a cat's favorite color? Purr-ple!",
    "Why did the tomato turn red? It saw the salad dressing!",
    "What do you call two birds in love? Tweethearts!",
    "What did the ocean say to the beach? Nothing, it just waved!",
    "Why did the golfer bring two pairs of pants? In case he got a hole in one!",
    "What do you call a dinosaur with a big vocabulary? A thesaurus!",
    "Why was the broom late? It over-swept!",
    "What's a skeleton's least favorite room? The living room!",
    "Why did the frog take the bus? His car got toad!",
    "What do you call a pile of cats? A meow-ntain!",
    "Why did the picture go to jail? It was framed!",
]

KID_PUNS_DE = [
    "Was ist grün und klopft an der Tür? Ein Klopfsalat!",
    "Was ist gelb und kann nicht schwimmen? Ein Bagger!",
    "Was ist ein Keks unter einem Baum? Ein schattiges Plätzchen!",
    "Was sagt ein Mathebuch zum anderen? „Ich habe so viele Probleme!“",
    "Was ist weiß und stört beim Frühstück? Eine Lawine!",
    "Warum hat der Marienkäfer immer gute Laune? Weil er die Punkte schon hat!",
    "Was macht ein Clown im Büro? Faxen!",
    "Warum können Geister so schlecht lügen? Weil man durch sie hindurchschaut!",
    "Was ist rot und schlecht für die Zähne? Ein Ziegelstein!",
    "Was macht ein Pirat am Computer? Er drückt die Enter-Taste!",
    "Was sitzt auf dem Baum und ruft „Aha“? Ein Uhu mit Sprachfehler!",
    "Was sagt die Null zur Acht? „Schöner Gürtel!“",
    "Warum geht die Sonne jeden Abend unter? Weil sie müde ist!",
    "Was ist braun und sitzt im Wald? Ein Igel beim Picknick!",
    "Was ist rund, gelb und lacht den ganzen Tag? Ein Smiley!",
    "Was ist orange und klingt wie ein Papagei? Eine Karotte!",
    "Was ruft ein Keks, wenn er hinfällt? „Oh, Krümel!“",
    "Welcher Fisch kann am besten rechnen? Ein Vier-Flosser!",
    "Was ist grün und läuft durch den Garten? Ein Rennsalat!",
    "Was ist blau und steht am Straßenrand? Eine Frostbeule!",
]


def draw_daily_pun(d, rect, opts, ctx, style):
    x, y, w, h = rect
    doy = ctx["now"].timetuple().tm_yday
    lang = style.get("lang", "en")
    puns = KID_PUNS_DE if lang == "de" else KID_PUNS
    pun = puns[doy % len(puns)]
    align = style.get("align", "left")
    weight = style.get("weight", "regular")

    valign = style.get("valign", "top")
    lh_mult = float(style.get("line_height", 1.05))

    top = y
    if opts.get("show_title", True) and h > 54:
        hdr = opts.get("title", L("JOKE", lang))
        hf = fit_font(d, hdr, w, h * 0.16, "bold", start=max(12, int(h * 0.15)))
        draw_line(d, hdr, x, y, w, hf, align)
        top = y + text_wh(d, hdr, hf)[1] + int(style.get("title_gap", max(18, int(h * 0.07))))

    avail = (y + h) - top
    f, lines, lh = fit_wrapped(d, pun, w, avail, weight, start=avail, lh_mult=lh_mult)
    draw_block(d, lines, x, top, w, avail, f, lh, align, valign)


# Daily German proverb (Sprichwort). The text lives in quotes.json next to this
# file -- hand-screened to be kid-appropriate -- so you can edit the list without
# touching code. One is shown per day, chosen by day-of-year, so it rotates on
# its own and needs no network.
_QUOTES_CACHE = None


def _load_quotes():
    global _QUOTES_CACHE
    if _QUOTES_CACHE is None:
        try:
            with open(os.path.join(HERE, "quotes.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            _QUOTES_CACHE = {
                "quotes": [q for q in data.get("quotes", []) if str(q).strip()],
                "label": data.get("label"),
            }
        except Exception as exc:
            print(f"quotes.json not loaded ({exc})")
            _QUOTES_CACHE = {"quotes": [], "label": None}
    return _QUOTES_CACHE


def draw_quote(d, rect, opts, ctx, style):
    x, y, w, h = rect
    data = _load_quotes()
    quotes = data["quotes"]
    lang = style.get("lang", "en")
    align = style.get("align", "left")
    weight = style.get("weight", "regular")
    valign = style.get("valign", "top")
    lh_mult = float(style.get("line_height", 1.1))

    if not quotes:
        msg = "quotes.json fehlt" if lang == "de" else "quotes.json missing"
        f = fit_font(d, msg, w, h * 0.3, "regular", start=h * 0.2)
        draw_line(d, msg, x, y, w, f, align)
        return

    # Which proverb: normally one per day (by day-of-year). The editor's
    # "Another quote" button sets QUOTE_PICK to preview a different one; the
    # live device never sets it, so it keeps rotating once a day.
    pick = os.environ.get("QUOTE_PICK", "").strip()
    try:
        idx = int(pick) % len(quotes) if pick else ctx["now"].timetuple().tm_yday % len(quotes)
    except ValueError:
        idx = ctx["now"].timetuple().tm_yday % len(quotes)
    quote = f"„{quotes[idx]}“"          # wrap in German quote marks „ "

    # Title above the motto, in a smaller font than the motto itself.
    title = opts.get("title") or ("Motto des Tages" if lang == "de" else "Motto of the day")
    show_title = opts.get("show_title", True) and h > 70
    title_h = max(14, int(h * 0.16)) if show_title else 0
    gap = max(6, int(h * 0.05)) if show_title else 0

    avail = h - title_h - gap
    mf, lines, lh = fit_wrapped(d, quote, w, avail, weight, start=avail, lh_mult=lh_mult)

    top = y
    if show_title:
        # Title fits its strip, but never bigger than ~65% of the motto font,
        # so the motto always stays the largest thing in the tile.
        tf = fit_font(d, title, w, title_h, "bold", start=title_h)
        cap = max(10, int(mf.size * 0.65))
        if tf.size > cap:
            tf = load_font("bold", cap)
        draw_line(d, title, x, y, w, tf, align)
        top = y + text_wh(d, title, tf)[1] + gap

    draw_block(d, lines, x, top, w, (y + h) - top, mf, lh, align,
               valign if valign != "top" else "middle")


# --- Moon phase -------------------------------------------------------------
# Computed locally, no network: a short HTML page is all mondphase.info/api
# serves, and the moon's phase is exact astronomy. Reference new moon
# 2000-01-06 18:14 UTC; synodic month 29.530588853 days. Accurate to a few
# hours, which is plenty for a once-a-day e-ink tile, and it can never break
# because a website changed.
SYNODIC = 29.530588853
_NEW_MOON_REF = datetime(2000, 1, 6, 18, 14, tzinfo=ZoneInfo("UTC"))

MOON_NAMES = {
    "en": ["New Moon", "Waxing Crescent", "First Quarter", "Waxing Gibbous",
           "Full Moon", "Waning Gibbous", "Last Quarter", "Waning Crescent"],
    "de": ["Neumond", "Zunehmende Sichel", "Erstes Viertel", "Zunehmender Mond",
           "Vollmond", "Abnehmender Mond", "Letztes Viertel", "Abnehmende Sichel"],
}
MOON_TREND = {
    "en": {"wax": "Waxing", "wane": "Waning"},
    "de": {"wax": "Zunehmend", "wane": "Abnehmend"},   # filling / emptying
}


def moon_info(now):
    """Return (frac, illum, waxing, idx). frac runs 0 (new) -> 0.5 (full) -> 1."""
    days = (now.astimezone(ZoneInfo("UTC")) - _NEW_MOON_REF).total_seconds() / 86400.0
    frac = (days % SYNODIC) / SYNODIC
    illum = 0.5 * (1 - math.cos(2 * math.pi * frac))       # lit fraction 0..1
    waxing = frac < 0.5
    idx = int(frac * 8 + 0.5) % 8                           # 0..7 phase bucket
    return frac, illum, waxing, idx


def draw_moon_disk(img, cx, cy, r, frac):
    """Moon disk centred at (cx,cy), radius r: the lit part filled black (so a
    full moon is a solid disk, a crescent a thin sliver, a new moon an empty
    ring), the rest left white, the whole disk outlined. frac: 0 new .. 0.5
    full .. 1 new. The terminator is the half-ellipse x = ±xc·cos(2π·frac)."""
    d = ImageDraw.Draw(img)
    cos = math.cos(2 * math.pi * frac)
    for dy in range(-r, r + 1):
        xc = int(round(math.sqrt(max(0.0, r * r - dy * dy))))
        if xc <= 0:
            continue
        if frac < 0.5:                       # waxing: lit on the right
            xt = int(round(xc * cos))
            x0, x1 = xt, xc                  # lit spans terminator -> right limb
        else:                                # waning: lit on the left
            xt = int(round(-xc * cos))
            x0, x1 = -xc, xt                 # lit spans left limb -> terminator
        if x1 >= x0:
            d.line([(cx + x0, cy + dy), (cx + x1, cy + dy)], fill=0)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=0, width=2)


def _moon_text(d, x, y, w, h, name, sub, align, valign):
    nf = fit_font(d, name, w, h * 0.52, "bold", start=h * 0.52)
    sf = fit_font(d, sub, w, h * 0.3, "regular", start=h * 0.3)
    nh = text_wh(d, name, nf)[1]
    sh = text_wh(d, sub, sf)[1]
    gap = max(3, int(h * 0.08))
    total = nh + gap + sh
    if valign == "middle":
        cy = y + max(0, (h - total) // 2)
    elif valign == "bottom":
        cy = y + max(0, h - total)
    else:
        cy = y
    draw_line(d, name, x, cy, w, nf, align)
    draw_line(d, sub, x, cy + nh + gap, w, sf, align)


def draw_moon(d, rect, opts, ctx, style):
    x, y, w, h = rect
    img = ctx["img"]
    lang = style.get("lang", "en")
    frac, illum, waxing, idx = moon_info(ctx["now"])
    name = MOON_NAMES.get(lang, MOON_NAMES["en"])[idx]
    trend = MOON_TREND.get(lang, MOON_TREND["en"])["wax" if waxing else "wane"]
    sub = f"{trend} · {round(illum * 100)}%"      # filling/emptying + lit %

    wide = w >= h * 1.25
    if wide:
        r = max(8, min(h // 2 - 6, int(w * 0.22)))
        cx = x + r + 4
        cy = y + h // 2
        draw_moon_disk(img, cx, cy, r, frac)
        tx = x + 2 * r + 16
        align = style.get("align", "left")
        _moon_text(d, tx, y, (x + w) - tx, h, name, sub, align, "middle")
    else:
        r = max(8, min(w // 2 - 6, int(h * 0.28)))
        cx = x + w // 2
        cy = y + r + 6
        draw_moon_disk(img, cx, cy, r, frac)
        ty = y + 2 * r + 12
        align = style.get("align", "center")
        _moon_text(d, x, ty, w, (y + h) - ty, name, sub, align, "top")


# --- Countdown (days until a date; defaults to the next Eurovision) ---------
def draw_countdown(d, rect, opts, ctx, style):
    """Big "days until" number with a label beneath. Options:
    date (YYYY-MM-DD target), label (line under the number), sub (small line).
    Defaults target the Eurovision 2027 grand final."""
    from datetime import date as _date
    x, y, w, h = rect
    lang = style.get("lang", "en")
    align = style.get("align", "center")
    valign = style.get("valign", "middle")
    today = ctx["now"].date()

    target = None
    try:
        parts = [int(v) for v in str(opts.get("date", "2027-05-15")).split("-")]
        target = _date(parts[0], parts[1], parts[2])
    except Exception:
        target = None

    if target is None:
        big, label = "?", opts.get("label", "")
    else:
        days = (target - today).days
        if days > 0:
            big = str(days)
            label = opts.get("label") or (
                "Tage bis Eurovision" if lang == "de" else "days until Eurovision")
        elif days == 0:
            big = "Heute!" if lang == "de" else "Today!"
            label = opts.get("label") or "Eurovision"
        else:
            big = "\u2713"                       # already happened
            label = opts.get("label") or (
                "Eurovision vorbei" if lang == "de" else "Eurovision over")

    sub = str(opts.get("sub", "")).strip()
    has_sub = bool(sub)
    gap = max(2, int(h * 0.04))

    # Wide, short tile -> banner: big number on the left, label + sub stacked on
    # its right. Otherwise stack them centred. A short strip wastes its height on
    # three stacked lines, so the banner keeps the number large.
    if w >= h * 1.6:
        nf = fit_font(d, big, int(w * 0.5), h, "bold", start=h)
        nw = text_wh(d, big, nf)[0]
        nh = text_wh(d, big, nf)[1]
        d.text((x, y + (h - nh) // 2), big, font=nf, fill=0)
        tx = x + nw + max(10, int(w * 0.04))
        tw = (x + w) - tx
        lf = fit_font(d, label, tw, h * 0.42, "bold", start=h * 0.42) if label else None
        lh = text_wh(d, label, lf)[1] if label else 0
        sf = fit_font(d, sub, tw, h * 0.3, "regular", start=h * 0.3) if has_sub else None
        sh = text_wh(d, sub, sf)[1] if has_sub else 0
        total = lh + (gap + sh if has_sub else 0)
        ty = y + max(0, (h - total) // 2)
        if label:
            draw_line(d, label, tx, ty, tw, lf, "left")
            ty += lh + gap
        if has_sub:
            draw_line(d, sub, tx, ty, tw, sf, "left")
        return

    nf = fit_font(d, big, w, h * (0.5 if has_sub else 0.6), "bold",
                  start=h * (0.5 if has_sub else 0.6))
    nh = text_wh(d, big, nf)[1]
    lf = fit_font(d, label, w, h * 0.22, "regular", start=h * 0.22) if label else None
    lh = text_wh(d, label, lf)[1] if label else 0
    sf = fit_font(d, sub, w, h * 0.16, "regular", start=h * 0.16) if has_sub else None
    sh = text_wh(d, sub, sf)[1] if has_sub else 0

    total = nh + (gap + lh if label else 0) + (gap + sh if has_sub else 0)
    if valign == "middle":
        cy = y + max(0, (h - total) // 2)
    elif valign == "bottom":
        cy = y + max(0, h - total)
    else:
        cy = y

    draw_line(d, big, x, cy, w, nf, align)
    cy += nh + gap
    if label:
        draw_line(d, label, x, cy, w, lf, align)
        cy += lh + gap
    if has_sub:
        draw_line(d, sub, x, cy, w, sf, align)


def draw_image(d, rect, opts, ctx, style):
    """Fetch an image, dither it to crisp 1-bit, and fit it to the box."""
    x, y, w, h = rect
    canvas = ctx["img"]
    source = opts.get("source", "picsum")
    if source == "url" and opts.get("url"):
        url = opts["url"]
    else:
        day = ctx["now"].strftime("%Y%m%d")     # same photo all day, new each day
        url = f"https://picsum.photos/seed/{day}/{max(2, w)}/{max(2, h)}"
    try:
        r = requests.get(url, timeout=25)
        r.raise_for_status()
        pic = Image.open(io.BytesIO(r.content))
        pic = ImageOps.fit(pic, (max(1, w), max(1, h))).convert("L")  # cover+crop
        if opts.get("contrast", True):
            pic = ImageOps.autocontrast(pic, cutoff=1)
        if opts.get("invert", False):
            pic = ImageOps.invert(pic)
        bw = pic.convert("1").convert("L")       # Floyd-Steinberg dither -> 0/255
        canvas.paste(bw, (x, y))
    except Exception as exc:
        print(f"Image fetch failed: {exc}")
        f = fit_font(d, "Image unavailable", w, h * 0.2, "regular", start=h * 0.18)
        draw_line(d, "Image unavailable", x, y + h // 2, w, f, "center")


# --- Calendar (Google "secret iCal" link; URL from env or a local .ical_url) ---
def _ical_url():
    url = os.environ.get("ICAL_URL")
    if url:
        return url.strip()
    p = os.path.join(HERE, ".ical_url")
    if os.path.exists(p):
        return open(p).read().strip()
    return None


WEEKDAY_DE = ["MONTAG", "DIENSTAG", "MITTWOCH", "DONNERSTAG",
              "FREITAG", "SAMSTAG", "SONNTAG"]


def get_calendar(now):
    """Return (events, error) for the current week (Mon-Sun).
    events = list of {date, time (HH:MM or None), title, all_day}."""
    url = _ical_url()
    if not url:
        return None, "Calendar not connected"
    try:
        import icalendar
        import recurring_ical_events
        r = requests.get(url, timeout=25)
        r.raise_for_status()
        cal = icalendar.Calendar.from_ical(r.content)
        monday = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0)
        end = monday + timedelta(days=7)
        out = []
        for e in recurring_ical_events.of(cal).between(monday, end):
            s = e.get("DTSTART").dt
            title = str(e.get("SUMMARY", "(no title)"))
            if hasattr(s, "hour"):
                st = s.astimezone(now.tzinfo) if s.tzinfo else s
                out.append({"date": st.date(), "time": st.strftime("%H:%M"),
                            "title": title, "all_day": False})
            else:
                out.append({"date": s, "time": None, "title": title, "all_day": True})
        return out, None
    except Exception as exc:
        print(f"Calendar error: {exc}")
        return None, "Calendar unavailable"


def _draw_cal_week(d, x, y, w, h, events, today, lang="en",
                   lh_mult=1.2, valign="top", size_override=0):
    """Weekly view: weekday headers, events below, past days struck.

    Text size is independent of the gaps. The font grows to fill the box
    (bounded by the tile width and height), and line spacing follows the font
    (text height x the line-height multiplier). The old version set the line
    height to tile_height / number_of_rows, which stretched a few rows across
    the whole tile -- big gaps -- while the width-limited font stayed small."""
    from collections import defaultdict
    by_day = defaultdict(list)
    for e in events:
        if e["all_day"]:                      # user wants all-day events ignored
            continue
        by_day[e["date"]].append(e)

    monday = today - timedelta(days=today.weekday())
    groups = []                               # (weekday_label, [titles], struck)
    for i in range(7):
        day = monday + timedelta(days=i)
        evs = sorted(by_day.get(day, []), key=lambda e: (e["time"] or ""))
        if not evs:
            continue
        groups.append((WD[lang][i], [e["title"] for e in evs], day < today))
    if not groups:
        f = fit_font(d, L("no_week", lang), w, h * 0.3, "regular", start=h * 0.2)
        draw_line(d, L("no_week", lang), x, y, w, f, "left")
        return

    lh_mult = min(2.5, max(0.9, lh_mult))     # ignore pathological overrides
    indent = 14

    # Long titles wrap onto several lines instead of forcing the whole view to
    # shrink to fit the longest one on a single line -- that single-line rule
    # was why a bigger Text size "did nothing": one long event capped it.
    def layout_lines(sz):
        """Visual lines (kind, text, struck) with titles wrapped to width, or
        None if a weekday header or an unbreakable word can't fit the width."""
        fb, fr = load_font("bold", sz), load_font("regular", sz)
        out = []
        for label, titles, struck in groups:
            if text_wh(d, label, fb)[0] > w:
                return None
            out.append(("day", label, False))
            for t in titles:
                for wl in wrap_text(d, t, fr, w - indent):
                    if text_wh(d, wl, fr)[0] > w - indent:
                        return None
                    out.append(("event", wl, struck))
            out.append(("sep", "", False))
        if out and out[-1][0] == "sep":
            out.pop()
        return out

    def total_h(sz, lines):
        th = text_wh(d, "Ag", load_font("regular", sz))[1]
        lh = th * lh_mult
        return sum((lh * 0.55 if k == "sep" else lh) for k, _, _ in lines)

    # Largest size whose wrapped lines fit the box. A size_override is honoured
    # but still shrinks if even wrapped it would overflow the tile height.
    size = size_override if size_override else max(12, int(h * 0.26))
    lines = None
    while size > 9:
        ls = layout_lines(size)
        if ls is not None and total_h(size, ls) <= h:
            lines = ls
            break
        size -= 1
    if lines is None:
        size = 9
        lines = layout_lines(9) or []

    fb, fr = load_font("bold", size), load_font("regular", size)
    th = text_wh(d, "Ag", fr)[1]
    line_h = th * lh_mult
    sep_h = line_h * 0.55

    total = total_h(size, lines)
    if valign == "middle":
        cy = y + max(0, (h - total) / 2)
    elif valign == "bottom":
        cy = y + max(0, h - total)
    else:
        cy = y

    for k, t, struck in lines:
        if k == "sep":
            yy = int(cy + sep_h / 2)
            d.line((x, yy, x + w, yy), fill=0, width=1)
            cy += sep_h
        else:
            font = fb if k == "day" else fr
            tx = x if k == "day" else x + indent
            d.text((tx, cy), t, font=font, fill=0)
            if struck:
                tw, _ = text_wh(d, t, font)
                sy = int(cy + th / 2)
                d.line((tx, sy, tx + tw, sy), fill=0, width=2)
            cy += line_h


def draw_calendar(d, rect, opts, ctx, style):
    x, y, w, h = rect
    mode = opts.get("mode", "today")
    lang = style.get("lang", "en")
    align = style.get("align", "left")
    valign = style.get("valign", "top")
    lh_mult = float(style.get("line_height", 1.25))
    size_override = int(style.get("size") or 0)
    events, err = ctx.get("calendar", (None, "…"))
    today = ctx["now"].date()

    top = y
    if opts.get("show_title", True) and h > 50:
        hdr = opts.get("title", L("THISWEEK", lang) if mode == "week" else L("TODAY", lang))
        hf = fit_font(d, hdr, w, h * 0.16, "bold", start=max(12, int(h * 0.15)))
        draw_line(d, hdr, x, y, w, hf, align)
        top = y + text_wh(d, hdr, hf)[1] + int(style.get("title_gap", max(16, int(h * 0.06))))
    avail = (y + h) - top

    if err:
        f = fit_font(d, err, w, min(avail, h * 0.3), "regular", start=h * 0.22)
        draw_line(d, err, x, top, w, f, align)
        return

    if mode == "week":
        _draw_cal_week(d, x, top, w, avail, events or [], today, lang,
                       lh_mult, valign, size_override)
        return

    evs = sorted([e for e in (events or []) if e["date"] == today],
                 key=lambda e: (e["time"] or ""))
    if not evs:
        f = fit_font(d, L("no_today", lang), w, min(avail, h * 0.3), "regular", start=h * 0.22)
        draw_line(d, L("no_today", lang), x, top, w, f, align)
        return
    lines = [(f"{e['time']}  {e['title']}" if e["time"] else f"• {e['title']}")
             for e in evs[:int(opts.get("max", 6))]]
    lh_mult = min(2.5, max(0.9, lh_mult))      # ignore pathological overrides

    def _fits_w(sz):
        ff = load_font("regular", sz)
        return all(text_wh(d, ln, ff)[0] <= w for ln in lines)

    def _total_h(sz):
        return text_wh(d, "Ag", load_font("regular", sz))[1] * lh_mult * len(lines)

    # Grow the font to fill the box (bounded by width and stacked height), the
    # same way as the week view, so a couple of events read large with tight
    # spacing instead of tiny text spread across the tile.
    size = size_override if size_override else max(12, int(avail * 0.9 / max(1, len(lines))))
    while size > 9 and not (_fits_w(size) and _total_h(size) <= avail):
        size -= 1
    f = load_font("regular", max(9, size))
    lh = text_wh(d, "Ag", f)[1] * lh_mult
    draw_block(d, lines, x, top, w, avail, f, lh, align, valign)


def _bvg_stop_id(name):
    r = requests.get("https://v6.bvg.transport.rest/locations",
                     params={"query": name, "results": 1, "stops": "true",
                             "addresses": "false", "poi": "false"}, timeout=20)
    r.raise_for_status()
    d = r.json()
    return d[0]["id"] if d else None


BVG_MIN_LEAD_MIN = 5          # hide buses leaving sooner than this (can't catch them)


def get_bvg(opts, now):
    """Return (departures, error). departures = list of (datetime, line, dest)."""
    stop = opts.get("stop")
    if not stop:
        return None, "No stop set"
    try:
        sid = stop if str(stop).isdigit() else _bvg_stop_id(stop)
        if not sid:
            return None, "Stop not found"
        params = {"duration": 120, "results": 40}
        direction = opts.get("direction")
        if direction:                          # filter toward a stop (not headsign)
            did = direction if str(direction).isdigit() else _bvg_stop_id(direction)
            if did:
                params["direction"] = did
        r = requests.get(f"https://v6.bvg.transport.rest/stops/{sid}/departures",
                         params=params, timeout=20)
        r.raise_for_status()
        data = r.json()
        deps = data.get("departures", data if isinstance(data, list) else [])
        line = (opts.get("line") or "").lower()
        out = []
        for dep in deps:
            ln = ((dep.get("line") or {}).get("name") or "")
            dest = dep.get("direction") or ""
            if line and ln.lower() != line:
                continue
            when = dep.get("when") or dep.get("plannedWhen")
            if not when:
                continue
            dt = datetime.fromisoformat(when)
            if dt < now + timedelta(minutes=BVG_MIN_LEAD_MIN):
                continue                            # leaving too soon to catch
            out.append((dt, ln, dest))
        out.sort(key=lambda t: t[0])
        return out, None
    except Exception as exc:
        print(f"BVG error: {exc}")
        return None, "BVG unavailable"


def draw_bus_icon(d, x, y, s):
    w = int(s * 1.5)
    lw = max(2, int(s * 0.09))
    d.rounded_rectangle([x, y, x + w, y + s], radius=int(s * 0.18),
                        outline=0, width=lw)
    d.line([x + lw, y + int(s * 0.42), x + w - lw, y + int(s * 0.42)],
           fill=0, width=max(1, int(s * 0.07)))          # window strip
    r = max(2, int(s * 0.12))
    for cx in (x + int(w * 0.28), x + int(w * 0.72)):     # wheels
        d.ellipse([cx - r, y + s - r, cx + r, y + s + r], fill=0)


def draw_bvg(d, rect, opts, ctx, style):
    x, y, w, h = rect
    now = ctx["now"]
    line = opts.get("line") or ""
    direction = opts.get("direction") or ""
    deps, err = get_bvg(opts, now)

    row_h = h / 2
    # Row 1: bus icon + "LINE -> DIRECTION"
    header = (f"{line} → {direction}").strip().strip("→").strip() or "BVG"
    icon_s = int(min(row_h * 0.6, 34))
    hx = x + int(icon_s * 1.5) + 10
    hf = fit_font(d, header, max(10, w - (hx - x)), row_h * 0.8, "bold", start=row_h * 0.8)
    _, th = text_wh(d, header, hf)
    draw_bus_icon(d, x, y + int((row_h - icon_s) / 2), icon_s)
    d.text((hx, y + int((row_h - th) / 2)), header, font=hf, fill=0)

    # Row 2: times, comma-separated
    if err or not deps:
        msg = err or "No departures"
        f = fit_font(d, msg, w, row_h * 0.7, "regular", start=row_h * 0.6)
        d.text((x, int(y + row_h + (row_h - text_wh(d, msg, f)[1]) / 2)), msg, font=f, fill=0)
        return
    times = ", ".join(t.strftime("%H:%M") for t, _, _ in deps[:int(opts.get("count", 3))])
    tf = fit_font(d, times, w, row_h * 0.7, "bold", start=row_h * 0.7)
    _, th2 = text_wh(d, times, tf)
    d.text((x, int(y + row_h + (row_h - th2) / 2)), times, font=tf, fill=0)


def draw_weather_now(d, rect, opts, ctx, style):
    x, y, w, h = rect
    align = style.get("align", "left")
    lang = style.get("lang", "en")
    wx = ctx["weather"]
    hdr = f"{L('WEATHER', lang)} · {ctx['loc']['label']}"
    hf = fit_font(d, hdr, w, h * 0.2, "bold", start=h * 0.18)
    _, hh = text_wh(d, hdr, hf)
    draw_line(d, hdr, x, y, w, hf, align)
    top = y + hh + max(6, int(h * 0.04))

    if not wx:
        f = fit_font(d, L("wx_na", lang), w, h * 0.3, "regular", start=h * 0.2)
        draw_line(d, L("wx_na", lang), x, top, w, f, align)
        return

    desc = (WMO_DE if lang == "de" else WMO).get(wx.get("code"), wx.get("desc", ""))
    body_h = (y + h) - top
    temp = f"{wx['temp']}°"
    tf = fit_font(d, temp, w, body_h * 0.58, "bold", start=body_h * 0.58)
    draw_line(d, temp, x, top, w, tf, align)
    df = fit_font(d, desc, w, body_h * 0.28, "regular", start=body_h * 0.28)
    draw_line(d, desc, x, top + int(body_h * 0.66), w, df, align)


def draw_rain_icon(d, x, y, s):
    # A rain-cloud glyph: a cloud silhouette with three streaks of rain below,
    # drawn to fill an s-by-s box with top-left at (x, y).
    cw = s
    ch = s * 0.6                         # cloud band height
    base = y + ch                        # flat bottom of the cloud
    r1, r2, r3 = ch * 0.42, ch * 0.30, ch * 0.34     # centre, left, right puffs
    cxl, cxc, cxr = x + cw * 0.30, x + cw * 0.52, x + cw * 0.72
    d.ellipse([cxc - r1, base - 2 * r1, cxc + r1, base], fill=0)
    d.ellipse([cxl - r2, base - 2 * r2, cxl + r2, base], fill=0)
    d.ellipse([cxr - r3, base - 2 * r3, cxr + r3, base], fill=0)
    d.rectangle([x + cw * 0.18, base - r2 * 1.3, x + cw * 0.82, base], fill=0)
    lw = max(2, int(s * 0.08))
    ry0, ry1 = base + s * 0.1, y + s
    for fx in (0.34, 0.52, 0.70):        # three diagonal rain streaks
        sx = x + cw * fx
        d.line([sx + s * 0.05, ry0, sx - s * 0.05, ry1], fill=0, width=lw)


def draw_weather_forecast(d, rect, opts, ctx, style):
    x, y, w, h = rect
    align = style.get("align", "left")
    lang = style.get("lang", "en")
    wx = ctx["weather"]
    fhdr = L("FORECAST", lang)
    hf = fit_font(d, fhdr, w, h * 0.2, "bold", start=h * 0.18)
    _, hh = text_wh(d, fhdr, hf)
    draw_line(d, fhdr, x, y, w, hf, align)
    top = y + hh + max(6, int(h * 0.04))

    if not wx:
        f = fit_font(d, L("wx_na", lang), w, h * 0.3, "regular", start=h * 0.2)
        draw_line(d, L("wx_na", lang), x, top, w, f, align)
        return

    temp = f"{wx['high']}°-{wx['low']}°"
    rain = "--" if wx["rain"] is None else f"{wx['rain']}%"

    avail = (y + h) - top
    line_h = avail / 2
    icon_s = int(line_h * 0.6)
    gap = max(4, int(icon_s * 0.35))
    # One font size that fits both lines (rain line minus the icon's room).
    f1 = fit_font(d, temp, w, line_h * 0.8, "regular", start=line_h * 0.8)
    f2 = fit_font(d, rain, max(10, w - icon_s - gap), line_h * 0.8,
                  "regular", start=line_h * 0.8)
    lf = f1 if f1.size <= f2.size else f2

    # Line 1: X°-Y°
    draw_line(d, temp, x, top, w, lf, align)

    # Line 2: raindrop + ZZ%
    tw, th = text_wh(d, rain, lf)
    group_w = icon_s + gap + tw
    if align == "center":
        gx = x + (w - group_w) / 2
    elif align == "right":
        gx = x + w - group_w
    else:
        gx = x
    ry = top + line_h
    draw_rain_icon(d, int(gx), int(ry + (line_h - icon_s) / 2), icon_s)
    d.text((int(gx + icon_s + gap), int(ry + (line_h - th) / 2)),
           rain, font=lf, fill=0)


WIDGETS = {
    "date": draw_date,
    "weather_now": draw_weather_now,
    "weather_forecast": draw_weather_forecast,
    "text": draw_text,
    "daily_pun": draw_daily_pun,
    "quote": draw_quote,
    "moon": draw_moon,
    "countdown": draw_countdown,
    "image": draw_image,
    "calendar": draw_calendar,
    "bvg": draw_bvg,
}


# ---------------------------------------------------------------------------
# Compose the grid
# ---------------------------------------------------------------------------
def render(layout, ctx):
    W = layout["canvas"]["width"]
    H = layout["canvas"]["height"]
    cols = max(1, layout["grid"]["cols"])
    rows = max(1, layout["grid"]["rows"])
    borders_default = layout.get("show_borders", True)

    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    cw, ch = W / cols, H / rows
    ctx["img"] = img                         # so image widgets can paste onto it

    for wdg in layout.get("widgets", []):
        style = wdg.get("style") or {}
        x = round(wdg["col"] * cw)
        y = round(wdg["row"] * ch)
        bw = round(wdg["cols"] * cw)
        bh = round(wdg["rows"] * ch)
        pad = max(0, int(style.get("pad", 12)))
        b = style.get("border", None)
        show_border = borders_default if b is None else bool(b)
        if show_border:
            d.rectangle([x + 3, y + 3, x + bw - 3, y + bh - 3], outline=0, width=1)
        rect = (x + pad, y + pad, bw - 2 * pad, bh - 2 * pad)
        fn = WIDGETS.get(wdg.get("type"))
        if fn and rect[2] > 10 and rect[3] > 10:
            fn(d, rect, wdg.get("options", {}), ctx, style)
        if style.get("invert"):              # white-on-black tile
            box = (x, y, x + bw, y + bh)
            img.paste(ImageOps.invert(img.crop(box).convert("L")), (x, y))

    return img.convert("1", dither=Image.NONE)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    os.makedirs(IMAGES_DIR, exist_ok=True)
    os.makedirs(API_DIR, exist_ok=True)

    layout = load_layout()
    loc = layout.get("location", DEFAULT_LAYOUT["location"])
    refresh_rate = int(layout.get("refresh_rate", 1800))

    now = datetime.now(ZoneInfo(loc["timezone"]))
    needs_weather = any(
        w.get("type", "").startswith("weather") for w in layout.get("widgets", [])
    )
    weather = get_weather(loc) if needs_weather else None
    ctx = {"now": now, "weather": weather, "loc": loc}
    if any(w.get("type") == "calendar" for w in layout.get("widgets", [])):
        ctx["calendar"] = get_calendar(now)

    bitmap = render(layout, ctx)

    buf = io.BytesIO()
    bitmap.save(buf, format="PNG", optimize=True)
    png = buf.getvalue()
    if len(png) > MAX_PNG_BYTES:
        print(f"WARNING: image is {len(png)} bytes (> {MAX_PNG_BYTES}).")

    digest = hashlib.sha256(png).hexdigest()[:16]
    filename = f"trmnl-{digest}.png"          # <=31 chars, changes with content

    for old in glob.glob(os.path.join(IMAGES_DIR, "trmnl-*.png")):
        os.remove(old)
    with open(os.path.join(IMAGES_DIR, filename), "wb") as fh:
        fh.write(png)
    with open(os.path.join(IMAGES_DIR, "latest.png"), "wb") as fh:
        fh.write(png)                         # stable name for the editor/preview
    print(f"Wrote image: {filename} ({len(png)} bytes)")

    image_url = f"{BASE_URL}/images/{filename}"
    display = {"status": 0, "image_url": image_url,
               "filename": filename, "refresh_rate": refresh_rate}
    with open(os.path.join(API_DIR, "display"), "w") as fh:
        json.dump(display, fh, indent=2)

    setup = {"status": 200, "api_key": "trmnl-static-key", "friendly_id": "TRMNL01",
             "image_url": image_url, "filename": filename,
             "message": "Welcome to your TRMNL dashboard"}
    with open(os.path.join(API_DIR, "setup"), "w") as fh:
        json.dump(setup, fh, indent=2)
    print("Wrote api/display and api/setup")


if __name__ == "__main__":
    main()
