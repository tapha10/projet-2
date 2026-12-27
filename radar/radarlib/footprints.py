"""Empreintes que personne ne regarde. Chaque fait = un lien ou une commande relançable.
Chaque piste est listée, même quand elle n'a rien donné."""
import json
import re
from datetime import timedelta
from urllib.parse import quote

import yaml

from . import config, db, http, projects, text

ENTITY = re.compile(r"\b((?:[A-Z][A-Za-z0-9&'.-]+[ ,]+){1,5}(?:Ltd\.?|Limited|LLC|Inc\.?|Foundation|GmbH|S\.A\.|Pte\.? Ltd\.?|Corp\.?|DAO LLC|SEZC|AG))(?=[\s,.;)\"]|$)")
JURIS = re.compile(r"\b(Seychelles|British Virgin Islands|BVI|Cayman Islands|Panama|Singapore|Switzerland|Delaware|Marshall Islands|"
                   r"Hong Kong|Dubai|United Arab Emirates|Gibraltar|Estonia|Lithuania|England and Wales)\b")
KNOWN_ORGS = ["binance", "bnb-chain", "coinbase", "okx", "bybit-exchange", "paradigmxyz", "a16z", "jumpcrypto", "wintermute-research"]
DERIV = re.compile(r"Derivatives|Options|Perp|Dexs|Exchange", re.I)
JOB = re.compile(r"token (launch|listing|generation)|listing manager|market mak|tokenomics|exchange relations|airdrop", re.I)
SUB = re.compile(r"^(app|token|claim|staking|stake|airdrop|points|pro|trade|testnet|beta|vault|dark|options|perps?|v[23]|rewards|governance|tge)\b")


def fact(piste, fait, lien, date=None, **kw):
    return {"piste": piste, "fait": fait, "lien": lien, "date": date or db.today(), "niveau": "PROUVÉ", **kw}


def _domain(p):
    return text.domain(p["url"] or "")


def _name(p):
    return re.sub(r"\s+(V\d|Protocol|Finance|Network|Exchange|Perps?|DEX|AMM|Labs)$", "", p["nom"], flags=re.I).strip()


def appstore(p, ctx):
    name = _name(p)
    url = f"https://itunes.apple.com/search?term={quote(name)}&entity=software&limit=10&country=us"
    res = http.get_json(url, ttl=86400)["results"]
    dom = _domain(p)
    linked = [x for x in ctx["links"] if "apps.apple.com" in x]
    ids = {m.group(1) for x in linked for m in [re.search(r"/id(\d+)", x)] if m}
    hits = [a for a in res if str(a.get("trackId")) in ids or (dom and (text.domain(a.get("sellerUrl") or "") == dom
                                                                      or dom in (a.get("description") or "").lower()))]
    if ids and not hits:
        hits = http.get_json(f"https://itunes.apple.com/lookup?id={','.join(ids)}", ttl=86400)["results"]
    out = []
    for a in hits[:2]:
        lk = f"https://itunes.apple.com/lookup?id={a['trackId']}"
        out.append(fact("App Store", f"App « {a['trackName']} » éditée par « {a.get('sellerName')} », sortie le {a.get('releaseDate', '')[:10]}", lk,
                        entite=a.get("sellerName")))
        others = http.get_json(f"https://itunes.apple.com/lookup?id={a['artistId']}&entity=software&limit=20", ttl=86400)["results"]
        names = [o["trackName"] for o in others if o.get("wrapperType") == "software" and o["trackId"] != a["trackId"]]
        if names:
            out.append(fact("App Store", f"Le même éditeur publie aussi : {', '.join(names[:6])}",
                            f"https://itunes.apple.com/lookup?id={a['artistId']}&entity=software", entite=a.get("sellerName")))
    return out


