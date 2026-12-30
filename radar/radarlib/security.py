"""Éliminatoires, quel que soit le score."""
import re

import yaml
from datetime import timedelta

from . import config, db, http, market, projects, text

CHAINS = {"ethereum": "1", "binance-smart-chain": "56", "arbitrum-one": "42161", "base": "8453", "optimistic-ethereum": "10",
          "polygon-pos": "137", "avalanche": "43114", "linea": "59144", "scroll": "534352", "sonic": "146"}
RPCS = {"1": "https://ethereum-rpc.publicnode.com", "8453": "https://base-rpc.publicnode.com",
        "42161": "https://arbitrum-one-rpc.publicnode.com", "10": "https://optimism-rpc.publicnode.com",
        "56": "https://bsc-rpc.publicnode.com", "137": "https://polygon-bor-rpc.publicnode.com"}


def rpc(cid, method, params):
    if str(cid) not in RPCS:
        return None
    d = http.try_json(RPCS[str(cid)], method="POST", json_body={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, ttl=86400)
    return (d or {}).get("result")


def safe_info(addr, cid):
    """Signataires et seuil d'un multisig Safe, lus sur un nœud public."""
    owners = rpc(cid, "eth_call", [{"to": addr, "data": "0xa0e67e2b"}, "latest"])     # getOwners()
    threshold = rpc(cid, "eth_call", [{"to": addr, "data": "0xe75235b8"}, "latest"])  # getThreshold()
    if not owners or not threshold or len(owners) < 130:
        return None
    n = int(owners[66:130], 16)
    signers = ["0x" + owners[130 + 64 * i + 24: 130 + 64 * (i + 1)] for i in range(min(n, 30))]
    return {"signataires": signers, "seuil": int(threshold, 16)} if signers else None


def goplus(plats):
    """(données, chaîne, adresse) pour la première chaîne couverte par GoPlus."""
    for chain, cid in CHAINS.items():
        addr = plats.get(chain)
        if not addr:
            continue
        d = http.try_json(f"https://api.gopluslabs.io/api/v1/token_security/{cid}?contract_addresses={addr}", ttl=3600)
        res = (d or {}).get("result") or {}
        if res:
            return next(iter(res.values())), cid, addr
    addr = plats.get("solana")
    if addr:
        d = http.try_json(f"https://api.gopluslabs.io/api/v1/solana/token_security?contract_addresses={addr}", ttl=3600)
        res = (d or {}).get("result") or {}
        if res:
            return next(iter(res.values())), "solana", addr
    return None, None, None


def is_single_wallet(addr, cid):
    if not addr or re.fullmatch(r"0x0{40}|0x0{36}dead", addr, re.I):
        return False
    code = rpc(cid, "eth_getCode", [addr, "latest"])
    return None if code is None else code in ("0x", "0x0")


def contract_problems(sec, cid):
    """Problèmes du contrat d'après GoPlus. Renvoie (éliminatoires, non_vérifiés)."""
    e = config.cfg()["eliminatoires"]
    bad, unknown = [], []
    if cid == "solana":
        for k, label in (("mintable", "mint"), ("freezable", "gel des comptes")):
            x = sec.get(k) or {}
            if x.get("status") == "1" and len(x.get("authority") or []) == 1:
                bad.append(f"{label} aux mains d'une seule autorité")
        holders = sec.get("holders") or []
    else:
        flag = lambda k: str(sec.get(k)) == "1"
        if flag("is_honeypot") or flag("cannot_sell_all") or flag("cannot_buy"):
            bad.append("contrat non vendable (honeypot)")
        for k in ("buy_tax", "sell_tax"):
            try:
                if float(sec.get(k) or 0) > e["taxe_max"]:
                    bad.append(f"taxe {k} de {float(sec[k]):.0%}")
            except ValueError:
                pass
        if flag("is_mintable") or flag("is_blacklisted") or flag("owner_change_balance"):
            single = is_single_wallet(sec.get("owner_address"), cid)
            if single:
                bad.append("mint ou blacklist aux mains d'une seule adresse")
            elif single is None and sec.get("owner_address"):
                unknown.append("nature du propriétaire (mint/blacklist) non vérifiée")
        if flag("hidden_owner"):
            bad.append("propriétaire caché")
        holders = sec.get("holders") or []
    loose = []
    for h in holders:
        try:
            pct = float(h.get("percent") or 0)
        except ValueError:
            continue
        if not h.get("tag") and not int(h.get("is_contract") or 0) and not int(h.get("is_locked") or 0) \
                and not re.fullmatch(r"0x0{36}(0000|dead)", h.get("address") or "", re.I):
            loose.append(pct)
    if loose and (max(loose) > e["wallet_non_identifie_max"] or sum(loose[:10]) > e["top10_non_identifies_max"]):
        bad.append(f"forte concentration : plus gros wallet non identifié {max(loose):.0%}, top 10 {sum(loose[:10]):.0%}")
    if not holders:
        unknown.append("répartition des détenteurs inconnue")
    return bad, unknown


def official_contract(plats, pages, raw):
    hay = (raw + " ".join(pages.values())).lower()
    for chain, addr in plats.items():
        if addr.lower() in hay:
            url = next((u for u, t in pages.items() if addr.lower() in t.lower()), next(iter(pages), None))
            return chain, addr, url
    return None


def official_contract_deep(plats, site, seen=(), links=()):
    """Deuxième recherche : plan du site et export texte de la documentation officielle."""
    dom = text.domain(site)
    brand = dom.split(".")[0]
    doms = [dom] + sorted({text.domain(u) for u in seen if len(brand) >= 5 and text.domain(u).split(".")[0] == brand} - {dom})
    urls = [u for d in doms[:3] for u in (f"https://docs.{d}/llms-full.txt", f"https://docs.{d}/sitemap.xml", f"https://{d}/llms-full.txt")]
    found = {}
    # liens « token / claim / contrat » vus sur des pages du même propriétaire
    todo = sorted((x for x in links if text.domain(x).split(".")[0] == brand and re.search(r"claim|token|contract|address|deploy", x, re.I)),
                  key=lambda x: (0 if re.search(r"claim|contract|address", x, re.I) else 1, len(x)))[:8]
    for u in urls:
        try:
            s, _, body = http.fetch(u, ttl=86400, timeout=25)
        except Exception:
            continue
        if s >= 400:
            continue
        t = body.decode("utf-8", "replace")
        if u.endswith(".xml"):
            todo += [x for x in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", t) if re.search(r"token|contract|address|deploy", x, re.I)][:6]
        else:
            found[u] = t
    for u in dict.fromkeys(todo):
        try:
            s, _, body = http.fetch(u, ttl=86400, timeout=25)
            if s < 400:
                found[u] = body.decode("utf-8", "replace")
        except Exception:
            pass
    return official_contract(plats, found, "")


def coordinated_pump(symbol, name):
    """Plusieurs comptes avec le même texte en 48 h."""
    since = db.iso(db.now() - timedelta(hours=48))
    rows = [r for r in db.q("SELECT auteur, simhash, texte FROM docs WHERE vu>=? AND simhash IS NOT NULL AND (texte LIKE ? OR texte LIKE ?)",
                            since, f"%${symbol}%", f"%{name}%")
            if f"${symbol}" in r["texte"] or text.mentions_word(name, r["texte"])]
    n = config.cfg()["eliminatoires"]["messages_identiques_min_auteurs"]
    for a in rows:
        authors = {b["auteur"] for b in rows if b["auteur"] and text.hamming(a["simhash"], b["simhash"]) <= 3}
        if len(authors) >= n:
            return True
    return False


CLIFF = re.compile(r"unlocks? at the end of the first year|(one[- ]year|1[- ]year|12[- ]months?) cliff|cliff of (one year|1 year|12 months)", re.I)


def first_year_cliff(pages, listed, today, horizon):
    """(date, page) du premier déblocage annuel s'il tombe dans l'horizon. listed = date de première cotation."""
    if not listed:
        return None
    due = listed + timedelta(days=365)
    if not today <= due <= today + timedelta(days=horizon):
        return None
    for url, t in pages.items():
        if CLIFF.search(" ".join(t.split())):
            return due.date().isoformat(), url
    return None


def manual_unlock(slug, today, path=None):
    """Prochain déblocage mensuel noté à la main dans unlocks.yaml."""
    path = path or config.ROOT / "unlocks.yaml"
    u = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(slug) if path.exists() else None
    if not u:
        return None
    y, m = today.year, today.month
    for _ in range(3):
        due = today.replace(year=y, month=m, day=min(u["jour"], 28))
        if due >= today and str(u["debut"]) <= due.date().isoformat() <= str(u["fin"]):
            return {"date": due.date().isoformat(), "pct": u["pct"], "url": u["url"], "estime": True}
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return None


def listing_date(gecko_id):
    """Première cotation, seulement si elle date de moins d'un an (au-delà, l'historique gratuit est tronqué)."""
    d = http.try_json(f"https://api.coingecko.com/api/v3/coins/{gecko_id}/market_chart?vs_currency=usd&days=365&interval=daily", ttl=86400)
    if not d or not d.get("prices"):
        return None
    first = db.parse_date("1970-01-01") + timedelta(milliseconds=d["prices"][0][0])
    return first if (db.now() - first).days < 363 else None


def check(p, q, pages, raw, unlock, links=()):
    """Renvoie {eliminatoires, non_verifies, contrat, goplus...}."""
    plats = market.contracts(p)
    native = projects.extra(projects.get(p["slug"])).get("natif")
    out = {"eliminatoires": [], "non_verifies": [], "contrat": None, "goplus": None, "chaine_id": None, "adresse": None}
    if plats:
        sec, cid, addr = goplus(plats)
        out.update(goplus=sec, chaine_id=cid, adresse=addr)
        if sec is None:
            out["non_verifies"].append("sécurité du contrat non vérifiable (chaîne non couverte ou API indisponible)")
        else:
            bad, unk = contract_problems(sec, cid)
            out["eliminatoires"] += bad
            out["non_verifies"] += unk
        off = official_contract(plats, pages, raw) or official_contract_deep(plats, p["url"], pages, links)
        if off:
            out["contrat"] = {"chaine": off[0], "adresse": off[1], "lien": off[2]}
        else:
            out["eliminatoires"].append("adresse du contrat non confirmée par le site officiel (risque de faux token)")
    elif native:
        out["contrat"] = {"chaine": "actif natif", "adresse": "pas de contrat (actif natif)", "lien": p["url"]}
    else:
        out["non_verifies"].append("adresses de contrat indisponibles")
    ok, detail, link = market.liquidity(p, q)
    out["liquidite"] = {"detail": detail, "lien": link}
    if ok is False:
        out["eliminatoires"].append("liquidité trop faible : " + detail)
    elif ok is None:
        out["non_verifies"].append(detail)
    e = config.cfg()["eliminatoires"]
    if unlock and unlock.get("date") and (unlock.get("pct") or 0) > e["unlock_max_pct"]:
        d = db.parse_date(unlock["date"])
        if d and db.now() <= d <= db.now() + timedelta(days=e["unlock_horizon_jours"]):
            out["eliminatoires"].append(f"unlock de {unlock['pct']} % le {unlock['date'][:10]}")
    noted = manual_unlock(p["slug"], db.now())
    if noted and noted["pct"] > e["unlock_max_pct"] and db.parse_date(noted["date"]) <= db.now() + timedelta(days=e["unlock_horizon_jours"]):
        out["unlock"] = noted
        out["eliminatoires"].append(f"déblocage d'environ {noted['pct']} % de l'offre en circulation le {noted['date']}")
    cliff = p["gecko_id"] and first_year_cliff(pages, listing_date(p["gecko_id"]), db.now(), e["unlock_horizon_jours"])
    if cliff:
        out["unlock"] = {"date": cliff[0], "pct": None, "url": cliff[1], "estime": True}
        out["eliminatoires"].append(f"premier déblocage de fin de première année vers le {cliff[0]} (montant à lire : {cliff[1]})")
    if coordinated_pump(q["symbole"], p["nom"]):
        out["eliminatoires"].append("plusieurs comptes poussent le token avec le même texte (pump organisé)")
    return out
