import os, re, hashlib, logging, time
from datetime import datetime
from sqlalchemy import (create_engine, MetaData, Table, Column, Integer, String, Text, Boolean, Float,
                        DateTime, ForeignKey, UniqueConstraint, select, insert, update, delete,
                        func, desc, and_, or_, not_, text, inspect)

log = logging.getLogger("cinevora.db")
SCHEMA_VERSION = 2

def _url():
    u = os.environ.get("DATABASE_URL", "sqlite:///cinevora.db")
    if u.startswith("postgres://"):
        u = u.replace("postgres://", "postgresql://", 1)
    return u

engine = create_engine(_url(), pool_pre_ping=True, pool_recycle=300)
IS_PG = engine.dialect.name == "postgresql"
md = MetaData()

# ------------------------------------------------------------------ tables
movies = Table(   # movies AND series (kind = 'movie' | 'series'); naam purana rakha taake data na toote
    "movies", md,
    Column("id", Integer, primary_key=True),
    Column("slug", String(220), unique=True, index=True, nullable=False),
    Column("title", String(300), nullable=False),
    Column("year", Integer, index=True),
    Column("release_date", String(10)),
    Column("overview", Text),
    Column("poster_url", Text),
    Column("genres", String(300)),
    Column("language", String(200)),
    Column("country", String(250)),
    Column("region", String(20), index=True),
    Column("quality", String(40)),
    Column("runtime", Integer),
    Column("source", String(20), index=True),
    Column("source_id", String(150), index=True),
    Column("is_free", Boolean, default=False, index=True),
    Column("archive_id", String(250)),
    Column("download_url", Text),
    Column("license", String(300)),
    Column("trailer_yt", String(20)),
    Column("wiki_url", Text),
    Column("popularity", Integer, default=0, index=True),
    Column("created_at", DateTime, default=datetime.utcnow),
    Column("updated_at", DateTime, default=datetime.utcnow),
    # ---- v2 columns
    Column("kind", String(10), default="movie"),
    Column("original_language", String(100)),
    Column("audio_languages", String(300)),     # sirf verified source se bharta hai (Hindi Dubbed ke liye)
    Column("backdrop_url", Text),
    Column("rating", Float),
    Column("vote_count", Integer),
    Column("tmdb_id", Integer),
    Column("directors", String(300)),
    Column("is_web", Boolean, default=False),
    Column("season_count", Integer),
    Column("episode_count", Integer),
    UniqueConstraint("source", "source_id", name="uq_source"),
)
meta = Table("meta", md, Column("k", String(60), primary_key=True), Column("v", Text))

seasons = Table(
    "seasons", md,
    Column("id", Integer, primary_key=True),
    Column("title_id", Integer, ForeignKey("movies.id", ondelete="CASCADE"), index=True, nullable=False),
    Column("season_number", Integer, nullable=False),
    Column("name", String(200)), Column("overview", Text), Column("air_date", String(10)),
    Column("poster_url", Text),
    UniqueConstraint("title_id", "season_number", name="uq_season"),
)
episodes = Table(
    "episodes", md,
    Column("id", Integer, primary_key=True),
    Column("title_id", Integer, ForeignKey("movies.id", ondelete="CASCADE"), index=True, nullable=False),
    Column("season_id", Integer, ForeignKey("seasons.id", ondelete="CASCADE"), index=True, nullable=False),
    Column("season_number", Integer, nullable=False),
    Column("episode_number", Integer, nullable=False),
    Column("name", String(300)), Column("overview", Text), Column("air_date", String(10)),
    Column("runtime", Integer), Column("still_url", Text),
    UniqueConstraint("season_id", "episode_number", name="uq_episode"),
)
sources = Table(   # authorized playback sources
    "sources", md,
    Column("id", Integer, primary_key=True),
    Column("title_id", Integer, ForeignKey("movies.id", ondelete="CASCADE"), index=True, nullable=False),
    Column("episode_id", Integer, ForeignKey("episodes.id", ondelete="CASCADE"), index=True),
    Column("provider", String(80), nullable=False),
    Column("source_type", String(20), nullable=False),   # mp4 | hls | dash | youtube | archive_embed | external
    Column("embed_url", Text, nullable=False),
    Column("language", String(60)),
    Column("subtitles_url", Text), Column("subtitle_lang", String(20)),
    Column("quality", String(40)),
    Column("countries", String(200)),                    # khali = har mulk
    Column("auth_status", String(20), default="pending"),  # pending | verified | revoked
    Column("embed_allowed", Boolean, default=False),
    Column("expires_at", DateTime),
    Column("note", String(300)),
    Column("created_at", DateTime, default=datetime.utcnow),
)
credits = Table(
    "credits", md,
    Column("id", Integer, primary_key=True),
    Column("title_id", Integer, ForeignKey("movies.id", ondelete="CASCADE"), index=True, nullable=False),
    Column("name", String(200), nullable=False),
    Column("role", String(20), nullable=False),          # cast | director
    Column("character", String(200)), Column("sort", Integer, default=0),
)

