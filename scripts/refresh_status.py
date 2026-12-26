#!/usr/bin/env python3
"""
ScrapeIndex weekly freshness refresh (stdlib only, no pip installs).

Probes each vendor's public status feed (Statuspage v2, Instatus, Better Stack),
checks the HTTP status of each vendor pricing URL, then writes:
  - status-live.json   (served at /scrapeindex/status-live.json)
  - status/index.html  (human-readable page with "Last automated status check: YYYY-MM-DD")
and adds /status/ to sitemap.xml once.

Safety rules:
  - Only the three files above are ever written. Existing pages are never modified.
  - If a feed or pricing check fails transiently, the previous value is kept.
  - If every status feed fails, nothing is written and the script exits non-zero.
  - Output is deterministic apart from timestamps, so unchanged data = no commit.

Usage:
  python3 scripts/refresh_status.py            # refresh files in the repo root
  python3 scripts/refresh_status.py --dry-run  # fetch and print, write nothing
"""

from __future__ import annotations

import argparse
import html
import json
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
SITE_URL = "https://digitalshelflabs.github.io/scrapeindex"
USER_AGENT = "Mozilla/5.0 (compatible; ScrapeIndex-StatusBot/1.0; +https://digitalshelflabs.github.io/scrapeindex/)"
TIMEOUT = 25
WINDOW_DAYS = 90

# feed kinds: "statuspage" (summary.json + incidents.json), "instatus" (summary.json,
# active incidents only), "betterstack" (index.json), None (no public JSON feed found).
VENDORS: List[Dict[str, Any]] = [
    {"slug": "zyte", "name": "Zyte API", "status_page_url": "https://status.zyte.com", "feed_kind": "statuspage", "feed_url": "https://status.zyte.com/api/v2/summary.json", "pricing_url": "https://www.zyte.com/pricing/"},
    {"slug": "scraperapi", "name": "ScraperAPI", "status_page_url": "https://status.scraperapi.com", "feed_kind": None, "feed_url": None, "pricing_url": "https://www.scraperapi.com/docs/ai/pricing/"},
    {"slug": "zenrows", "name": "ZenRows", "status_page_url": "https://status.zenrows.com", "feed_kind": "betterstack", "feed_url": "https://status.zenrows.com/index.json", "pricing_url": "https://www.zenrows.com/pricing.md"},
    {"slug": "scrapingbee", "name": "ScrapingBee", "status_page_url": "https://status.scrapingbee.com", "feed_kind": "statuspage", "feed_url": "https://status.scrapingbee.com/api/v2/summary.json", "pricing_url": "https://www.scrapingbee.com/pricing/"},
    {"slug": "scrapingdog", "name": "Scrapingdog", "status_page_url": "https://www.scrapingdog.com/status/apis/", "feed_kind": None, "feed_url": None, "pricing_url": "https://www.scrapingdog.com/pricing/"},
    {"slug": "scrape-do", "name": "Scrape.do", "status_page_url": "https://status.scrape.do", "feed_kind": None, "feed_url": None, "pricing_url": "https://scrape.do/pricing/"},
    {"slug": "decodo", "name": "Decodo (formerly Smartproxy)", "status_page_url": "https://status.decodo.com", "feed_kind": "instatus", "feed_url": "https://status.decodo.com/summary.json", "pricing_url": "https://decodo.com/scraping/web"},
    {"slug": "apify", "name": "Apify", "status_page_url": "https://status.apify.com", "feed_kind": "statuspage", "feed_url": "https://status.apify.com/api/v2/summary.json", "pricing_url": "https://apify.com/pricing"},
    {"slug": "bright-data", "name": "Bright Data", "status_page_url": "https://brightdata.com/network-status", "feed_kind": None, "feed_url": None, "pricing_url": "https://brightdata.com/pricing/web-unlocker"},
    {"slug": "scrapfly", "name": "Scrapfly", "status_page_url": "https://scrapfly.statuspage.io/", "feed_kind": "statuspage", "feed_url": "https://scrapfly.statuspage.io/api/v2/summary.json", "pricing_url": "https://scrapfly.io/pricing"},
    {"slug": "oxylabs", "name": "Oxylabs", "status_page_url": "https://uptime.oxylabs.io/", "feed_kind": "statuspage", "feed_url": "https://uptime.oxylabs.io/api/v2/summary.json", "pricing_url": "https://oxylabs.io/pricing/web-scraper-api"},
    {"slug": "scrapegraphai", "name": "ScrapeGraphAI", "status_page_url": "https://scrapegraphai.com/api-status", "feed_kind": None, "feed_url": None, "pricing_url": "https://scrapegraphai.com/pricing"},
    {"slug": "webscrapingapi", "name": "WebScrapingAPI", "status_page_url": "https://status.webscrapingapi.com", "feed_kind": "betterstack", "feed_url": "https://status.webscrapingapi.com/index.json", "pricing_url": "https://www.webscrapingapi.com/pricing"},
    {"slug": "firecrawl", "name": "Firecrawl", "status_page_url": "https://status.firecrawl.dev", "feed_kind": "betterstack", "feed_url": "https://status.firecrawl.dev/index.json", "pricing_url": "https://www.firecrawl.dev/pricing"},
    {"slug": "scrapingant", "name": "ScrapingAnt", "status_page_url": None, "feed_kind": None, "feed_url": None, "pricing_url": "https://scrapingant.com/pricing/"},
    {"slug": "serpapi", "name": "SerpApi", "status_page_url": "https://status.serpapi.com", "feed_kind": "statuspage", "feed_url": "https://status.serpapi.com/api/v2/summary.json", "pricing_url": "https://serpapi.com/pricing"},
]


