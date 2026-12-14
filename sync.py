"""Daily automatic catalog update. Sirf legal/open sources:
 - Internet Archive: public-domain / Creative Commons (non-NC) full movies -> stream + download
 - Wikidata (CC0) + Wikipedia summary (CC BY-SA): movie info for Hollywood/Bollywood/South/International
 - YouTube video IDs from Wikidata: official trailer/video embed (no download)
Koi piracy, koi scraping, koi TMDB (jab tak commercial license na ho)."""
import os, re, csv, html, time, logging, threading
from pathlib import Path
from urllib.parse import urlparse
from datetime import datetime, date
import requests
import db

log = logging.getLogger("cinevora.sync")
SITE_URL = os.environ.get("SITE_URL", "https://cinevora.com")
CONTACT = os.environ.get("CONTACT_EMAIL", "contact@cinevora.com")
YEARS_BACK = int(os.environ.get("YEARS_BACK", "3"))
MIN_SITELINKS = int(os.environ.get("MIN_SITELINKS", "4"))
WIKI_MAX_NEW = int(os.environ.get("WIKI_MAX_NEW", "200"))
ARCHIVE_MAX_NEW = int(os.environ.get("ARCHIVE_MAX_NEW", "60"))
MIN_RUNTIME = int(os.environ.get("MIN_RUNTIME", "40"))  # minutes; shorts skip

S = requests.Session()
S.headers["User-Agent"] = f"CineVoraBot/1.0 ({SITE_URL}; {CONTACT})"
_lock = threading.Lock()

def http_get(url, params=None, timeout=45, tries=3, headers=None):
    for i in range(tries):
        try:
            r = S.get(url, params=params, timeout=timeout, headers=headers)
            if r.status_code == 200:
                return r
            if r.status_code in (429, 500, 502, 503, 504):
                try: wait = min(int(r.headers.get("Retry-After", 0)), 60)
                except ValueError: wait = 0
                time.sleep(wait or 5 * (i + 1)); continue
            log.warning("HTTP %s for %s", r.status_code, url)
            return None
        except requests.RequestException as e:
            log.warning("request error %s: %s", url, e); time.sleep(3 * (i + 1))
    return None

def first(v):
    if isinstance(v, list): return v[0] if v else None
    return v

def clean_text(t, limit=1000):
    t = html.unescape(re.sub(r"<[^>]+>", " ", first(t) or ""))
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        t = (cut[:cut.rfind(". ") + 1] if ". " in cut else cut.rstrip()) or cut
    return t

SOUTH = ("tamil", "telugu", "malayalam", "kannada")
def classify(countries, langs):
    c, l = (countries or "").lower(), (langs or "").lower()
    if "india" in c:
        if any(x in l for x in SOUTH): return "south"
        if "pakistan" in c: return "pakistani"
        if "hindi" in l: return "bollywood"
        return "international"
    if "pakistan" in c: return "pakistani"
    if "united states" in c: return "hollywood"
    return "international"

# ---------------------------------------------------------------- Internet Archive
LIC_OK = re.compile(r"(publicdomain|creativecommons\.org|public domain)", re.I)
LIC_NC = re.compile(r"(by-nc|/nc)", re.I)   # NonCommercial = ads wali site par allowed nahi
def licence_ok(url):
    return bool(url) and bool(LIC_OK.search(url)) and not LIC_NC.search(url)

ARCHIVE_QUERIES = [
    "collection:feature_films AND mediatype:movies",
    "mediatype:movies AND licenseurl:*publicdomain*",
]

def archive_region(lang):
    l = (lang or "").lower()
    if "hindi" in l: return "bollywood"
    if any(x in l for x in SOUTH): return "south"
    if "english" in l or not l: return "hollywood"
    return "international"

def pick_mp4(files):
    mp4 = [f for f in files if f.get("name", "").lower().endswith(".mp4") and not f.get("private")]
    if not mp4: return None
    pref = [f for f in mp4 if (f.get("format") or "").lower() in ("h.264", "mpeg4", "h.264 hd")]
    return (pref or mp4)[0]