# ------------------------------------------------------------------ meta, locks
def get_meta(k):
    with engine.connect() as c:
        r = c.execute(select(meta.c.v).where(meta.c.k == k)).first()
    return r[0] if r else None

def set_meta(k, v):
    with engine.begin() as c:
        if c.execute(select(meta.c.k).where(meta.c.k == k)).first():
            c.execute(update(meta).where(meta.c.k == k).values(v=str(v)))
        else:
            c.execute(insert(meta).values(k=k, v=str(v)))

def acquire_lock(name, ttl=10800):
    """Multi-instance safe lock. PostgreSQL: advisory lock; SQLite: meta row with expiry. None = kisi aur ke paas hai."""
    key = int(hashlib.sha1(name.encode()).hexdigest()[:8], 16)
    if IS_PG:
        conn = engine.connect()
        if conn.execute(text("select pg_try_advisory_lock(:k)"), {"k": key}).scalar():
            return ("pg", conn, key)
        conn.close(); return None
    v = get_meta("lock:" + name)
    if v and time.time() - float(v) < ttl: return None
    set_meta("lock:" + name, time.time()); return ("meta", None, name)

def release_lock(h):
    if not h: return
    kind, conn, key = h
    try:
        if kind == "pg":
            conn.execute(text("select pg_advisory_unlock(:k)"), {"k": key}); conn.close()
        else:
            set_meta("lock:" + key, 0)
    except Exception:
        log.exception("lock release failed")

# ------------------------------------------------------------------ init + migrations
def init_db():
    md.create_all(engine)          # naye tables / bilkul naya DB
    migrate()

def migrate():
    """Safe, repeatable migration. Purana data kabhi delete nahi hota; sirf columns/tables jorte hain."""
    ver = int(get_meta("schema_version") or 1)
    if ver >= SCHEMA_VERSION:
        return
    have = {c["name"] for c in inspect(engine).get_columns("movies")}
    with engine.begin() as c:
        for col in movies.columns:
            if col.name not in have:
                c.execute(text(f'ALTER TABLE movies ADD COLUMN {col.name} {col.type.compile(engine.dialect)}'))
                log.info("migration: added movies.%s", col.name)
        for name, cols in (("ix_movies_kind", "kind"), ("ix_movies_orig_lang", "original_language"),
                           ("ix_movies_is_web", "is_web")):
            c.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON movies ({cols})"))
        c.execute(update(movies).where(movies.c.kind.is_(None)).values(kind="movie"))
        c.execute(update(movies).where(movies.c.is_web.is_(None)).values(is_web=False))
        # original_language: Wikidata ki 'language' field original language thi
        rows = c.execute(select(movies.c.id, movies.c.language).where(and_(
            movies.c.source == "wikidata", movies.c.original_language.is_(None),
            movies.c.language.isnot(None)))).fetchall()
        for rid, lang in rows:
            first = (lang or "").split(",")[0].strip()
            if first:
                c.execute(update(movies).where(movies.c.id == rid).values(original_language=first))
        # purani Internet Archive movies ke liye sources rows
        arch = c.execute(select(movies.c.id, movies.c.archive_id, movies.c.download_url, movies.c.quality,
                                movies.c.language, movies.c.license).where(
            and_(movies.c.is_free.is_(True), movies.c.archive_id.isnot(None)))).fetchall()
        for mid, aid, dl, q, lang, lic in arch:
            if not c.execute(select(sources.c.id).where(and_(sources.c.title_id == mid,
                                                             sources.c.provider == "Internet Archive"))).first():
                c.execute(insert(sources).values(**_archive_source(mid, aid, dl, q, lang, lic)))
    set_meta("schema_version", SCHEMA_VERSION)
    log.info("migration complete: schema_version=%s", SCHEMA_VERSION)

