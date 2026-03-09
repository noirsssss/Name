"""
ShortMax CORS Proxy + Request Spoofer
Bug Bounty Research Tool
-------------------------------
Mimics legitimate ShortMax app traffic to avoid detection.
Useful for testing: bot detection gaps, rate limiting, header validation.
"""

from flask import Flask, request, Response, stream_with_context, jsonify, send_from_directory
import requests
import random
import time
import uuid
import os

app = Flask(__name__)

SUPABASE_API = "https://raoencwngpnjmjikjjzv.supabase.co/functions/v1/shortmax-api"
CDN_DOMAIN   = "akamai-static.shorttv.live"

# ════════════════════════════════════════
# 🎭 SPOOF PROFILES
# Mimics real ShortMax app traffic
# ════════════════════════════════════════

# Real Android app User-Agents
ANDROID_UA = [
    "com.shortmax.app/2.17.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230805.001)",
    "com.shortmax.app/2.17.0 (Linux; Android 12; SM-G991B Build/SP1A.210812.016)",
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.6099.144 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; Pixel 8 Pro) AppleWebKit/537.36 Chrome/121.0.0.0 Mobile Safari/537.36",
]

# iOS app User-Agents
IOS_UA = [
    "ShortMax/2.17.0 CFNetwork/1408.0.4 Darwin/22.5.0",
    "ShortMax/2.17.0 CFNetwork/1335.0.3 Darwin/21.6.0",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/21A329",
]

ALL_UA = ANDROID_UA + IOS_UA

# App version pool
APP_VERSIONS = ["2.17.0", "2.16.5", "2.16.0", "2.15.8"]

# Language/locale pool
LOCALES = ["id-ID,id;q=0.9,en-US;q=0.8", "en-US,en;q=0.9", "zh-CN,zh;q=0.9"]

# Track request timing for human-like pacing
_last_request = 0

def human_delay(min_ms=200, max_ms=800):
    """Add realistic human-like delay between requests"""
    global _last_request
    now = time.time()
    elapsed = (now - _last_request) * 1000
    delay_needed = random.uniform(min_ms, max_ms) - elapsed
    if delay_needed > 0:
        time.sleep(delay_needed / 1000)
    _last_request = time.time()

def spoof_headers(platform=None):
    """
    Generate realistic request headers that mimic the ShortMax app.
    
    Bug Bounty Finding Target:
    - Does the API validate X-App-Version? (should reject fake versions)
    - Does it validate X-Device-ID format? (should be consistent per device)
    - Does it check User-Agent against known app signatures?
    - Is there rate limiting per device/IP?
    """
    if platform is None:
        platform = random.choice(["android", "ios"])
    
    ua = random.choice(ANDROID_UA if platform == "android" else IOS_UA)
    
    headers = {
        # ── Identity spoofing ──
        "User-Agent":        ua,
        "X-App-Version":     random.choice(APP_VERSIONS),
        "X-Platform":        platform,
        "X-Device-ID":       str(uuid.uuid4()),     # random per request = no tracking
        "X-Request-ID":      str(uuid.uuid4()),     # unique request ID
        "X-Session-ID":      str(uuid.uuid4()),     # fake session

        # ── Origin spoofing ──
        "Origin":            "https://shortmax.com",
        "Referer":           "https://shortmax.com/watch",

        # ── Browser-like headers ──
        "Accept":            "application/json, text/plain, */*",
        "Accept-Language":   random.choice(LOCALES),
        "Accept-Encoding":   "gzip, deflate, br",
        "Connection":        "keep-alive",
        "Cache-Control":     "no-cache",
        "Pragma":            "no-cache",

        # ── CDN-specific (Akamai) ──
        "X-Forwarded-For":   f"{random.randint(1,255)}.{random.randint(0,255)}.{random.randint(0,255)}.{random.randint(1,254)}",
    }
    return headers

# ════════════════════════════════════════
# CORS — allow everything
# ════════════════════════════════════════
@app.after_request
def add_cors(r):
    r.headers["Access-Control-Allow-Origin"]  = "*"
    r.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    r.headers["Access-Control-Allow-Headers"] = "*"
    return r

@app.route("/options-preflight", methods=["OPTIONS"])
def options_preflight(p=None):
    return Response(status=200)

