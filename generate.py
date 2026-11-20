#!/usr/bin/env python3
"""
Generate an 800x480 monochrome (1-bit) PNG dashboard for a TRMNL 7.5" OG display,
then write a static `api/display` JSON file that points the device to the new image.

Everything the device needs is served as plain static files from GitHub Pages:
    https://USERNAME.github.io/REPO/api/display   <-- JSON the TRMNL polls
    https://USERNAME.github.io/REPO/images/...     <-- the PNG it then downloads

No running server is required. A GitHub Action (or a Claude scheduled task) runs
this script every 30 minutes and commits the result back to the repo.
"""

import glob
import hashlib
import io
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------------------
# CONFIG  --  the only lines you might need to edit
# ---------------------------------------------------------------------------
# The public address Cloudflare serves this project at (no trailing slash).
BASE_URL = os.environ.get(
    "BASE_URL", "https://trmnl-dashboard.roiesh.workers.dev"
).rstrip("/")

MAX_PNG_BYTES = 90_000   # keep the image comfortably under 90 KB

# Berlin. (Open-Meteo needs the coordinates; the clock uses the timezone.)
LATITUDE   = 52.52
LONGITUDE  = 13.405
TIMEZONE   = "Europe/Berlin"
LOCATION_LABEL = "Berlin"

REFRESH_RATE = 1800   # seconds the device waits before polling again (1800 = 30 min)

WIDTH, HEIGHT = 800, 480

HERE       = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(HERE, "public")   # the folder Cloudflare serves
IMAGES_DIR = os.path.join(PUBLIC_DIR, "images")
API_DIR    = os.path.join(PUBLIC_DIR, "api")

# ---------------------------------------------------------------------------
# Fonts -- production runs on Ubuntu (DejaVu); Mac fallback is Arial.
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


def load_font(style, size):
    for path in FONT_CANDIDATES[style]:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


# ---------------------------------------------------------------------------
# Weather -- Open-Meteo, free, no API key required.
# ---------------------------------------------------------------------------
WMO = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Rain showers", 81: "Rain showers", 82: "Violent showers",
    85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "Thunderstorm", 99: "Thunderstorm + hail",
}