def _archive_source(mid, aid, dl, quality, lang, lic):
    is_mp4 = bool(dl and dl.lower().endswith(".mp4"))
    return dict(title_id=mid, provider="Internet Archive", source_type="mp4" if is_mp4 else "archive_embed",
                embed_url=dl if is_mp4 else f"https://archive.org/embed/{aid}", language=lang, quality=quality,
                auth_status="verified", embed_allowed=True,
                note=f"Public domain / open license: {lic or ''}"[:300], created_at=datetime.utcnow())

# ------------------------------------------------------------------ titles
def slugify(s):
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s[:120] or "title"

def find(source, source_id):
    with engine.connect() as c:
        r = c.execute(select(movies).where(and_(movies.c.source == source,
                                                movies.c.source_id == source_id))).first()
    return dict(r._mapping) if r else None

def upsert(d):
    """Empty values purana data overwrite nahi karte. True = naya record bana."""
    now = datetime.utcnow()
    clean = {k: v for k, v in d.items() if v not in (None, "") and k in movies.c}
    with engine.begin() as c:
        row = c.execute(select(movies.c.id).where(and_(movies.c.source == d["source"],
                                                       movies.c.source_id == d["source_id"]))).first()
        if row:
            clean.pop("slug", None); clean["updated_at"] = now
            c.execute(update(movies).where(movies.c.id == row[0]).values(**clean))
            return False
        base = slugify(f"{d['title']}-{d.get('year') or ''}")
        slug = base
        if c.execute(select(movies.c.id).where(movies.c.slug == slug)).first():
            slug = f"{base}-{hashlib.sha1(d['source_id'].encode()).hexdigest()[:6]}"
        clean.setdefault("kind", "movie")
        clean.update(slug=slug, created_at=now, updated_at=now)
        c.execute(insert(movies).values(**clean))
        return True

VISIBLE = and_(movies.c.overview.isnot(None), movies.c.overview != "")

def _row(r):
    x = dict(r._mapping)
    yt = x.get("trailer_yt")
    x["image"] = x.get("poster_url") or (f"https://i.ytimg.com/vi/{yt}/maxresdefault.jpg" if yt else None)
    x["kind"] = x.get("kind") or "movie"
    return x

def _like(col, v): return col.ilike(f"%{v}%")

def _conds(kind=None, region=None, free=None, source=None, min_year=None, max_year=None, year=None,
           genre=None, language=None, country=None, exclude_country=None, audio=None, dubbed=None,
           web=None, q=None, exclude_id=None):
    cond = [VISIBLE]
    if kind: cond.append(movies.c.kind == kind)
    if region: cond.append(movies.c.region == region)
    if free is not None: cond.append(movies.c.is_free == free)
    if source: cond.append(movies.c.source == source)
    if min_year: cond.append(movies.c.year >= min_year)
    if max_year: cond.append(movies.c.year <= max_year)
    if year: cond.append(movies.c.year == year)
    if genre: cond.append(_like(movies.c.genres, genre))
    if language: cond.append(or_(_like(movies.c.original_language, language), _like(movies.c.language, language)))
    if country: cond.append(_like(movies.c.country, country))
    for ec in (exclude_country or []):
        cond.append(or_(movies.c.country.is_(None), not_(_like(movies.c.country, ec))))
    if audio: cond.append(_like(movies.c.audio_languages, audio))
    if dubbed:   # Hindi dubbed = verified source mein Hindi audio, lekin original language Hindi nahi
        cond += [_like(movies.c.audio_languages, dubbed),
                 or_(movies.c.original_language.is_(None), not_(_like(movies.c.original_language, dubbed)))]
    if web is not None: cond.append(movies.c.is_web == web)
    if exclude_id: cond.append(movies.c.id != exclude_id)
    if q:
        like = f"%{q}%"
        cond.append(or_(movies.c.title.ilike(like), movies.c.genres.ilike(like), movies.c.language.ilike(like),
                        movies.c.country.ilike(like), movies.c.directors.ilike(like)))
    return and_(*cond)