def googleplay(p, ctx):
    # La recherche Google Play est interdite par robots.txt : seules les fiches liées par le projet sont lues.
    ids = {m.group(1) for x in ctx["links"] for m in [re.search(r"play\.google\.com/store/apps/details\?id=([\w.]+)", x)] if m}
    out = []
    for i in list(ids)[:2]:
        url = f"https://play.google.com/store/apps/details?id={i}&hl=en"
        html = http.get_text(url, ttl=86400)
        txt = text.html_text(html)[1]
        dev = re.search(r'href="/store/apps/dev(?:eloper)?\?id=([^"]+)"[^>]*>(?:<[^>]+>)*([^<]+)', html)
        ent = ENTITY.search(txt)
        who = (dev.group(2) if dev else None) or (ent.group(1) if ent else None)
        if who:
            out.append(fact("Google Play", f"Paquet {i} publié par « {who} »" + (f" (entité mentionnée : {ent.group(1)})" if ent else ""), url, entite=who))
    return out


def legal(p, ctx):
    out = []
    for url, t in ctx["pages"].items():
        if not re.search(r"terms|legal|privacy|tos\b", url, re.I):
            continue
        ents = list(dict.fromkeys(e.strip() for e in ENTITY.findall(t)))[:4]
        jur = list(dict.fromkeys(JURIS.findall(t)))[:3]
        if ents or jur:
            out.append(fact("Entité légale", f"Les conditions nomment {', '.join(ents) or 'aucune société'} ; juridiction : {', '.join(jur) or 'non précisée'}",
                            url, entite=", ".join(ents)))
        old_date = (db.now() - timedelta(days=365)).strftime("%Y%m%d")
        wb = http.try_json(f"https://archive.org/wayback/available?url={quote(url)}&timestamp={old_date}", ttl=86400 * 7)
        snap = ((wb or {}).get("archived_snapshots") or {}).get("closest")
        if snap and snap.get("available"):
            try:
                old = text.html_text(http.get_text(snap["url"].replace("http://", "https://"), ttl=86400 * 30))[1]
                olde = list(dict.fromkeys(e.strip() for e in ENTITY.findall(old)))[:4]
                if olde and ents and set(olde) != set(ents):
                    out.append(fact("Versions archivées", f"Entité différente dans la version du {snap['timestamp'][:8]} : {', '.join(olde)} → {', '.join(ents)}",
                                    snap["url"], entite=", ".join(olde)))
            except Exception:
                pass
        break
    return out


def trading_api(p, ctx):
    if not DERIV.search(p["categorie"] or ""):
        return []
    dom = _domain(p)
    out = []
    for host in (f"fapi.{dom}", f"api.{dom}"):
        url = f"https://{host}/fapi/v1/fundingInfo"
        d = None
        try:
            d = http.get_json(url, ttl=3600, timeout=15)
        except Exception:
            pass
        if isinstance(d, list) and d and "fundingIntervalHours" in d[0]:
            hours = {}
            for x in d:
                hours[x["fundingIntervalHours"]] = hours.get(x["fundingIntervalHours"], 0) + 1
            out.append(fact("Intervalle de funding", f"API au format Binance (/fapi/v1/) ; intervalles de funding (h → nb de marchés) : {hours}", url,
                            commande=f"curl {url}"))
            break
        try:
            bad = f"https://{host}/fapi/v1/klines?symbol=XXXX&interval=1m"
            _, _, body = http.fetch(bad, ttl=3600, timeout=15)
            j = json.loads(body)
            if isinstance(j, dict) and j.get("code") == -1121:
                out.append(fact("Format d'erreur API", f"Erreur identique à Binance : {j}", bad, commande=f"curl '{bad}'"))
                break
        except Exception:
            pass
    return out


