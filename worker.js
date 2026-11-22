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

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(triggerRebuild(env));
  },

  async fetch(request, env) {
    const url = new URL(request.url);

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

async function triggerRebuild(env) {
  if (!env.GH_DISPATCH_TOKEN) return;          // secret not set yet — skip
  await fetch(
    `https://api.github.com/repos/${GH_REPO}/actions/workflows/${GH_WORKFLOW}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "trmnl-dashboard-cron",   // GitHub rejects requests with none
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ ref: "main" }),
    }
  );
}