def sync_archive():
    added = seen = 0
    for q in ARCHIVE_QUERIES:
        for page in range(1, 6):
            if added >= ARCHIVE_MAX_NEW: return added
            params = [("q", q), ("sort[]", "downloads desc"), ("rows", 100), ("page", page), ("output", "json")]
            for f in ("identifier", "title", "year", "description", "language", "licenseurl", "downloads"):
                params.append(("fl[]", f))
            r = http_get("https://archive.org/advancedsearch.php", params=params)
            if not r: break
            try: docs = r.json()["response"]["docs"]
            except Exception: break
            if not docs: break
            for d in docs:
                ident = d.get("identifier")
                if not ident or added >= ARCHIVE_MAX_NEW: continue
                seen += 1
                if not licence_ok(first(d.get("licenseurl"))): continue
                if db.find("archive", ident): continue
                m = http_get(f"https://archive.org/metadata/{ident}")
                if not m: continue
                try: j = m.json()
                except Exception: continue
                md_ = j.get("metadata", {})
                if str(md_.get("access-restricted-item", "")).lower() == "true": continue
                lic = first(md_.get("licenseurl")) or first(d.get("licenseurl"))
                if not licence_ok(lic): continue
                f = pick_mp4(j.get("files", []))
                runtime = None
                try:
                    runtime = int(float(f.get("length")) / 60) if f and f.get("length") else None
                except Exception: pass
                if runtime is not None and runtime < MIN_RUNTIME: continue
                title = clean_text(md_.get("title") or d.get("title"), 200)
                if not title: continue
                ym = re.search(r"(1[89]\d\d|20\d\d)", str(first(md_.get("year") or md_.get("date") or d.get("year")) or ""))
                subj = md_.get("subject") or []
                if isinstance(subj, str): subj = re.split(r"[;,]", subj)
                subj = [s.strip() for s in subj if 2 < len(s.strip()) < 25][:3]
                lang = first(md_.get("language") or d.get("language")) or "English"
                desc = clean_text(md_.get("description") or d.get("description")) or \
                    "Full-length film from the Internet Archive's public-domain / open-license collection."
                dl = (f"https://archive.org/download/{ident}/{requests.utils.quote(f['name'])}"
                      if f else f"https://archive.org/details/{ident}")
                quality = f"{f['height']}p" if f and str(f.get("height", "")).isdigit() else "SD"
                try: pop = int(d.get("downloads") or 0)
                except Exception: pop = 0
                new = db.upsert(dict(
                        source="archive", source_id=ident, title=title, year=int(ym.group(1)) if ym else None,
                        overview=desc, poster_url=f"https://archive.org/services/img/{ident}",
                        genres=", ".join(subj) or "Classic", language=lang, country="",
                        region=archive_region(lang), quality=quality, runtime=runtime,
                        is_free=True, archive_id=ident, download_url=dl, license=lic,
                        popularity=pop, kind="movie", original_language=str(lang).split(",")[0].strip()))
                t = db.find("archive", ident)
                if t: db.add_source(db._archive_source(t["id"], ident, dl, quality, lang, lic))
                if new:
                    added += 1
                time.sleep(0.3)
    log.info("archive: added %s (seen %s)", added, seen)
    return added