def subdomains(p, ctx):
    dom = _domain(p)
    if not dom or dom in ("github.io", "gitbook.io", "vercel.app"):
        return []
    url = f"https://api.certspotter.com/v1/issuances?domain={dom}&include_subdomains=true&expand=dns_names"
    certs = http.get_json(url, ttl=86400)
    first = {}
    for c in certs:
        for n in c["dns_names"]:
            n = n.lstrip("*.")
            if text.domain(n) == dom:
                first[n] = min(first.get(n, "9"), c["not_before"][:10])
    key = f"sous-domaines:{dom}"
    old = db.one("SELECT valeur FROM instantanes WHERE cle=?", key)
    db.run("INSERT OR REPLACE INTO instantanes VALUES(?,?,?)", key, db.iso(), json.dumps(sorted(first)))
    recent = (db.now() - timedelta(days=45)).strftime("%Y-%m-%d")
    hot = sorted((n, d) for n, d in first.items() if SUB.match(n) and (d >= recent or (old and n not in json.loads(old["valeur"]))))
    if not hot:
        return []
    return [fact("Sous-domaines (certificats)", "Certificats récents : " + ", ".join(f"{n} ({d})" for n, d in hot[:8]), url,
                 nouveau=True)]


def github(p, ctx):
    orgs = projects.extra(p).get("github") or []
    if not orgs:
        orgs = list({m.group(1) for x in ctx["links"] for m in [re.search(r"github\.com/([\w-]+)", x)] if m})[:1]
    if not orgs:
        return []
    org = orgs[0]
    repos = http.get_json(f"https://api.github.com/orgs/{org}/repos?sort=created&direction=desc&per_page=15", ttl=43200)
    out = []
    recent = (db.now() - timedelta(days=45)).isoformat()
    new = [r for r in repos if r["created_at"] >= recent[:19] and not r["fork"]]
    if new:
        out.append(fact("GitHub dépôts récents", "Nouveaux dépôts : " + ", ".join(f"{r['name']} ({r['created_at'][:10]})" for r in new[:5]),
                        f"https://github.com/orgs/{org}/repositories"))
    for r in sorted(repos, key=lambda x: x.get("pushed_at") or "", reverse=True)[:2]:
        commits = http.try_json(f"https://api.github.com/repos/{org}/{r['name']}/commits?per_page=40", ttl=43200) or []
        hits = [c for c in commits if re.search(r"\b(TGE|claim|airdrop|listing|token launch|staking token)\b", c["commit"]["message"], re.I)]
        if hits:
            c = hits[0]
            out.append(fact("GitHub commits", f"Commit « {c['commit']['message'].splitlines()[0][:120]} » ({c['commit']['author']['date'][:10]})", c["html_url"]))
        contrib = http.try_json(f"https://api.github.com/repos/{org}/{r['name']}/contributors?per_page=8", ttl=86400) or []
        if contrib:
            out.append(fact("GitHub équipe technique", f"Principaux contributeurs de {r['name']} : " + ", ".join(u["login"] for u in contrib[:5]),
                            f"https://github.com/{org}/{r['name']}/graphs/contributors"))
        for u in contrib[:4]:
            member = http.try_json(f"https://api.github.com/users/{u['login']}/orgs", ttl=86400 * 7) or []
            shared = [m["login"] for m in member if m["login"].lower() in KNOWN_ORGS]
            if shared:
                out.append(fact("GitHub contributeurs communs", f"{u['login']}, contributeur de {r['name']}, est membre public de {', '.join(shared)}",
                                f"https://github.com/{u['login']}"))
                break
    return out


