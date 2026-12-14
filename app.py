import os, re, hmac, time, logging, threading
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape as xesc
from flask import Flask, render_template, request, abort, Response, redirect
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
VIDEOJS = "8.24.1"   # verified: Video.js 8 ki latest release; CDN: cdnjs

def C(title, desc, group, order="latest", note=None, **f):
    return dict(title=title, desc=desc, group=group, order=order, note=note, f=f)

CATS = {
    "latest": C("Latest Releases", "Newest movies from around the world, updated daily.", "top", kind="movie", source="wikidata"),
    "trending": C("Trending Movies", "The most talked-about recent movies right now.", "top", "trending", kind="movie", source="wikidata", recent=2),
    "popular": C("Popular Movies", "The most popular movies in the CineVora catalog.", "movies", "trending", kind="movie"),
    "hollywood": C("Hollywood Movies", "Hollywood and US movies with trailers and where to watch them legally.", "movies", kind="movie", region="hollywood"),
    "bollywood": C("Bollywood Movies", "Hindi cinema: new releases, details and trailers.", "movies", kind="movie", region="bollywood"),
    "south-indian": C("South Indian Movies", "Tamil, Telugu, Malayalam and Kannada movies.", "movies", kind="movie", region="south"),
    "hindi-dubbed": C("Hindi Dubbed Movies", "Movies with a verified Hindi dubbed audio version.", "movies", kind="movie", dubbed="Hindi",
                      note="This list only shows titles where a verified source declares Hindi audio for a non-Hindi film. Titles appear here as such sources are added."),
    "pakistani": C("Pakistani Movies", "Pakistani cinema: new releases, trailers and where to watch them legally.", "movies", kind="movie", region="pakistani"),
    "indian-punjabi": C("Indian Punjabi Movies", "Punjabi-language cinema from India.", "movies", kind="movie", language="Punjabi", country="India"),
    "animated-movies": C("Animated Movies", "Animated feature films from around the world.", "movies", kind="movie", genre="animat"),
    "classic": C("Classic & Old Movies", "Classic films from the golden age of cinema, including free public-domain titles.", "movies", "trending", kind="movie", max_year=1985),
    "international": C("International Movies", "Cinema from every other corner of the world.", "movies", kind="movie", region="international"),
    "free-movies": C("Free Legal Movies", "Full-length public-domain and Creative Commons films you can watch and download for free.", "free", "trending", free=True),
    "pakistani-dramas": C("Pakistani Dramas", "Pakistani television dramas.", "series", kind="series", country="Pakistan", web=False),
    "pakistani-web-series": C("Pakistani Web Series", "Web series from Pakistan.", "series", kind="series", country="Pakistan", web=True),
    "indian-web-series": C("Indian Web Series", "Web series from India.", "series", kind="series", country="India", web=True),
    "international-web-series": C("International Web Series", "Web series from the rest of the world.", "series", kind="series", web=True, exclude_country=["India", "Pakistan"]),
    "turkish-dramas": C("Turkish Dramas", "Turkish television dramas.", "series", kind="series", country="Turkey"),
    "animated-series": C("Animated Series", "Animated television and web series.", "series", kind="series", genre="animat"),
}
REGION_LABEL = {"hollywood": "Hollywood", "bollywood": "Bollywood", "south": "South Indian", "pakistani": "Pakistani", "international": "International"}
REGION_CAT = {"hollywood": "hollywood", "bollywood": "bollywood", "south": "south-indian", "pakistani": "pakistani", "international": "international"}

# ---------------------------------------------------------------- helpers
def base_url(): return SITE_URL or request.url_root.rstrip("/")
def abs_url(path): return base_url() + path

_nav_cache = {"t": 0, "v": None}
def nav_groups():
    if _nav_cache["v"] is None or time.time() - _nav_cache["t"] > 600:
        g = {"Movies": [], "Series": []}
        for slug, c in CATS.items():
            if c["group"] not in ("movies", "series"): continue
            f, _ = cat_filters(slug)
            if db.count_titles(**f) > 0:
                g["Movies" if c["group"] == "movies" else "Series"].append((slug, c["title"]))
        _nav_cache.update(t=time.time(), v=g)
    return _nav_cache["v"]