# ---------------------------------------------------------------- Wikidata + Wikipedia
SPARQL = """
SELECT ?film ?filmLabel ?date ?article ?sl
  (SAMPLE(?img) AS ?image) (SAMPLE(?pst) AS ?poster) (SAMPLE(?yt) AS ?ytid) (SAMPLE(?dur) AS ?duration)
  (GROUP_CONCAT(DISTINCT ?dirL; separator=", ") AS ?directors)
  (GROUP_CONCAT(DISTINCT ?genreL; separator=", ") AS ?genres)
  (GROUP_CONCAT(DISTINCT ?langL; separator=", ") AS ?langs)
  (GROUP_CONCAT(DISTINCT ?countryL; separator=", ") AS ?countries)
WHERE {
  ?film wdt:P31 wd:Q11424; wdt:P577 ?date; wikibase:sitelinks ?sl.
  FILTER(?date >= "%(y)d-01-01T00:00:00Z"^^xsd:dateTime && ?date < "%(y1)d-01-01T00:00:00Z"^^xsd:dateTime)
  FILTER(?sl >= %(msl)d)
  %(extra)s
  ?article schema:about ?film; schema:isPartOf <https://en.wikipedia.org/>.
  ?film rdfs:label ?filmLabel. FILTER(LANG(?filmLabel) = "en")
  OPTIONAL { ?film wdt:P18 ?img }
  OPTIONAL { ?film wdt:P3383 ?pst }
  OPTIONAL { ?film wdt:P1651 ?yt }
  OPTIONAL { ?film wdt:P2047 ?dur }
  OPTIONAL { ?film wdt:P57 ?dr. ?dr rdfs:label ?dirL. FILTER(LANG(?dirL) = "en") }
  OPTIONAL { ?film wdt:P136 ?g. ?g rdfs:label ?genreL. FILTER(LANG(?genreL) = "en") }
  OPTIONAL { ?film wdt:P364 ?lg. ?lg rdfs:label ?langL. FILTER(LANG(?langL) = "en") }
  OPTIONAL { ?film wdt:P495 ?ct. ?ct rdfs:label ?countryL. FILTER(LANG(?countryL) = "en") }
}
GROUP BY ?film ?filmLabel ?date ?article ?sl
ORDER BY DESC(?sl) LIMIT 150
"""

def wiki_summary(article_url):
    title = article_url.rsplit("/", 1)[-1]
    r = http_get("https://en.wikipedia.org/api/rest_v1/page/summary/" + title, timeout=25, tries=2)
    if not r: return None
    try: return clean_text(r.json().get("extract"), 1000)
    except Exception: return None

def sync_wikidata():
    added = new_overviews = 0
    today = date.today()
    for y in range(today.year, today.year - YEARS_BACK - 1, -1):
        rows = []
        for msl, extra in ((MIN_SITELINKS, ""), (1, "?film wdt:P495 wd:Q843."), (1, "?film wdt:P495 wd:Q668; wdt:P364 ?xl. VALUES ?xl { wd:Q5885 wd:Q8097 wd:Q36236 wd:Q33673 }"), (1, "?film wdt:P495 wd:Q668; wdt:P364 wd:Q1568.")):  # Pakistan, South India, Hindi (kam sitelinks bhi chalenge)
            r = http_get("https://query.wikidata.org/sparql",
                         params={"query": SPARQL % dict(y=y, y1=y + 1, msl=msl, extra=extra), "format": "json"},
                         headers={"Accept": "application/sparql-results+json"}, timeout=90)
            if not r: continue
            try: rows += r.json()["results"]["bindings"]
            except Exception: continue
            time.sleep(1)
        done = set()
        for b in rows:
            v = lambda k: (b.get(k) or {}).get("value")
            qid = (v("film") or "").rsplit("/", 1)[-1]
            if not qid or qid in done: continue
            done.add(qid)
            rd = (v("date") or "")[:10]
            if rd and rd > today.isoformat(): continue   # abhi release nahi hui
            title = v("filmLabel")
            if not title or re.fullmatch(r"Q\d+", title): continue
            yt = v("ytid") if re.fullmatch(r"[\w-]{11}", v("ytid") or "") else None
            img = v("poster") or v("image")
            if img: img = img.replace("http://", "https://") + ("&" if "?" in img else "?") + "width=500"
            runtime = None
            try:
                mins = round(float(v("duration")) / 60) if v("duration") else None
                runtime = mins if mins and 0 < mins < 600 else None
            except Exception: pass
            overview = None
            if not db.has_overview("wikidata", qid) and new_overviews < WIKI_MAX_NEW:
                overview = wiki_summary(v("article")); new_overviews += 1; time.sleep(0.15)
            try: pop = int(v("sl") or 0)
            except Exception: pop = 0
            if db.upsert(dict(
                    source="wikidata", source_id=qid, title=title, year=int(rd[:4]) if rd else y,
                    release_date=rd, overview=overview, poster_url=img, genres=v("genres"),
                    language=v("langs"), country=v("countries"), kind="movie",
                    original_language=(v("langs") or "").split(",")[0].strip() or None, directors=(v("directors") or "")[:300],
                    region=classify(v("countries"), v("langs")), runtime=runtime,
                    is_free=False, trailer_yt=yt, wiki_url=v("article"), popularity=pop)):
                added += 1
        time.sleep(2)
    log.info("wikidata: added %s", added)
    return added