def portfolio_snapshot(force=False):
    """Diff quotidien des pages portefeuille des fonds."""
    urls = yaml.safe_load((config.ROOT / "sources.yaml").read_text(encoding="utf-8"))["portfolios"]
    if not force and db.get("portfolios_maj") == db.today():
        return []
    added, errors = [], {}
    for fund, url in urls.items():
        try:
            html = http.get_text(url, timeout=40)
            t = text.html_text(html)[1]
            alts = re.findall(r'(?:alt|aria-label|title)="([^"]{2,60})"', html)
            items = sorted(set(text.norm(x) for x in t.split("\n") + alts if 1 < len(x) < 60))
            doms = sorted(set(text.domain(x) for x in text.links(html, url)) - {text.domain(url), ""})
            if len(doms) < 10 and len(items) < 40:
                raise IOError("page rendue en JavaScript : contenu illisible")
        except Exception as e:
            errors[fund] = str(e)[:150]
            continue
        key = f"portfolio:{fund}"
        old = db.one("SELECT valeur FROM instantanes WHERE cle=?", key)
        val = {"noms": items, "domaines": doms, "url": url, "nouveaux": {}}
        if old:
            o = json.loads(old["valeur"])
            val["nouveaux"] = o.get("nouveaux", {})
            for d in set(doms) - set(o["domaines"]):
                val["nouveaux"][d] = db.today()
                added.append((fund, d))
            for n in set(items) - set(o["noms"]):
                val["nouveaux"][n] = db.today()
        db.run("INSERT OR REPLACE INTO instantanes VALUES(?,?,?)", key, db.iso(), json.dumps(val))
    db.put("portfolios_erreurs", errors)
    db.put("portfolios_maj", db.today())
    return added


def investors(p, ctx=None):
    """Investisseurs confirmés par la page portefeuille du fonds lui-même (source primaire)."""
    dom, name = _domain(p), text.norm(_name(p))
    out = []
    for r in db.q("SELECT * FROM instantanes WHERE cle LIKE 'portfolio:%'"):
        v = json.loads(r["valeur"])
        fund = r["cle"].split(":", 1)[1]
        by_dom = dom and dom in v["domaines"]
        by_name = len(name) >= 4 and name in v["noms"]
        if by_dom or by_name:
            added = v["nouveaux"].get(dom) or v["nouveaux"].get(name)
            out.append(fact("Portefeuille de fonds", f"{_name(p)} figure sur la page portefeuille de {fund}"
                            + (f" (ajouté le {added}, repéré par diff)" if added else "")
                            + ("" if by_dom else " (correspondance par le nom : à confirmer)"), v["url"],
                            investisseur=fund, ajoute=added, par_domaine=bool(by_dom)))
    return out


def onchain(p, ctx):
    sec = ctx.get("goplus")
    if not sec:
        return []
    out = []
    creator, addr, chain = sec.get("creator_address"), ctx.get("adresse"), ctx.get("chaine_id")
    explorer = {"1": "eth", "8453": "base", "42161": "arbitrum", "10": "optimism"}.get(str(chain))
    if creator and explorer:
        url = f"https://{explorer}.blockscout.com/api/v2/addresses/{creator}/transactions?filter=to"
        d = http.try_json(url, ttl=86400)
        if d and d.get("items"):
            first = d["items"][-1]
            f = first.get("from") or {}
            tag = f.get("name") or ((f.get("public_tags") or [{}])[0].get("display_name"))
            out.append(fact("Financeur du déployeur", f"Déployeur {creator} approvisionné par {f.get('hash')}" + (f" ({tag})" if tag else " (non étiqueté)"),
                            f"https://{explorer}.blockscout.com/tx/{first['hash']}"))
    holders = [h for h in sec.get("holders", []) if h.get("tag")]
    if holders:
        out.append(fact("Gros détenteurs identifiés", ", ".join(f"{h['tag']} {float(h['percent']):.1%}" for h in holders[:5]),
                        f"https://api.gopluslabs.io/api/v1/token_security/{chain}?contract_addresses={addr}"))
    return out


