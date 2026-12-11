"""Daily automatic catalog update. Sirf legal/open sources:
 - Internet Archive: public-domain / Creative Commons (non-NC) full movies -> stream + download
 - Wikidata (CC0) + Wikipedia summary (CC BY-SA): movie info for Hollywood/Bollywood/South/International
 - YouTube video IDs from Wikidata: official trailer/video embed (no download)
Koi piracy, koi scraping, koi TMDB (jab tak commercial license na ho)."""
import os, re, html, time, logging, threading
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
                time.sleep(5 * (i + 1)); continue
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
                if db.upsert(dict(
                        source="archive", source_id=ident, title=title, year=int(ym.group(1)) if ym else None,
                        overview=desc, poster_url=f"https://archive.org/services/img/{ident}",
                        genres=", ".join(subj) or "Classic", language=lang, country="",
                        region=archive_region(lang), quality=quality, runtime=runtime,
                        is_free=True, archive_id=ident, download_url=dl, license=lic,
                        popularity=pop)):
                    added += 1
                time.sleep(0.3)
    log.info("archive: added %s (seen %s)", added, seen)
    return added

# ---------------------------------------------------------------- Wikidata + Wikipedia
SPARQL = """
SELECT ?film ?filmLabel ?date ?article ?sl
  (SAMPLE(?img) AS ?image) (SAMPLE(?pst) AS ?poster) (SAMPLE(?yt) AS ?ytid) (SAMPLE(?dur) AS ?duration)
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
                    language=v("langs"), country=v("countries"),
                    region=classify(v("countries"), v("langs")), runtime=runtime,
                    is_free=False, trailer_yt=yt, wiki_url=v("article"), popularity=pop)):
                added += 1
        time.sleep(2)
    log.info("wikidata: added %s", added)
    return added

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
    if not _lock.acquire(blocking=False):
        return "already running"
    try:
        db.set_meta("sync_status", "running")
        a = w = 0
        try: w = sync_wikidata()
        except Exception: log.exception("wikidata sync failed")
        try: a = sync_archive()
        except Exception: log.exception("archive sync failed")
        t = 0
        try: t = sync_trailers()
        except Exception: log.exception("trailer sync failed")
        db.set_meta("last_sync", datetime.utcnow().isoformat())
        db.set_meta("sync_status", f"done: +{w} wikidata, +{a} archive, +{t} trailers")
        return f"done: +{w} wikidata, +{a} archive, +{t} trailers"
    finally:
        _lock.release()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db.init_db()
    print(run_sync())
