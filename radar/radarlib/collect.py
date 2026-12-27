"""Connecteurs : chaque source renvoie des documents. Une panne n'arrête pas les autres."""
import email
import imaplib
import os
import re
import shutil
import time
from datetime import timedelta
from email.header import decode_header, make_header
from urllib.parse import quote, urlparse

import feedparser
import yaml
from bs4 import BeautifulSoup

from . import config, db, http, nlp, text

NEUF_MAX = 8  # documents complets téléchargés par source et par passage


def load_sources():
    data = yaml.safe_load((config.ROOT / "sources.yaml").read_text(encoding="utf-8"))
    import json
    for s in data["sources"]:
        db.run("INSERT INTO sources(name,spec,groupe,poids,ajoute) VALUES(?,?,?,?,?) "
               "ON CONFLICT(name) DO UPDATE SET spec=excluded.spec, groupe=excluded.groupe, poids=excluded.poids",
               s["name"], json.dumps(s), s["groupe"], s.get("poids", 2), db.iso())
    return data


def known(url):
    return db.one("SELECT 1 FROM docs WHERE url=?", url) is not None


def add_doc(source, url, titre, texte, publie=None, auteur=None, archive=None):
    """Enregistre un document, déduplique, envoie ses bons passages dans la file."""
    texte = text.clean(texte)
    if len(texte) < 60 or known(url) or text.LEAK.search((titre or "") + " " + texte[:500]):
        return None
    d = db.parse_date(publie)
    if d and d > db.now() + timedelta(days=2):
        d = None
    cutoff = db.now() - timedelta(days=config.cfg()["fenetre"]["declencheur_jours"])
    if archive is None:
        archive = not d or d < cutoff  # date inconnue : jamais une urgence
    if d and d < db.now() - timedelta(days=365 * config.cfg()["PROFONDEUR_ARCHIVES"]):
        return None
    h, sh = text.sha(texte), text.simhash(texte)
    dup = db.one("SELECT id FROM docs WHERE hash=?", h)
    if not dup and sh:
        for r in db.q("SELECT id,simhash FROM docs WHERE simhash IS NOT NULL ORDER BY id DESC LIMIT 1500"):
            if text.hamming(sh, r["simhash"]) <= 3:
                dup = r
                break
    inj = bool(text.INJECTION.search(texte))
    cur = db.run("INSERT OR IGNORE INTO docs(source,url,titre,publie,vu,texte,hash,simhash,archive,injection,auteur,doublon_de)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", source, url, (titre or "")[:300], d.isoformat() if d else None, db.iso(),
                 texte[:200_000], h, sh, int(archive), int(inj), auteur, dup["id"] if dup else None)
    if not cur.rowcount:
        return None
    doc_id = cur.lastrowid
    db.run("UPDATE sources SET docs=docs+1 WHERE name=?", source)
    db.incr(f"lus:{db.today()}")
    if inj:
        db.event("injection", f"Instructions cachées dans {url} : ignorées, fiabilité de {source} abaissée")
        db.run("UPDATE sources SET fiabilite=MAX(0.1,fiabilite-0.3) WHERE name=?", source)
    if not dup:
        nlp.queue_passages(doc_id, texte, "archives" if archive else "neuf")
    return doc_id


def add_page(source, url, publie=None, titre=None, archive=None, auteur=None):
    """Télécharge une page ou un PDF puis l'enregistre."""
    if known(url):
        return None
    try:
        s, ctype, body = http.fetch(url)
    except http.Refused:
        return None
    if s >= 400:
        return None
    if "pdf" in ctype or url.lower().split("?")[0].endswith(".pdf"):
        return add_doc(source, url, titre or url.rsplit("/", 1)[-1], text.pdf_text(body), publie, auteur, archive)
    t, txt, pub = text.html_text(body.decode("utf-8", "replace"))
    return add_doc(source, url, titre or t, txt, pub or publie, auteur, archive)