def list_titles(order="latest", page=1, per=24, **f):
    where = _conds(**f)
    if order == "trending":
        ob = [desc(movies.c.popularity), desc(func.coalesce(movies.c.year, 0))]
    elif order == "added":
        ob = [desc(movies.c.created_at)]
    elif order == "oldest":
        ob = [func.coalesce(movies.c.year, 9999), desc(movies.c.popularity)]
    elif order == "title":
        ob = [movies.c.title]
    else:
        ob = [desc(func.coalesce(movies.c.year, 0)), desc(func.coalesce(movies.c.release_date, "")), desc(movies.c.popularity)]
    with engine.connect() as c:
        total = c.execute(select(func.count()).select_from(movies).where(where)).scalar() or 0
        rows = c.execute(select(movies).where(where).order_by(*ob)
                         .limit(per).offset((max(page, 1) - 1) * per)).fetchall()
    return [_row(r) for r in rows], total

list_movies = list_titles   # purana naam

def count_titles(**f):
    with engine.connect() as c:
        return c.execute(select(func.count()).select_from(movies).where(_conds(**f))).scalar() or 0

def get_movie_by_id(mid):
    with engine.connect() as c:
        r = c.execute(select(movies).where(movies.c.id == mid)).first()
    return _row(r) if r else None

def get_movie(slug):
    with engine.connect() as c:
        r = c.execute(select(movies).where(movies.c.slug == slug)).first()
    return _row(r) if r else None

def all_slugs():
    with engine.connect() as c:
        return c.execute(select(movies.c.slug, movies.c.updated_at, movies.c.kind).where(VISIBLE)).fetchall()

def has_overview(source, source_id):
    m = find(source, source_id)
    return bool(m and m.get("overview"))

def facets():
    """Filter dropdowns ke liye: genres, languages, countries, years (DB mein jo maujood hai)."""
    with engine.connect() as c:
        rows = c.execute(select(movies.c.genres, movies.c.original_language, movies.c.language,
                                movies.c.country, movies.c.year).where(VISIBLE).limit(20000)).fetchall()
    g, l, co, y = {}, {}, {}, set()
    for genres, ol, lang, country, year in rows:
        for t in (genres or "").split(","):
            t = t.strip()
            if t and t != "Classic": g[t] = g.get(t, 0) + 1
        for t in ((ol or (lang or "").split(",")[0]),):
            t = (t or "").strip()
            if t: l[t] = l.get(t, 0) + 1
        for t in (country or "").split(","):
            t = t.strip()
            if t: co[t] = co.get(t, 0) + 1
        if year: y.add(year)
    top = lambda d, n: [k for k, _ in sorted(d.items(), key=lambda kv: -kv[1])[:n]]
    return dict(genres=sorted(top(g, 30)), languages=sorted(top(l, 30)), countries=sorted(top(co, 30)),
                years=sorted(y, reverse=True)[:40])

def trailer_candidates(limit):
    with engine.connect() as c:
        return c.execute(select(movies.c.id, movies.c.title, movies.c.year).where(and_(
            VISIBLE, movies.c.source == "wikidata",
            or_(movies.c.trailer_yt.is_(None), movies.c.trailer_yt == ""))
        ).order_by(desc(movies.c.popularity)).limit(limit * 8)).fetchall()

def set_trailer(mid, vid):
    with engine.begin() as c:
        c.execute(update(movies).where(movies.c.id == mid).values(trailer_yt=vid))

def credit_candidates(limit):
    with engine.connect() as c:
        have = select(credits.c.title_id).distinct()
        return c.execute(select(movies.c.id, movies.c.source_id).where(and_(
            VISIBLE, movies.c.source == "wikidata", movies.c.id.notin_(have)))
            .order_by(desc(movies.c.popularity)).limit(limit * 4)).fetchall()

# ------------------------------------------------------------------ credits, seasons, episodes
def set_credits(title_id, rows):
    with engine.begin() as c:
        c.execute(delete(credits).where(credits.c.title_id == title_id))
        for i, (name, role, char) in enumerate(rows):
            c.execute(insert(credits).values(title_id=title_id, name=name, role=role, character=char, sort=i))

def credits_for(title_id):
    with engine.connect() as c:
        rows = c.execute(select(credits).where(credits.c.title_id == title_id).order_by(credits.c.sort)).fetchall()
    return [dict(r._mapping) for r in rows]

def upsert_season(title_id, number, **f):
    with engine.begin() as c:
        r = c.execute(select(seasons.c.id).where(and_(seasons.c.title_id == title_id,
                                                      seasons.c.season_number == number))).first()
        vals = {k: v for k, v in f.items() if v not in (None, "")}
        if r:
            if vals: c.execute(update(seasons).where(seasons.c.id == r[0]).values(**vals))
            return r[0]
        return c.execute(insert(seasons).values(title_id=title_id, season_number=number, **vals)).inserted_primary_key[0]

