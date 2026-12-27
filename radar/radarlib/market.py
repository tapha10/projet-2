"""Prix, liquidité, fenêtre d'entrée et plan de sortie. Tout est calculé ici, jamais par le modèle."""
import time
from datetime import timedelta
from statistics import median

from . import config, db, http, projects

CG = "https://api.coingecko.com/api/v3"


def quote(gecko_id, ttl=120):
    d = http.try_json(f"{CG}/coins/markets?vs_currency=usd&ids={gecko_id}&price_change_percentage=7d,30d", ttl=ttl)
    if not d:
        return None
    m = d[0]
    return {"prix": m.get("current_price"), "capi": m.get("market_cap") or None, "fdv": m.get("fully_diluted_valuation") or None,
            "volume": m.get("total_volume"), "circulant": m.get("circulating_supply"), "offre": m.get("total_supply"),
            "symbole": (m.get("symbol") or "").upper(), "nom": m.get("name"), "var_30j": m.get("price_change_percentage_30d_in_currency"),
            "lu_le": db.iso(), "lien": f"https://www.coingecko.com/fr/pièces/{gecko_id}"}


def history(gecko_id, days=200):
    """[(timestamp, prix)] quotidiens (API gratuite coins.llama.fi)."""
    start = int(time.time()) - days * 86400
    d = http.try_json(f"https://coins.llama.fi/chart/coingecko:{gecko_id}?start={start - start % 86400}&span={days}&period=1d", ttl=6 * 3600)
    try:
        return [(x["timestamp"], x["price"]) for x in d["coins"][f"coingecko:{gecko_id}"]["prices"]]
    except (KeyError, TypeError):
        return []


def price_at(hist, when):
    if not hist or not when:
        return None
    t = when.timestamp()
    best = min(hist, key=lambda x: abs(x[0] - t))
    return best[1] if abs(best[0] - t) < 3 * 86400 else None


def atr(hist, n=14):
    closes = [p for _, p in hist][-(n + 1):]
    if len(closes) < 3:
        return None
    return sum(abs(b - a) for a, b in zip(closes, closes[1:])) / (len(closes) - 1)


def invalidation(hist, price):
    """Dernier creux significatif (bas local sur 11 jours, sous le prix), sinon prix − 2,5 ATR."""
    closes = [p for _, p in hist][-90:]
    a = atr(hist) or price * 0.08
    for i in range(len(closes) - 6, 4, -1):
        w = closes[i - 5:i + 6]
        if closes[i] == min(w) and closes[i] < price - a:
            if closes[i] > price * 0.45:
                return closes[i], "dernier creux significatif"
            break
    s = price - 2.5 * a
    return max(s, price * 0.5), "2,5 × ATR sous le prix (pas de creux proche)"


def comparables(p, quote_):
    """Capitalisation d'un concurrent similaire (même catégorie DefiLlama, token coté)."""
    e = projects.extra(p)
    peers = []
    for r in db.q("SELECT * FROM projets WHERE categorie=? AND gecko_id IS NOT NULL AND gecko_id!=?", p["categorie"], p["gecko_id"]):
        x = projects.extra(r)
        use = x.get("frais_30j") or 0
        peers.append((use, x.get("tvl") or 0, r["gecko_id"], r["nom"]))
    peers.sort(key=lambda x: (-x[0], -x[1]))
    ids = list(dict.fromkeys(x[2] for x in peers[:12]))
    if not ids:
        return []
    d = http.try_json(f"{CG}/coins/markets?vs_currency=usd&ids={','.join(ids)}", ttl=3600) or []
    return [{"nom": m["name"], "capi": m.get("market_cap"), "fdv": m.get("fully_diluted_valuation"), "id": m["id"]}
            for m in d if m.get("market_cap")]