def multisig(p, ctx):
    from . import security
    sec, cid = ctx.get("goplus") or {}, ctx.get("chaine_id")
    if str(cid) not in security.RPCS:
        return []
    cands = [sec.get("owner_address"), sec.get("creator_address")]
    cands += [h.get("address") for h in sec.get("holders", []) if int(h.get("is_contract") or 0)][:4]
    out = []
    for addr in dict.fromkeys(a for a in cands if a):
        info = security.safe_info(addr, cid)
        if info:
            cmd = f"""curl -s -X POST -H 'Content-Type: application/json' {security.RPCS[str(cid)]} -d '{{"jsonrpc":"2.0","id":1,"method":"eth_call","params":[{{"to":"{addr}","data":"0xa0e67e2b"}},"latest"]}}'"""
            out.append(fact("Multisig", f"Multisig {addr} : {info['seuil']} signatures sur {len(info['signataires'])} "
                            f"({', '.join(s[:10] for s in info['signataires'][:5])}…)",
                            f"https://api.gopluslabs.io/api/v1/token_security/{cid}?contract_addresses={ctx.get('adresse')}", commande=cmd))
    return out[:2]


def treasury(p, ctx):
    for slug in (p["slug"], (projects.extra(p).get("parent") or "").replace("parent#", "")):
        url = f"https://api.llama.fi/treasury/{slug}"
        d = http.try_json(url, ttl=86400) if slug else None
        if d:
            break
    tv = (d or {}).get("currentChainTvls") or {}
    total = sum(v for k, v in tv.items() if "-" not in k and k != "OwnTokens")
    if not total and not tv.get("OwnTokens"):
        return []
    from .market import money
    return [fact("Trésorerie", f"Trésorerie suivie on-chain : {money(total)} hors token propre, {money(tv.get('OwnTokens') or 0)} en token propre", url)]


def jobs(p, ctx):
    slug = _domain(p).split(".")[0]
    urls = [("https://boards-api.greenhouse.io/v1/boards/{}/jobs", lambda d: d["jobs"], "title", "absolute_url"),
            ("https://api.lever.co/v0/postings/{}?mode=json", lambda d: d, "text", "hostedUrl"),
            ("https://api.ashbyhq.com/posting-api/job-board/{}", lambda d: d["jobs"], "title", "jobUrl")]
    for tpl, lst, tk, lk in urls:
        d = http.try_json(tpl.format(slug), ttl=86400)
        if not d:
            continue
        try:
            hits = [j for j in lst(d) if JOB.search(j.get(tk, ""))]
        except (KeyError, TypeError):
            continue
        if hits:
            return [fact("Offres d'emploi", "Postes ouverts : " + " ; ".join(j[tk] for j in hits[:4]), hits[0].get(lk) or tpl.format(slug))]
    return []


def rdap(p, ctx):
    dom = _domain(p)
    d = http.try_json(f"https://rdap.org/domain/{dom}", ttl=86400 * 7)
    if not d:
        return []
    ev = {e["eventAction"]: e["eventDate"][:10] for e in d.get("events", [])}
    return [fact("RDAP", f"Domaine {dom} enregistré le {ev.get('registration', 'inconnu')}", f"https://rdap.org/domain/{dom}")]


def investigate(p, ctx):
    facts, empty = [], []
    for name, fn in PISTES.items():
        try:
            res = fn(p, ctx)
        except Exception as e:
            empty.append(f"{name} : inaccessible ({type(e).__name__})")
            continue
        if res:
            facts += res
        else:
            empty.append(f"{name} : rien")
        db.beat("analyste", f"enquête {p['nom']} : {name}")
    for i, f in enumerate(facts):
        f["id"] = i
    return facts, empty


BACKING = r"(we (are )?(invest|led|back)|our investment|we.ve invested|proud to (back|lead|invest)|co-led|led the (round|seed|series))"


def fund_articles(p):
    """Seconde recherche « soutien » : un fonds qui écrit lui-même avoir investi est une source primaire."""
    name = _name(p)
    if len(name) < 4:
        return None
    for r in db.q("SELECT d.url, d.titre, d.texte, d.source FROM docs d JOIN sources s ON s.name=d.source "
                  "WHERE s.groupe='fonds' AND d.texte LIKE ? ORDER BY d.publie DESC LIMIT 30", f"%{name}%"):
        for m in re.finditer(rf"(?<![\w-]){re.escape(name)}(?![\w-])", r["texte"]):
            zone = r["texte"][max(0, m.start() - 200): m.end() + 200]
            if re.search(BACKING, zone, re.I):
                return {"fonds": r["source"], "url": r["url"], "extrait": zone}
    return None


