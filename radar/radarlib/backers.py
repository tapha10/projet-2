"""Qui est derrière un projet : toutes les sources publiques gratuites, avec leur niveau de preuve.

PROUVÉ      = le fonds l'écrit lui-même (page portefeuille ou article)
ANNONCÉ     = base publique (levées DefiLlama) ou site du projet : à confirmer
DÉCLARÉ     = document légal (conditions d'utilisation, dépôt SEC Form D)
"""
import re
from urllib.parse import quote

from . import db, footprints, http, projects, text

FONDS = ["a16z", "Andreessen Horowitz", "Paradigm", "Pantera", "Multicoin", "Dragonfly", "Polychain", "Framework Ventures", "Electric Capital",
         "Coinbase Ventures", "Binance Labs", "YZi Labs", "OKX Ventures", "Animoca Brands", "Hashed", "Hack VC", "Lightspeed", "Sequoia",
         "Founders Fund", "Galaxy Ventures", "Jump Crypto", "Wintermute", "Delphi Ventures", "Maven11", "Spartan", "Variant", "1kx",
         "Placeholder", "IOSG", "HashKey", "Robot Ventures", "Blockchain Capital", "Lemniscap", "Mechanism Capital", "Circle Ventures",
         "Franklin Templeton", "BlackRock", "ParaFi", "Standard Crypto", "Haun Ventures", "Kraken Ventures", "Bybit", "Mirana"]


ALIAS = {"Binance Labs": "YZi Labs (ex-Binance Labs)"}


def levees(p):
    """Levées publiques (champ « raises » des fiches DefiLlama, gratuites) : protocole et groupe parent."""
    parent = projects.extra(p).get("parent") or ""
    out, seen = [], set()
    for slug in dict.fromkeys([p["slug"], parent.replace("parent#", ""), footprints._name(p).lower().replace(" ", "-")]):
        if not slug:
            continue
        url = f"https://api.llama.fi/protocol/{slug}"
        d = http.try_json(url, ttl=86400) or {}
        for r in d.get("raises") or []:
            # une autre fiche que la sienne n'est acceptée que si DefiLlama la rattache au même groupe
            if slug != p["slug"] and str(r.get("defillamaId")) != parent and slug != parent.replace("parent#", ""):
                continue
            key = (r.get("date"), r.get("round"))
            if key in seen:
                continue
            seen.add(key)
            lead = [ALIAS.get(n, n) for n in r.get("leadInvestors") or []]
            out.append({"date": db.parse_date("1970-01-01").fromtimestamp(r["date"]).date().isoformat() if r.get("date") else None,
                        "tour": r.get("round"), "montant_m": r.get("amount"), "menants": lead,
                        "autres": [ALIAS.get(n, n) for n in r.get("otherInvestors") or []], "source": r.get("source") or url, "url": url})
    return out


def confirmes(p, noms):
    """Recoupement : le fonds lui-même liste-t-il le projet ? {fonds: lien}"""
    out = {f["investisseur"]: f["lien"] for f in footprints.investors(p) if f.get("par_domaine")}
    par_nom = {f["investisseur"]: f["lien"] for f in footprints.investors(p) if not f.get("par_domaine")}
    for fund, url in par_nom.items():  # nom seul : n'est retenu que si la levée cite aussi ce fonds
        if any(text.norm(fund).split()[0] in text.norm(n) for n in noms):
            out.setdefault(fund, url)
    return out


def sur_le_site(p, pages):
    """Fonds connus cités sur les pages du projet, près d'un mot d'investissement."""
    found = {}
    for url, t in pages.items():
        for f in FONDS:
            for m in re.finditer(rf"(?<![\w-]){re.escape(f)}(?![\w-])", t):
                zone = t[max(0, m.start() - 600): m.end() + 300]
                if re.search(r"investor|invest(ed|ment) (in|from|by)|backed by|backers|funding round|raised|led by", zone, re.I) or re.search(r"investor|backer", url, re.I):
                    found.setdefault(f, url)
    return found


