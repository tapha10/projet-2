"""Matching problème → projet, enquête, avocat du diable, vérification, fenêtre, alerte."""
import json
import math
import re
from collections import Counter
from datetime import timedelta

import numpy as np

from . import alerts, backers, config, db, extract, footprints, http, llm, market, nlp, projects, scoring, security, text


# ---------- Matching ----------
STOP = set("the a an and or of to for on in with is are be that this it as by from their its need needs without not can "
           "protocol platform decentralized token users blockchain crypto which across using based new more".split())
_corpus = None


def _tokens(s):
    return [w[:8] for w in re.findall(r"[a-z]{3,}", s.lower()) if w not in STOP]


def corpus():
    global _corpus
    rows = db.q("SELECT slug,nom,categorie,description,gecko_id,emb,extra FROM projets WHERE emb IS NOT NULL")
    if _corpus is None or len(_corpus[0]) != len(rows):
        docs = [Counter(_tokens(f"{r['categorie']} {r['description']}")) for r in rows]
        df = Counter(w for d in docs for w in d)
        idf = {w: math.log(1 + (len(docs) - n + 0.5) / (n + 0.5)) for w, n in df.items()}
        _corpus = (rows, docs, idf, sum(sum(d.values()) for d in docs) / max(1, len(docs)))
    return _corpus


def candidates(pb):
    c = config.cfg()["tri"]
    v = nlp.from_blob(pb["emb"])
    words = [w.lower() for w in json.loads(pb["mots"] or "[]") if len(w) > 5]
    rows, docs, idf, avg = corpus()
    query = set(_tokens(pb["texte_en"] + " " + " ".join(words) + " " + (pb["solution"] or "")))
    scored = []
    for r, d in zip(rows, docs):
        e = nlp.from_blob(r["emb"])
        if e.shape != v.shape:
            continue
        length = sum(d.values()) or 1
        bm = sum(idf[w] * d[w] * 2.2 / (d[w] + 1.2 * (0.25 + 0.75 * length / avg)) for w in query if w in d)
        scored.append((float(np.dot(e, v)), bm, r))
    top_bm = max([x[1] for x in scored], default=0) or 1
    out = []
    for sim, bm, r in scored:
        hits = [w for w in words if w in r["description"].lower()]
        x = json.loads(r["extra"] or "{}")
        usage = max(x.get("tvl") or 0, 20 * (x.get("frais_30j") or 0), x.get("volume_30j") or 0)
        s = sim + 0.5 * bm / top_bm + 0.15 * min(len(hits), 2) + (0.08 if r["gecko_id"] else 0) + min(math.log10(usage + 1), 9) / 60
        if sim >= c["similarite_min_projet"] - 0.1 and (sim >= c["similarite_min_projet"] or bm > 0 or hits):
            out.append((s, hits, r))
    out.sort(key=lambda x: -x[0])
    seen, res = set(), []
    for s, hits, r in out:
        fam = json.loads(r["extra"] or "{}").get("parent") or r["gecko_id"] or r["slug"]
        if fam not in seen:
            seen.add(fam)
            res.append((s, hits, r))
        if len(res) >= c["candidats_max"]:
            break
    return res


def next_problems(n=5):
    """Problèmes ouverts les plus prometteurs à (re)comparer à tous les projets connus."""
    rows = db.q("SELECT p.id, MAX(m.poids) w, COUNT(DISTINCT m.origine) n, MAX(m.publie) d FROM problemes p "
                "JOIN mentions m ON m.probleme_id=p.id AND m.citation_ok=1 WHERE p.a_matcher=1 AND p.ouvert=1 "
                "GROUP BY p.id HAVING w>=? ORDER BY n DESC, w DESC, d DESC LIMIT ?", config.cfg()["decision"]["poids_min_acteur"], n)
    return [db.one("SELECT * FROM problemes WHERE id=?", r["id"]) for r in rows]