def _feed(url):
    s, _, body = http.fetch(url)
    if s >= 400:
        raise IOError(f"HTTP {s}")
    f = feedparser.parse(body)
    if not f.entries and f.bozo:
        raise IOError(f"flux illisible : {f.bozo_exception}")
    return f.entries


def _entry(source, e, full=True, archive=None):
    url = e.get("link")
    if not url or known(url):
        return 0
    body = e["content"][0]["value"] if e.get("content") else e.get("summary", "")
    txt = BeautifulSoup(body, "html.parser").get_text("\n")
    pub = None
    t = e.get("published_parsed") or e.get("updated_parsed")
    if t:
        pub = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", t)
    if full and len(txt) < 1500:
        try:
            s, ctype, page = http.fetch(url)
            if s < 400:
                page_txt = text.pdf_text(page) if "pdf" in ctype else text.html_text(page.decode("utf-8", "replace"))[1]
                if len(page_txt) > len(txt):
                    txt = page_txt
        except Exception:
            pass
    return 1 if add_doc(source, url, e.get("title", ""), e.get("title", "") + "\n" + txt, pub, e.get("author"), archive) else 0


def rss(src, spec):
    entries = _feed(spec["url"])
    n, start = 0, time.time()
    for e in entries[:40]:
        n += _entry(src, e, full=n < NEUF_MAX and time.time() - start < 120)
    return n


def sitemap_entries(url, include=None, depth=0):
    s, _, body = http.fetch(url, ttl=6 * 3600)
    if s >= 400:
        raise IOError(f"HTTP {s} {url}")
    xml = body.decode("utf-8", "replace")
    out = []
    if "<sitemapindex" in xml[:2000] and depth < 2:
        for loc in sorted(re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml), reverse=True)[:40]:  # les plus récents
            out += sitemap_entries(loc, include, depth + 1)
        return out
    for block in re.findall(r"<url>(.*?)</url>", xml, re.S):
        loc = re.search(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]]+?)\s*(?:\]\]>)?\s*</loc>", block)
        if not loc or (include and not re.search(include, loc.group(1))):
            continue
        lm = re.search(r"<lastmod>\s*([^<]+?)\s*</lastmod>", block)
        out.append((re.sub(r"(?<!:)//+", "/", loc.group(1).replace("&amp;", "&")), lm.group(1) if lm else None))
    return out


def sitemap(src, spec):
    entries = sitemap_entries(spec["url"], spec.get("include"))
    if not entries:
        raise IOError("plan du site vide pour ce motif")
    entries.sort(key=lambda x: x[1] or "", reverse=True)
    n = tried = 0
    for url, lm in entries:
        if tried >= NEUF_MAX:
            break
        if known(url):
            continue
        tried += 1
        n += bool(add_page(src, url, publie=lm))
    return n


def html_listing(src, spec):
    page = http.get_text(spec["url"])
    if spec.get("page_seule"):
        t, txt, _ = text.html_text(page)
        key = f"page:{src}"
        h = text.sha(txt)
        if db.get(key) == h:
            return 0
        db.put(key, h)
        return 1 if add_doc(src, spec["url"] + "#" + db.today(), t, txt, db.iso(), archive=False) else 0
    urls = text.links(page, spec["url"], spec.get("include"))
    if not urls:
        raise IOError("aucun lien d'article trouvé sur la page")
    n = tried = 0
    for u in urls:
        if tried >= NEUF_MAX:
            break
        if not known(u):
            tried += 1
            n += bool(add_page(src, u))
    return n


def snapshot(src, spec, before=None):
    where = f"created_lt:{before}," if before else ""
    query = ('{proposals(first:40,where:{%sflagged:false},orderBy:"created",orderDirection:desc)'
             '{id title body created scores_total votes space{id name}}}') % where
    data = http.get_json("https://hub.snapshot.org/graphql", method="POST", json_body={"query": query})["data"]["proposals"]
    n = 0
    for p in data:
        if p.get("votes", 0) < 20 and before:
            continue
        url = f"https://snapshot.org/#/{p['space']['id']}/proposal/{p['id']}"
        n += bool(add_doc(src, url, p["title"], f"{p['title']}\n{p.get('body') or ''}",
                          time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(p["created"])), p["space"]["name"]))
    return (n, data[-1]["created"] if data else None) if before is not None else n


