"""Critères pondérés et décision. OUI = tous les points, PARTIEL = la moitié, NON/INCONNU = 0."""
from . import config

VAL = {"OUI": 1.0, "PARTIEL": 0.5, "NON": 0.0, "INCONNU": 0.0}
INDISPENSABLES = ("A", "B", "G")
FORTS = ("C", "D", "E")
NOMS = {"A": "problème réel", "B": "solution qui correspond", "C": "produit en service", "D": "soutien sérieux",
        "E": "peu de monde en parle", "F": "indices convergents", "G": "empreinte cachée"}


def score(criteres):
    pts = config.cfg()["points"]
    return sum(pts[k] * VAL.get(criteres.get(k, {}).get("v", "INCONNU"), 0) for k in pts)


def decide(criteres, token_link, window_status, eliminatoires, non_verifies, declencheur):
    """Renvoie (couleur, motif). Couleurs : 🟢 🟠 🔴 ⚪ (surveiller) ✖ (rejeté)."""
    d = config.cfg()["decision"]
    s = score(criteres)
    v = {k: criteres.get(k, {}).get("v", "INCONNU") for k in config.cfg()["points"]}
    if eliminatoires:
        return "✖", "éliminatoire : " + " ; ".join(eliminatoires)
    if s < d["surveiller"]:
        return "✖", f"score {s:.0f} < {d['surveiller']}"
    if v["A"] != "OUI" or v["B"] != "OUI":
        return "⚪", "critère indispensable incomplet : " + ", ".join(NOMS[k] for k in ("A", "B") if v[k] != "OUI")
    if v["G"] != "OUI":
        return "⚪", "empreinte manquante"
    if s < d["alerte"]:
        return "⚪", f"score {s:.0f} < {d['alerte']}"
    if not token_link:
        return "⚪", "lien entre le produit et le token non démontré"
    if non_verifies:
        return "⚪", "sécurité non vérifiée : " + " ; ".join(non_verifies)
    if not declencheur:
        return "⚪", "aucun déclencheur récent : Radar le guette"
    if window_status == "⚪":
        return "⚪", "fenêtre incalculable (objectif ou prix de référence inconnu)"
    return window_status, "fenêtre fermée : ne pas courir après" if window_status == "🔴" else "conditions réunies"


def missing(criteres):
    v = {k: criteres.get(k, {}).get("v", "INCONNU") for k in config.cfg()["points"]}
    lines = [f"{NOMS[k]} {v[k].lower()} (critère fort)" for k in FORTS if v[k] != "OUI"]
    lines += [f"{NOMS[k]} {v[k].lower()} (indispensable)" for k in INDISPENSABLES if v[k] != "OUI"]
    if v["F"] != "OUI":
        lines.append(f"{NOMS['F']} {v['F'].lower()}")
    return lines


def marks(criteres):
    icon = {"OUI": "✅", "PARTIEL": "◐", "NON": "❌", "INCONNU": "❔"}
    return " ".join(f"{k}{icon[criteres.get(k, {}).get('v', 'INCONNU')]}" for k in "ABCDEFG")