def cat_filters(slug):
    f = dict(CATS[slug]["f"]); order = CATS[slug]["order"]
    recent = f.pop("recent", None)
    if recent: f["min_year"] = datetime.utcnow().year - recent
    return f, order

def fetch_cat(slug, page=1, per=PER_PAGE):
    f, order = cat_filters(slug)
    return db.list_titles(order=order, page=page, per=per, **f)

def page_arg():
    try: return max(1, min(int(request.args.get("page", 1)), 500))
    except ValueError: return 1

FILTER_ARGS = ("genre", "year", "language", "country", "sort", "kind", "cat", "hindi_dubbed", "punjabi", "q")
def user_filters(base, order, allow_country=True):
    f, a = dict(base), request.args
    if a.get("genre"): f["genre"] = a["genre"][:40]
    if a.get("year", "").isdigit(): f["year"] = int(a["year"])
    if a.get("language"): f["language"] = a["language"][:40]
    if allow_country and a.get("country") and not f.get("country"): f["country"] = a["country"][:40]
    if a.get("kind") in ("movie", "series") and "kind" not in f: f["kind"] = a["kind"]
    if a.get("hindi_dubbed"): f["dubbed"] = "Hindi"
    if a.get("punjabi"): f["language"] = "Punjabi"
    if a.get("sort") in ("latest", "trending", "oldest", "title"): order = a["sort"]
    return f, order

def has_filters(): return any(request.args.get(k) for k in FILTER_ARGS if k != "q")

def series_cat(m):
    c = (m.get("country") or "").lower()
    if "pakistan" in c: return "pakistani-web-series" if m.get("is_web") else "pakistani-dramas"
    if "turkey" in c: return "turkish-dramas"
    if "india" in c and m.get("is_web"): return "indian-web-series"
    if m.get("is_web"): return "international-web-series"
    return None

def title_crumbs(m, extra=None):
    cr = [("Home", "/")]
    slug = series_cat(m) if m["kind"] == "series" else ("free-movies" if m.get("is_free") else REGION_CAT.get(m.get("region")))
    if slug: cr.append((CATS[slug]["title"], "/" + slug))
    path = ("/series/" if m["kind"] == "series" else "/movie/") + m["slug"]
    cr.append((m["title"], path))
    return cr + (extra or [])

@app.context_processor
def inject():
    return dict(site_name=SITE_NAME, tagline=TAGLINE, adsense_client=ADSENSE_CLIENT, adsense_slot=ADSENSE_SLOT,
                contact_email=CONTACT, cats=CATS, nav_groups=nav_groups(), region_label=REGION_LABEL,
                now_year=datetime.utcnow().year, canonical=(SITE_URL or request.url_root.rstrip("/")) + request.path,
                videojs=VIDEOJS, breadcrumb_ld=breadcrumb_ld, yt_id=yt_id)

def yt_id(url):
    m = re.search(r"(?:embed/|v=|youtu\.be/)([\w-]{11})", url or "")
    return m.group(1) if m else ""

def breadcrumb_ld(crumbs):
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": abs_url(p)} for i, (n, p) in enumerate(crumbs)]}

def ld_title(m, credits):
    is_movie = m["kind"] == "movie"
    d = {"@context": "https://schema.org", "@type": "Movie" if is_movie else "TVSeries", "name": m["title"],
         "url": abs_url(("/movie/" if is_movie else "/series/") + m["slug"]), "description": m["overview"],
         "image": m.get("poster_url"), "genre": [g.strip() for g in (m.get("genres") or "").split(",") if g.strip()] or None,
         "inLanguage": m.get("original_language")}
    d["datePublished" if is_movie else "startDate"] = m.get("release_date") or (str(m["year"]) if m.get("year") else None)
    if not is_movie:
        d["numberOfSeasons"], d["numberOfEpisodes"] = m.get("season_count"), m.get("episode_count")
    dirs = [c["name"] for c in credits if c["role"] == "director"]
    cast = [c["name"] for c in credits if c["role"] == "cast"]
    if dirs and is_movie: d["director"] = [{"@type": "Person", "name": n} for n in dirs]
    if cast: d["actor"] = [{"@type": "Person", "name": n} for n in cast]
    return {k: v for k, v in d.items() if v}