def hn(src, spec, before=None):
    n, oldest = 0, None
    reqs = spec["requetes"]
    for req in reqs:
        url = f"https://hn.algolia.com/api/v1/search_by_date?query={quote(req)}&tags=(comment,story)&hitsPerPage=20"
        if before:
            url += f"&numericFilters=created_at_i<{before}"
        for h in http.get_json(url)["hits"]:
            body = h.get("comment_text") or h.get("story_text") or ""
            title = h.get("title") or h.get("story_title") or ""
            txt = title + "\n" + BeautifulSoup(body, "html.parser").get_text("\n")
            if len(txt) > 200:
                n += bool(add_doc(src, f"https://news.ycombinator.com/item?id={h['objectID']}", title, txt,
                                  h["created_at"], h.get("author")))
            oldest = min(oldest or h["created_at_i"], h["created_at_i"])
    return (n, oldest) if before is not None else n


def edgar(src, spec, start=None, end=None):
    if not os.environ.get("SEC_CONTACT_EMAIL"):
        raise IOError("la SEC refuse les documents sans contact : renseignez SEC_CONTACT_EMAIL dans .env")
    n = 0
    end = end or db.now().date()
    start = start or end - timedelta(days=10)
    for req in spec["requetes"]:
        url = (f"https://efts.sec.gov/LATEST/search-index?q={quote(req)}&dateRange=custom"
               f"&startdt={start}&enddt={end}")
        hits = http.get_json(url, ttl=3600).get("hits", {}).get("hits", [])
        got = 0
        for h in hits:
            if got >= 4:
                break
            adsh, fname = h["_id"].split(":", 1)
            cik = int(h["_source"]["ciks"][0])
            doc = f"https://www.sec.gov/Archives/edgar/data/{cik}/{adsh.replace('-', '')}/{fname}"
            if known(doc):
                continue
            got += 1
            title = f"{h['_source']['display_names'][0]} — {h['_source'].get('root_forms', ['?'])[0]}"
            n += bool(add_page(src, doc, publie=h["_source"]["file_date"], titre=title,
                               auteur=h["_source"]["display_names"][0]))
    return n


def github(src, spec):
    n = 0
    for req in spec["requetes"]:
        data = http.get_json(f"https://api.github.com/search/issues?q={quote(req)}&sort=created&order=desc&per_page=15", ttl=1800)
        for it in data.get("items", []):
            n += bool(add_doc(src, it["html_url"], it["title"], f"{it['title']}\n{it.get('body') or ''}"[:8000],
                              it["created_at"], it["user"]["login"]))
    return n


def telegram(src, spec, before=None):
    url = f"https://t.me/s/{spec['canal']}" + (f"?before={before}" if before else "")
    soup = BeautifulSoup(http.get_text(url), "html.parser")
    n, oldest = 0, None
    msgs = soup.select("div.tgme_widget_message[data-post]")
    if not msgs:
        raise IOError("aperçu public Telegram vide")
    for m in msgs:
        num = int(m["data-post"].split("/")[1])
        oldest = min(oldest or num, num)
        body = m.select_one(".tgme_widget_message_text")
        t = m.select_one("time[datetime]")
        if body:
            txt = body.get_text("\n")
            n += bool(add_doc(src, f"https://t.me/{m['data-post']}", txt[:100], txt, t["datetime"] if t else None,
                              spec["canal"]))
    return (n, oldest) if before is not None else n