# ---------------------------------------------------------------- TV series (Wikidata)
SERIES_SPARQL = """
SELECT ?film ?filmLabel ?date ?article ?sl
  (SAMPLE(?img) AS ?image) (SAMPLE(?yt) AS ?ytid) (SAMPLE(?ns) AS ?nseasons) (SAMPLE(?ne) AS ?nepisodes)
  (MAX(?isweb) AS ?web)
  (GROUP_CONCAT(DISTINCT ?genreL; separator=", ") AS ?genres)
  (GROUP_CONCAT(DISTINCT ?langL; separator=", ") AS ?langs)
  (GROUP_CONCAT(DISTINCT ?countryL; separator=", ") AS ?countries)
WHERE {
  ?film wdt:P31 ?cls. VALUES ?cls { wd:Q5398426 wd:Q526877 }
  ?film (wdt:P580|wdt:P577) ?date; wikibase:sitelinks ?sl.
  BIND(IF(?cls = wd:Q526877, 1, 0) AS ?isweb)
  FILTER(?date >= "%(y)d-01-01T00:00:00Z"^^xsd:dateTime && ?date < "%(y1)d-01-01T00:00:00Z"^^xsd:dateTime)
  FILTER(?sl >= %(msl)d)
  %(extra)s
  ?article schema:about ?film; schema:isPartOf <https://en.wikipedia.org/>.
  ?film rdfs:label ?filmLabel. FILTER(LANG(?filmLabel) = "en")
  OPTIONAL { ?film wdt:P18 ?img }
  OPTIONAL { ?film wdt:P1651 ?yt }
  OPTIONAL { ?film wdt:P2437 ?ns }
  OPTIONAL { ?film wdt:P1113 ?ne }
  OPTIONAL { ?film wdt:P136 ?g. ?g rdfs:label ?genreL. FILTER(LANG(?genreL) = "en") }
  OPTIONAL { ?film wdt:P364 ?lg. ?lg rdfs:label ?langL. FILTER(LANG(?langL) = "en") }
  OPTIONAL { ?film wdt:P495 ?ct. ?ct rdfs:label ?countryL. FILTER(LANG(?countryL) = "en") }
}
GROUP BY ?film ?filmLabel ?date ?article ?sl
ORDER BY DESC(?sl) LIMIT 120
"""
SERIES_QUERIES = ((3, ""), (1, "?film wdt:P495 wd:Q843."), (1, "?film wdt:P495 wd:Q43."), (2, "?film wdt:P495 wd:Q668."))

def _int(x):
    try: return int(float(x))
    except Exception: return None

def sync_series():
    added = new_overviews = 0
    today = date.today()
    for y in range(today.year, today.year - YEARS_BACK - 1, -1):
        rows = []
        for msl, extra in SERIES_QUERIES:
            r = http_get("https://query.wikidata.org/sparql",
                         params={"query": SERIES_SPARQL % dict(y=y, y1=y + 1, msl=msl, extra=extra), "format": "json"},
                         headers={"Accept": "application/sparql-results+json"}, timeout=90)
            if not r: continue
            try: rows += r.json()["results"]["bindings"]
            except Exception: continue
            time.sleep(1)
        done = set()
        for b in rows:
            v = lambda k: (b.get(k) or {}).get("value")
            qid = (v("film") or "").rsplit("/", 1)[-1]
            if not qid or qid in done: continue
            done.add(qid)
            title = v("filmLabel")
            if not title or re.fullmatch(r"Q\d+", title): continue
            rd = (v("date") or "")[:10]
            if rd and rd > today.isoformat(): continue
            img = v("image")
            if img: img = img.replace("http://", "https://") + ("&" if "?" in img else "?") + "width=500"
            yt = v("ytid") if re.fullmatch(r"[\w-]{11}", v("ytid") or "") else None
            overview = None
            if not db.has_overview("wikidata", qid) and new_overviews < WIKI_MAX_NEW:
                overview = wiki_summary(v("article")); new_overviews += 1; time.sleep(0.15)
            if db.upsert(dict(
                    source="wikidata", source_id=qid, title=title, kind="series", year=int(rd[:4]) if rd else y,
                    release_date=rd, overview=overview, poster_url=img, genres=v("genres"), language=v("langs"),
                    original_language=(v("langs") or "").split(",")[0].strip() or None, country=v("countries"),
                    region=classify(v("countries"), v("langs")), is_free=False, trailer_yt=yt, wiki_url=v("article"),
                    popularity=_int(v("sl")) or 0, is_web=(v("web") == "1"),
                    season_count=_int(v("nseasons")), episode_count=_int(v("nepisodes")))):
                added += 1
        time.sleep(2)
    log.info("series: added %s", added)
    return added

