// Tiny Worker in front of the static files.
//
// 1. fetch():     Everything is served straight from ./public EXCEPT
//    /api/display, where we overwrite `refresh_rate` with the seconds left
//    until the next round :00 / :30 so the device wakes on the half-hour grid.
//    (Boundaries are on the minute, the same wall-clock moment in every
//    timezone, so UTC math is correct for Berlin too.)
//
// 2. /__rebuild:   An external scheduler (cron-job.org) hits this endpoint
//    at :27 and :57 to tell the GitHub Action to regenerate the dashboard.
//    It must send the CRON_KEY secret in the "x-cron-key" header. The
//    GH_DISPATCH_TOKEN secret authorizes the workflow_dispatch to GitHub.
//    scheduled() is deliberately a no-op (see below) so a stray Cloudflare
//    cron trigger can't fire a second, redundant rebuild.

const GH_REPO = "roieshalom/trmnl-dashboard";
const GH_WORKFLOW = "update.yml";

export default {
  // Intentionally dormant. Regeneration is driven solely by an external
  // scheduler (cron-job.org) hitting /__rebuild. A leftover Cloudflare Cron
  // Trigger was ALSO firing this handler, which dispatched a second,
  // redundant Actions run ~50s after each real one. We no longer rebuild
  // here, so even if that cron trigger still exists it does nothing. (Delete
  // the trigger in the Cloudflare dashboard → Worker → Triggers to tidy up.)
  async scheduled(event, env, ctx) {
    // no-op
  },

  async fetch(request, env) {
    const url = new URL(request.url);

    // Rebuild trigger for an external scheduler (e.g. cron-job.org), since
    // both GitHub's and Cloudflare's own crons proved unreliable here.
    // The caller must send the shared key in the "x-cron-key" header; the
    // key itself lives in the CRON_KEY secret, never in this file.
    if (url.pathname === "/__rebuild") {
      if (!env.CRON_KEY || request.headers.get("x-cron-key") !== env.CRON_KEY) {
        return new Response("forbidden\n", { status: 403 });
      }
      const result = await triggerRebuild(env);
      return new Response(`rebuild: ${result}\n`, { status: 200 });
    }

    // Keep the rendered calendar private. The device sends its Access-Token
    // header on every poll (the key it got from /api/setup), so gating these
    // paths on it blocks browsers, crawlers and anyone with just the URL,
    // while the device keeps working untouched. The device's own image uses
    // an unguessable content-hashed name (trmnl-<hash>.png) that only the
    // gated /api/display reveals, so that stays open for the device to fetch.
    //   - Default token matches what /api/setup hands out; set a DEVICE_TOKEN
    //     secret (and re-provision the device) to rotate to a real secret.
    const GATED = ["/api/display", "/api/setup", "/images/latest.png"];
    if (GATED.includes(url.pathname)) {
      const expected = env.DEVICE_TOKEN || "trmnl-static-key";
      if (request.headers.get("Access-Token") !== expected) {
        return new Response("forbidden\n", { status: 403 });
      }
    }

    if (url.pathname === "/api/display") {
      // Pull the generated JSON from the static assets.
      const assetRes = await env.ASSETS.fetch(
        new URL("/api/display", url.origin)
      );
      let data;
      try {
        data = await assetRes.json();
      } catch {
        // If something is wrong with the file, just pass it through.
        return assetRes;
      }

      data.refresh_rate = secondsToNextHalfHour();

      // Force a full-flash e-ink refresh (no ghosting) during the day, but
      // let it do the quiet fast/partial refresh overnight (00:05–06:00
      // Berlin) so the screen doesn't blink while you sleep.
      data.maximum_compatibility = !inQuietWindow();

      return new Response(JSON.stringify(data), {
        headers: {
          "content-type": "application/json; charset=utf-8",
          "cache-control": "no-store",
        },
      });
    }

    // Everything else: serve the static file as-is.
    return env.ASSETS.fetch(request);
  },
};

function secondsToNextHalfHour() {
  const now = new Date();
  const m = now.getUTCMinutes();
  const s = now.getUTCSeconds();

  const minsToNext = m < 30 ? 30 - m : 60 - m;
  let secs = minsToNext * 60 - s;

  // If we're almost on a boundary, don't schedule a tiny 20-second nap that
  // just burns battery waking twice — roll on to the boundary after next.
  if (secs < 300) secs += 1800;

  return secs;
}

function inQuietWindow() {
  // True between 00:05 and 06:00 Europe/Berlin.
  // The Workers runtime can't do Intl with a named timezone, so compute the
  // Berlin offset by hand: CEST (UTC+2) from the last Sunday of March 01:00
  // UTC to the last Sunday of October 01:00 UTC, otherwise CET (UTC+1).
  const now = new Date();
  const year = now.getUTCFullYear();
  const lastSundayUTC = (monthIndex) => {
    const d = new Date(Date.UTC(year, monthIndex + 1, 1, 1, 0, 0, 0)); // 1st of next month
    d.setUTCDate(d.getUTCDate() - 1 - ((d.getUTCDay() + 6) % 7));      // step back to Sunday
    return d;
  };
  const dstStart = lastSundayUTC(2);   // last Sunday of March
  const dstEnd = lastSundayUTC(9);     // last Sunday of October
  const offsetH = now >= dstStart && now < dstEnd ? 2 : 1;
  const berlin = new Date(now.getTime() + offsetH * 3600 * 1000);
  const mins = berlin.getUTCHours() * 60 + berlin.getUTCMinutes();
  return mins >= 5 && mins < 360;      // 00:05 .. 06:00
}

async function triggerRebuild(env) {
  if (!env.GH_DISPATCH_TOKEN) return "no GH_DISPATCH_TOKEN secret";
  const res = await fetch(
    `https://api.github.com/repos/${GH_REPO}/actions/workflows/${GH_WORKFLOW}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "trmnl-dashboard-cron",   // GitHub rejects requests with none
        "Content-Type": "application/json",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify({ ref: "main" }),
    }
  );
  // GitHub returns 204 No Content on success. Surface anything else.
  if (res.status === 204) return "ok (204)";
  const body = await res.text().catch(() => "");
  return `HTTP ${res.status} ${body.slice(0, 300)}`;
}