def fetch(url: str, method: str = "GET") -> Tuple[int, bytes]:
    req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read() if method == "GET" else b""
            return int(resp.status), body
    except urllib.error.HTTPError as e:
        return int(e.code), b""
    except Exception:
        return 0, b""


def fetch_json(url: str) -> Optional[Any]:
    code, body = fetch(url)
    if code != 200 or not body:
        return None
    try:
        return json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return None


def parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def count_recent(dates: List[Optional[datetime]], now: datetime) -> int:
    cutoff = now - timedelta(days=WINDOW_DAYS)
    return sum(1 for d in dates if d is not None and d >= cutoff)


STATUSPAGE_LABELS = {
    "none": ("operational", "All Systems Operational"),
    "minor": ("degraded", "Minor Service Issues"),
    "major": ("partial_outage", "Partial System Outage"),
    "critical": ("major_outage", "Major System Outage"),
    "maintenance": ("maintenance", "Maintenance"),
}


def probe_statuspage(feed_url: str, now: datetime) -> Optional[Dict[str, Any]]:
    summary = fetch_json(feed_url)
    if not isinstance(summary, dict) or not isinstance(summary.get("status"), dict):
        return None
    indicator = str(summary["status"].get("indicator", "")).lower()
    state, default_desc = STATUSPAGE_LABELS.get(indicator, ("unknown", "Unknown"))
    desc = summary["status"].get("description") or default_desc
    incidents_url = feed_url.rsplit("/", 1)[0] + "/incidents.json"
    incidents = fetch_json(incidents_url)
    count: Optional[int] = None
    scope = "unavailable"
    if isinstance(incidents, dict) and isinstance(incidents.get("incidents"), list):
        dates = [parse_time(i.get("started_at") or i.get("created_at")) for i in incidents["incidents"] if isinstance(i, dict)]
        count = count_recent(dates, now)
        scope = "full_history"
    return {"state": state, "description": desc, "indicator": indicator, "incidents_90d": count, "incident_scope": scope, "active_incidents": None}


def probe_instatus(feed_url: str, now: datetime) -> Optional[Dict[str, Any]]:
    data = fetch_json(feed_url)
    if not isinstance(data, dict) or not isinstance(data.get("page"), dict):
        return None
    raw = str(data["page"].get("status", "")).upper()
    active = data.get("activeIncidents") if isinstance(data.get("activeIncidents"), list) else []
    if raw == "UP":
        state, desc = ("operational", "All Systems Operational") if not active else ("degraded", "Operational with active incident(s)")
    elif raw in ("HASISSUES", "DOWN"):
        state, desc = "degraded", "Active incident(s) reported"
    else:
        state, desc = "unknown", raw or "Unknown"
    if active and any(str(i.get("impact", "")).upper() in ("MAJOROUTAGE",) for i in active if isinstance(i, dict)):
        state, desc = "major_outage", "Major outage reported"
    dates = [parse_time(i.get("started")) for i in active if isinstance(i, dict)]
    # Instatus summary.json only lists currently active incidents, not resolved history.
    return {"state": state, "description": desc, "indicator": raw, "incidents_90d": count_recent(dates, now), "incident_scope": "active_incidents_only", "active_incidents": len(active)}


