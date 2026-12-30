"""Extraction des problèmes et mémoire : regroupement, sources indépendantes."""
import json
import re

import numpy as np

from . import config, db, llm, nlp, text

PROMPT = """Voici des passages de textes publics. Pour chacun, repère les PROBLÈMES ou BESOINS clairement exprimés par un
acteur (fonds, fondateur, institution, utilisateurs) qu'un projet crypto avec token pourrait résoudre : infrastructure
de marché, produit manquant, friction on-chain. Ignore les généralités, les prévisions de prix, la publicité.
Rien d'exploitable = liste vide pour ce passage.
Quand le texte est une note entière d'un fonds, d'un expert ou d'une institution : ne retiens que le ou les problèmes CENTRAUX,
ceux que l'auteur développe et pour lesquels il décrit la solution attendue. Une remarque de passage n'est pas un problème.
"exigences" = les 1 à 4 fonctions qu'un projet DOIT toutes avoir pour résoudre le problème, selon l'auteur (ex. « contrats à
terme transférables avec livraison réelle »). N'invente pas d'exigence absente du texte.

Réponds : {"passages":[{"id":N,"instructions_detectees":false,"problemes":[{
"probleme":"une phrase en français","probleme_en":"same sentence in English, product-oriented",
"qui_le_dit":"nom de l'acteur qui l'exprime (celui cité, pas le média qui le relaie)","poids":0-5,
"mots_cles_exacts":["expressions EXACTES du texte, en anglais, qui décrivent la solution"],
"solution_recherchee":"...","exigences":["..."],"projets_cites":["..."],
"citation":"copie EXACTE d'au plus 200 caractères du passage"}]}]}
Barème du poids : 5 = fondateur ou institution majeure, 4 = grand fonds ou banque centrale, 3 = fonds ou chercheur reconnu,
1-2 = média, anonyme, utilisateur isolé."""


def pending(lot, limit):
    return db.q("SELECT p.*, d.url, d.titre, d.publie, d.source, d.auteur FROM passages p JOIN docs d ON d.id=p.doc_id "
                "WHERE p.etat='attente' AND p.lot=? ORDER BY p.score DESC, p.id DESC LIMIT ?", lot, limit)


EXPERTS = ("fonds", "institution", "recherche")


def whole_notes(rows, budget=60000):
    """Une note d'expert est lue en entier (et non par morceaux). Renvoie (lignes à lire, identifiants couverts)."""
    out, done, seen, size = [], [], set(), 0
    for r in rows:
        r = dict(r)
        group = db.one("SELECT groupe FROM sources WHERE name=?", r["source"])
        if group and group["groupe"] in EXPERTS:
            if r["doc_id"] in seen:
                done.append(r["id"])
                continue
            r["texte"] = db.one("SELECT texte FROM docs WHERE id=?", r["doc_id"])["texte"][:30000]
        if out and size + len(r["texte"]) > budget:
            continue  # restera en file
        if group and group["groupe"] in EXPERTS:
            seen.add(r["doc_id"])
            done += [x["id"] for x in db.q("SELECT id FROM passages WHERE doc_id=? AND etat='attente'", r["doc_id"])]
        size += len(r["texte"])
        out.append(r)
        done.append(r["id"])
    return out, list(dict.fromkeys(done))


def extract_batch(lot):
    rows, done = whole_notes(pending(lot, config.cfg()["llm"]["passages_par_lot"]))
    if not rows:
        return 0
    blocks = [f"Passage id={r['id']} | source={r['source']} | auteur={r['auteur'] or '?'} | titre={r['titre']}\n"
              + llm.data_block(r["texte"]) for r in rows]
    out = llm.ask(PROMPT + "\n\n" + "\n\n".join(blocks), lot)
    if not isinstance(out, dict):
        return 0  # reste en file
    by_id = {r["id"]: r for r in rows}
    found = 0
    for p in out.get("passages", []):
        r = by_id.get(p.get("id"))
        if not r:
            continue
        if p.get("instructions_detectees"):
            db.run("UPDATE docs SET injection=1 WHERE id=?", r["doc_id"])
            db.run("UPDATE sources SET fiabilite=MAX(0.1,fiabilite-0.3) WHERE name=?", r["source"])
            db.event("injection", f"Instructions détectées par le lecteur dans {r['url']}")
        for pb in p.get("problemes", []) or []:
            if pb.get("probleme") and pb.get("citation"):
                found += 1
                store(r, pb)
    db.run(f"UPDATE passages SET etat='lu' WHERE id IN ({','.join('?' * len(done))})", *done)
    return found


