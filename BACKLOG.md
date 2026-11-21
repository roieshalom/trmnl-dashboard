# Backlog — TRMNL Dashboard

Ideas and tasks for later. Nothing here is active yet.

## Editor: single live-preview view (drop the flip)  — effort S–M
Instead of flipping between wireframe and preview, show the live rendered
preview full-time with a toggleable **grid overlay** on top. Edit directly on
the rendered image; auto re-render (debounced) after each change rather than on
a button. Work: remove flip card, keep preview `<img>` always visible, layer the
grid/widget boxes over it for drag/select, add debounce + grid on/off toggle.

## Scheduling / rules engine (foundation for the next few)  — effort M
Named "appearances" (saved widget compositions) + rules:
- Assign appearances to days of week / hours of day.
- Update frequency by time: e.g. 00:00–06:00 no updates, daytime more frequent
  (control via `refresh_rate` + skipping regeneration in quiet hours).
- Switch appearance based on a Google Calendar all-day event (needs the secret
  iCal hookup; reused by a future calendar widget).
Build the engine once; each rule type is a small add-on. Order: frequency → day/hour → calendar.

## Send messages to the display  — effort M (+M for WhatsApp)
A "message" widget + a place to drop text that the render picks up. Optional:
wire the user's WhatsApp bot to post the message (bot does an HTTP call or git
write to a small store the Action reads).

## Low-battery indicator  ⬅ next up
Show a small "⚠ Low battery" mark on the dashboard when the TRMNL's battery is
low.

- **Why it's not trivial:** the device reports its **battery voltage** in the
  HTTP request headers it sends when polling. The current dashboard is a
  pre-rendered static file served by an assets-only Cloudflare Worker, so those
  headers are discarded — the render step (GitHub Actions) never sees them.
- **Approach:** turn the assets-only Worker into a small **dynamic Worker** that:
  1. reads the battery-voltage header on each `/api/display` request,
  2. stores the latest value in **Workers KV** (free),
  3. exposes it so the next `generate.py` run can read it and draw the warning.
  The indicator would be ~one refresh cycle behind (≈15–30 min), which is fine.
- **Threshold:** LiPo roughly 4.2 V full → 3.3 V empty; warn under ~3.5 V (tune
  after observing real readings). Confirm the exact header name from the firmware.
- **Scope note:** just the warning icon first (simplest). A full battery %/bar
  gauge is a later, bigger version of the same plumbing.

## Other "later" ideas
- **Real Google Calendar** — replace the `get_calendar_events()` placeholder;
  store the Google credential as a GitHub Actions secret.
- **Cloudflare Access privacy lock** — before real calendar data goes live, gate
  the Worker so only the device (via a service token) can read it.
- **Mac control UI** — a small local menu-bar/web app to edit config and trigger
  a deploy, instead of editing `generate.py` + pushing by hand.
- **Drop or slow the clock** — the on-screen clock only changes when the device
  wakes, so consider removing it or matching it to the refresh interval.
