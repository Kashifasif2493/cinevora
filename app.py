import os, re, hmac, time, logging, threading
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from flask import Flask, render_template, request, abort, Response, redirect, make_response
from flask_compress import Compress
import markdown as md_lib
import db, sync

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("cinevora")
app = Flask(__name__)
Compress(app)
db.init_db()

SITE_NAME, TAGLINE = "CineVora", "Movies. Discover. Enjoy."
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
CONTACT = os.environ.get("CONTACT_EMAIL", "contact@example.com")
ADSENSE_CLIENT = os.environ.get("ADSENSE_CLIENT", "").strip()
ADSENSE_SLOT = os.environ.get("ADSENSE_SLOT", "").strip()
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")
SYNC_EVERY = int(os.environ.get("SYNC_EVERY_HOURS", "24"))
PER_PAGE = 24
ART_DIR = Path(__file__).parent / "content" / "articles"

CATS = {
    "latest": ("Latest Movies", "Newest movies from around the world, updated daily.", dict(order="latest", source="wikidata")),
    "trending": ("Trending Movies", "The most talked-about recent movies right now.", dict(order="trending", source="wikidata", recent=2)),
    "hollywood": ("Hollywood Movies", "Hollywood and US movies with trailers and where to watch them legally.", dict(region="hollywood", order="latest")),
    "bollywood": ("Bollywood Movies", "Hindi cinema: new releases, details and trailers.", dict(region="bollywood", order="latest")),
    "pakistani": ("Pakistani Movies", "Pakistani cinema: new releases, trailers and where to watch them legally.", dict(region="pakistani", order="latest")),
    "south-indian": ("South Indian Movies", "Tamil, Telugu, Malayalam and Kannada movies.", dict(region="south", order="latest")),
    "international": ("International Movies", "Cinema from every other corner of the world.", dict(region="international", order="latest")),
    "free-movies": ("Free Legal Movies", "Full-length public-domain and Creative Commons films you can watch and download for free.", dict(free=True, order="trending")),
}
REGION_LABEL = {"hollywood": "Hollywood", "bollywood": "Bollywood", "south": "South Indian", "pakistani": "Pakistani", "international": "International"}

@app.context_processor
def inject():
    return dict(site_name=SITE_NAME, tagline=TAGLINE, adsense_client=ADSENSE_CLIENT,
                adsense_slot=ADSENSE_SLOT, contact_email=CONTACT, cats=CATS,
                region_label=REGION_LABEL, now_year=datetime.utcnow().year,
                canonical=(SITE_URL or request.url_root.rstrip("/")) + request.path)

def base_url():
    return SITE_URL or request.url_root.rstrip("/")

@app.after_request
def headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "public, max-age=604800"
    elif request.method == "GET" and resp.mimetype == "text/html" and resp.status_code == 200:
        resp.headers["Cache-Control"] = "public, max-age=300"
    return resp

def page_arg():
    try: return max(1, min(int(request.args.get("page", 1)), 500))
    except ValueError: return 1

def fetch_cat(slug, page=1, per=PER_PAGE):
    title, desc, f = CATS[slug]
    f = dict(f)
    recent = f.pop("recent", None)
    if recent: f["min_year"] = datetime.utcnow().year - recent
    return db.list_movies(page=page, per=per, **f)