def playback(m, episode=None):
    rows = db.sources_for(m["id"], episode["id"] if episode else None)
    country = (request.headers.get("CF-IPCountry") or "").strip() or None   # sirf Cloudflare ke peeche milta hai
    playable, official = db.classify_sources(rows, country)
    state = "available" if playable else ("official" if official else "coming_soon")
    active = None
    if playable:
        want = request.args.get("src", "")
        active = next((s for s in playable if str(s["id"]) == want), playable[0])
    return state, playable, official, active

def vjs_needed(active): return bool(active and active["source_type"] in ("mp4", "hls", "dash"))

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

# ---------------------------------------------------------------- category pages
def make_cat_view(slug):
    def view():
        c = CATS[slug]; page = page_arg()
        f, order = cat_filters(slug)
        f, order = user_filters(f, order)
        items, total = db.list_titles(order=order, page=page, per=PER_PAGE, **f)
        return render_template("list.html", heading=c["title"], desc=c["desc"], items=items, total=total, page=page,
                               pages=max(1, -(-total // PER_PAGE)), path="/" + slug, note=c["note"],
                               facets=db.facets(), args=request.args, noindex=has_filters(),
                               crumbs=[("Home", "/"), (c["title"], "/" + slug)])
    view.__name__ = "cat_" + slug.replace("-", "_")
    return view
for _s in CATS:
    app.add_url_rule("/" + _s, view_func=make_cat_view(_s))

@app.route("/")
def home():
    trending, _ = fetch_cat("trending", per=16)
    latest, _ = fetch_cat("latest", per=16)
    free, _ = fetch_cat("free-movies", per=16)
    rows = {k: fetch_cat(k, per=12)[0] for k in ("hollywood", "bollywood", "pakistani", "south-indian", "international",
                                                  "pakistani-dramas", "turkish-dramas", "indian-web-series", "animated-movies")}
    hero = next((m for m in trending if m.get("poster_url")), trending[0] if trending else None)
    site_ld = [{"@context": "https://schema.org", "@type": "Organization", "name": SITE_NAME, "url": abs_url("/"),
                "logo": abs_url("/static/favicon.svg")},
               {"@context": "https://schema.org", "@type": "WebSite", "name": SITE_NAME, "url": abs_url("/"),
                "potentialAction": {"@type": "SearchAction", "target": abs_url("/search?q={search_term_string}"),
                                    "query-input": "required name=search_term_string"}}]
    return render_template("index.html", trending=trending, latest=latest, free=free, rows=rows, hero=hero,
                           syncing=db.get_meta("last_sync") is None, ld=site_ld)

# ---------------------------------------------------------------- title pages
@app.route("/movie/<slug>")
def movie(slug):
    m = db.get_movie(slug) or abort(404)
    if m["kind"] == "series": return redirect("/series/" + slug, 301)
    return title_page(m, "movie.html")

@app.route("/series/<slug>")
def series(slug):
    m = db.get_movie(slug) or abort(404)
    if m["kind"] != "series": return redirect("/movie/" + slug, 301)
    return title_page(m, "series.html")

def title_page(m, template):
    m["region"] = m.get("region") or "international"
    related, _ = db.list_titles(kind=m["kind"], region=m["region"], order="trending", per=6, exclude_id=m["id"])
    credits = db.credits_for(m["id"])
    state, playable, official, active = playback(m)
    seasons = db.seasons_with_episodes(m["id"]) if m["kind"] == "series" else []
    playable_eps = db.playable_episode_ids(m["id"], (request.headers.get("CF-IPCountry") or "").strip() or None) if seasons else set()
    crumbs = title_crumbs(m)
    q = quote(m["title"] + (f" {m['year']}" if m.get("year") else ""))
    return render_template(template, m=m, related=related, credits=credits, seasons=seasons, state=state,
                           playable=playable, official=official, active=active, use_vjs=vjs_needed(active), playable_eps=playable_eps,
                           genres=[g.strip() for g in (m.get("genres") or "").split(",") if g.strip()],
                           ld=[ld_title(m, credits)], crumbs=crumbs,
                           jw=f"https://www.justwatch.com/us/search?q={quote(m['title'])}",
                           yts="https://www.youtube.com/results?search_query=" + quote(m["title"] + " official trailer"))

@app.route("/series/<slug>/season-<int:sn>/episode-<int:en>")
def episode(slug, sn, en):
    m = db.get_movie(slug) or abort(404)
    if m["kind"] != "series": abort(404)
    ep = db.get_episode(m["id"], sn, en) or abort(404)
    state, playable, official, active = playback(m, ep)
    path = f"/series/{slug}/season-{sn}/episode-{en}"
    title = ep.get("name") or f"Episode {en}"
    ld = {"@context": "https://schema.org", "@type": "TVEpisode", "name": title, "episodeNumber": en,
          "partOfSeason": {"@type": "TVSeason", "seasonNumber": sn},
          "partOfSeries": {"@type": "TVSeries", "name": m["title"], "url": abs_url("/series/" + slug)},
          "description": ep.get("overview"), "datePublished": ep.get("air_date")}
    ld = {k: v for k, v in ld.items() if v}
    crumbs = title_crumbs(m)[:-1] + [(m["title"], "/series/" + slug), (f"S{sn}E{en}", path)]
    return render_template("episode.html", m=m, ep=ep, sn=sn, en=en, state=state, playable=playable, official=official,
                           active=active, use_vjs=vjs_needed(active), ld=[ld], crumbs=crumbs, ep_title=title, path=path)

@app.route("/watch/<slug>")
def watch(slug):
    m = db.get_movie(slug) or abort(404)
    state, playable, official, active = playback(m)
    if state != "available":
        return redirect(f"/{'series' if m['kind'] == 'series' else 'movie'}/{slug}#watch", 302)
    return render_template("watch.html", m=m, state=state, playable=playable, active=active,
                           use_vjs=vjs_needed(active), crumbs=title_crumbs(m, [("Watch", f"/watch/{slug}")]))

@app.route("/download/<slug>")
def download(slug):
    m = db.get_movie(slug) or abort(404)
    if not (m["is_free"] and m.get("download_url")):
        return redirect(f"/movie/{slug}#watch", 302)
    return render_template("download.html", m=m, crumbs=title_crumbs(m, [("Download", f"/download/{slug}")]))

@app.route("/search")
def search():
    q = (request.args.get("q") or "").strip()[:80]
    page = page_arg()
    base, order = {}, "trending"
    cat = request.args.get("cat")
    if cat in CATS: base, order = cat_filters(cat)
    f, order = user_filters(base, order)
    if q: f["q"] = q
    items, total = db.list_titles(order=order, page=page, **f) if (q and len(q) >= 2) or has_filters() else ([], 0)
    return render_template("search.html", q=q, items=items, total=total, page=page, pages=max(1, -(-total // PER_PAGE)),
                           facets=db.facets(), args=request.args, path="/search", crumbs=[("Home", "/"), ("Search", "/search")])

# ---------------------------------------------------------------- static pages + articles
for _p, _t in (("about", "About Us"), ("contact", "Contact Us"), ("privacy", "Privacy Policy"), ("dmca", "DMCA / Copyright Policy")):
    def _mk(p=_p, t=_t):
        def v(): return render_template(f"{p}.html", heading=t, crumbs=[("Home", "/"), (t, "/" + p)])
        v.__name__ = "page_" + p
        return v
    app.add_url_rule("/" + _p, view_func=_mk())
app.add_url_rule("/privacy-policy", "pp", lambda: redirect("/privacy", 301))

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
    return render_template("articles.html", items=load_articles(), heading="Movie Guides & Articles",
                           crumbs=[("Home", "/"), ("Articles", "/articles")])

@app.route("/articles/<slug>")
def article(slug):
    a = next((x for x in load_articles() if x["slug"] == slug), None) or abort(404)
    ld = {"@context": "https://schema.org", "@type": "Article", "headline": a["title"], "datePublished": a["date"] or None,
          "description": a["summary"], "author": {"@type": "Organization", "name": SITE_NAME}}
    return render_template("article.html", a=a, ld=[{k: v for k, v in ld.items() if v}],
                           crumbs=[("Home", "/"), ("Articles", "/articles"), (a["title"], "/articles/" + slug)])

# ---------------------------------------------------------------- SEO / ads / health
@app.route("/robots.txt")
def robots():
    return Response(f"User-agent: *\nAllow: /\nDisallow: /search\nDisallow: /admin\nSitemap: {base_url()}/sitemap.xml\n", mimetype="text/plain")

@app.route("/ads.txt")
def ads_txt():
    if not ADSENSE_CLIENT: abort(404)
    return Response(f"google.com, {ADSENSE_CLIENT.replace('ca-', '')}, DIRECT, f08c47fec0942fa0\n", mimetype="text/plain")

def _xml(body, extra_ns=""):
    return Response('<?xml version="1.0" encoding="UTF-8"?>' + body.replace("<urlset ", f'<urlset {extra_ns} ', 1) if extra_ns else
                    '<?xml version="1.0" encoding="UTF-8"?>' + body, mimetype="application/xml")

@app.route("/sitemap.xml")
def sitemap_index():
    b = base_url(); now = datetime.utcnow().date().isoformat()
    parts = "".join(f"<sitemap><loc>{b}/sitemap-{n}.xml</loc><lastmod>{now}</lastmod></sitemap>" for n in ("main", "movies", "series"))
    return _xml(f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{parts}</sitemapindex>')

@app.route("/sitemap-main.xml")
def sitemap_main():
    b = base_url()
    urls = [b + "/"] + [f"{b}/{s}" for s in CATS] + [f"{b}/{p}" for p in ("articles", "about", "contact", "privacy", "dmca")]
    items = "".join(f"<url><loc>{xesc(u)}</loc></url>" for u in urls)
    items += "".join(f"<url><loc>{b}/articles/{xesc(a['slug'])}</loc>" + (f"<lastmod>{a['date']}</lastmod>" if a["date"] else "") + "</url>" for a in load_articles())
    return _xml(f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</urlset>')

def _titles_sitemap(kind, prefix):
    b = base_url(); items = []
    for slug, upd, k in db.all_slugs():
        if (k or "movie") != kind: continue
        items.append(f"<url><loc>{b}{prefix}{xesc(slug)}</loc>" + (f"<lastmod>{upd.date().isoformat()}</lastmod>" if upd else "") + "</url>")
    return _xml('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(items[:45000]) + "</urlset>")

@app.route("/sitemap-movies.xml")
def sitemap_movies(): return _titles_sitemap("movie", "/movie/")

@app.route("/sitemap-series.xml")
def sitemap_series(): return _titles_sitemap("series", "/series/")

@app.route("/health")
def health():
    return {"ok": True, "schema_version": db.get_meta("schema_version"), "last_sync": db.get_meta("last_sync"),
            "status": db.get_meta("sync_status"), "last_error": db.get_meta("last_sync_error")}

@app.route("/admin/sync")
def admin_sync():
    if not ADMIN_KEY or not hmac.compare_digest(request.args.get("key", ""), ADMIN_KEY):
        abort(404)
    threading.Thread(target=sync.run_sync, daemon=True).start()
    return "Sync started. /health par status dekhein.", 200, {"Content-Type": "text/plain"}

@app.errorhandler(404)
def nf(e):
    return render_template("404.html"), 404

# ---------------------------------------------------------------- scheduler (DB lock se multi-instance safe)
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
