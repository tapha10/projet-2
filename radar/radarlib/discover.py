"""Boucle 3 : nouvelles sources à partir des liens cités dans les textes utiles."""
import json
import re

import feedparser
from bs4 import BeautifulSoup

from . import collect, db, http, nlp, text

IGNORE = re.compile(r"(twitter|x|youtube|youtu|facebook|linkedin|instagram|reddit|google|apple|github|t|discord|medium|substack|"
                    r"wikipedia|archive|coingecko|coinmarketcap|etherscan|amazon|spotify|bloomberg|wsj|ft|reuters|nytimes)\.(com|org|be|me|gg|co)$")


def candidates(limit=10):
    """Liens sortants des documents qui ont produit des problèmes."""
    tested = set(db.get("sources_testees", []))
    have = {text.domain(json.loads(r["spec"]).get("url", "")) for r in db.q("SELECT spec FROM sources")}
    rows = db.q("SELECT DISTINCT d.url FROM docs d JOIN mentions m ON m.doc_id=d.id ORDER BY d.id DESC LIMIT 25")
    if len(rows) < 10:
        rows += db.q("SELECT d.url FROM docs d JOIN sources s ON s.name=d.source WHERE s.groupe IN ('fonds','recherche') ORDER BY d.id DESC LIMIT 25")
    count = {}
    for r in rows:
        if not r["url"].startswith("http"):
            continue
        try:
            html = http.get_text(r["url"], ttl=86400, timeout=30)
        except Exception:
            continue
        for u in text.links(html, r["url"]):
            dom = text.domain(u)
            if dom and dom != text.domain(r["url"]) and dom not in have and dom not in tested and not IGNORE.search(dom):
                count[dom] = count.get(dom, 0) + 1
        db.beat("sources", r["url"])
    return sorted(count, key=lambda d: -count[d])[:limit]


def find_feed(domain):
    for base in (f"https://{domain}", f"https://www.{domain}"):
        try:
            html = http.get_text(base, timeout=25)
        except Exception:
            continue
        soup = BeautifulSoup(html, "html.parser")
        urls = [l.get("href") for l in soup.find_all("link", type=re.compile("(rss|atom)\\+xml")) if l.get("href")]
        from urllib.parse import urljoin
        for u in [urljoin(base, x) for x in urls][:3] + [base + "/feed", base + "/rss.xml"]:
            try:
                s, _, body = http.fetch(u, timeout=25)
            except Exception:
                continue
            f = feedparser.parse(body) if s < 400 else None
            if f and len(f.entries) >= 3:
                return u, f.entries
    return None, None


def discover():
    added = []
    tested = db.get("sources_testees", [])
    for dom in candidates():
        tested.append(dom)
        url, entries = find_feed(dom)
        db.beat("sources", f"test {dom}")
        if not url:
            continue
        sample = " ".join(BeautifulSoup(e.get("title", "") + " " + e.get("summary", ""), "html.parser").get_text() for e in entries[:15])
        if len(nlp.DOMAIN.findall(sample)) < 8:  # hors sujet
            continue
        name = "auto-" + dom
        spec = {"name": name, "type": "rss", "url": url, "groupe": "media", "poids": 2}
        db.run("INSERT OR IGNORE INTO sources(name,spec,groupe,poids,decouverte,ajoute) VALUES(?,?,?,?,1,?)",
               name, json.dumps(spec), "media", 2, db.iso())
        added.append(name)
    db.put("sources_testees", tested[-500:])
    db.event("sources", f"{len(added)} source(s) ajoutée(s) : {', '.join(added) or 'aucune'}")
    return added