def make_cat_view(slug):
    def view():
        title, desc, _ = CATS[slug]
        page = page_arg()
        items, total = fetch_cat(slug, page)
        return render_template("list.html", heading=title, desc=desc, items=items, total=total,
                               page=page, pages=max(1, -(-total // PER_PAGE)), path="/" + slug)
    view.__name__ = "cat_" + slug.replace("-", "_")
    return view
for _s in CATS:
    app.add_url_rule("/" + _s, view_func=make_cat_view(_s))

@app.route("/")
def home():
    trending, _ = fetch_cat("trending", per=16)
    latest, _ = fetch_cat("latest", per=16)
    free, _ = fetch_cat("free-movies", per=16)
    regions = {r: db.list_movies(region=r, per=12)[0] for r in ("hollywood", "bollywood", "pakistani", "south", "international")}
    hero = next((m for m in trending if m.get("poster_url")), trending[0] if trending else None)
    return render_template("index.html", trending=trending, latest=latest, free=free,
                           regions=regions, hero=hero, syncing=db.get_meta("last_sync") is None)

@app.route("/movie/<slug>")
def movie(slug):
    m = db.get_movie(slug) or abort(404)
    m["region"] = m.get("region") or "international"
    related, _ = db.list_movies(region=m.get("region"), order="trending", per=6, exclude_id=m["id"])
    q = quote(m["title"] + (f" {m['year']}" if m.get("year") else ""))
    genres = [g.strip() for g in (m.get("genres") or "").split(",") if g.strip()]
    ld = {"@context": "https://schema.org", "@type": "Movie", "name": m["title"], "description": m["overview"],
          "datePublished": m.get("release_date") or (str(m["year"]) if m.get("year") else None),
          "image": m.get("image"), "genre": genres or None, "inLanguage": m.get("language")}
    ld = {k: v for k, v in ld.items() if v}
    mp4 = bool(m.get("download_url") and m["download_url"].lower().endswith(".mp4"))
    return render_template("movie.html", m=m, related=related, genres=genres, ld=ld, mp4=mp4,
                           yts="https://www.youtube.com/results?search_query=" + quote(m["title"] + " official trailer"),
                           jw=f"https://www.justwatch.com/us/search?q={quote(m['title'])}",
                           gq=f"https://www.google.com/search?q={q}+where+to+watch")

@app.route("/watch/<slug>")
def watch(slug):
    m = db.get_movie(slug) or abort(404)
    if not (m["is_free"] and m.get("archive_id")):
        return redirect(f"/movie/{slug}#watch", 302)
    mp4 = bool(m.get("download_url") and m["download_url"].lower().endswith(".mp4"))
    return render_template("watch.html", m=m, mp4=mp4)

@app.route("/download/<slug>")
def download(slug):
    m = db.get_movie(slug) or abort(404)
    if not (m["is_free"] and m.get("download_url")):
        return redirect(f"/movie/{slug}#watch", 302)
    return render_template("download.html", m=m)

@app.route("/search")
def search():
    q = (request.args.get("q") or "").strip()[:80]
    page = page_arg()
    items, total = db.list_movies(q=q, order="trending", page=page) if len(q) >= 2 else ([], 0)
    return render_template("search.html", q=q, items=items, total=total, page=page,
                           pages=max(1, -(-total // PER_PAGE)))

# ---- static pages
for _p, _t in (("about", "About Us"), ("contact", "Contact Us"), ("privacy", "Privacy Policy"), ("dmca", "DMCA / Copyright Policy")):
    def _mk(p=_p, t=_t):
        def v(): return render_template(f"{p}.html", heading=t)
        v.__name__ = "page_" + p
        return v
    app.add_url_rule("/" + _p, view_func=_mk())
app.add_url_rule("/privacy-policy", "pp", lambda: redirect("/privacy", 301))

# ---- articles (original content for SEO + AdSense)
def load_articles():
    out = []
    for f in sorted(ART_DIR.glob("*.md")):
        raw = f.read_text(encoding="utf-8")
        head, _, body = raw.partition("\n\n")
        meta = dict(l.split(":", 1) for l in head.splitlines() if ":" in l)
        out.append(dict(slug=f.stem, title=meta.get("title", f.stem).strip(), date=meta.get("date", "").strip(),
                        summary=meta.get("summary", "").strip(), html=md_lib.markdown(body)))
    return sorted(out, key=lambda a: a["date"], reverse=True)

@app.route("/articles")
def articles():
    return render_template("articles.html", items=load_articles(), heading="Movie Guides & Articles")

@app.route("/articles/<slug>")
def article(slug):
    a = next((x for x in load_articles() if x["slug"] == slug), None) or abort(404)
    return render_template("article.html", a=a)

# ---- SEO / ads / health
@app.route("/robots.txt")
def robots():
    return Response(f"User-agent: *\nAllow: /\nDisallow: /search\nDisallow: /admin\nSitemap: {base_url()}/sitemap.xml\n", mimetype="text/plain")

@app.route("/ads.txt")
def ads_txt():
    if not ADSENSE_CLIENT: abort(404)
    pub = ADSENSE_CLIENT.replace("ca-", "")
    return Response(f"google.com, {pub}, DIRECT, f08c47fec0942fa0\n", mimetype="text/plain")

@app.route("/sitemap.xml")
def sitemap():
    b = base_url()
    urls = [(b + "/", None)] + [(f"{b}/{s}", None) for s in CATS] + \
           [(f"{b}/{p}", None) for p in ("articles", "about", "contact", "privacy", "dmca")] + \
           [(f"{b}/articles/{a['slug']}", a["date"]) for a in load_articles()] + \
           [(f"{b}/movie/{s}", u.date().isoformat() if u else None) for s, u in db.all_slugs()]
    xml = ['<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u, lm in urls[:50000]:
        xml.append(f"<url><loc>{u}</loc>" + (f"<lastmod>{lm}</lastmod>" if lm else "") + "</url>")
    xml.append("</urlset>")
    return Response("".join(xml), mimetype="application/xml")

@app.route("/health")
def health():
    return {"ok": True, "last_sync": db.get_meta("last_sync"), "status": db.get_meta("sync_status")}

@app.route("/admin/sync")
def admin_sync():
    if not ADMIN_KEY or not hmac.compare_digest(request.args.get("key", ""), ADMIN_KEY):
        abort(404)
    threading.Thread(target=sync.run_sync, daemon=True).start()
    return "Sync started. /health par status dekhein.", 200, {"Content-Type": "text/plain"}

@app.errorhandler(404)
def nf(e):
    return render_template("404.html"), 404

# ---- daily scheduler (single gunicorn worker => ek hi thread)
def _scheduler():
    time.sleep(10)
    while True:
        try:
            last = db.get_meta("last_sync")
            if not last or datetime.utcnow() - datetime.fromisoformat(last) > timedelta(hours=SYNC_EVERY):
                log.info("scheduled sync: %s", sync.run_sync())
        except Exception:
            log.exception("scheduler error")
        time.sleep(1800)

if os.environ.get("RUN_SCHEDULER", "1") == "1":
    threading.Thread(target=_scheduler, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
