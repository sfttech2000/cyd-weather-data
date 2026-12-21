// sft-data: hands the hourly data files (GitHub Pages, https) to the CYD Weather boards over plain http - the boards
// then need no TLS for them (TLS takes a lot of an ESP32's memory).
//   GET /d/<file>  -> https://sfttech2000.github.io/cyd-weather-data/<file>, cached 5 minutes
//   GET /m/<b|l>/<z>/<x>/<y>.<jpg|bin>  -> the same path of https://sfttech2000.github.io/cyd-weather-maps/ (map tiles,
//   for boards that have no memory for TLS), cached a week
// Older than 24 hours (the job stopped) = 503: the board then asks the original source itself.
// Deploy: bash deploy.sh (the API token from %USERPROFILE%\.cf_token).

const ORIGIN = 'https://sfttech2000.github.io/cyd-weather-data/';
const MAPS = 'https://sfttech2000.github.io/cyd-weather-maps/';
const TILE = /^\/m\/(b\/[789]\/\d{1,3}\/\d{1,3}\.jpg|l\/[789]\/\d{1,3}\/\d{1,3}\.bin)$/;
const FILE = /^[a-z0-9_]{1,40}\.(json|csv|xml|txt|bin)$/;
const TYPES = { json: 'application/json', csv: 'text/csv', xml: 'application/xml', txt: 'text/plain', bin: 'application/octet-stream' };
const MAX_AGE_S = 24 * 3600;  // (GitHub runs the schedule late or skips it for hours)

export default {
  // every 30 minutes (cron in deploy.sh): ask GitHub to run the collector now. GitHub's own schedule ran hours late on
  // this small repo. GH_TOKEN: a fine-grained token, this repo only, "Actions: read and write" (a Worker secret)
  async scheduled(event, env, ctx) {
    if (!env.GH_TOKEN) return;
    const r = await fetch('https://api.github.com/repos/sfttech2000/cyd-weather-data/actions/workflows/collect.yml/dispatches', {
      method: 'POST',
      headers: {
        Authorization: 'Bearer ' + env.GH_TOKEN,
        Accept: 'application/vnd.github+json',
        'User-Agent': 'sft-data-worker',
      },
      body: JSON.stringify({ ref: 'main' }),
    });
    if (r.status !== 204) console.log('dispatch', r.status, await r.text());
  },

  async fetch(req) {
    const path = new URL(req.url).pathname;
    const tile = TILE.exec(path);
    if (tile) {
      const r = await fetch(MAPS + tile[1], { cf: { cacheTtlByStatus: { '200-299': 604800, '404': 3600, '500-599': 0 }, cacheEverything: true } });
      if (!r.ok) return new Response('none\n', { status: r.status === 404 ? 404 : 502 });
      return new Response(await r.arrayBuffer(), {
        headers: { 'Content-Type': tile[1].endsWith('.jpg') ? 'image/jpeg' : 'application/octet-stream', 'Cache-Control': 'public, max-age=604800' },
      });
    }
    const parts = path.split('/').filter(Boolean);
    if (parts.length !== 2 || parts[0] !== 'd' || !FILE.test(parts[1]))
      return new Response('cyd-weather-data: /d/<file>, see meta.json\n', { status: 404 });
    const name = parts[1];
    const r = await fetch(ORIGIN + name, { cf: { cacheTtlByStatus: { '200-299': 300, '404': 30, '500-599': 0 }, cacheEverything: true } });
    if (r.status === 404) return new Response('none\n', { status: 404 });
    if (!r.ok) return new Response('origin ' + r.status + '\n', { status: 502 });
    const lm = Date.parse(r.headers.get('last-modified') || '');
    if (lm && Date.now() - lm > MAX_AGE_S * 1000) return new Response('stale\n', { status: 503 });
    const body = await r.arrayBuffer();  // (whole: a Content-Length for the board's progress bar)
    return new Response(body, {
      headers: {
        'Content-Type': TYPES[name.split('.').pop()] + (name.endsWith('.bin') ? '' : '; charset=utf-8'),
        'Cache-Control': 'public, max-age=300',
        'Last-Modified': r.headers.get('last-modified') || '',
      },
    });
  },
};