def target(p, q, hist):
    """T1 : comparaison avec décote, ou résistance. Renvoie (prix, explication) ou (None, raison)."""
    price, decote = q["prix"], config.cfg()["fenetre"]["decote_comparable"]
    out = []
    peers = comparables(p, q)
    if peers and q["capi"]:
        above = sorted([x for x in peers if x["capi"] > q["capi"]], key=lambda x: x["capi"])
        if above:
            ref = above[len(above) // 2] if len(above) > 2 else above[0]
            by_capi = price * ref["capi"] * (1 - decote) / q["capi"]
            by_fdv = price * ref["fdv"] * (1 - decote) / q["fdv"] if ref.get("fdv") and q.get("fdv") else None
            val = min(by_capi, by_fdv) if by_fdv else by_capi
            expl = (f"comparaison {ref['nom']} : capi {money(ref['capi'])} × (1−{decote:.0%}) / capi {money(q['capi'])} → {fp(by_capi)}"
                    + (f" ; en FDV {money(ref['fdv'])} / {money(q['fdv'])} → {fp(by_fdv)}" if by_fdv else " ; FDV inconnue"))
            if val > price * 1.05:
                out.append((val, expl))
    highs = [x for _, x in hist]
    if highs and max(highs) > price * 1.15:
        h = max(highs)
        fdv = f" ; FDV à ce prix {money(q['fdv'] * h / price)}" if q.get("fdv") else ""
        capi = f", capi à ce prix {money(q['capi'] * h / price)}" if q.get("capi") else ""
        out.append((h, f"résistance : plus haut sur {len(highs)} jours {fp(h)}{capi}{fdv}"))
    if not out:
        return None, "aucune comparaison ni résistance au-dessus du prix : objectif non justifiable"
    return min(out, key=lambda x: x[0])  # le plus prudent


def supply_unlocks(gecko_id):
    """Équivalent gratuit des calendriers d'unlock : offre en circulation reconstituée (capi / prix, CoinGecko).
    Repère les marches > seuil et, si elles reviennent chaque mois, estime la suivante. C'est un INDICE."""
    url = f"{CG}/coins/{gecko_id}/market_chart?vs_currency=usd&days=180&interval=daily"
    d = http.try_json(url, ttl=86400)
    if not d:
        return None
    prices = {t // 86400000: v for t, v in d.get("prices", [])}
    supply = [(t // 86400000, c / prices[t // 86400000]) for t, c in d.get("market_caps", []) if c and prices.get(t // 86400000)]
    return analyse_supply(supply, url)


def analyse_supply(supply, url=""):
    """supply = [(numéro de jour, offre)]."""
    if len(supply) < 60:
        return None
    lim = config.cfg()["eliminatoires"]["unlock_max_pct"]
    jumps = []
    for i in range(1, len(supply) - 2):
        before, after = supply[i - 1][1], supply[i + 2][1]
        step = supply[i][1] / before - 1
        # marche durable (pas un bruit de données d'un jour)
        if step * 100 > lim and after / before - 1 > lim / 100 * 0.8 and (not jumps or supply[i][0] - jumps[-1][0] > 10):
            jumps.append((supply[i][0], step * 100))
    now_day = supply[-1][0]
    d30 = [s for day, s in supply if day >= now_day - 30]
    out = {"dilution_30j": (d30[-1] / d30[0] - 1) * 100, "sauts": len(jumps), "url": url, "date": None, "pct": None}
    gaps = [b[0] - a[0] for a, b in zip(jumps, jumps[1:])]
    if gaps and 26 <= median(gaps) <= 35 and now_day - jumps[-1][0] < 45:
        nxt = jumps[-1][0] + round(median(gaps))
        while nxt < now_day:
            nxt += round(median(gaps))
        out["date"] = (db.parse_date("1970-01-01") + timedelta(days=nxt)).date().isoformat()
        out["pct"] = round(median(j[1] for j in jumps), 1)
    return out


def target2(p, q, hist, t1):
    """Second objectif, seulement s'il est justifié : comparable supérieur avec la même décote."""
    decote = config.cfg()["fenetre"]["decote_comparable"]
    if not q.get("capi") or not t1:
        return None
    for ref in sorted(comparables(p, q), key=lambda x: x["capi"]):
        val = q["prix"] * ref["capi"] * (1 - decote) / q["capi"]
        if ref.get("fdv") and q.get("fdv"):
            val = min(val, q["prix"] * ref["fdv"] * (1 - decote) / q["fdv"])
        if val > t1 * 1.25:
            return val, f"comparaison {ref['nom']} (capi {money(ref['capi'])}, décote {decote:.0%}) → {fp(val)}"
    return None


def funding_8h(symbol):
    """Funding le plus élevé ramené à 8 h sur les API publiques (Aster, OKX, Hyperliquid)."""
    out = []
    a = http.try_json(f"https://fapi.asterdex.com/fapi/v1/premiumIndex?symbol={symbol}USDT", ttl=900)
    if isinstance(a, dict) and a.get("lastFundingRate"):
        info = http.try_json("https://fapi.asterdex.com/fapi/v1/fundingInfo", ttl=86400) or []
        hours = next((x.get("fundingIntervalHours", 8) for x in info if x.get("symbol") == f"{symbol}USDT"), 8)
        out.append((float(a["lastFundingRate"]) * 8 / hours, "Aster"))
    o = http.try_json(f"https://www.okx.com/api/v5/public/funding-rate?instId={symbol}-USDT-SWAP", ttl=900)
    if o and o.get("data"):
        out.append((float(o["data"][0]["fundingRate"]), "OKX"))
    h = http.try_json("https://api.hyperliquid.xyz/info", method="POST", json_body={"type": "metaAndAssetCtxs"}, ttl=900)
    if h:
        for meta, ctx in zip(h[0]["universe"], h[1]):
            if meta["name"] == symbol:
                out.append((float(ctx["funding"]) * 8, "Hyperliquid"))
    return max(out) if out else None


def window(price, p0, s, t1, t0, catalyst=None, unlock=None, now=None):
    """Statut 🟢 / 🟠 / 🔴 selon les règles de config.yaml."""
    f = config.cfg()["fenetre"]
    now = now or db.now()
    limits = [(t0 + timedelta(days=f["jours_apres_T0"]), f"{f['jours_apres_T0']} jours après T0")]
    if catalyst:
        limits.append((catalyst - timedelta(hours=f["heures_avant_catalyseur"]), "48 h avant le catalyseur"))
    if unlock:
        limits.append((unlock - timedelta(days=f["jours_avant_unlock"]), "30 jours avant l'unlock"))
    deadline, why = min(limits, key=lambda x: x[0])
    emax = (t1 + f["R"] * s) / (1 + f["R"]) if t1 and s else None
    rise = price / p0 - 1 if p0 else None
    if emax is None or rise is None:
        status = "⚪"
    elif price > emax or rise > f["hausse_orange_max"] or now > deadline:
        status = "🔴"
    elif rise >= f["hausse_verte_max"] or (deadline - now) < timedelta(days=5):
        status = "🟠"
    else:
        status = "🟢"
    return {"statut": status, "emax": emax, "hausse": rise, "date_limite": deadline.isoformat(), "raison_date": why,
            "s": s, "t1": t1, "p0": p0, "t0": t0.isoformat()}


def liquidity(p, q):
    """La position bougerait-elle le prix de plus de 2 % ?"""
    size = config.cfg()["TAILLE_POSITION"]
    lim = config.cfg()["eliminatoires"]["impact_prix_max"]
    d = http.try_json(f"{CG}/coins/{p['gecko_id']}/tickers?depth=true&order=volume_desc", ttl=900) or {}
    best = None
    for t in d.get("tickers", []):
        up = t.get("cost_to_move_up_usd")
        if up and not t.get("is_stale") and not t.get("is_anomaly") and (not best or up > best[0]):
            best = (up, t["market"]["name"])
    link = f"{CG}/coins/{p['gecko_id']}/tickers?depth=true"
    if best and best[0] >= size:
        return True, f"+{lim:.0%} de profondeur = {money(best[0])} sur {best[1]} (position {money(size)})", link
    ds = http.try_json(f"https://api.dexscreener.com/latest/dex/search?q={q['symbole']}", ttl=900) or {}
    addrs = {a.lower() for a in contracts(p).values()}
    liq = max([((x.get("liquidity") or {}).get("usd") or 0, x.get("url")) for x in ds.get("pairs", [])
               if x["baseToken"]["address"].lower() in addrs], default=(0, None))
    if liq[0]:
        impact = 4 * size / liq[0]  # pool x·y=k
        return impact <= lim, f"pool DEX {money(liq[0])} : impact estimé {impact:.1%}", liq[1]
    if best:
        return False, f"+{lim:.0%} de profondeur = {money(best[0])} seulement (position {money(size)})", link
    return None, "liquidité inconnue", link


def contracts(p):
    """{chaîne: adresse} selon CoinGecko."""
    e = projects.extra(p)
    if "plateformes" not in e or not e["plateformes"]:
        d = http.try_json(f"{CG}/coins/{p['gecko_id']}?localization=false&tickers=false&market_data=false&community_data=false&developer_data=false", ttl=86400)
        if d is None:
            return {}
        plats = {k: v for k, v in (d.get("platforms") or {}).items() if k and v}
        links = d.get("links") or {}
        projects.set_extra(p["slug"], plateformes=plats, natif=not plats,
                           homepage=[x for x in links.get("homepage", []) if x])
        return plats
    return e["plateformes"]


def fp(x):
    if x is None:
        return "inconnu"
    return f"{x:,.2f} $" if x >= 1 else f"{x:.4g} $"


def money(x):
    if x is None:
        return "inconnu"
    for unit, d in (("Md$", 1e9), ("M$", 1e6), ("k$", 1e3)):
        if abs(x) >= d:
            return f"{x / d:.1f} {unit}"
    return f"{x:.0f} $"