def get_weather():
    """Return a dict with current + today's high/low, or None on failure."""
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "current": "temperature_2m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": TIMEZONE,
        "forecast_days": 1,
    }
    try:
        r = requests.get(url, params=params, timeout=20)
        r.raise_for_status()
        d = r.json()
        code = int(d["current"]["weather_code"])
        rain = d["daily"]["precipitation_probability_max"][0]
        return {
            "temp": round(d["current"]["temperature_2m"]),
            "desc": WMO.get(code, "Unknown"),
            "high": round(d["daily"]["temperature_2m_max"][0]),
            "low": round(d["daily"]["temperature_2m_min"][0]),
            "rain": None if rain is None else int(rain),
        }
    except Exception as exc:
        print(f"Weather fetch failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Calendar -- placeholder for now. Swap in real Google Calendar events later.
# ---------------------------------------------------------------------------
def get_calendar_events():
    """Return a list of (time, title) tuples. Placeholder until wired up."""
    return [
        ("--:--", "Google Calendar not connected yet"),
        ("", "Add your credentials to show today's events"),
    ]


# ---------------------------------------------------------------------------
# Drawing helpers
# ---------------------------------------------------------------------------
def text_width(draw, text, font):
    return draw.textbbox((0, 0), text, font=font)[2]


def render(now, weather, events):
    # Draw on 8-bit grayscale (smooth text), threshold to pure 1-bit at the end.
    img = Image.new("L", (WIDTH, HEIGHT), 255)   # white
    d = ImageDraw.Draw(img)
    BLACK = 0

    f_day   = load_font("bold", 46)
    f_date  = load_font("regular", 26)
    f_clock = load_font("bold", 120)
    f_h2    = load_font("bold", 30)
    f_temp  = load_font("bold", 96)
    f_body  = load_font("regular", 30)
    f_small = load_font("regular", 24)

    M = 36  # margin

    # ---- Header: clock (right) first, then day+date sized to fit beside it ----
    clock = now.strftime("%H:%M")
    cw = text_width(d, clock, f_clock)
    clock_x = WIDTH - M - cw
    d.text((clock_x, 20), clock, font=f_clock, fill=BLACK)

    # Auto-shrink the date so it never collides with the clock, whatever the
    # font (local Arial vs. the wider DejaVu used in CI render on the device).
    date_str = now.strftime("%a %d.%m.%Y").upper()   # e.g. "FRI 20.11.2026"
    dsize = 46
    f_date_big = load_font("bold", dsize)
    while text_width(d, date_str, f_date_big) > clock_x - M - 24 and dsize > 28:
        dsize -= 2
        f_date_big = load_font("bold", dsize)
    d.text((M, 24), date_str, font=f_date_big, fill=BLACK)
    d.text((M, 86), "Updated " + now.strftime("%H:%M %Z"),
           font=f_small, fill=BLACK)

    d.line((M, 168, WIDTH - M, 168), fill=BLACK, width=3)

    # ---- Weather block ----
    d.text((M, 186), f"WEATHER  ·  {LOCATION_LABEL}", font=f_h2, fill=BLACK)
    if weather:
        temp = f"{weather['temp']}°"
        d.text((M, 224), temp, font=f_temp, fill=BLACK)
        tw = text_width(d, temp, f_temp)
        d.text((M + tw + 28, 246), weather["desc"], font=f_body, fill=BLACK)
        rain_txt = "--" if weather["rain"] is None else f"{weather['rain']}%"
        d.text((M + tw + 28, 288),
               f"High {weather['high']}°   Low {weather['low']}°   Rain {rain_txt}",
               font=f_body, fill=BLACK)
    else:
        d.text((M, 244), "Weather unavailable", font=f_body, fill=BLACK)

    d.line((M, 338, WIDTH - M, 338), fill=BLACK, width=3)

    # ---- Calendar block ----
    d.text((M, 356), "TODAY", font=f_h2, fill=BLACK)
    y = 398
    for t, title in events:
        if t:
            d.text((M, y), t, font=f_body, fill=BLACK)
            d.text((M + 120, y), title, font=f_body, fill=BLACK)
        else:
            d.text((M + 120, y), title, font=f_small, fill=BLACK)
        y += 40

    # Threshold to 1-bit. dither=NONE keeps text crisp (no speckle) for e-ink.
    return img.convert("1", dither=Image.NONE)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    os.makedirs(IMAGES_DIR, exist_ok=True)
    os.makedirs(API_DIR, exist_ok=True)

    now = datetime.now(ZoneInfo(TIMEZONE))
    weather = get_weather()
    events = get_calendar_events()

    bitmap = render(now, weather, events)

    # Encode the PNG once, in memory, so we can hash the exact bytes.
    buf = io.BytesIO()
    bitmap.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()

    if len(png_bytes) > MAX_PNG_BYTES:
        print(f"WARNING: image is {len(png_bytes)} bytes (> {MAX_PNG_BYTES}).")

    # Filename = short content hash, so it changes only when the picture changes
    # and stays well under the TRMNL's 31-character limit.
    digest = hashlib.sha256(png_bytes).hexdigest()[:16]
    filename = f"trmnl-{digest}.png"          # e.g. trmnl-1a2b3c4d5e6f7a8b.png (23 chars)

    # Keep the working tree to one screen image: drop old ones first.
    for old in glob.glob(os.path.join(IMAGES_DIR, "trmnl-*.png")):
        os.remove(old)

    out_path = os.path.join(IMAGES_DIR, filename)
    with open(out_path, "wb") as fh:
        fh.write(png_bytes)
    # Stable copy for the index.html web preview only (device never uses this).
    with open(os.path.join(IMAGES_DIR, "latest.png"), "wb") as fh:
        fh.write(png_bytes)
    print(f"Wrote image: {out_path} ({len(png_bytes)} bytes)")

    image_url = f"{BASE_URL}/images/{filename}"

    # api/display -- what the TRMNL polls every refresh_rate seconds.
    display = {
        "status": 0,
        "image_url": image_url,
        "filename": filename,
        "refresh_rate": REFRESH_RATE,
    }
    with open(os.path.join(API_DIR, "display"), "w") as fh:
        json.dump(display, fh, indent=2)
    print("Wrote api/display ->", json.dumps(display))

    # api/setup -- some BYOS firmware calls this once on first boot to register.
    # Static values are fine: the static display endpoint ignores the api_key.
    setup = {
        "status": 200,
        "api_key": "trmnl-static-key",
        "friendly_id": "TRMNL01",
        "image_url": image_url,
        "filename": filename,
        "message": "Welcome to your TRMNL dashboard",
    }
    with open(os.path.join(API_DIR, "setup"), "w") as fh:
        json.dump(setup, fh, indent=2)
    print("Wrote api/setup")


if __name__ == "__main__":
    main()