# ════════════════════════════════════════
# /api  — Supabase API proxy
# ════════════════════════════════════════
@app.route("/api")
def api_proxy():
    params  = dict(request.args)
    platform = request.args.get("_platform", None)  # optional platform hint
    # Remove internal params before forwarding
    params.pop("_platform", None)

    human_delay(100, 400)  # light delay for API calls

    try:
        r = requests.get(
            SUPABASE_API,
            params=params,
            headers=spoof_headers(platform),
            timeout=12
        )
        return Response(
            r.content,
            status=r.status_code,
            content_type=r.headers.get("Content-Type", "application/json")
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ════════════════════════════════════════
# /stream  — HLS stream proxy + CORS bypass
# Rewrites .m3u8 segment URLs through this proxy
# ════════════════════════════════════════
@app.route("/stream", methods=["GET", "HEAD"])
def stream_proxy():
    url = request.args.get("url", "")
    if not url:
        return jsonify({"error": "missing url"}), 400

    # Allowlist — only proxy trusted domains
    ALLOWED = [CDN_DOMAIN, "shorttv.live", "shortmax.com"]
    if not any(d in url for d in ALLOWED):
        return jsonify({"error": "domain not allowed"}), 403

    # ── HEAD request: just check if URL exists ──
    if request.method == "HEAD":
        try:
            r = requests.head(url, headers=spoof_headers(), timeout=8, allow_redirects=True)
            return Response(
                status=r.status_code,
                headers={"Content-Type": r.headers.get("Content-Type","application/vnd.apple.mpegurl")}
            )
        except Exception as e:
            return Response(status=404)

    human_delay(50, 200)  # light delay for segments

    try:
        r = requests.get(
            url,
            headers=spoof_headers(),
            stream=True,
            timeout=20
        )

        content_type = r.headers.get("Content-Type", "")

        # ── .m3u8 manifest: rewrite segment URLs ──
        if ".m3u8" in url or "mpegurl" in content_type.lower():
            content  = r.text
            base_url = url.rsplit("/", 1)[0] + "/"

            lines = []
            for line in content.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    # It's a segment or sub-manifest URL
                    if stripped.startswith("http"):
                        seg_url = stripped
                    else:
                        seg_url = base_url + stripped

                    # Preserve auth_key from original URL if missing
                    if "auth_key=" in url and "auth_key=" not in seg_url:
                        auth = url.split("auth_key=")[1].split("&")[0]
                        sep  = "&" if "?" in seg_url else "?"
                        seg_url += f"{sep}auth_key={auth}"

                    # Route through this proxy
                    proxied = f"/stream?url={requests.utils.quote(seg_url, safe='')}"
                    lines.append(proxied)
                else:
                    lines.append(line)

            return Response(
                "\n".join(lines),
                status=200,
                content_type="application/vnd.apple.mpegurl",
                headers={"Cache-Control": "no-cache, no-store"}
            )

        # ── .ts video segments: stream bytes directly ──
        def generate():
            for chunk in r.iter_content(chunk_size=16384):
                if chunk:
                    yield chunk

        return Response(
            stream_with_context(generate()),
            status=r.status_code,
            content_type=r.headers.get("Content-Type", "video/MP2T"),
            headers={"Cache-Control": "no-cache"}
        )

    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ════════════════════════════════════════
# /headers — Debug: show what headers
# we're sending (for bug bounty report)
# ════════════════════════════════════════
@app.route("/headers")
def show_headers():
    """Shows what spoofed headers look like — useful for bug bounty report"""
    samples = {
        "android": spoof_headers("android"),
        "ios":     spoof_headers("ios"),
    }
    return jsonify(samples)

# ════════════════════════════════════════
# /health
# ════════════════════════════════════════
@app.route("/player")
def player():
    return jsonify({
        "status":    "ok",
        "endpoints": ["/api", "/stream", "/headers"],
        "spoof":     "active",
        "features":  ["cors-bypass", "ua-rotation", "device-id-spoof", "human-delay"]
    })

# ════════════════════════════════════════
# /noir  — Secret admin recon page (only you know this URL)
# Usage: /noir?key=yourpassword
# ════════════════════════════════════════
ADMIN_KEY = os.environ.get("ADMIN_KEY", "noir2024")  # set ADMIN_KEY env var in Replit secrets

@app.route("/noir")
def admin_recon():
    key = request.args.get("key", "")
    if key != ADMIN_KEY:
        return Response("404 Not Found", status=404, content_type="text/plain")

    return Response("""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Admin Recon</title>
<style>
*{box-sizing:border-box;margin:0;padding:0;}
body{background:#060608;color:#0f0;font-family:monospace;padding:12px;font-size:12px;}
h2{color:#0f0;margin-bottom:10px;font-size:14px;}
h3{color:#0a0;margin:12px 0 6px;font-size:12px;text-transform:uppercase;}
input,select{background:#0a0a0a;border:1px solid #0f0;color:#0f0;padding:6px 8px;border-radius:4px;width:100%;font-family:monospace;font-size:11px;margin-bottom:6px;}
button{background:#003300;border:1px solid #0f0;color:#0f0;padding:7px 14px;border-radius:4px;cursor:pointer;font-family:monospace;font-size:11px;width:100%;margin-bottom:6px;}
button:hover{background:#004400;}
pre{background:#020202;border:1px solid #030;padding:8px;border-radius:4px;white-space:pre-wrap;word-break:break-all;max-height:300px;overflow-y:auto;color:#0a0;font-size:10px;margin-top:6px;}
.row{display:flex;gap:6px;} .row input{flex:1;}
.badge{display:inline-block;padding:2px 8px;border-radius:3px;font-size:10px;margin:2px;}
.ok{background:#003300;color:#0f0;border:1px solid #0f0;}
.fail{background:#330000;color:#f55;border:1px solid #f55;}
.section{background:#080808;border:1px solid #111;border-radius:6px;padding:10px;margin-bottom:10px;}
</style>
</head>
<body>
<h2>🕵️ ADMIN RECON — ShortMax</h2>

<div class="section">
<h3>🔍 Search Endpoint Bruteforce</h3>
<input id="kw" value="tuan gelap" placeholder="search keyword"/>
<input id="lang" value="in" placeholder="lang (in/en/zh)"/>
<button onclick="bruteSearch()">▶ Bruteforce All Search Endpoints</button>
<div id="searchResults"></div>
</div>

<div class="section">
<h3>🚀 Custom Endpoint Test</h3>
<div class="row">
  <input id="ep" value="foryou" placeholder="endpoint"/>
  <input id="p1k" value="page" placeholder="param1 key"/>
  <input id="p1v" value="1" placeholder="param1 val"/>
</div>
<div class="row">
  <input id="p2k" value="lang" placeholder="param2 key"/>
  <input id="p2v" value="in" placeholder="param2 val"/>
  <input id="p3k" value="pageSize" placeholder="param3 key"/>
  <input id="p3v" value="5" placeholder="param3 val"/>
</div>
<input id="extra" placeholder="extra params e.g. keyword=tuan&pageNum=1"/>
<button onclick="customTest()">▶ Send</button>
<pre id="customOut">// result here</pre>
</div>

<div class="section">
<h3>📋 All Endpoint Scan</h3>
<button onclick="scanAll()">▶ Scan All Known Endpoints</button>
<div id="scanOut"></div>
</div>

<script>
const API = '/api';

async function call(params) {
  const r = await fetch(API + '?' + params);
  const t = await r.text();
  try { return {status: r.status, data: JSON.parse(t)}; }
  catch(e) { return {status: r.status, data: t}; }
}

async function bruteSearch() {
  const kw = document.getElementById('kw').value;
  const lang = document.getElementById('lang').value;
  const out = document.getElementById('searchResults');
  out.innerHTML = '<span style="color:#ff0">⏳ Testing all search combos...</span>';

  const combos = [
    ['search', `keyword=${encodeURIComponent(kw)}&lang=${lang}&pageSize=10`],
    ['search', `q=${encodeURIComponent(kw)}&lang=${lang}&pageSize=10`],
    ['search', `query=${encodeURIComponent(kw)}&lang=${lang}&pageSize=10`],
    ['search', `keyword=${encodeURIComponent(kw)}&pageNum=1&pageSize=10&lang=${lang}`],
    ['searchPage', `keyword=${encodeURIComponent(kw)}&lang=${lang}&pageSize=10`],
    ['searchPageV2', `keyword=${encodeURIComponent(kw)}&lang=${lang}&pageSize=10`],
    ['searchPageV2', `keyword=${encodeURIComponent(kw)}&pageNum=1&pageSize=10&lang=${lang}`],
    ['searchRankingV2', `keyword=${encodeURIComponent(kw)}&lang=${lang}`],
    ['searchRanking', `keyword=${encodeURIComponent(kw)}&lang=${lang}`],
    ['ranking', `keyword=${encodeURIComponent(kw)}&lang=${lang}`],
  ];

  let html = '';
  for (const [ep, params] of combos) {
    const full = `endpoint=${ep}&${params}`;
    try {
      const res = await call(full);
      const d = res.data;
      const items = d.data || d.list || d.results || d.result || [];
      const isOk = Array.isArray(items) && items.length > 0;
      const badge = isOk
        ? `<span class="badge ok">✅ ${items.length} results</span>`
        : `<span class="badge fail">❌ ${d.error || d.errorCode || 'no data'}</span>`;
      html += `<div style="margin:4px 0;padding:4px;background:#050505;border-radius:3px;">
        ${badge} <code style="color:#666;font-size:10px">endpoint=${ep}&${params.substring(0,60)}</code>
        ${isOk ? '<pre style="max-height:80px;margin-top:4px">'+JSON.stringify(items[0],null,2).substring(0,300)+'</pre>' : ''}
      </div>`;
    } catch(e) {
      html += `<div><span class="badge fail">❌ ERROR</span> <code>${ep}</code> — ${e.message}</div>`;
    }
  }
  out.innerHTML = html || '<span style="color:#f55">All failed</span>';
}

async function customTest() {
  const ep = document.getElementById('ep').value;
  const p1k = document.getElementById('p1k').value;
  const p1v = document.getElementById('p1v').value;
  const p2k = document.getElementById('p2k').value;
  const p2v = document.getElementById('p2v').value;
  const p3k = document.getElementById('p3k').value;
  const p3v = document.getElementById('p3v').value;
  const extra = document.getElementById('extra').value;
  const out = document.getElementById('customOut');
  out.textContent = '⏳...';
  let params = `endpoint=${ep}`;
  if(p1k && p1v) params += `&${p1k}=${encodeURIComponent(p1v)}`;
  if(p2k && p2v) params += `&${p2k}=${encodeURIComponent(p2v)}`;
  if(p3k && p3v) params += `&${p3k}=${encodeURIComponent(p3v)}`;
  if(extra) params += '&' + extra;
  try {
    const res = await call(params);
    out.textContent = JSON.stringify(res.data, null, 2);
  } catch(e) { out.textContent = 'Error: ' + e; }
}

async function scanAll() {
  const out = document.getElementById('scanOut');
  out.innerHTML = '<span style="color:#ff0">⏳ Scanning...</span>';
  const endpoints = ['foryou','trending','new','home','stream','watch','detail','episodes',
    'search','searchPage','searchPageV2','searchRankingV2','ranking','recommend',
    'banner','category','collect','config','login','user','token','dramaList',
    'homeConfig','getHomeClassList','classlist','genres','genre','tag','tags',
    'latest','popular','hot','featured','top','list','feed'];
  let html = '';
  for(const ep of endpoints) {
    try {
      const res = await call(`endpoint=${ep}&page=1&lang=in&pageSize=3&dramaId=1165086&ep=1`);
      const d = res.data;
      const isOk = (d.data && d.data.length) || d.ok || d.url || d.stream;
      const badge = isOk
        ? `<span class="badge ok">✅ VALID</span>`
        : `<span class="badge fail">❌ ${(d.error||'').substring(0,30)}</span>`;
      html += `<div style="padding:2px 0">${badge} <code>${ep}</code></div>`;
    } catch(e) {
      html += `<div><span class="badge fail">❌ ERR</span> <code>${ep}</code></div>`;
    }
  }
  out.innerHTML = html;
}
</script>
</body>
</html>""", content_type="text/html")

# ════════════════════════════════════════
# / — Serve HTML player
# ════════════════════════════════════════
@app.route("/", methods=["GET", "HEAD", "OPTIONS"])
def index():
    return send_from_directory("static", "index.html")

# ════════════════════════════════════════
if __name__ == "__main__":
    # Replit uses port 5000 by default for Python repls
    port = int(os.environ.get("PORT", 5000))
    print(f"""
╔══════════════════════════════════════╗
║  ShortMax CORS Proxy + Spoofer       ║
║  Bug Bounty Research Tool            ║
╠══════════════════════════════════════╣
║  Running on port {port}                ║
║  / → HTML Player                     ║
║  /api    → Supabase API proxy        ║
║  /stream → HLS stream proxy          ║
║  /headers → Spoofed headers debug    ║
╚══════════════════════════════════════╝
    """)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