def _sitemap(url, depth=0):
    """[(adresse, date de modification)] d'un plan de site, index compris."""
    try:
        s, _, body = http.fetch(url, ttl=6 * 3600, timeout=30)
    except Exception:
        return []
    if s >= 400:
        return []
    xml = body.decode("utf-8", "replace")
    if "<sitemapindex" in xml:
        kids = re.findall(r"<loc>\s*(.*?)\s*</loc>", xml)[:6] if depth < 1 else []
        return [x for k in kids for x in _sitemap(k.replace("&amp;", "&"), depth + 1)]
    out = []
    for block in re.findall(r"<url>(.*?)</url>", xml, re.S):
        loc, mod = re.search(r"<loc>\s*(.*?)\s*</loc>", block), re.search(r"<lastmod>\s*([\d-]{10})", block)
        if loc:
            out.append((loc.group(1).replace("&amp;", "&"), mod.group(1) if mod else None))
    return out


def recent_pages(urls, days, today):
    """Pages modifiées récemment. Si presque tout porte la même date, c'est une reconstruction du site : ignoré."""
    dated = [(u, m) for u, m in urls if m]
    if len(dated) > 5:
        top = max(sum(m == x for _, m in dated) for x in {m for _, m in dated})
        if top > len(dated) * 0.6:
            return []
    since = (today - timedelta(days=days)).date().isoformat()
    return sorted(((u, m) for u, m in dated if m >= since), key=lambda x: x[1], reverse=True)


STOP = {"with", "their", "from", "that", "this", "into", "for", "the", "and", "problem", "systems", "additional", "find", "pay"}


def find_terms(t, terms):
    """Une expression entière, sinon deux mots significatifs différents à moins de 300 caractères."""
    for term in terms:
        m = re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", t, re.I)
        if m:
            return m
    words = {w for term in terms for w in re.findall(r"[A-Za-z]+", term) if (len(w) >= 4 or w.isupper()) and w.lower() not in STOP}
    if len(words) < 2:
        return None
    hits = list(re.finditer(r"(?<![\w-])(" + "|".join(sorted(words, key=len, reverse=True)) + r")(?![\w-])", t, re.I))
    for a, b in zip(hits, hits[1:]):
        if a.group(1).lower() != b.group(1).lower() and b.start() - a.start() < 300:
            return a
    return None


def docs_changes(p, ctx):
    """Empreinte : ce qui vient d'apparaître ou de changer dans la documentation et le site, lié au problème."""
    dom = _domain(p)
    if not dom:
        return []
    hosts = [f"docs.{dom}", dom] + [text.domain(l) for l in ctx.get("links", []) if re.match(r"https?://docs\.", l)]
    urls = []
    for h in list(dict.fromkeys(hosts))[:4]:
        urls += _sitemap(f"https://{h}/sitemap.xml")
    if not urls:
        return []
    key = f"docs:{p['slug']}"
    old = db.one("SELECT valeur FROM instantanes WHERE cle=?", key)
    known_urls = set(json.loads(old["valeur"])) if old else None
    db.run("INSERT OR REPLACE INTO instantanes VALUES(?,?,?)", key, db.iso(), json.dumps(sorted(u for u, _ in urls)))
    new = [(u, m, "nouvelle page") for u, m in urls if known_urls and u not in known_urls]
    changed = [(u, m, "page modifiée") for u, m in recent_pages(urls, 60, db.now())]
    terms = [t for t in ctx.get("mots", []) if len(t) > 3]
    cands = list(dict((u, (u, m, k)) for u, m, k in changed + new).values())
    cands.sort(key=lambda c: (c[2] == "nouvelle page", sum(t.lower() in c[0].lower() for t in terms), c[1] or ""), reverse=True)
    out = []
    for url, mod, kind in cands[:12]:
        try:
            s, ctype, body = http.fetch(url, ttl=86400, timeout=30)
        except Exception:
            continue
        if s >= 400 or "html" not in ctype:
            continue
        title, t = text.html_text(body.decode("utf-8", "replace"))[:2]
        hit = find_terms(t, terms)
        if not hit and kind != "nouvelle page":
            continue
        i = hit.start() if hit else 0
        extrait = " ".join(t[max(0, i - 150): i + 250].split())
        out.append(fact("Documentation récente", f"{kind} « {title[:80]} »" + (f" ({mod})" if mod else "") + f" : {extrait}",
                        url, date=mod, extrait=" ".join(t[i:i + 80].split())))
        if len(out) >= 3:
            break
    return out


