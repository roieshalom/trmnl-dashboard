# TRMNL Dashboard — private repo + Cloudflare Workers (wrangler)

A server-free dashboard for a **TRMNL 7.5" OG DIY** display. A script renders a
black-and-white 800×480 PNG (Berlin date/time, Berlin weather with rain chance,
a calendar placeholder) and writes the JSON the device reads. The **source lives
in a private GitHub repo**; a free GitHub Action regenerates the image every 30
minutes and deploys it **directly to a Cloudflare Worker** with `wrangler`.

## How it works

```
GitHub Action (every 30 min, free)
   └─ runs generate.py → builds public/:
   │     ├─ images/trmnl-<hash>.png   (800×480, 1-bit, ~5 KB)
   │     ├─ api/display                (JSON pointing at that image)
   │     └─ api/setup                  (first-boot registration JSON)
   └─ wrangler deploy → uploads public/ to the Cloudflare Worker

Cloudflare serves it (free):
   https://trmnl-dashboard.roiesh.workers.dev/api/display   ← the device reads this
```

`wrangler deploy` (Direct Upload) does **not** use Cloudflare's Git auto-deploy
and does **not** count against the free build quota, so 30-minute updates are safe.

## Key files

| File | What it is |
|------|------------|
| `generate.py` | Renders the PNG, writes `public/api/display` + `public/api/setup`. |
| `wrangler.jsonc` | Tells Cloudflare to serve `public/` as static assets under the Worker named `trmnl-dashboard`. |
| `.github/workflows/update.yml` | Runs every 30 min; deploys with `wrangler`. |
| `public/_headers` | Forces fresh JSON + correct `Content-Type`. |
| `public/` generated files | Created in CI and deployed — never committed. |

---

## Setup — add two GitHub Secrets (one-time)

The Action needs permission to deploy to your Cloudflare account. You add two
values; you never paste them into code.

### A. Find your Account ID
1. Log in at <https://dash.cloudflare.com>.
2. Open **Workers & Pages** (or **Compute (Workers)**).
3. On the right-hand side, copy **Account ID** (a 32-character hex string).

### B. Create an API token
1. Go to <https://dash.cloudflare.com/profile/api-tokens> → **Create Token**.
2. Use the **"Edit Cloudflare Workers"** template → **Use template**.
3. Under *Account Resources*, select **your account**. (Zone Resources can stay
   "All zones" — it isn't used here.)
4. **Continue to summary → Create Token**.
5. **Copy the token now** — Cloudflare shows it only once.

   The one permission that actually matters is **Account → Workers Scripts →
   Edit** (the template includes it). That's enough to deploy the Worker and its
   static assets.

### C. Add both to GitHub
In the repo: **Settings → Secrets and variables → Actions → Secrets tab →
New repository secret**, twice:
- `CLOUDFLARE_API_TOKEN` = the token from step B
- `CLOUDFLARE_ACCOUNT_ID` = the Account ID from step A

### D. Deploy
Repo → **Actions → Update TRMNL dashboard → Run workflow**. With the secrets set,
it generates a fresh image and deploys it. After that it runs itself every 30 min.
(Before the secrets exist, the run is green but *skips* the deploy with a notice.)

### E. (Optional) Turn off Cloudflare's Git auto-deploy
If you previously connected this repo to the Worker for Git builds, you can
disconnect it (Worker → Settings → Build) so only the Action deploys. Not
required — the Action's `wrangler deploy` wins regardless.

---

## Point the TRMNL at your URL
On your DIY device's firmware (BYOS build), set the server/API URL to:
```
https://trmnl-dashboard.roiesh.workers.dev/api/display
```

## Privacy — before adding a real calendar
- The **repo is private** — code and history are protected. ✅
- The **served files** at `trmnl-dashboard.roiesh.workers.dev` are reachable by
  anyone with that exact (unlisted) URL. It is **not** password-protected.
- Before putting real calendar data on screen, lock it with **Cloudflare Access**
  (Zero Trust) + a service token the device sends. Ask and I'll set it up.

## Changing things
- **City**: edit `LATITUDE`, `LONGITUDE`, `TIMEZONE`, `LOCATION_LABEL` in `generate.py`.
- **Refresh**: edit `REFRESH_RATE` in `generate.py` **and** the `cron` in the workflow.
- **Worker name / URL**: edit `BASE_URL` in `generate.py` **and** `name` in `wrangler.jsonc` (keep them matching your `.workers.dev` subdomain).
- **Real Google Calendar**: replace `get_calendar_events()`; store the Google credential as a GitHub secret. Ask and I'll wire it up.

## Run locally (optional)
```bash
pip install -r requirements.txt
python generate.py
open public/images/latest.png
```

# TRMNL OG 7.5" e-ink dashboard — served from Cloudflare Workers.