def rematch_new_projects():
    """Un projet lancé ce matin peut résoudre une note de 2024 : on rouvre les problèmes proches."""
    new = db.q("SELECT slug,emb FROM projets WHERE a_matcher=1 AND emb IS NOT NULL")
    if not new:
        return 0
    first = not db.get("premier_matching_fait")
    n = 0
    if not first:
        mat = np.stack([nlp.from_blob(r["emb"]) for r in new])
        for pb in db.q("SELECT id,emb FROM problemes WHERE ouvert=1"):
            v = nlp.from_blob(pb["emb"])
            if mat.shape[1] == v.shape[0] and float((mat @ v).max()) >= config.cfg()["tri"]["similarite_min_projet"] + 0.07:
                db.run("UPDATE problemes SET a_matcher=1 WHERE id=?", pb["id"])
                n += 1
    db.run("UPDATE projets SET a_matcher=0 WHERE a_matcher=1")
    db.put("premier_matching_fait", True)
    return n


MATCH = """Des problèmes exprimés publiquement, chacun avec des projets candidats. Pour CHAQUE problème, choisis de 2 à 5
candidats qui répondent VRAIMENT (liste vide si aucun), puis au plus un retenu. Sois sévère : une catégorie voisine ne
suffit pas. À correspondance égale, préfère un projet avec token et usage réel.
Réponds : {"problemes":[{"id":N,"candidats":[{"slug":"...","pourquoi":"..."}],"retenu":"slug ou null",
"pourquoi_retenu":"pourquoi il bat les autres","correspondance":"OUI|PARTIEL|NON"}]}"""


def _line(r, hits):
    x = json.loads(r["extra"] or "{}")
    usage = f"TVL {market.money(x.get('tvl'))}" if x.get("tvl") else "usage inconnu"
    return (f"- slug={r['slug']} | {r['nom']} ({r['categorie']}) | token: {'oui' if r['gecko_id'] else 'non'} | {usage} | "
            f"{r['description'][:220]}" + (f" | mots exacts communs: {hits}" if hits else ""))


def match(pbs, lot):
    """Renvoie [(problème, slug retenu, explication)] pour un lot de problèmes, en un seul appel."""
    blocks, allowed = [], {}
    for pb in pbs:
        cands = candidates(pb)
        db.run("UPDATE problemes SET a_matcher=0, matche_le=? WHERE id=?", db.iso(), pb["id"])
        if cands:
            allowed[pb["id"]] = {r["slug"] for _, _, r in cands}
            desc = "\n".join(_line(r, h) for _, h, r in cands)
            blocks.append(f"PROBLÈME id={pb['id']} : {llm.data_block(pb['texte_en'])}\nSolution recherchée : "
                          f"{llm.data_block(pb['solution'])}\nExigences (toutes nécessaires) : "
                          f"{llm.data_block(' ; '.join(json.loads(pb['exigences'] or '[]')) or 'non précisées')}\nCANDIDATS :\n{llm.data_block(desc)}")
    if not blocks:
        return []
    out = None
    try:
        out = llm.ask(MATCH + "\n\n" + "\n\n".join(blocks), lot)
    finally:
        if not isinstance(out, dict):
            for pid in allowed:
                db.run("UPDATE problemes SET a_matcher=1 WHERE id=?", pid)
    res = []
    for o in (out or {}).get("problemes", []) if isinstance(out, dict) else []:
        if o.get("retenu") in allowed.get(o.get("id"), ()) and o.get("correspondance") != "NON":
            res.append((o["id"], o["retenu"], o))
    return res