def npm_packages(p, ctx):
    """Paquets de code publiés récemment par le projet (équivalent gratuit de l'activité GitHub)."""
    name, dom = _name(p).lower().replace(" ", ""), _domain(p)
    d = http.try_json(f"https://registry.npmjs.org/-/v1/search?text={quote(name)}&size=20", ttl=86400) or {}
    since = (db.now() - timedelta(days=60)).date().isoformat()
    out = []
    for o in d.get("objects", []):
        pk = o["package"]
        links = " ".join(str(v) for v in (pk.get("links") or {}).values())
        official = (dom and dom in links) or pk["name"].startswith(f"@{name}/") or pk["name"].startswith(f"@{name}-")
        when = (pk.get("date") or "")[:10]
        if official and when >= since:
            out.append(fact("Paquet de code", f"Paquet {pk['name']} publié le {when} : {(pk.get('description') or 'sans description')[:200]}",
                            f"https://www.npmjs.com/package/{pk['name']}", date=when, extrait=pk["name"]))
    return out[:3]


def fallback_reported(name, terms, ours):
    """GDELT muet : on compte dans nos propres sources de presse et sur Hacker News (vérification plus faible)."""
    hn_url = f"https://hn.algolia.com/api/v1/search?query={quote(name + ' ' + (terms or ''))}&tags=story"
    corpus = db.one("SELECT COUNT(*) n FROM docs d JOIN sources s ON s.name=d.source WHERE s.groupe IN ('media','fonds','recherche')")["n"]
    hn = http.try_json(hn_url, ttl=86400)
    if corpus < 300 or hn is None:  # trop peu de matière pour conclure
        return None, hn_url, ours
    hits = sum(name.lower() in (h.get("title") or "").lower() for h in hn.get("hits", []))
    return ours + hits <= 2, hn_url, ours + hits


def little_reported(p, terms):
    """Le fait est-il déjà repris par des médias ? True = peu relevé, None = invérifiable."""
    name = _name(p)
    q = f'"{name}" "{terms}"' if terms else f'"{name}"'
    ours = db.one("SELECT COUNT(DISTINCT source) n FROM docs WHERE texte LIKE ? AND texte LIKE ?", f"%{name}%", f"%{terms or name}%")["n"]
    url = f"https://api.gdeltproject.org/api/v2/doc/doc?query={quote(q)}&mode=artlist&format=json&maxrecords=10&timespan=12months"
    try:
        d = http.get_json(url, ttl=86400)
    except Exception:
        return fallback_reported(name, terms, ours)
    n = len({a.get("domain") for a in d.get("articles", [])})
    return n <= 2 and ours <= 2, url, max(n, ours)


PISTES = {"App Store": appstore, "Google Play": googleplay, "Entité légale et archives": legal, "API de trading / funding": trading_api,
          "Sous-domaines": subdomains, "GitHub": github, "On-chain": onchain, "Multisig": multisig, "Trésorerie": treasury, "Offres d'emploi": jobs, "RDAP": rdap,
          "Documentation récente": docs_changes, "Paquets de code": npm_packages,
          "Portefeuilles de fonds": lambda p, ctx: investors(p)}