def farcaster(src, spec, cursor=None):
    fid = spec.get("fid")
    if not fid:
        u = http.get_json(f"https://api.farcaster.xyz/v2/user-by-username?username={spec['username']}", ttl=86400 * 30)
        fid = u["result"]["user"]["fid"]
    url = f"https://api.farcaster.xyz/v2/casts?fid={fid}&limit=50" + (f"&cursor={cursor}" if cursor else "")
    data = http.get_json(url)
    n = 0
    for c in data["result"]["casts"]:
        if len(c.get("text", "")) > 120:
            ts = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(c["timestamp"] / 1000))
            link = f"https://farcaster.xyz/{c['author']['username']}/{c['hash'][:10]}"
            n += bool(add_doc(src, link, c["text"][:100], c["text"], ts, spec.get("auteur")))
    nxt = (data.get("next") or {}).get("cursor")
    return (n, nxt) if cursor is not None else n


def podcast(src, spec, start=0, limit=2):
    """Épisodes qui publient leur transcription (balise podcast:transcript), sans rien transcrire ni payer."""
    s, _, body = http.fetch(spec["url"], ttl=6 * 3600)
    if s >= 400:
        raise IOError(f"HTTP {s}")
    items = re.findall(r"<item[ >].*?</item>", body.decode("utf-8", "replace"), re.S)
    rank = {"text/plain": 0, "text/vtt": 1, "application/srt": 2, "application/x-subrip": 2, "text/html": 3}
    n, pos, tried = 0, start, 0
    while pos < len(items) and tried < limit:
        it = items[pos]
        pos += 1
        tags = [(dict(re.findall(r'(\w+)="([^"]*)"', t))) for t in re.findall(r"<podcast:transcript\b([^>]*)>", it)]
        tags = sorted((t for t in tags if t.get("url")), key=lambda t: rank.get(t.get("type"), 9))
        if not tags:
            continue
        url = tags[0]["url"].replace("&amp;", "&")
        if known(url):
            continue
        tried += 1
        try:
            st, ctype, raw = http.fetch(url)
        except http.Refused:
            continue
        if st >= 400:
            continue
        txt = raw.decode("utf-8", "replace")
        if "html" in ctype or tags[0].get("type") == "text/html":
            txt = text.html_text(txt)[1]
        txt = re.sub(r"(?m)^(WEBVTT.*|\d+|[\d:.,]+\s*-->.*)$", "", txt)  # horodatages
        txt = re.sub(r"<[^>]+>", " ", txt)
        title = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", it, re.S)
        pub = re.search(r"<pubDate>(.*?)</pubDate>", it)
        d = db.parse_date(pub.group(1).strip()) if pub else None
        n += bool(add_doc(src, url, title.group(1) if title else "Épisode", txt, d.isoformat() if d else None))
    return (n, pos, len(items))


def podcast_neuf(src, spec):
    return podcast(src, spec)[0]


def okx(src, spec):
    d = http.get_json("https://www.okx.com/api/v5/support/announcements?annType=announcements-new-listings")
    n = 0
    for it in d["data"][0]["details"][:30]:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(int(it["pTime"]) / 1000))
        n += bool(add_doc(src, it["url"], it["title"], f"Annonce OKX : {it['title']} (publiée le {ts[:10]})", ts, "OKX"))
    return n


def kucoin(src, spec):
    d = http.get_json("https://api.kucoin.com/api/v3/announcements?annType=new-listings&lang=en_US&pageSize=20")
    n = 0
    for it in d["data"]["items"]:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(it["cTime"] / 1000))
        n += bool(add_doc(src, it["annUrl"], it["annTitle"], f"Annonce KuCoin : {it['annTitle']}. {it.get('annDesc', '')}", ts, "KuCoin"))
    return n


CONNECTORS = {"rss": rss, "sitemap": sitemap, "html": html_listing, "snapshot": snapshot, "hn": hn, "edgar": edgar,
              "github": github, "podcast": podcast_neuf, "telegram": telegram, "farcaster": farcaster, "okx": okx, "kucoin": kucoin}