# ---------------------------------------------------------------- cast (Wikidata) - lazy, thora thora
CAST_SPARQL = """
SELECT ?pL ?cL WHERE {
  wd:%s p:P161 ?st. ?st ps:P161 ?p. ?p rdfs:label ?pL. FILTER(LANG(?pL) = "en")
  OPTIONAL { ?st pq:P453 ?c. ?c rdfs:label ?cL. FILTER(LANG(?cL) = "en") }
} LIMIT 12
"""
CREDITS_MAX = int(os.environ.get("CREDITS_MAX", "40"))

def fill_credits():
    done = 0
    for mid, qid in db.credit_candidates(CREDITS_MAX):
        if done >= CREDITS_MAX: break
        if not re.fullmatch(r"Q\d+", qid or "") or db.get_meta(f"cr{mid}"): continue
        r = http_get("https://query.wikidata.org/sparql", params={"query": CAST_SPARQL % qid, "format": "json"},
                     headers={"Accept": "application/sparql-results+json"}, timeout=40, tries=2)
        done += 1
        if not r: continue
        db.set_meta(f"cr{mid}", "1")
        try: res = r.json()["results"]["bindings"]
        except Exception: continue
        rows, seen = [], set()
        t = db.get_movie_by_id(mid)
        for d in (t.get("directors") or "").split(","):
            if d.strip(): rows.append((d.strip(), "director", None))
        for b in res:
            n = (b.get("pL") or {}).get("value")
            if n and n not in seen:
                seen.add(n); rows.append((n, "cast", (b.get("cL") or {}).get("value")))
        if rows: db.set_credits(mid, rows)
        time.sleep(0.5)
    return done

# ---------------------------------------------------------------- authorized sources (content/sources.csv)
EMBED_HOSTS = {"youtube": ("www.youtube.com", "www.youtube-nocookie.com", "youtube.com"),
               "archive_embed": ("archive.org", "www.archive.org")}
YT_HOSTS = ("www.youtube.com", "youtube.com", "m.youtube.com", "www.youtube-nocookie.com", "youtu.be")
YT_ID = re.compile(r"(?:embed/|v=|youtu\.be/)([\w-]{11})")

def _truthy(x): return str(x or "").strip().lower() in ("1", "true", "yes", "y")