def upsert_episode(title_id, season_id, season_number, number, **f):
    with engine.begin() as c:
        r = c.execute(select(episodes.c.id).where(and_(episodes.c.season_id == season_id,
                                                       episodes.c.episode_number == number))).first()
        vals = {k: v for k, v in f.items() if v not in (None, "")}
        if r:
            if vals: c.execute(update(episodes).where(episodes.c.id == r[0]).values(**vals))
            return r[0]
        return c.execute(insert(episodes).values(title_id=title_id, season_id=season_id,
                         season_number=season_number, episode_number=number, **vals)).inserted_primary_key[0]

def seasons_with_episodes(title_id):
    with engine.connect() as c:
        ss = c.execute(select(seasons).where(seasons.c.title_id == title_id).order_by(seasons.c.season_number)).fetchall()
        ee = c.execute(select(episodes).where(episodes.c.title_id == title_id)
                       .order_by(episodes.c.season_number, episodes.c.episode_number)).fetchall()
    out = []
    for s in ss:
        s = dict(s._mapping)
        s["episodes"] = [dict(e._mapping) for e in ee if e.season_id == s["id"]]
        out.append(s)
    return out

def get_episode(title_id, season_number, episode_number):
    with engine.connect() as c:
        r = c.execute(select(episodes).where(and_(episodes.c.title_id == title_id,
                      episodes.c.season_number == season_number, episodes.c.episode_number == episode_number))).first()
    return dict(r._mapping) if r else None

# ------------------------------------------------------------------ sources
ALLOWED_TYPES = ("mp4", "hls", "dash", "youtube", "archive_embed", "external")

def add_source(d):
    """Sirf title_id+episode_id+embed_url par unique. True = naya."""
    if d.get("source_type") not in ALLOWED_TYPES or not str(d.get("embed_url", "")).startswith("https://"):
        return False
    with engine.begin() as c:
        cond = [sources.c.title_id == d["title_id"], sources.c.embed_url == d["embed_url"]]
        cond.append(sources.c.episode_id == d["episode_id"] if d.get("episode_id") else sources.c.episode_id.is_(None))
        r = c.execute(select(sources.c.id).where(and_(*cond))).first()
        vals = {k: v for k, v in d.items() if k in sources.c and k != "id"}
        if r:
            c.execute(update(sources).where(sources.c.id == r[0]).values(**vals)); return False
        c.execute(insert(sources).values(**vals)); return True

def sources_for(title_id, episode_id=None):
    cond = [sources.c.title_id == title_id]
    cond.append(sources.c.episode_id == episode_id if episode_id else sources.c.episode_id.is_(None))
    with engine.connect() as c:
        rows = c.execute(select(sources).where(and_(*cond)).order_by(sources.c.id)).fetchall()
    return [dict(r._mapping) for r in rows]

def classify_sources(rows, country=None):
    """-> (playable, official_links). Playable = verified + embed_allowed + expiry nahi guzri + mulk allowed."""
    now = datetime.utcnow(); playable, official = [], []
    for s in rows:
        if s["auth_status"] != "verified": continue
        if s.get("expires_at") and s["expires_at"] < now: continue
        if s.get("countries") and (not country or country.upper() not in s["countries"].upper()): continue  # mulk pata na ho to restricted source nahi chalta
        if s["embed_allowed"] and s["source_type"] != "external": playable.append(s)
        elif s["source_type"] == "external" or not s["embed_allowed"]: official.append(s)
    return playable, official

def playable_episode_ids(title_id, country=None):
    with engine.connect() as c:
        rows = c.execute(select(sources).where(and_(sources.c.title_id == title_id, sources.c.episode_id.isnot(None)))).fetchall()
    rows = [dict(r._mapping) for r in rows]
    ok, _ = classify_sources(rows, country)
    return {s["episode_id"] for s in ok}

def add_audio_language(title_id, language):
    if not language: return
    with engine.begin() as c:
        cur = c.execute(select(movies.c.audio_languages).where(movies.c.id == title_id)).scalar() or ""
        langs = [x.strip() for x in cur.split(",") if x.strip()]
        if language not in langs:
            langs.append(language)
            c.execute(update(movies).where(movies.c.id == title_id).values(audio_languages=", ".join(langs)))