def same_company(name, company):
    """« Immunefi Tea Club Ltd » oui ; « BRV Aster Fund II, L.P. » ou « Derive-Ventures I » non."""
    if re.search(r"\b(fund|ventures?|capital|partners|L\.?P\.?|series of|SPV|trust)\b", company, re.I):
        return False
    return re.match(rf"{re.escape(name)}(?![\w-])", company.strip(), re.I) is not None


def form_d(p):
    """Sociétés ayant déclaré une levée à la SEC (Form D) sous le nom du projet."""
    name = footprints._name(p)
    if len(name) < 4:
        return []
    url = f"https://efts.sec.gov/LATEST/search-index?q={quote(chr(34) + name + chr(34))}&forms=D"
    d = http.try_json(url, ttl=86400 * 7) or {}
    out = []
    for h in d.get("hits", {}).get("hits", []):
        who = h["_source"]["display_names"][0].split("  (")[0]
        if not same_company(name, who) or h["_source"]["file_date"] < "2017":
            continue
        adsh, fname = h["_id"].split(":", 1)
        doc = f"https://www.sec.gov/Archives/edgar/data/{int(h['_source']['ciks'][0])}/{adsh.replace('-', '')}/{fname}"
        people = []
        try:  # les dirigeants nécessitent SEC_CONTACT_EMAIL (exigence de la SEC)
            xml = http.get_text(doc, ttl=86400 * 30)
            people = [f"{a} {b}" for a, b in re.findall(r"<firstName>([^<]+)</firstName>\s*(?:<middleName>[^<]*</middleName>\s*)?<lastName>([^<]+)</lastName>", xml)]
        except Exception:
            pass
        out.append({"societe": who, "date": h["_source"]["file_date"], "lien": doc, "dirigeants": list(dict.fromkeys(people))[:12]})
    return out[:3]


def profile(p, pages=None):
    if pages is None:
        pages, _, _ = projects.site_pages(p)
    rs = levees(p)
    noms = list(dict.fromkeys(n for r in rs for n in r["menants"] + r["autres"]))
    ents = {}
    for url, t in pages.items():
        if re.search(r"terms|legal|privacy|tos\b|disclaimer", url, re.I):
            for e in footprints.ENTITY.findall(t):
                if re.search(r"insurance|arbitration|centre|commission|authority|bank|court", e, re.I):
                    continue  # organisme cité dans les conditions, pas la société du projet
                ents.setdefault(e.strip(), url)
    return {"levees": rs, "annonces": noms, "confirmes": confirmes(p, noms), "site": sur_le_site(p, pages),
            "entites": dict(list(ents.items())[:5]), "form_d": form_d(p)}


def show(prof, name):
    out = [f"QUI EST DERRIÈRE {name}"]
    if prof["confirmes"]:
        out.append("[PROUVÉ] fonds qui listent eux-mêmes le projet : " + " ; ".join(f"{k} {v}" for k, v in prof["confirmes"].items()))
    for r in prof["levees"]:
        out.append(f"[ANNONCÉ] levée {r['date'] or '?'} {r['tour'] or ''} " + (f"{r['montant_m']} M$" if r["montant_m"] else "montant inconnu")
                   + f" | menée par : {', '.join(r['menants']) or 'non précisé'} | autres : {', '.join(r['autres']) or '—'}\n           {r['source']}")
    extra = {k: v for k, v in prof["site"].items() if k not in prof["annonces"] and k not in prof["confirmes"]}
    if extra:
        out.append("[À VÉRIFIER] noms cités sur le site près d'un mot d'investissement (parfois des clients ou partenaires) : " + " ; ".join(f"{k} {v}" for k, v in extra.items()))
    for k, v in prof["entites"].items():
        out.append(f"[DÉCLARÉ] société dans les conditions : {k} {v}")
    for f in prof["form_d"]:
        who = ", ".join(f["dirigeants"]) or "noms lisibles avec SEC_CONTACT_EMAIL ou en ouvrant le lien"
        out.append(f"[DÉCLARÉ] SEC Form D ({f['date']}) « {f['societe']} », correspondance par le nom | dirigeants : {who}\n           {f['lien']}")
    if len(out) == 1:
        out.append("Aucune source publique gratuite consultée ne nomme qui que ce soit.")
    return "\n".join(out)
