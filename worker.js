// Tiny Worker in front of the static files.
//
// 1. fetch():     Everything is served straight from ./public EXCEPT
//    /api/display, where we overwrite `refresh_rate` with the seconds left
//    until the next round :00 / :30 so the device wakes on the half-hour grid.
//    (Boundaries are on the minute, the same wall-clock moment in every
//    timezone, so UTC math is correct for Berlin too.)
//
// 2. scheduled(): A Cloudflare Cron Trigger fires every 30 minutes and tells
//    the GitHub Action to regenerate the dashboard. GitHub's own cron is
//    unreliable (it silently drops most scheduled runs), so Cloudflare's
//    reliable cron does the poking instead. Needs a GitHub token in the
//    GH_DISPATCH_TOKEN secret (set in the Cloudflare dashboard).

const GH_REPO = "roieshalom/trmnl-dashboard";
const GH_WORKFLOW = "update.yml";

// The external scheduler sometimes fires a single slot twice (seen ~44s
// apart), launching two GitHub Actions runs for the same half-hour. Real
// slots are 30 min apart, so a 10-minute cooldown collapses a double-fire
// into one dispatch without ever skipping a legitimate rebuild.
const REBUILD_COOLDOWN_S = 600;
const REBUILD_MARKER = "https://trmnl-dashboard.internal/last-rebuild";

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(triggerRebuild(env));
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

  // De-dupe near-simultaneous triggers (per Cloudflare data center) so a
  // double-firing scheduler doesn't launch two runs. Set the marker BEFORE
  // dispatching to close the race; clear it again if the dispatch fails so
  // the next trigger can still retry this slot.
  const cache = caches.default;
  if (await cache.match(REBUILD_MARKER)) return "skipped (cooldown)";
  await cache.put(
    REBUILD_MARKER,
    new Response("1", {
      headers: { "Cache-Control": `max-age=${REBUILD_COOLDOWN_S}` },
    })
  );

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
  // Dispatch failed: clear the cooldown so the next trigger can retry.
  await cache.delete(REBUILD_MARKER);
  const body = await res.text().catch(() => "");
  return `HTTP ${res.status} ${body.slice(0, 300)}`;
}