def import_sources_csv():
    """Sirf wo sources jin ko aap ne CSV mein 'verified' + embed_allowed likha ho, tab hi player mein chalte hain."""
    path = Path(__file__).parent / "content" / "sources.csv"
    if not path.exists(): return 0
    n = 0
    with open(path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(l for l in fh if not l.lstrip().startswith("#")):
            slug = (row.get("slug") or "").strip()
            if not slug: continue
            t = db.get_movie(slug)
            if not t: log.warning("sources.csv: title not found: %s", slug); continue
            stype = (row.get("type") or "").strip().lower()
            url = (row.get("url") or "").strip()
            if stype == "youtube":
                if url.startswith("http") and (urlparse(url).hostname or "") not in YT_HOSTS:
                    log.warning("sources.csv: youtube host not allowed for %s: %s", slug, url); continue
                m = YT_ID.search(url) or re.fullmatch(r"([\w-]{11})", url)
                if not m: log.warning("sources.csv: bad youtube url for %s", slug); continue
                url = f"https://www.youtube-nocookie.com/embed/{m.group(1)}"
            host = urlparse(url).hostname or ""
            if stype in EMBED_HOSTS and host not in EMBED_HOSTS[stype]:
                log.warning("sources.csv: host not allowed for %s: %s", slug, host); continue
            ep_id = None
            ep = (row.get("episode") or "").strip().upper()
            if ep:
                m = re.fullmatch(r"S(\d+)E(\d+)", ep)
                if not m: continue
                sn, en = int(m.group(1)), int(m.group(2))
                sid = db.upsert_season(t["id"], sn)
                ep_id = db.upsert_episode(t["id"], sid, sn, en, name=(row.get("episode_name") or "").strip() or None)
            exp = None
            if (row.get("expires") or "").strip():
                try: exp = datetime.strptime(row["expires"].strip(), "%Y-%m-%d")
                except ValueError: pass
            status = (row.get("auth_status") or "pending").strip().lower()
            lang = (row.get("language") or "").strip() or None
            ok = db.add_source(dict(
                title_id=t["id"], episode_id=ep_id, provider=(row.get("provider") or "Unknown").strip()[:80],
                source_type=stype, embed_url=url, language=lang,
                subtitles_url=(row.get("subtitles_url") or "").strip() or None,
                subtitle_lang=(row.get("subtitle_lang") or "").strip() or None,
                quality=(row.get("quality") or "").strip() or None, countries=(row.get("countries") or "").strip() or None,
                auth_status=status if status in ("pending", "verified", "revoked") else "pending",
                embed_allowed=_truthy(row.get("embed_allowed")), expires_at=exp,
                note=(row.get("note") or "").strip()[:300] or None))
            n += 1
            if status == "verified" and _truthy(row.get("embed_allowed")) and lang and \
               lang.lower() != (t.get("original_language") or "").lower():
                db.add_audio_language(t["id"], lang)
    log.info("sources.csv: processed %s rows", n)
    return n

YT_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
TRAILER_MAX = int(os.environ.get("TRAILER_MAX", "60"))   # 1 search = 100 quota; free quota 10,000/din

def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", html.unescape(s or "").lower()).strip()

def sync_trailers():
    """YouTube Data API se official trailer dhoondta hai (sirf embed ke liye). Key na ho to skip."""
    if not YT_KEY: return 0
    tried = found = fails = 0
    for mid, title, year in db.trailer_candidates(TRAILER_MAX):
        if tried >= TRAILER_MAX or fails >= 3: break
        if db.get_meta(f"tt{mid}"): continue
        r = http_get("https://www.googleapis.com/youtube/v3/search", timeout=25, tries=1, params={
            "part": "snippet", "q": f"{title} {year or ''} official trailer", "type": "video",
            "videoEmbeddable": "true", "maxResults": 5, "key": YT_KEY})
        tried += 1
        if not r: fails += 1; continue
        db.set_meta(f"tt{mid}", "1")
        try: items = r.json().get("items", [])
        except Exception: continue
        for it in items:
            vt = _norm(it["snippet"]["title"])
            if "trailer" in vt and _norm(title) in vt:
                db.set_trailer(mid, it["id"]["videoId"]); found += 1; break
        time.sleep(0.2)
    log.info("trailers: found %s of %s", found, tried)
    return found

def run_sync():
    h = db.acquire_lock("sync")
    if not h:
        return "already running"
    try:
        db.set_meta("sync_status", "running")
        res, errs = {}, []
        for name, fn in (("wikidata", sync_wikidata), ("series", sync_series), ("archive", sync_archive),
                         ("credits", fill_credits), ("sources", import_sources_csv), ("trailers", sync_trailers)):
            try: res[name] = fn()
            except Exception as e:
                log.exception("%s sync failed", name); errs.append(f"{name}: {e}"[:120]); res[name] = 0
        db.set_meta("last_sync", datetime.utcnow().isoformat())
        db.set_meta("last_sync_error", "; ".join(errs))
        status = "done: " + ", ".join(f"+{v} {k}" for k, v in res.items()) + (f" | errors: {len(errs)}" if errs else "")
        db.set_meta("sync_status", status)
        return status
    finally:
        db.release_lock(h)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db.init_db()
    print(run_sync())