BETTERSTACK_LABELS = {
    "operational": ("operational", "All Systems Operational"),
    "degraded": ("degraded", "Degraded Performance"),
    "downtime": ("major_outage", "Downtime"),
    "maintenance": ("maintenance", "Maintenance"),
}


def probe_betterstack(feed_url: str, now: datetime) -> Optional[Dict[str, Any]]:
    data = fetch_json(feed_url)
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        return None
    attrs = data["data"].get("attributes") or {}
    raw = str(attrs.get("aggregate_state", "")).lower()
    state, desc = BETTERSTACK_LABELS.get(raw, ("unknown", raw or "Unknown"))
    included = data.get("included") if isinstance(data.get("included"), list) else []
    reports = [i for i in included if isinstance(i, dict) and i.get("type") == "status_report"]
    dates = [parse_time((r.get("attributes") or {}).get("starts_at")) for r in reports]
    active = sum(1 for r in reports if not (r.get("attributes") or {}).get("ends_at"))
    return {"state": state, "description": desc, "indicator": raw, "incidents_90d": count_recent(dates, now), "incident_scope": "status_reports_listed_on_page", "active_incidents": active}


def check_pricing(url: str) -> int:
    code, _ = fetch(url, method="HEAD")
    if code in (0, 403, 405, 429, 500, 501) or code >= 400:
        code_get, _ = fetch(url, method="GET")
        if code_get:
            code = code_get
    return code


def probe_vendor(v: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    result: Dict[str, Any] = {"status": None, "pricing_http_status": check_pricing(v["pricing_url"])}
    kind = v.get("feed_kind")
    if kind == "statuspage":
        result["status"] = probe_statuspage(v["feed_url"], now)
    elif kind == "instatus":
        result["status"] = probe_instatus(v["feed_url"], now)
    elif kind == "betterstack":
        result["status"] = probe_betterstack(v["feed_url"], now)
    return result


def load_previous(path: Path) -> Dict[str, Dict[str, Any]]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {v["slug"]: v for v in doc.get("vendors", []) if isinstance(v, dict) and "slug" in v}
    except Exception:
        return {}


def build_doc(root: Path, now: datetime) -> Tuple[Dict[str, Any], List[str]]:
    previous = load_previous(root / "status-live.json")
    warnings: List[str] = []
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda v: probe_vendor(v, now), VENDORS))

    vendors: List[Dict[str, Any]] = []
    feeds_ok = 0
    feeds_configured = sum(1 for v in VENDORS if v.get("feed_kind"))
    checked_iso = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    for v, res in zip(VENDORS, results):
        prev = previous.get(v["slug"], {})
        entry: Dict[str, Any] = {
            "slug": v["slug"],
            "name": v["name"],
            "status_page_url": v.get("status_page_url"),
            "feed_url": v.get("feed_url"),
            "feed_type": v.get("feed_kind"),
        }
        st = res["status"]
        if v.get("feed_kind") and st is not None:
            feeds_ok += 1
            entry.update({
                "feed_ok": True,
                "operational_status": st["state"],
                "status_description": st["description"],
                "incidents_90d": st["incidents_90d"],
                "incident_scope": st["incident_scope"],
                "active_incidents": st["active_incidents"],
                "status_checked_at": checked_iso,
            })
        elif v.get("feed_kind"):
            warnings.append(f"{v['slug']}: status feed unavailable, kept previous value")
            entry.update({
                "feed_ok": False,
                "operational_status": prev.get("operational_status", "unknown"),
                "status_description": prev.get("status_description", "Feed unavailable"),
                "incidents_90d": prev.get("incidents_90d"),
                "incident_scope": prev.get("incident_scope", "unavailable"),
                "active_incidents": prev.get("active_incidents"),
                "status_checked_at": prev.get("status_checked_at"),
            })
        else:
            entry.update({
                "feed_ok": None,
                "operational_status": "no_public_feed",
                "status_description": "No public machine-readable status feed",
                "incidents_90d": None,
                "incident_scope": "none",
                "active_incidents": None,
                "status_checked_at": None,
            })

        p_code = res["pricing_http_status"]
        entry["pricing_url"] = v["pricing_url"]
        if p_code == 0 and prev.get("pricing_http_status"):
            warnings.append(f"{v['slug']}: pricing URL unreachable, kept previous HTTP status")
            entry["pricing_http_status"] = prev.get("pricing_http_status")
            entry["pricing_reachable"] = prev.get("pricing_reachable")
        else:
            entry["pricing_http_status"] = p_code
            entry["pricing_reachable"] = p_code == 200
        vendors.append(entry)

    doc = {
        "site": "ScrapeIndex",
        "description": "Automated weekly check of public vendor status feeds and pricing page availability for the 16 web scraping APIs indexed by ScrapeIndex.",
        "generated_at": checked_iso,
        "checked_date": now.strftime("%Y-%m-%d"),
        "schedule": "Weekly, Mondays 07:00 UTC (GitHub Actions)",
        "incident_window_days": WINDOW_DAYS,
        "summary": {
            "vendors_total": len(VENDORS),
            "status_feeds_configured": feeds_configured,
            "status_feeds_ok": feeds_ok,
            "operational": sum(1 for e in vendors if e["operational_status"] == "operational"),
            "with_issues": sum(1 for e in vendors if e["operational_status"] in ("degraded", "partial_outage", "major_outage", "maintenance")),
            "pricing_pages_reachable": sum(1 for e in vendors if e.get("pricing_reachable")),
        },
        "vendors": vendors,
    }
    doc["_feeds_ok"] = feeds_ok
    return doc, warnings