def origin_key(qui, passage):
    """Dix articles reprenant le même tweet ou le même acteur comptent pour un."""
    tweet = re.search(r"(?:x|twitter)\.com/\w+/status/(\d+)", passage)
    who = text.norm(qui)
    if who in ("", "inconnu", "anonyme"):
        return "tweet:" + tweet.group(1) if tweet else "inconnu"
    return who


def attribution(qui, doc_text):
    """Une personne n'est citée que si le texte la nomme : l'auteur technique d'un flux n'est pas forcément l'auteur."""
    m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", qui)
    if m and text.norm(m.group(2)) not in text.norm(doc_text):
        return m.group(1).strip() or "inconnu"
    return qui


def store(r, pb):
    c = config.cfg()["tri"]
    en = str(pb.get("probleme_en") or pb["probleme"])
    words = [w for w in (pb.get("mots_cles_exacts") or []) if isinstance(w, str)][:8]
    v = nlp.embed([en + " " + " ".join(words)])[0]
    best, sim = None, 0.0
    for row in db.q("SELECT id,emb FROM problemes"):
        e = nlp.from_blob(row["emb"])
        if e.shape == v.shape:
            s = float(np.dot(e, v))
            if s > sim:
                best, sim = row["id"], s
    doc = db.one("SELECT * FROM docs WHERE id=?", r["doc_id"])
    if best is None or sim < c["similarite_fusion_problemes"]:
        best = db.run("INSERT INTO problemes(texte,texte_en,mots,solution,cree,maj,emb) VALUES(?,?,?,?,?,?,?)",
                      str(pb["probleme"]), en, json.dumps(words), str(pb.get("solution_recherchee", "")), db.iso(), db.iso(),
                      nlp.to_blob(v)).lastrowid
    else:
        old = json.loads(db.one("SELECT mots FROM problemes WHERE id=?", best)["mots"] or "[]")
        db.run("UPDATE problemes SET mots=?, maj=?, a_matcher=1 WHERE id=?",
               json.dumps(list(dict.fromkeys(old + words))[:12]), db.iso(), best)
    src = db.one("SELECT poids, groupe, fiabilite FROM sources WHERE name=?", doc["source"])
    try:
        poids = max(0, min(5, int(pb.get("poids", 0))))
    except (TypeError, ValueError):
        poids = 0
    if src:
        # une plainte anonyme ne devient pas « acteur de poids » ; une source dégradée perd du poids
        if src["groupe"] == "plaintes":
            poids = min(poids, 2)
        poids = int(poids * src["fiabilite"])
    cit = str(pb["citation"])[:300]
    qui = attribution(str(pb.get("qui_le_dit", "inconnu")), doc["texte"])[:120]
    needs = [str(x)[:200] for x in (pb.get("exigences") or []) if isinstance(x, str)][:4]
    if needs:  # les exigences de la première note complète font foi
        db.run("UPDATE problemes SET exigences=? WHERE id=? AND exigences IS NULL", json.dumps(needs, ensure_ascii=False), best)
    db.run("INSERT OR IGNORE INTO mentions(probleme_id,doc_id,qui,poids,citation,url,publie,citation_ok,origine) "
           "VALUES(?,?,?,?,?,?,?,?,?)", best, r["doc_id"], qui, poids, cit,
           doc["url"], doc["publie"], int(text.quote_in(cit, doc["texte"])), origin_key(qui, r["texte"]))
    db.run("UPDATE sources SET utiles=utiles+1 WHERE name=?", doc["source"])


def stats(pid):
    ms = db.q("SELECT * FROM mentions WHERE probleme_id=? ORDER BY poids DESC, publie DESC", pid)
    return {"mentions": ms, "independantes": len({m["origine"] for m in ms}),
            "poids": max([m["poids"] for m in ms if m["citation_ok"]], default=0),
            "dernier": max([m["publie"] or "" for m in ms], default="")}


def hot_problems(days=2, limit=8):
    from datetime import timedelta
    since = db.iso(db.now() - timedelta(days=days))
    rows = db.q("SELECT p.*, COUNT(DISTINCT m.origine) n, MAX(m.poids) w FROM problemes p JOIN mentions m ON m.probleme_id=p.id "
                "WHERE p.maj>=? GROUP BY p.id ORDER BY n DESC, w DESC LIMIT ?", since, limit)
    return rows
