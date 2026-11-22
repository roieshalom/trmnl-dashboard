// Tiny Worker in front of the static files.
//
// Everything is still served straight from ./public EXCEPT /api/display.
// For that one request we take the static JSON the generator produced and
// overwrite `refresh_rate` with the number of seconds left until the next
// round :00 or :30. The TRMNL device sleeps for exactly that long, so it
// always wakes up on the half-hour grid instead of drifting.
//
// Boundaries are on the minute (:00 / :30), which is the same wall-clock
// moment in every timezone, so UTC math is correct for Berlin too.

export default {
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