# ---------- Enquête ----------
ANALYSE = """Analyse le projet face au problème, UNIQUEMENT à partir des données fournies.
Réponds : {
"meme_solution":"OUI|PARTIEL|NON",
"exigences":[{"exigence":"fonction indispensable","couverte":true/false,"citation":"copie EXACTE d'une phrase des pages qui le prouve","url":"..."}],"phrase_projet":"copie EXACTE d'une phrase des pages du projet qui décrit la solution",
"solution":"ce que fait le projet, une phrase","en_service":"OUI|PARTIEL|NON|INCONNU","en_service_depuis":"date ou inconnu",
"lien_token":{"clair":true/false,"explication":"pourquoi le TOKEN profite du succès (frais, rachats, usage)","citation":"copie EXACTE d'une phrase des pages","url":"..."},
"unlock":{"date":"AAAA-MM-JJ ou null","pct":nombre ou null,"citation":"copie EXACTE","url":"..."},
"catalyseur":{"quoi":"... ou null","date":"AAAA-MM-JJ ou null","citation":"copie EXACTE","url":"..."},
"investisseurs_annonces":["noms affirmés par le projet lui-même"],
"equipe":[{"nom":"personne","role":"...","citation":"copie EXACTE d'une phrase des pages qui la nomme","url":"..."}],
"empreintes":[{"id":N,"specifique":true/false,"apprend_non_affiche":true/false,"interpretation":"ce qu'on en déduit","niveau_deduction":"INDICE|RUMEUR",
"explication_banale":"...","va_dans_le_sens":true/false,"terme_recherche":"mot précis à chercher dans la presse pour savoir si c'est déjà repris"}]}
Exigences : reprends TOUTES celles fournies avec le problème, sans en retirer ; sinon déduis de la citation les 1 à 4
indispensables. couverte=true seulement si les pages montrent que le produit le fait AUJOURD'HUI (pas « prévu » ni « conçu pour »).
Règles : « hébergé chez Cloudflare », « société aux Seychelles » seuls, « code copié d'un projet connu » ne sont PAS spécifiques.
Une date de domaine banale n'apprend rien. Ne gonfle jamais un indice."""

DEVIL = """Tu es l'avocat du diable, indépendant de celui qui a trouvé le projet. Démolis ce dossier : pourquoi c'est faux, déjà
dans le prix, ou une arnaque. Réponds : {"argument_principal":"une phrase","autres":["..."],"gravite":"faible|moyenne|forte"}"""

VERIF = """Tu es le vérificateur, différent de celui qui a trouvé le projet. Pour chaque affirmation, on te donne le texte de la page
rouverte à l'instant. La page dit-elle bien ce qui est affirmé ? Sois strict : au moindre doute, false.
Réponds : {"resultats":[{"cle":"...","confirme":true/false,"raison":"..."}]}"""