def fetch_source(row):
    import json
    spec = json.loads(row["spec"])
    try:
        n = CONNECTORS[spec["type"]](row["name"], spec)
        interval = 15 if row["groupe"] in ("media", "annonces") else 60
        if row["utiles"] >= 5:
            interval = 15
        elif row["docs"] > 40 and row["utiles"] == 0:
            interval = 360
        db.run("UPDATE sources SET dernier_ok=?, erreur=NULL, echecs=0, intervalle=?, prochain=? WHERE name=?",
               db.iso(), interval, time.time() + interval * 60 - 30, row["name"])
        return n
    except Exception as e:
        fails = row["echecs"] + 1
        db.run("UPDATE sources SET erreur=?, echecs=?, prochain=? WHERE name=?", f"{type(e).__name__}: {e}"[:300], fails,
               time.time() + min(fails, 12) * 1800, row["name"])
        return 0


def due_sources():
    return db.q("SELECT * FROM sources WHERE prochain<=? ORDER BY poids DESC, utiles DESC", time.time())


# ---------- Boîte de dépôt et e-mail ----------
def inbox():
    n = 0
    done = config.INBOX / "traites"
    for f in list(config.INBOX.glob("*")):
        if not f.is_file() or f.name == "LISEZMOI.txt":
            continue
        content = f.read_text(encoding="utf-8", errors="replace")
        urls = re.findall(r"https?://[^\s\"'<>]+", content)
        pasted = "\n".join(re.findall(r"^#\s*texte\s*:\s*(.+)$", content, re.M))
        for i, u in enumerate(urls):
            host = urlparse(u).netloc
            if pasted and i == 0:
                n += bool(add_doc("inbox", u, "Lien déposé", pasted, db.iso(), archive=False))
            elif host.endswith(("x.com", "twitter.com")):
                db.event("inbox", f"X n'est pas lisible sans API payante : ajoutez '# texte: …' pour {u}")
            else:
                n += bool(add_page("inbox", u))
        done.mkdir(exist_ok=True)
        shutil.move(str(f), done / f"{int(time.time())}-{f.name}")
    return n


def imap():
    host = os.environ.get("IMAP_HOST")
    if not host:
        return 0
    n = 0
    M = imaplib.IMAP4_SSL(host, timeout=60)
    try:
        M.login(os.environ["IMAP_USER"], os.environ["IMAP_PASSWORD"])
        M.select(f'"{os.environ.get("IMAP_FOLDER", "Radar")}"', readonly=True)
        since = (db.now() - timedelta(days=30)).strftime("%d-%b-%Y")
        _, data = M.search(None, f"(SINCE {since})")
        for num in data[0].split()[-60:]:
            _, hdr = M.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            mid = hdr[0][1].decode(errors="replace").split(":", 1)[-1].strip() or num.decode()
            url = "imap://" + mid.strip("<>")
            if known(url):
                continue
            _, raw = M.fetch(num, "(BODY.PEEK[])")
            msg = email.message_from_bytes(raw[0][1])
            parts = []
            for p in msg.walk():
                if p.get_content_type() in ("text/plain", "text/html"):
                    body = (p.get_payload(decode=True) or b"").decode(p.get_content_charset() or "utf-8", "replace")
                    parts.append((p.get_content_type(), body))
            body = next((b for t, b in parts if t == "text/plain"), None) or \
                next((BeautifulSoup(b, "html.parser").get_text("\n") for t, b in parts), "")
            d = db.parse_date(msg.get("Date"))
            n += bool(add_doc("newsletter-email", url, str(make_header(decode_header(msg.get("Subject", "")))), body,
                              d.isoformat() if d else None, str(make_header(decode_header(msg.get("From", ""))))))
    finally:
        try:
            M.logout()
        except Exception:
            pass
    return n