STATE_LABELS = {
    "operational": "Operational",
    "degraded": "Degraded",
    "partial_outage": "Partial outage",
    "major_outage": "Major outage",
    "maintenance": "Maintenance",
    "unknown": "Unknown",
    "no_public_feed": "No public feed",
}
FEED_LABELS = {"statuspage": "Statuspage JSON", "instatus": "Instatus JSON", "betterstack": "Better Stack JSON", None: "&mdash;"}
SCOPE_NOTES = {
    "active_incidents_only": "active only",
    "status_reports_listed_on_page": "listed reports",
}


def esc(x: Any) -> str:
    return html.escape(str(x), quote=True)


def render_status_page(doc: Dict[str, Any], template_html: str) -> str:
    date = doc["checked_date"]
    rows = []
    for e in doc["vendors"]:
        state = e["operational_status"]
        label = STATE_LABELS.get(state, state)
        if e.get("status_page_url"):
            status_cell = f'<a href="{esc(e["status_page_url"])}" rel="noopener noreferrer" target="_blank">{esc(label)}</a>'
        else:
            status_cell = esc(label)
        if e.get("status_description") and state not in ("no_public_feed",):
            status_cell += f'<br><span style="font-size:0.82rem;color:var(--muted);">{esc(e["status_description"])}</span>'
        inc = e.get("incidents_90d")
        if inc is None:
            inc_cell = "&mdash;"
        else:
            note = SCOPE_NOTES.get(e.get("incident_scope"))
            inc_cell = esc(inc) + (f' <span style="font-size:0.82rem;color:var(--muted);">({note})</span>' if note else "")
        p_code = e.get("pricing_http_status")
        p_cell = f'<a href="{esc(e["pricing_url"])}" rel="noopener noreferrer" target="_blank">HTTP {esc(p_code) if p_code else "unreachable"}</a>'
        rows.append(
            "          <tr>"
            f'<td><a href="../apis/{esc(e["slug"])}/index.html">{esc(e["name"])}</a></td>'
            f"<td>{status_cell}</td>"
            f"<td>{FEED_LABELS.get(e.get('feed_type'), '&mdash;')}</td>"
            f"<td>{inc_cell}</td>"
            f"<td>{p_cell}</td>"
            "</tr>"
        )
    s = doc["summary"]
    body = f"""
    <section class="hero">
      <div class="breadcrumb"><a href="../index.html">Home</a> &rsaquo; Live Status</div>
      <h1>Live Vendor Status &amp; Pricing-Page Checks</h1>
      <p class="lead">Automated weekly check of the public status feeds and pricing pages of the 16 web scraping &amp; web-data APIs indexed by ScrapeIndex.</p>
      <div class="meta-pills">
        <span class="pill" id="freshness-badge">Last automated status check: {esc(date)}</span>
        <span class="pill">{esc(s["status_feeds_ok"])}/{esc(s["status_feeds_configured"])} status feeds read</span>
        <span class="pill">{esc(s["operational"])} operational</span>
        <span class="pill">{esc(s["pricing_pages_reachable"])}/{esc(s["vendors_total"])} pricing pages reachable</span>
      </div>
    </section>
    <article class="card">
      <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr><th>API</th><th>Current status</th><th>Status feed</th><th>Incidents (last {esc(doc["incident_window_days"])} days)</th><th>Pricing page</th></tr>
        </thead>
        <tbody>
{chr(10).join(rows)}
        </tbody>
      </table>
      </div>
      <p style="font-size:0.85rem;color:var(--muted);margin-top:12px;">Status values come straight from each vendor's own public status page feed at the check time; "No public feed" means the vendor does not publish a machine-readable status feed, not that the service is down. Incident counts marked "active only" cover unresolved incidents only. Machine-readable data: <a href="../status-live.json">status-live.json</a> (generated {esc(doc["generated_at"])}). Refreshed automatically every Monday. See also the <a href="../changelog/index.html">pricing &amp; benchmark changelog</a>.</p>
    </article>
"""
    head_end = template_html.index("</head>")
    head = template_html[:head_end]
    # Rewrite head metadata from the changelog template.
    import re
    title = "Live Vendor Status &amp; Pricing-Page Checks | ScrapeIndex"
    desc = "Automated weekly status check of 16 web scraping APIs: live vendor status feeds, 90-day incident counts, and pricing page availability."
    canon = f"{SITE_URL}/status/"
    head = re.sub(r"<title>.*?</title>", f"<title>{title}</title>", head, count=1, flags=re.S)
    head = re.sub(r'<meta name="description" content="[^"]*">', f'<meta name="description" content="{desc}">', head, count=1)
    head = re.sub(r'<link rel="canonical" href="[^"]*">', f'<link rel="canonical" href="{canon}">', head, count=1)
    head = re.sub(r'<meta property="og:title" content="[^"]*">', f'<meta property="og:title" content="{title}">', head, count=1)
    head = re.sub(r'<meta property="og:description" content="[^"]*">', f'<meta property="og:description" content="{desc}">', head, count=1)
    head = re.sub(r'<meta property="og:url" content="[^"]*">', f'<meta property="og:url" content="{canon}">', head, count=1)
    header_start = template_html.index("<body>")
    header_end = template_html.index("<main class=\"container\">")
    header = template_html[header_start:header_end]
    footer = template_html[template_html.index('<footer class="site-footer">'):]
    return head + "</head>\n" + header + '<main class="container">\n' + body + "\n  </main>\n  " + footer


