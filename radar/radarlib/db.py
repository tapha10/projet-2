import json
import sqlite3
import threading
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS sources(name TEXT PRIMARY KEY, spec TEXT, groupe TEXT, poids INTEGER, fiabilite REAL DEFAULT 1.0,
  dernier_ok TEXT, erreur TEXT, echecs INTEGER DEFAULT 0, docs INTEGER DEFAULT 0, utiles INTEGER DEFAULT 0,
  intervalle INTEGER DEFAULT 60, prochain REAL DEFAULT 0, decouverte INTEGER DEFAULT 0, ajoute TEXT);
CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY, source TEXT, url TEXT UNIQUE, titre TEXT, publie TEXT, vu TEXT,
  texte TEXT, hash TEXT, simhash TEXT, archive INTEGER DEFAULT 0, injection INTEGER DEFAULT 0, auteur TEXT, doublon_de INTEGER);
CREATE INDEX IF NOT EXISTS docs_hash ON docs(hash);
CREATE INDEX IF NOT EXISTS docs_publie ON docs(publie);
CREATE TABLE IF NOT EXISTS passages(id INTEGER PRIMARY KEY, doc_id INTEGER, texte TEXT, score REAL, lot TEXT,
  etat TEXT DEFAULT 'attente', cree TEXT);
CREATE TABLE IF NOT EXISTS archives(source TEXT PRIMARY KEY, curseur TEXT, fini INTEGER DEFAULT 0, plus_ancien TEXT,
  lus INTEGER DEFAULT 0, maj TEXT);
CREATE TABLE IF NOT EXISTS problemes(id INTEGER PRIMARY KEY, texte TEXT, texte_en TEXT, mots TEXT, solution TEXT,
  cree TEXT, maj TEXT, emb BLOB, ouvert INTEGER DEFAULT 1, a_matcher INTEGER DEFAULT 1, matche_le TEXT);
CREATE TABLE IF NOT EXISTS mentions(id INTEGER PRIMARY KEY, probleme_id INTEGER, doc_id INTEGER, qui TEXT, poids INTEGER,
  citation TEXT, url TEXT, publie TEXT, citation_ok INTEGER, origine TEXT, UNIQUE(probleme_id, doc_id));
CREATE TABLE IF NOT EXISTS projets(slug TEXT PRIMARY KEY, nom TEXT, symbole TEXT, gecko_id TEXT, categorie TEXT,
  description TEXT, url TEXT, extra TEXT, emb BLOB, vu TEXT, maj TEXT, a_matcher INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS dossiers(id INTEGER PRIMARY KEY, slug TEXT, probleme_id INTEGER, cree TEXT, maj TEXT,
  score REAL, couleur TEXT, donnees TEXT, alerte_le TEXT, controle_le TEXT, UNIQUE(slug, probleme_id));
CREATE TABLE IF NOT EXISTS alertes(id INTEGER PRIMARY KEY, dossier_id INTEGER, ts TEXT, genre TEXT, message TEXT,
  envoyee INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY, dossier_id INTEGER, slug TEXT, symbole TEXT, ts TEXT, couleur TEXT,
  score REAL, prix REAL, fenetre TEXT, plan TEXT, j1 REAL, j7 REAL, j30 REAL);
CREATE TABLE IF NOT EXISTS instantanes(cle TEXT PRIMARY KEY, ts TEXT, valeur TEXT);
CREATE TABLE IF NOT EXISTS cache(url TEXT PRIMARY KEY, ts REAL, statut INTEGER, type TEXT, corps BLOB);
CREATE TABLE IF NOT EXISTS evenements(id INTEGER PRIMARY KEY, ts TEXT, genre TEXT, texte TEXT);
"""

_local = threading.local()


def now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(d=None):
    return (d or now()).isoformat()


def parse_date(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime
            d = parsedate_to_datetime(str(s))
        except Exception:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def conn():
    c = getattr(_local, "c", None)
    if c is None:
        config.cfg()
        c = sqlite3.connect(config.DATA / "radar.db", timeout=60, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=60000")
        c.executescript(SCHEMA)
        if "exigences" not in [r[1] for r in c.execute("PRAGMA table_info(problemes)")]:
            c.execute("ALTER TABLE problemes ADD COLUMN exigences TEXT")
        _local.c = c
    return c


def q(sql, *a):
    return conn().execute(sql, a).fetchall()


def one(sql, *a):
    return conn().execute(sql, a).fetchone()


def run(sql, *a):
    return conn().execute(sql, a)


def get(k, default=None):
    r = one("SELECT v FROM kv WHERE k=?", k)
    return json.loads(r["v"]) if r else default


def put(k, v):
    run("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", k, json.dumps(v))


def incr(k, n=1):
    run("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=CAST(v AS INTEGER)+?", k, str(n), n)


def today():
    return now().strftime("%Y-%m-%d")


def event(genre, texte):
    run("INSERT INTO evenements(ts,genre,texte) VALUES(?,?,?)", iso(), genre, texte[:2000])


def beat(boucle, info=""):
    put(f"battement:{boucle}", {"ts": iso(), "info": info})