# ---------- Archives : du plus récent au plus ancien ----------
def archive_step(row, batch=6):
    """Avance d'un pas dans le passé pour une source. Position conservée dans la table archives."""
    import json
    spec = json.loads(row["spec"])
    arc = spec.get("archive") or ({"type": "sitemap", "url": spec["url"], "include": spec.get("include")}
                                  if spec["type"] == "sitemap" else None)
    if not arc:
        return None
    name = row["name"]
    db.run("INSERT OR IGNORE INTO archives(source,curseur) VALUES(?,?)", name, "null")
    st = db.one("SELECT * FROM archives WHERE source=?", name)
    if st["fini"]:
        return None
    cur = json.loads(st["curseur"])
    limit = db.now() - timedelta(days=365 * config.cfg()["PROFONDEUR_ARCHIVES"])
    done, oldest, n, t = False, None, 0, arc["type"]
    if t == "sitemap":
        entries = sorted(sitemap_entries(arc["url"], arc.get("include")), key=lambda x: (x[1] or "", x[0]), reverse=True)
        pos = cur or 0
        tried = 0
        while pos < len(entries) and tried < batch:
            url, lm = entries[pos]
            d = db.parse_date(lm)
            if d and d < limit:
                done = True
                break
            pos += 1
            if not known(url):
                tried += 1
                n += bool(add_page(name, url, publie=lm, archive=True))
                oldest = lm or oldest
        cur, done = pos, done or pos >= len(entries)
    elif t == "paged":
        page = cur or 2
        entries = _feed(arc["url"].format(page=page))
        for e in entries:
            n += _entry(name, e, archive=True)
            if e.get("published_parsed"):
                oldest = time.strftime("%Y-%m-%d", e["published_parsed"])
        cur = page + 1
        done = not entries or bool(oldest and db.parse_date(oldest) < limit)
    elif t == "rss_tout":
        entries = _feed(spec["url"])
        pos = cur if cur is not None else 0
        for e in entries[pos:pos + batch]:
            n += _entry(name, e, archive=True)
            if e.get("published_parsed"):
                oldest = time.strftime("%Y-%m-%d", e["published_parsed"])
        cur = pos + batch
        done = cur >= len(entries) or bool(oldest and db.parse_date(oldest) < limit)
    elif t == "discourse":
        page = cur or 1
        data = http.get_json(f"{arc['url']}/latest.json?order=created&page={page}")
        topics = data["topic_list"]["topics"]
        for tp in topics[:30]:
            oldest = tp["created_at"]
            url = f"{arc['url']}/t/{tp['slug']}/{tp['id']}"
            if known(url) or tp.get("posts_count", 0) < 3 or n >= batch:
                continue
            full = http.try_json(f"{arc['url']}/t/{tp['id']}.json")
            if full:
                body = BeautifulSoup(full["post_stream"]["posts"][0]["cooked"], "html.parser").get_text("\n")
                n += bool(add_doc(name, url, tp["title"], tp["title"] + "\n" + body, tp["created_at"], archive=True))
        cur = page + 1
        done = not topics or bool(oldest and db.parse_date(oldest) < limit)
    elif t in ("snapshot", "hn", "telegram"):
        fn = {"snapshot": snapshot, "hn": hn, "telegram": telegram}[t]
        start = cur or (int(time.time()) - 21 * 86400 if t != "telegram" else 10 ** 9)
        n, nxt = fn(name, spec, before=start)
        done = not nxt or nxt >= start or (t != "telegram" and nxt < limit.timestamp())
        cur = nxt or start
        if nxt and t != "telegram":
            oldest = time.strftime("%Y-%m-%d", time.gmtime(nxt))
    elif t == "podcast":
        n, pos, total = podcast(name, spec, start=cur or 0, limit=batch)
        cur, done = pos, pos >= total
    elif t == "farcaster":
        n, nxt = farcaster(name, spec, cursor=cur or "")
        cur, done = nxt, not nxt
    elif t == "edgar":
        from datetime import date
        end = date.fromisoformat(cur) if cur else db.now().date() - timedelta(days=10)
        begin = end - timedelta(days=30)
        n = edgar(name, spec, start=begin, end=end)
        cur, oldest = begin.isoformat(), begin.isoformat()
        done = begin < limit.date()
    db.run("UPDATE archives SET curseur=?, fini=?, plus_ancien=COALESCE(?,plus_ancien), lus=lus+?, maj=? WHERE source=?",
           json.dumps(cur), int(done), oldest[:10] if oldest else None, n, db.iso(), name)
    return n