def ensure_sitemap_entry(root: Path, date: str) -> bool:
    sm = root / "sitemap.xml"
    if not sm.exists():
        return False
    text = sm.read_text(encoding="utf-8")
    loc = f"{SITE_URL}/status/"
    if f"<loc>{loc}</loc>" in text:
        return False
    entry = f"  <url><loc>{loc}</loc><lastmod>{date}</lastmod></url>\n"
    idx = text.rfind("</urlset>")
    if idx == -1:
        return False
    sm.write_text(text[:idx] + entry + text[idx:], encoding="utf-8")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Refresh ScrapeIndex live vendor status files.")
    ap.add_argument("--root", type=Path, default=ROOT, help="Site root (default: repo root)")
    ap.add_argument("--dry-run", action="store_true", help="Fetch and print without writing files")
    args = ap.parse_args()
    root: Path = args.root.resolve()

    now = datetime.now(timezone.utc)
    doc, warnings = build_doc(root, now)
    feeds_ok = doc.pop("_feeds_ok")
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)

    if feeds_ok == 0:
        print("error: no status feed could be read; leaving existing files untouched", file=sys.stderr)
        return 1

    json_text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    template_path = root / "changelog" / "index.html"
    page_html = render_status_page(doc, template_path.read_text(encoding="utf-8"))

    if args.dry_run:
        print(json_text)
        return 0

    (root / "status-live.json").write_text(json_text, encoding="utf-8")
    status_dir = root / "status"
    status_dir.mkdir(exist_ok=True)
    (status_dir / "index.html").write_text(page_html, encoding="utf-8")
    added = ensure_sitemap_entry(root, doc["checked_date"])

    print(json.dumps({"checked_date": doc["checked_date"], "summary": doc["summary"], "sitemap_entry_added": added, "warnings": warnings}, indent=2))
    for e in doc["vendors"]:
        print(f"{e['slug']:15s} {e['operational_status']:15s} incidents_90d={e['incidents_90d']} pricing_http={e['pricing_http_status']} feed={e['feed_type']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
