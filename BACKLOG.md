# Backlog — TRMNL Dashboard

Ideas and tasks for later. Nothing here is active yet.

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
