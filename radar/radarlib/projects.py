"""Univers des projets : DefiLlama (gratuit) + CoinGecko. Lecture des sites et docs."""
import json
import re

from . import config, db, http, nlp, text

SKIP = {"CEX", "Chain"}


def refresh(force=False):
    """Une fois par jour : liste DefiLlama, frais et volumes."""
    if not force and db.get("projets_maj") == db.today():
        return 0
    protos = http.get_json("https://api.llama.fi/protocols", timeout=90)
    fees = (http.try_json("https://api.llama.fi/overview/fees?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=true") or {}).get("protocols", [])
    dexs = (http.try_json("https://api.llama.fi/overview/dexs?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=true") or {}).get("protocols", [])
    usage = {}
    for key, lst in (("frais", fees), ("volume", dexs)):
        for p in lst:
            u = usage.setdefault(p.get("slug") or "", {})
            u[f"{key}_30j"] = p.get("total30d")
            u[f"{key}_7j_var"] = p.get("change_7dover7d")
    # tokens déclarés au niveau du « protocole parent »
    parents = {}
    for p in protos:
        if p.get("parentProtocol") and p.get("gecko_id"):
            parents[p["parentProtocol"]] = p["gecko_id"]
    cg = http.try_json("https://api.coingecko.com/api/v3/coins/list", ttl=7 * 86400, timeout=90) or []
    index_cg = {}
    for c in cg:
        index_cg.setdefault((text.norm(c["name"]), c["symbol"].upper()), []).append(c["id"])
    new = []
    for p in protos:
        if p.get("category") in SKIP or p.get("deadFrom") or not p.get("slug"):
            continue
        gecko = p.get("gecko_id") or parents.get(p.get("parentProtocol"))
        if not gecko and p.get("symbol") not in (None, "-"):
            base = re.sub(r"\s+(V\d+|AMM|DEX|Lending|Perps?|Bridge|Exchange|Protocol|Finance|Network|Labs)$", "", p.get("name", ""), flags=re.I)
            ids = index_cg.get((text.norm(base), p["symbol"].upper()), [])
            gecko = ids[0] if len(ids) == 1 else None  # ambigu = on ne devine pas
        desc = (p.get("description") or "").strip()
        if not desc:
            continue
        extra = {"tvl": p.get("tvl"), "tvl_7j": p.get("change_7d"), "twitter": p.get("twitter"), "github": p.get("github"),
                 "chains": p.get("chains"), "address": p.get("address"), "symbol": p.get("symbol"),
                 "parent": p.get("parentProtocol"), "listed": p.get("listedAt"), "audit_links": p.get("audit_links"),
                 **usage.get(p["slug"], {})}
        sym = p.get("symbol") if p.get("symbol") not in (None, "-") else None
        old = db.one("SELECT extra, description FROM projets WHERE slug=?", p["slug"])
        if old:
            merged = json.loads(old["extra"] or "{}")
            merged.update(extra)
            db.run("UPDATE projets SET nom=?, symbole=?, gecko_id=?, categorie=?, description=?, url=?, extra=?, maj=? WHERE slug=?",
                   p["name"], sym, gecko, p.get("category"), desc, p.get("url"), json.dumps(merged), db.iso(), p["slug"])
            if old["description"] != desc:
                db.run("UPDATE projets SET emb=NULL, a_matcher=1 WHERE slug=?", p["slug"])
        else:
            db.run("INSERT INTO projets(slug,nom,symbole,gecko_id,categorie,description,url,extra,vu,maj) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   p["slug"], p["name"], sym, gecko, p.get("category"), desc, p.get("url"), json.dumps(extra), db.iso(), db.iso())
            new.append(p["slug"])
    index()
    db.put("projets_maj", db.today())
    return len(new)


def index():
    rows = db.q("SELECT slug,nom,categorie,description FROM projets WHERE emb IS NULL")
    for i in range(0, len(rows), 512):
        chunk = rows[i:i + 512]
        vs = nlp.embed([f"{r['nom']}. {r['categorie']}. {r['description']}" for r in chunk])
        for r, v in zip(chunk, vs):
            db.run("UPDATE projets SET emb=? WHERE slug=?", nlp.to_blob(v), r["slug"])


def get(slug):
    return db.one("SELECT * FROM projets WHERE slug=?", slug)


def extra(p):
    return json.loads(p["extra"] or "{}")


def set_extra(slug, **kw):
    e = extra(get(slug))
    e.update(kw)
    db.run("UPDATE projets SET extra=? WHERE slug=?", json.dumps(e), slug)


ARTICLE = re.compile(r"^https?://([^?#]+/(blog|news|announcements?|updates)/([^?#]*/)?|blog\.[^/?#]+/)[^/?#.]{12,}/?$", re.I)


def recent_posts(links, official, seen, limit=5, tries=16):
    """Les dernières annonces du projet (les plus récentes d'abord) : un lancement s'y lit avant l'accueil."""
    cands = sorted((l for l in links if ARTICLE.search(l) and official(l) and l not in seen),
                   key=lambda l: (not re.search(r"announc|introduc|launch", l, re.I), l))[:tries]
    found = []
    for u in cands:
        try:
            s, ctype, body = http.fetch(u, ttl=86400, timeout=30)
        except Exception:
            continue
        if s < 400 and "html" in ctype:
            title, body_text, published = text.html_text(body.decode("utf-8", "replace"))
            found.append((published or "", u, body_text[:200000]))
    return {u: t for _, u, t in sorted(found, reverse=True)[:limit]}


TOKEN_DOC = re.compile(r"token[-_]?(disclosure|omics|distribution|unlock)|whitepaper", re.I)


def token_documents(links, official, limit=4):
    """Documents sur le token (pages et PDF) : c'est là que figure le calendrier de déblocage."""
    out, queue, seen = {}, [l for l in links if TOKEN_DOC.search(l) and official(l)], set()
    queue.sort(key=lambda l: (not l.lower().endswith(".pdf"), "disclosure" not in l.lower(), len(l)))
    while queue and len(out) < limit and len(seen) < 8:
        u = queue.pop(0)
        if u in seen:
            continue
        seen.add(u)
        try:
            s, ctype, body = http.fetch(u, ttl=86400, timeout=40)
        except Exception:
            continue
        if s >= 400:
            continue
        if "pdf" in ctype:
            out[u] = text.pdf_text(body)[:200000]
            continue
        html = body.decode("utf-8", "replace")
        out[u] = text.html_text(html)[1][:200000]
        queue[:0] = [l for l in text.links(html, u) if l.lower().endswith(".pdf") and TOKEN_DOC.search(l) and official(l)]
    return out


def site_pages(p, max_pages=12):
    """Accueil, docs, tokenomics, conditions : {url: texte}, plus tous les liens vus. Cache 1 jour."""
    url = p["url"]
    pages, all_links, raw = {}, set(), ""
    if not url:
        return pages, all_links, raw
    dom = text.domain(url)
    brand = dom.split(".")[0]
    # un domaine frère (marque.foundation, docs.marque.org) lié depuis le site officiel reste officiel
    official = lambda x: text.domain(x) == dom or (len(brand) >= 5 and text.domain(x).split(".")[0] == brand)
    want = re.compile(r"docs|doc\.|gitbook|token|about|team|company|terms|legal|privacy|invest|backer|blog|announc|whitepaper|litepaper|contract|address", re.I)
    queue, seen = [url], set()
    while queue and len(pages) < max_pages:
        u = queue.pop(0)
        if u in seen:
            continue
        seen.add(u)
        try:
            s, ctype, body = http.fetch(u, ttl=86400, timeout=30)
        except Exception:
            continue
        if s >= 400:
            continue
        if "pdf" in ctype:
            pages[u] = text.pdf_text(body)[:200000]
            continue
        html = body.decode("utf-8", "replace")
        raw += html[:400_000]
        pages[u] = text.html_text(html)[1][:200000]
        found = text.links(html, u)
        all_links.update(found)
        nxt = [x for x in found if want.search(x) and (official(x) or "gitbook" in x) and x not in seen]
        nxt.sort(key=lambda x: (0 if re.search(r"token|contract|terms|invest|backer", x, re.I) else 1, len(x)))
        queue += nxt[:10]
        if len(pages) == 1:
            queue += [f"https://docs.{dom}", url.rstrip("/") + "/terms"]
    pages.update(recent_posts(all_links, official, set(pages)))
    pages.update(token_documents(all_links, official))
    return pages, all_links, raw