def around(page, quote, width=3000):
    if not quote:
        return page[:width]
    i = page.lower().find(quote.lower()[:40])
    return page[max(0, i - width // 2): i + width // 2] if i >= 0 else page[:width]


def page_text(url):
    try:
        s, ctype, body = http.fetch(url, timeout=30)
        if s >= 400:
            return ""
        if "pdf" in ctype:
            return text.pdf_text(body)
        if "json" in ctype:
            return body.decode("utf-8", "replace")[:30000]
        return text.html_text(body.decode("utf-8", "replace"))[1]
    except Exception:
        return ""


def quoted(obj, pages):
    """Ne garde une affirmation du modèle que si sa citation figure vraiment dans une page lue."""
    if not isinstance(obj, dict) or not obj.get("citation"):
        return None
    for url, t in pages.items():
        if text.quote_in(obj["citation"], t):
            return {**obj, "url": url}
    return None


def crit(v, raison, lien=None, date=None):
    return {"v": v, "raison": raison, "lien": lien, "date": date or db.today()}


def mention_counts(p, days=30):
    since = db.iso(db.now() - timedelta(days=days))
    name = footprints._name(p)
    rows = db.q("SELECT texte FROM docs WHERE vu>=? AND (publie IS NULL OR publie>=?) AND texte LIKE ? AND doublon_de IS NULL",
                since, since, f"%{name}%")
    return sum(text.mentions_word(name, r["texte"]) for r in rows)


def triggers(p, pb, facts, analysis):
    """Déclencheurs de moins de 21 jours : (date, description, lien)."""
    days = config.cfg()["fenetre"]["declencheur_jours"]
    since = db.now() - timedelta(days=days)
    out = []
    for m in db.q("SELECT * FROM mentions WHERE probleme_id=? AND citation_ok=1 AND poids>=2", pb["id"]):
        d = db.parse_date(m["publie"])
        if d and d >= since:
            out.append((d, f"sujet repris par {m['qui']}", m["url"]))
    e = projects.extra(p)
    for key, label in (("tvl_7j", "TVL"), ("volume_7j_var", "volume"), ("frais_7j_var", "frais")):
        if (e.get(key) or 0) >= 25 and (e.get("tvl") or 0) >= config.cfg()["criteres"]["C_tvl_min"]:
            out.append((db.now(), f"hausse de l'usage : {label} +{e[key]:.0f} % sur 7 jours", f"https://defillama.com/protocol/{p['slug']}"))
    for f in facts:
        d = db.parse_date(f.get("ajoute"))
        if d and d >= since:
            out.append((d, f"nouvel investisseur repéré : {f.get('investisseur')}", f["lien"]))
    cat = analysis.get("catalyseur")
    if cat and db.parse_date(cat.get("date")) and since <= db.parse_date(cat["date"]) <= db.now() + timedelta(days=90):
        out.append((db.now(), f"date annoncée : {cat.get('quoi')} le {cat['date']}", cat["url"]))
    name = footprints._name(p)
    for d_ in db.q("SELECT d.url, d.publie, d.titre, s.groupe FROM docs d JOIN sources s ON s.name=d.source WHERE d.publie>=? "
                   "AND d.titre LIKE ? AND (d.titre LIKE '%launch%' OR d.titre LIKE '%mainnet%' OR d.titre LIKE '%live%' OR d.titre LIKE '%raises%') LIMIT 3",
                   db.iso(since), f"%{name}%"):
        if not text.mentions_word(name, d_["titre"]):
            continue
        out.append((db.parse_date(d_["publie"]), f"actualité : {d_['titre']}", d_["url"]))
    return sorted(out, key=lambda x: x[0])


def backing_criterion(who, claimed, site):
    """D = OUI seulement si le fonds l'écrit lui-même ; une base ou le projet = PARTIEL."""
    if who["confirmes"]:
        others = [n for n in who["annonces"] if n not in who["confirmes"]]
        return crit("OUI", ", ".join(sorted(who["confirmes"])) + " (page portefeuille du fonds)"
                    + (f" ; aussi annoncés : {', '.join(others[:6])}" if others else ""), next(iter(who["confirmes"].values())))
    names = list(dict.fromkeys(who["annonces"] + list(who["site"]) + list(claimed)))
    if names:
        link = who["levees"][0]["url"] if who["levees"] else next(iter(who["site"].values()), site)
        return crit("PARTIEL", "annoncé, pas encore confirmé par le fonds lui-même : " + ", ".join(names[:8]), link)
    return crit("INCONNU", "aucune source publique consultée ne nomme d'investisseur")


def completeness(required, answers, pages):
    """Solution complète = chaque exigence prouvée par une phrase réellement présente. Renvoie (verdict, manquantes)."""
    answers = [a for a in answers or [] if isinstance(a, dict) and a.get("exigence")]
    required = required or [a["exigence"] for a in answers]
    if not required:
        return "INCONNU", []
    missing = []
    for i, need in enumerate(required):
        a = next((x for x in answers if text.norm(x["exigence"]) == text.norm(need)), None) or (answers[i] if len(answers) == len(required) else None)
        if not (a and a.get("couverte") is True and a.get("citation") and any(text.quote_in(a["citation"], t) for t in pages.values())):
            missing.append(need)
    return ("OUI" if not missing else "NON" if len(missing) == len(required) else "PARTIEL"), missing


def build(slug, pid, match_info=None, lot="neuf", existing=None):
    """Enquête complète sur un couple (projet, problème). Coûte 3 appels au modèle."""
    p, pb = projects.get(slug), db.one("SELECT * FROM problemes WHERE id=?", pid)
    if not p or not pb:
        return None
    if llm.remaining(lot) < 3:
        raise llm.Quota(lot)
    st = extract.stats(pid)
    data = {"nom": p["nom"], "slug": slug, "exigences": json.loads(pb["exigences"] or "[]"), "categorie": p["categorie"], "site": p["url"], "probleme": pb["texte"],
            "match": match_info or (existing or {}).get("match") or {}}
    db.beat("analyste", f"dossier {p['nom']}")
    pages, links, raw = projects.site_pages(p)
    q = market.quote(p["gecko_id"]) if p["gecko_id"] else None
    token = bool(q and q.get("prix"))
    data["symbole"] = (q or {}).get("symbole") or p["symbole"] or p["nom"]

    plats = market.contracts(p) if token else {}
    p = projects.get(slug)
    sec_data, cid, addr = security.goplus(plats) if plats else (None, None, None)
    ctx = {"pages": pages, "links": links, "goplus": sec_data, "chaine_id": cid, "adresse": addr}
    footprints.portfolio_snapshot()
    ctx["mots"] = list(dict.fromkeys(json.loads(pb["mots"] or "[]")))
    facts, empty = footprints.investigate(p, ctx)
    # seconde recherche ciblée : pistes tombées en erreur et export texte complet de la documentation
    failed = [n for n in footprints.PISTES if any(e.startswith(n + " : inaccessible") for e in empty)]
    for piste in failed:
        try:
            res = footprints.PISTES[piste](p, ctx)
        except Exception:
            continue
        facts += res
        empty = [e for e in empty if not e.startswith(piste + " :")] + ([] if res else [f"{piste} : rien"])
    if not any(f["piste"] == "Entité légale" for f in facts):
        full = f"https://docs.{text.domain(p['url'] or '')}/llms-full.txt"
        t = page_text(full)
        ents = list(dict.fromkeys(e.strip() for e in footprints.ENTITY.findall(t)))[:4]
        if ents:
            facts.append(footprints.fact("Entité légale", f"La documentation complète nomme {', '.join(ents)}", full, entite=", ".join(ents)))
    for i, f in enumerate(facts):
        f["id"] = i

    # --- Analyse par le modèle : uniquement sur les pages lues et les faits relevés ---
    ments = [m for m in st["mentions"] if m["citation_ok"]]
    best = ments[0] if ments else None
    corpus = text.relevant(pages, json.loads(pb["mots"] or "[]") + pb["texte_en"].split())
    who = backers.profile(p, pages)
    fact_list = "\n".join(f"id={f['id']} [{f['piste']}] {f['fait']} ({f['lien']})" for f in facts) or "aucun"
    a = llm.ask(f"{ANALYSE}\n\nPROBLÈME : {llm.data_block(pb['texte_en'])}\nEXIGENCES : {llm.data_block(' ; '.join(json.loads(pb['exigences'] or '[]')) or 'non fournies')}\nPROJET : {llm.data_block(p['nom'] + ' — ' + p['description'])}\n"
                f"FAITS RELEVÉS :\n{llm.data_block(fact_list)}\nPAGES :\n{llm.data_block(corpus)}", lot)
    if not isinstance(a, dict):
        return None
    for key in ("lien_token", "unlock", "catalyseur"):
        a[key] = quoted(a.get(key), pages)
    team = [t for t in (quoted(x, pages) for x in (a.get("equipe") or [])[:8]) if t]
    phrase = a.get("phrase_projet") or ""
    phrase_url = next((u for u, t in pages.items() if text.quote_in(phrase, t)), None)
    if not phrase_url and text.quote_in(phrase, p["description"]):
        phrase_url = f"https://defillama.com/protocol/{slug}"

    # --- Empreintes : spécifique, apprend quelque chose, peu relevée ---
    reading = {e.get("id"): e for e in a.get("empreintes", []) if isinstance(e, dict)}
    checked = 0
    for f in facts:
        r = reading.get(f["id"], {})
        f.update({k: r.get(k) for k in ("specifique", "apprend_non_affiche", "interpretation", "explication_banale",
                                         "va_dans_le_sens", "niveau_deduction", "terme_recherche")})
        if f.get("specifique") and f.get("apprend_non_affiche") and f.get("niveau_deduction") != "RUMEUR" and checked < 4:
            checked += 1
            f["peu_releve"], f["recherche"], f["reprises"] = footprints.little_reported(p, f.get("terme_recherche") or f.get("entite"))
    strong = [f for f in facts if f.get("peu_releve") is True]
    maybe = [f for f in facts if f.get("specifique") and f.get("apprend_non_affiche") and f.get("peu_releve") is None and "peu_releve" in f]

    # --- Critères ---
    cr = {}
    w = config.cfg()["decision"]["poids_min_acteur"]
    if best and best["poids"] >= w:
        cr["A"] = crit("OUI", f"{best['qui']} : « {best['citation']} » ({st['independantes']} source(s) indépendante(s))", best["url"], (best["publie"] or "")[:10] or "date inconnue")
    elif best:
        cr["A"] = crit("PARTIEL", f"acteur de poids limité : {best['qui']}", best["url"])
    else:
        cr["A"] = crit("INCONNU", "aucune citation vérifiée")
    same = a.get("meme_solution", "NON")
    if same == "OUI" and not phrase_url:
        same = "PARTIEL"
    needs = json.loads(pb["exigences"] or "[]")
    full, lacking = completeness(needs, a.get("exigences"), pages)
    same = full  # la solution n'est complète que si chaque exigence est prouvée
    cr["B"] = crit(same if same in scoring.VAL else "INCONNU",
                   f"Problème : « {best['citation'] if best else pb['texte']} » | Projet : « {phrase or p['description'][:200]} »", phrase_url or p["url"])
    if lacking:
        cr["B"]["raison"] += " | il manque : " + " ; ".join(lacking)
    cr["G"] = crit("OUI", strong[0]["fait"], strong[0]["lien"]) if strong else \
        crit("PARTIEL", "fait spécifique mais impossible de vérifier s'il est déjà relayé : " + maybe[0]["fait"], maybe[0]["lien"]) if maybe else \
        crit("NON", "aucune empreinte spécifique et peu relevée ; pistes : " + " ; ".join(empty))
    ex = projects.extra(p)
    k = config.cfg()["criteres"]
    usage = [f"TVL {market.money(ex.get('tvl'))}" if ex.get("tvl") else None,
             f"frais 30 j {market.money(ex.get('frais_30j'))}" if ex.get("frais_30j") else None,
             f"volume 30 j {market.money(ex.get('volume_30j'))}" if ex.get("volume_30j") else None]
    usage = ", ".join(x for x in usage if x)
    big = (ex.get("tvl") or 0) >= k["C_tvl_min"] or (ex.get("frais_30j") or 0) >= k["C_frais_30j_min"] or (ex.get("volume_30j") or 0) >= k["C_volume_30j_min"]
    live = a.get("en_service", "INCONNU")
    cr["C"] = crit("OUI" if big and live in ("OUI", "PARTIEL", "INCONNU") else "PARTIEL" if usage or live == "OUI" else "NON" if live == "NON" else "INCONNU",
                   usage or "aucun usage mesurable", f"https://defillama.com/protocol/{slug}")
    solid = who["confirmes"]
    cr["D"] = backing_criterion(who, a.get("investisseurs_annonces") or [], p["url"])
    backing = footprints.fund_articles(p) if cr["D"]["v"] != "OUI" else None  # article écrit par le fonds
    if backing:
        cr["D"] = crit("OUI", f"{backing['fonds']} écrit avoir investi (article du fonds)", backing["url"])

    hist = market.history(p["gecko_id"]) if token else []
    n_ment = mention_counts(p)
    metrics = {}
    if token:
        low = min([x for _, x in hist[-90:]], default=None)
        ratio = q["volume"] / q["capi"] if q.get("capi") and q.get("volume") is not None else None
        rise_low = q["prix"] / low - 1 if low else None
        tests = [n_ment <= k["E_mentions_30j_max"], ratio is not None and ratio <= k["E_volume_sur_capi_max"],
                 rise_low is not None and rise_low <= k["E_hausse_depuis_creux_max"]]
        cr["E"] = crit("OUI" if all(tests) else "PARTIEL" if sum(tests) == 2 else "NON",
                       f"{n_ment} mentions/30 j dans les sources ; volume/capi {'inconnu' if ratio is None else f'{ratio:.0%}'} ; "
                       f"{'inconnu' if rise_low is None else f'+{rise_low:.0%}'} au-dessus du creux 90 j", q["lien"])
        metrics = {"mentions": n_ment, "volume": q.get("volume")}
    else:
        cr["E"] = crit("INCONNU", "pas de prix de marché")
    conv = [f["fait"] for f in facts if f.get("va_dans_le_sens") and f.get("specifique") and f.get("niveau_deduction") != "RUMEUR"]
    conv = list({f["piste"]: f["fait"] for f in facts if f["fait"] in conv}.values())
    if st["independantes"] >= 2:
        conv.append(f"{st['independantes']} sources indépendantes sur le problème")
    if solid:
        conv.append("investisseur confirmé")
    cr["F"] = crit("OUI" if len(conv) >= k["F_indices_min"] else "PARTIEL" if len(conv) == k["F_indices_min"] - 1 else "NON",
                   f"{len(conv)} indice(s) : " + " | ".join(conv[:5]), p["url"])

    # --- Vérificateur indépendant : rouvre chaque lien ---
    claims = []
    if cr["A"]["v"] != "INCONNU":
        t = page_text(best["url"]) or (db.one("SELECT texte FROM docs WHERE id=?", best["doc_id"])["texte"])
        claims.append(("A", f"{best['qui']} exprime ce problème : {pb['texte']}", t[:700] + "\n[…]\n" + around(t, best["citation"])))
    if cr["B"]["v"] in ("OUI", "PARTIEL") and phrase_url:
        claims.append(("B", f"Le projet propose une solution à ce problème : {pb['texte']}", around(page_text(phrase_url) or p["description"], phrase)))
    if backing:
        claims.append(("D", f"Le fonds qui publie ce texte déclare avoir lui-même investi dans {p['nom']}", backing["extrait"]))
    if cr["G"]["v"] in ("OUI", "PARTIEL"):
        g = (strong or maybe)[0]
        page = page_text(g["lien"])
        claims.append(("G", g["fait"], page[:500] + "\n[…]\n" + around(page, g.get("extrait") or footprints._name(p), 3500)))
    if a.get("lien_token") and a["lien_token"].get("clair"):
        claims.append(("token", a["lien_token"].get("explication", ""), around(pages[a["lien_token"]["url"]], a["lien_token"]["citation"])))
    block = "\n\n".join(f"cle={c}\nAffirmation : {llm.data_block(x)}\nPage rouverte : {llm.data_block(y or '(page illisible)')}" for c, x, y in claims)
    hopeless = scoring.score(cr) < config.cfg()["decision"]["surveiller"]  # inutile de dépenser du quota
    if hopeless:
        claims = []
    v = llm.ask(f"{VERIF}\n\n{block}", lot) if claims else {"resultats": []}
    if not isinstance(v, dict):
        return None
    confirmed = {r.get("cle"): r for r in v.get("resultats", []) if isinstance(r, dict)}
    for c, _, _ in claims:
        r = confirmed.get(c, {})
        if c in cr and r.get("confirme") is not True:
            cr[c]["v"] = "PARTIEL" if cr[c]["v"] == "OUI" else "NON"
            cr[c]["raison"] += f" | non confirmé par le vérificateur : {r.get('raison', 'pas de réponse')}"
    token_link = a.get("lien_token") if a.get("lien_token") and a["lien_token"].get("clair") and confirmed.get("token", {}).get("confirme") else None

    # --- Sécurité, déclencheur, fenêtre ---
    safety = {"eliminatoires": [], "non_verifies": [], "contrat": None}
    win = {"statut": "⚪"}
    trig = triggers(p, pb, facts, a)
    cat = a.get("catalyseur")
    cat_date = db.parse_date(cat.get("date")) if cat else None
    unlock = a.get("unlock")
    if token and not (unlock and unlock.get("date")):
        seen = market.supply_unlocks(p["gecko_id"])
        if seen and seen["date"]:
            unlock = {"date": seen["date"], "pct": seen["pct"], "url": seen["url"], "estime": True}
        elif seen:
            unlock = {"date": None, "pct": None, "url": seen["url"], "dilution_30j": round(seen["dilution_30j"], 1)}
    if token:
        q = market.quote(p["gecko_id"], ttl=0) or q  # prix relu en direct
        safety = security.check(p, q, pages, raw, unlock, links)
        if safety.get("unlock"):
            unlock = safety["unlock"]
        safety.pop("goplus", None)
        dates = sorted([db.parse_date(m["publie"]) for m in ments if m["publie"]])
        recent = [d for d in dates if d >= db.now() - timedelta(days=config.cfg()["fenetre"]["declencheur_jours"])]
        archive_thesis = not recent or (dates and dates[0] < recent[0])
        t0 = trig[0][0] if trig and archive_thesis else (recent[0] if recent else None)
        if t0:
            p0 = market.price_at(hist, t0) or (q["prix"] if t0 > db.now() - timedelta(days=1) else None)
            s, s_why = market.invalidation(hist, q["prix"])
            t1, t1_why = market.target(p, q, hist)
            big = unlock and (unlock.get("pct") is None or unlock["pct"] > config.cfg()["eliminatoires"]["unlock_max_pct"])
            un = db.parse_date(unlock.get("date")) if big else None
            win = market.window(q["prix"], p0, s, t1, t0, cat_date if cat_date and cat_date > db.now() else None,
                                un if un and un > db.now() else None)
            win.update(s_raison=s_why, t1_raison=t1_why, atr=market.atr(hist))
            second = market.target2(p, q, hist, t1)
            if second:
                win.update(t2=second[0], t2_raison=second[1])
        note = dates[0] if dates else None
        if note and archive_thesis:
            p_note = market.price_at(hist, note)
            data["depuis_note"] = {"date": note.date().isoformat(), "hausse": q["prix"] / p_note - 1 if p_note else None}

    # --- Avocat du diable ---
    summary = json.dumps({"projet": p["nom"], "probleme": pb["texte"], "criteres": cr, "prix": q, "fenetre": win,
                          "securite": safety.get("eliminatoires", []) + safety.get("non_verifies", [])}, ensure_ascii=False, default=str)
    if hopeless:
        devil = {"argument_principal": "non sollicité : dossier déjà sous le seuil de surveillance"}
    else:
        devil = llm.ask(f"{DEVIL}\n\n{llm.data_block(summary[:40000])}", lot) or {"argument_principal": "avis indisponible"}

    decl = [{"date": d.date().isoformat(), "quoi": w_, "lien": l} for d, w_, l in trig[-4:]]
    color, why = scoring.decide(cr, token_link, win["statut"], safety["eliminatoires"], safety["non_verifies"], decl)
    if not token:
        color, why = ("⚪", "pas encore de token : guetter sous-domaines token./claim., annonces de TGE, offres « listing »") \
            if scoring.score(cr) >= config.cfg()["decision"]["surveiller"] else ("✖", "pas de token et score trop faible")
    data.update(criteres=cr, score=scoring.score(cr), couleur=color, motif=why, token=token, prix=q, fenetre=win,
                faits=facts, pistes_vides=empty, diable=devil, securite=safety, lien_token=token_link, unlock=unlock,
                catalyseur=cat, declencheurs=decl, solution=a.get("solution"), en_service_depuis=a.get("en_service_depuis"),
                reference=metrics, note_date=(best["publie"] or "")[:10] if best else None,
                investisseurs=cr["D"], derriere=who, equipe=team, independantes=st["independantes"])
    return save(data, pid)


def save(data, pid):
    """Enregistre le dossier et déclenche les alertes nécessaires."""
    old = db.one("SELECT * FROM dossiers WHERE slug=? AND probleme_id=?", data["slug"], pid)
    if not old:  # un seul dossier alerté par projet
        old = db.one("SELECT * FROM dossiers WHERE slug=? AND alerte_le IS NOT NULL", data["slug"])
    prev = json.loads(old["donnees"]) if old else None
    if prev and prev.get("position"):
        data["position"] = prev["position"]
    if old:
        did = old["id"]
        db.run("UPDATE dossiers SET maj=?, controle_le=?, score=?, couleur=?, donnees=? WHERE id=?", db.iso(), db.today(), data["score"],
               data["couleur"], json.dumps(data, default=str), did)
    else:
        did = db.run("INSERT INTO dossiers(slug,probleme_id,cree,maj,controle_le,score,couleur,donnees) VALUES(?,?,?,?,?,?,?,?)",
                     data["slug"], pid, db.iso(), db.iso(), db.today(), data["score"], data["couleur"], json.dumps(data, default=str)).lastrowid
    alerts.on_dossier(did, data, prev, bool(old and old["alerte_le"]))
    return did


def find(token):
    t = token.lower()
    rows = db.q("SELECT * FROM dossiers ORDER BY score DESC")
    for r in rows:
        d = json.loads(r["donnees"])
        if t in (str(d.get("symbole", "")).lower(), r["slug"].lower(), d.get("nom", "").lower()):
            return r, d
    return None, None
