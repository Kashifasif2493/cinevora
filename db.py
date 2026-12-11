import os, re, hashlib
from datetime import datetime
from sqlalchemy import (create_engine, MetaData, Table, Column, Integer, String, Text,
                        Boolean, DateTime, UniqueConstraint, select, insert, update,
                        func, desc, and_, or_)

def _url():
    u = os.environ.get("DATABASE_URL", "sqlite:///cinevora.db")
    if u.startswith("postgres://"):
        u = u.replace("postgres://", "postgresql://", 1)
    return u

engine = create_engine(_url(), pool_pre_ping=True, pool_recycle=300)
md = MetaData()

movies = Table(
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
    UniqueConstraint("source", "source_id", name="uq_source"),
)
meta = Table("meta", md, Column("k", String(60), primary_key=True), Column("v", Text))

def init_db():
    md.create_all(engine)

def slugify(s):
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s[:120] or "movie"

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

def find(source, source_id):
    with engine.connect() as c:
        r = c.execute(select(movies).where(and_(movies.c.source == source,
                                                movies.c.source_id == source_id))).first()
    return dict(r._mapping) if r else None

def upsert(d):
    """d: dict of movie fields incl. source, source_id, title. Empty values never overwrite old data."""
    now = datetime.utcnow()
    clean = {k: v for k, v in d.items() if v not in (None, "")}
    with engine.begin() as c:
        row = c.execute(select(movies.c.id).where(and_(movies.c.source == d["source"],
                                                       movies.c.source_id == d["source_id"]))).first()
        if row:
            clean.pop("slug", None)
            clean["updated_at"] = now
            c.execute(update(movies).where(movies.c.id == row[0]).values(**clean))
            return False
        base = slugify(f"{d['title']}-{d.get('year') or ''}")
        slug = base
        if c.execute(select(movies.c.id).where(movies.c.slug == slug)).first():
            slug = f"{base}-{hashlib.sha1(d['source_id'].encode()).hexdigest()[:6]}"
        clean.update(slug=slug, created_at=now, updated_at=now)
        c.execute(insert(movies).values(**clean))
        return True

VISIBLE = and_(movies.c.overview.isnot(None), movies.c.overview != "")

def list_movies(region=None, free=None, source=None, min_year=None, order="latest",
                q=None, page=1, per=24, exclude_id=None):
    cond = [VISIBLE]
    if region: cond.append(movies.c.region == region)
    if free is not None: cond.append(movies.c.is_free == free)
    if source: cond.append(movies.c.source == source)
    if min_year: cond.append(movies.c.year >= min_year)
    if exclude_id: cond.append(movies.c.id != exclude_id)
    if q:
        like = f"%{q}%"
        cond.append(or_(movies.c.title.ilike(like), movies.c.genres.ilike(like),
                        movies.c.language.ilike(like)))
    if order == "trending":
        ob = [desc(movies.c.popularity), desc(movies.c.year)]
    elif order == "added":
        ob = [desc(movies.c.created_at)]
    else:
        ob = [desc(func.coalesce(movies.c.year, 0)),
              desc(func.coalesce(movies.c.release_date, "")), desc(movies.c.popularity)]
    where = and_(*cond)
    with engine.connect() as c:
        total = c.execute(select(func.count()).select_from(movies).where(where)).scalar() or 0
        rows = c.execute(select(movies).where(where).order_by(*ob)
                         .limit(per).offset((max(page, 1) - 1) * per)).fetchall()
    return [_row(r) for r in rows], total

def get_movie(slug):
    with engine.connect() as c:
        r = c.execute(select(movies).where(movies.c.slug == slug)).first()
    return _row(r) if r else None

def all_slugs():
    with engine.connect() as c:
        rows = c.execute(select(movies.c.slug, movies.c.updated_at).where(VISIBLE)).fetchall()
    return rows

def _row(r):
    x = dict(r._mapping)
    yt = x.get("trailer_yt")
    x["image"] = x.get("poster_url") or (f"https://i.ytimg.com/vi/{yt}/maxresdefault.jpg" if yt else None)
    return x

def trailer_candidates(limit):
    with engine.connect() as c:
        return c.execute(select(movies.c.id, movies.c.title, movies.c.year).where(and_(
            VISIBLE, movies.c.source == "wikidata",
            or_(movies.c.trailer_yt.is_(None), movies.c.trailer_yt == ""))
        ).order_by(desc(movies.c.popularity)).limit(limit * 8)).fetchall()

def set_trailer(mid, vid):
    with engine.begin() as c:
        c.execute(update(movies).where(movies.c.id == mid).values(trailer_yt=vid))

def has_overview(source, source_id):
    m = find(source, source_id)
    return bool(m and m.get("overview"))
