# TRMNL Dashboard — private repo + Cloudflare Pages

A server-free dashboard for a **TRMNL 7.5" OG DIY** display. A script renders a
black-and-white 800×480 PNG (Berlin date/time, Berlin weather, a calendar
placeholder) and writes a JSON file the device reads. The **source stays in a
private GitHub repo**; a free GitHub Action regenerates the image every 30
minutes and deploys the result to **Cloudflare Pages (free)**, which hosts it.

## How it works

```
GitHub Action (every 30 min, free)
   └─ runs generate.py  → builds public/:
   │     ├─ images/screen-<timestamp>.png   (800×480, 1-bit)
   │     └─ api/display                      (JSON pointing at that image)
   └─ wrangler uploads public/ to Cloudflare Pages (Direct Upload)

Cloudflare Pages serves it (free):
   https://trmnl-dashboard.pages.dev/api/display   ← the device reads this
```

The TRMNL polls `api/display` every 30 minutes (`refresh_rate: 1800`). Each run
uses a **new image filename**, so the device never shows a stale cached picture.

### Why Direct Upload (not the usual Git connection)?
Cloudflare's free tier allows **500 builds/month**. Updating every 30 minutes is
~1,440/month — over the limit. Deploying with `wrangler pages deploy` (Direct
Upload) skips Cloudflare's build system, so it isn't counted against that quota.

## Files

| File | What it is |
|------|------------|
| `generate.py` | Renders the PNG and writes `public/api/display`. |
| `requirements.txt` | The two Python libraries it needs. |
| `.github/workflows/update.yml` | Runs every 30 min; deploys with wrangler. |
| `public/` | The folder Cloudflare serves (`index.html`, `_headers`, generated `api/` + `images/`). |

---

## One-time setup

You'll do this once. Steps 1–2 are already done for you (repo created + pushed).

### 1. Private GitHub repo ✅
Created as **private** and pushed. Your code and history are not public.

### 2. Make a free Cloudflare account
Sign up at <https://dash.cloudflare.com/sign-up>. No card needed for the free plan.

### 3. Create the Cloudflare Pages project (Direct Upload)
1. In the dashboard, open **Workers & Pages → Create → Pages → Upload assets**.
2. Project name: **`trmnl-dashboard`** (this becomes your URL, so keep it exact).
3. When asked for files, drag in the local **`public`** folder once (just to
   create the project), then **Deploy**. Your site is now live at
   **`https://trmnl-dashboard.pages.dev`**. The Action will take over updates.

### 4. Get your two Cloudflare secrets
- **Account ID**: Workers & Pages → right-hand sidebar → *Account ID* → copy.
- **API token**: My Profile → **API Tokens → Create Token** → use the
  **"Cloudflare Pages — Edit"** template (or Create Custom Token with
  *Account → Cloudflare Pages → Edit*) → create → **copy the token now**
  (you can't see it again).

### 5. Add them to GitHub (never pasted into code)
In the repo: **Settings → Secrets and variables → Actions**.
- **Secrets** tab → *New repository secret*, twice:
  - `CLOUDFLARE_API_TOKEN` = the API token
  - `CLOUDFLARE_ACCOUNT_ID` = the Account ID
- **Variables** tab → *New repository variable*:
  - `BASE_URL` = `https://trmnl-dashboard.pages.dev`

### 6. Deploy from the Action
Repo → **Actions → Update TRMNL dashboard → Run workflow**. It generates a fresh
image and deploys it. After that it runs itself every 30 minutes.

### 7. Point the TRMNL at your URL
On your DIY device's firmware (BYOS / "bring your own server" build), set the
API/server URL to:
```
https://trmnl-dashboard.pages.dev/api/display
```
The device reads the JSON, downloads the image it names, shows it, then sleeps.

---

## Privacy — read this before adding a real calendar

- The **repo is private** — code, history, and secrets are protected. ✅
- The **served files** at `trmnl-dashboard.pages.dev` are reachable by anyone who
  knows that exact (unlisted, unguessable) URL. It is **not** password-protected.
- Today the calendar is a placeholder, so nothing personal is exposed. **Before
  you put real calendar data on screen**, lock the site with **Cloudflare Access**
  (Zero Trust → Access) using a *service token*, and add that token to the TRMNL's
  request headers. Ask and I'll walk you through it.

## Changing things

- **Different city**: edit `LATITUDE`, `LONGITUDE`, `TIMEZONE`, `LOCATION_LABEL`
  in `generate.py`.
- **Different refresh**: edit `REFRESH_RATE` (seconds) in `generate.py` **and**
  the `cron` line in `.github/workflows/update.yml`.
- **Real Google Calendar**: replace `get_calendar_events()`. Store the Google
  credential as a GitHub Actions *secret* and read it in the workflow. Ask and
  I'll wire it up (together with Cloudflare Access above).

## Run locally (optional)
```bash
pip install -r requirements.txt
python generate.py
open public/images/latest.png
```
