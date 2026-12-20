"""Carte du réseau sur le plan de la maison (bibliothèque standard uniquement).

Le plan vient du dépôt (`plan/maison.json` : étages, murs, pièces et leur zone de HA) ; sans lui, les pièces de HA sont rangées
en grille par étage. Chaque appareil est posé dans la pièce de sa zone de HA (registre des appareils), puis où l'utilisateur
l'a glissé (positions gardées dans /data/carte/positions.json). Liaisons : appareil Wi-Fi → box / répéteur, répéteur → box,
appareil Zigbee → son parent (carte du réseau Zigbee), routeur → son meilleur voisin.

Vie privée : téléphones et appareils inconnus jamais affichés (seulement les appareils fixes et les points d'accès).
"""
import json
import math
import os
import pathlib
import re
import threading
import unicodedata

DATA = pathlib.Path(os.environ.get("HA_MAISON_DATA", "/data"))
DIR = DATA / "carte"
GRILLE_L, GRILLE_H, GRILLE_ESPACE = 300, 220, 30


def _lire(path, defaut):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaut


def _bbox(poly):
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _dedans(poly, x, y):
    """Point dans un polygone (lancer de rayon)."""
    d = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[i - 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-9) + x1:
            d = not d
    return d


def plan_du_depot(repo):
    p = pathlib.Path(repo) / "plan" / "maison.json"
    d = _lire(p, None)
    if isinstance(d, dict) and d.get("etages"):
        return d
    return None


def plan_de_ha(cfg):
    """Sans plan dans le dépôt : une grille de pièces par étage, d'après les étages et zones de HA."""
    st = pathlib.Path(cfg) / ".storage" if cfg else None
    zones = (_lire(st / "core.area_registry", {}).get("data") or {}).get("areas") or [] if st else []
    etg = (_lire(st / "core.floor_registry", {}).get("data") or {}).get("floors") or [] if st else []
    etg = sorted(etg, key=lambda f: (f.get("level") if isinstance(f.get("level"), int) else 99, f.get("name") or ""))
    groupes = [(f.get("floor_id"), f.get("name") or f.get("floor_id")) for f in etg] + [(None, "Sans étage")]
    etages = []
    for fid, nom in groupes:
        zs = [z for z in zones if z.get("floor_id") == fid]
        if not zs:
            continue
        cols = max(1, min(4, math.ceil(math.sqrt(len(zs)))))
        pieces = []
        for i, z in enumerate(sorted(zs, key=lambda z: z.get("name") or "")):
            x, y = (i % cols) * (GRILLE_L + GRILLE_ESPACE), (i // cols) * (GRILLE_H + GRILLE_ESPACE)
            pieces.append({"id": z["id"], "nom": z.get("name") or z["id"], "zone_ha": z["id"],
                           "poly": [[x, y], [x + GRILLE_L, y], [x + GRILLE_L, y + GRILLE_H], [x, y + GRILLE_H]]})
        lignes = math.ceil(len(zs) / cols)
        w, h = cols * (GRILLE_L + GRILLE_ESPACE) - GRILLE_ESPACE, lignes * (GRILLE_H + GRILLE_ESPACE) - GRILLE_ESPACE
        etages.append({"cle": fid or "sans", "nom": nom, "vb": [-20, -20, w + 40, h + 40], "contour": None, "murs": [], "portes": [],
                       "pieces": pieces})
    return {"version": 1, "source": "pièces de Home Assistant", "etages": etages, "reperes": [{"role": "box", "piece": None}]}


def zones_des_appareils(cfg):
    """{nom de l'appareil dans HA: zone} (nom donné par l'utilisateur ou nom d'origine)."""
    st = pathlib.Path(cfg) / ".storage" if cfg else None
    out = {}
    for d in ((_lire(st / "core.device_registry", {}).get("data") or {}).get("devices") or [] if st else []):
        if d.get("area_id"):
            for n in (d.get("name_by_user"), d.get("name")):
                if n:
                    out.setdefault(str(n).strip(), d["area_id"])
    return out


def _etat_wifi(st):
    st = st or {}
    if st.get("en_panne"):
        return "off"
    if (st.get("pertes_pct") or 0) >= 5 or (st.get("coupures") or 0) >= 5:
        return "bad"
    if (st.get("pertes_pct") or 0) >= 1 or (st.get("coupures") or 0) >= 2:
        return "meh"
    return "ok" if st.get("mesures") else "inconnu"


def _etat_lqi(lqi):
    if lqi is None:
        return "inconnu"
    return "ok" if lqi >= 120 else "meh" if lqi >= 70 else "bad"


def noeuds_et_liens(r, z, zones_app):
    """Appareils (Wi-Fi fixes, points d'accès, Zigbee) et liaisons, sans positions."""
    import reseau
    noeuds, liens = [], []
    if r:
        aps = {p["cle"]: p for p in r.get("points_acces") or [] if not p.get("virtuel")}
        for p in aps.values():
            st = p.get("stat") or {}
            noeuds.append({"cle": "w:" + p["cle"], "nom": p["nom"], "type": p["role"], "reseau": "wifi", "zone": zones_app.get(p["nom"]),
                           "modele": p.get("modele"), "etat": _etat_wifi(st),
                           "info": [f"{len(p.get('clients') or [])} appareil(s) passent par lui",
                                    f"pertes 24 h : {st.get('pertes_pct')} %, coupures 24 h : {st.get('coupures', 0)}" if st.get("mesures") else "pas mesuré"]
                                   + [f"Wi-Fi {b.get('bande')} canal {b.get('canal')}" for b in p.get("bssids") or [] if not b.get("autre_reseau")]})
        box = next((k for k, p in aps.items() if p["role"] == "box"), None)
        for p in aps.values():
            if p["role"] == "repeteur" and box:
                st = p.get("stat") or {}
                liens.append({"de": "w:" + p["cle"], "a": "w:" + box, "reseau": "wifi", "type": "liaison", "etat": _etat_wifi(st),
                              "texte": f"latence {st.get('latence_ms')} ms, pertes {st.get('pertes_pct')} %" if st.get("mesures") else ""})
        for a in r.get("appareils") or []:
            if reseau.prive(a) or a.get("role") in ("box", "repeteur", "ignorer") or a.get("virtuel"):
                continue
            st = a.get("stat") or {}
            via = a.get("via") if a.get("via") in aps else None
            noeuds.append({"cle": "w:" + a["cle"], "nom": a["nom"], "type": "wifi", "reseau": "wifi", "zone": zones_app.get(a["nom"]),
                           "modele": a.get("modele"), "etat": "veille" if a.get("mesure") == "télé éteinte (pas mesurée)" else _etat_wifi(st),
                           "info": [f"par « {a.get('via_nom') or 'point d’accès inconnu'} » ({a.get('raison_via') or ''})",
                                    f"signal {a['rssi']} dBm" if a.get("rssi") is not None else "signal inconnu",
                                    f"pertes 24 h : {st.get('pertes_pct')} %, latence {st.get('latence_ms')} ms, coupures 24 h : {st.get('coupures', 0)}"
                                    if st.get("mesures") else (a.get("mesure") or "pas mesuré")]})
            if via:
                rs = a.get("rssi")
                liens.append({"de": "w:" + a["cle"], "a": "w:" + via, "reseau": "wifi", "type": "wifi",
                              "etat": "bad" if rs is not None and rs <= -80 else "meh" if rs is not None and rs <= -70 else _etat_wifi(st),
                              "texte": f"{rs} dBm" if rs is not None else ""})
    if z and z.get("appareils"):
        coord = z.get("coordinateur") or "Coordinator"      # nom donné par Zigbee2MQTT
        noeuds.append({"cle": "z:" + coord, "nom": "Coordinateur Zigbee", "type": "coordinateur", "reseau": "zigbee",
                       "zone": zones_app.get("Zigbee2MQTT Bridge"), "etat": "ok" if (z.get("pont") or {}).get("etat") == "online" else "bad",
                       "info": [f"canal {(z.get('pont') or {}).get('canal')}, {(z.get('pont') or {}).get('coordinateur') or ''}"]})
        noms = {a["nom"] for a in z["appareils"]} | {coord}
        routeurs = {a["nom"] for a in z["appareils"] if a.get("type") == "Router"} | {coord}
        liensz = z.get("liens") or {}
        for a in z["appareils"]:
            lqi = a.get("lqi_moy_24h") if a.get("lqi_moy_24h") is not None else a.get("lqi")
            etat = "off" if a.get("dispo") == "offline" else _etat_lqi(a.get("lqi_parent") if a.get("lqi_parent") is not None else lqi)
            noeuds.append({"cle": "z:" + a["nom"], "nom": a["nom"], "type": "routeur" if a.get("type") == "Router" else "zigbee",
                           "reseau": "zigbee", "zone": zones_app.get(a["nom"]), "modele": a.get("modele"), "etat": etat,
                           "info": [("relais (routeur)" if a.get("type") == "Router" else "sur pile / terminal") + (f", pile {a['batterie']} %" if a.get("batterie") is not None else ""),
                                    f"LQI {lqi}/255" if lqi is not None else "LQI inconnu",
                                    f"parent « {a['parent']} » (LQI {a.get('lqi_parent')})" if a.get("parent") else "",
                                    f"coupures 7 j : {a.get('coupures_7j', 0)}, échecs d'envoi : {a.get('echecs_7j', 0)}"]})
            if a.get("parent") in noms:
                liens.append({"de": "z:" + a["nom"], "a": "z:" + a["parent"], "reseau": "zigbee", "type": "parent",
                              "etat": _etat_lqi(a.get("lqi_parent")), "lqi": a.get("lqi_parent"), "texte": f"LQI {a.get('lqi_parent')}"})
        vus = {tuple(sorted((l["de"][2:], l["a"][2:]))) for l in liens if l["type"] == "parent"}
        for nom in sorted(routeurs - {coord}):                 # maillage : chaque routeur vers son meilleur voisin routeur pas déjà relié
            for autre, lqi, _rel in liensz.get(nom) or []:
                k = tuple(sorted((nom, autre)))
                if autre in routeurs and autre != nom and k not in vus:
                    vus.add(k)
                    liens.append({"de": "z:" + nom, "a": "z:" + autre, "reseau": "zigbee", "type": "maillage", "etat": _etat_lqi(lqi),
                                  "lqi": lqi, "texte": f"LQI {lqi}"})
                    break
    for n in noeuds:
        n["info"] = [x for x in n.get("info") or [] if x]
    return noeuds, liens


def _norm(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", t)


def _par_nom(cands, nom):
    """Parmi des pièces, celle dont le nom apparaît le plus tôt dans le nom de l'appareil (« Radiateur Petit Salon » → petit salon)."""
    n = _norm(nom)
    vus = []
    for et, p in cands:
        k = _norm(p.get("nom"))
        if len(k) >= 4 and k in n:
            vus.append((n.index(k), -len(k), et, p))
    return (vus and min(vus, key=lambda v: (v[0], v[1]))[2:]) or (None, None)


def piece_de(plan, zone, nom=None):
    """Pièce de la zone de HA ; si la zone couvre plusieurs pièces (« salon » = grand et petit salon), celle que nomme l'appareil."""
    cands = [(e["cle"], p) for e in plan["etages"] for p in e["pieces"] if zone and p.get("zone_ha") == zone]
    if len(cands) > 1 and nom:
        et, p = _par_nom(cands, nom)
        if p:
            return et, p
    return cands[0] if cands else (None, None)


def piece_du_nom(plan, nom):
    """Sans zone de HA : la pièce que nomme l'appareil (« Sonnette entrée », « Lumière Véranda »)."""
    return _par_nom([(e["cle"], p) for e in plan["etages"] for p in e["pieces"]], nom)


def piece_par_id(plan, pid):
    for e in plan["etages"]:
        for p in e["pieces"]:
            if p["id"] == pid:
                return e["cle"], p
    return None, None


def repere(plan, n):
    for r in plan.get("reperes") or []:
        if r.get("role") and r["role"] == n["type"] and r.get("piece"):
            return piece_par_id(plan, r["piece"])
        if r.get("motif") and n["reseau"] == "wifi" and n["type"] in ("box", "repeteur") and \
                re.search(r["motif"], f"{n['nom']} {n.get('modele') or ''}", re.I) and r.get("piece"):
            return piece_par_id(plan, r["piece"])
    return None, None


def placer(plan, noeuds, positions):
    """Position de chaque appareil : celle choisie par l'utilisateur, sinon dans la pièce de sa zone (en grille), sinon dans la
    pièce que nomme l'appareil, sinon « à placer »."""
    par_piece = {}
    for n in noeuds:
        p = positions.get(n["cle"])
        if p and any(e["cle"] == p.get("etage") for e in plan["etages"]):
            dans = next((pc["id"] for e in plan["etages"] if e["cle"] == p["etage"] for pc in e["pieces"]
                         if _dedans(pc["poly"], p["x"], p["y"])), None)       # pièce où l'utilisateur l'a posé
            n.update(etage=p["etage"], x=p["x"], y=p["y"], place="manuel", piece=dans)
            continue
        et, pc = repere(plan, n) if n["type"] in ("box", "repeteur", "coordinateur") else (None, None)
        place = "piece"
        if not pc:
            et, pc = piece_de(plan, n.get("zone"), n["nom"])
        if not pc:
            et, pc = piece_du_nom(plan, n["nom"])
            place = "nom"
        if pc:
            par_piece.setdefault((et, pc["id"]), (pc, []))[1].append(n)
            n.update(etage=et, piece=pc["id"], place=place)
        else:
            n.update(etage=None, x=None, y=None, place="a_placer")
    ordre = {"box": 0, "repeteur": 1, "coordinateur": 2, "wifi": 3, "routeur": 4, "zigbee": 5}
    for (et, _), (pc, lst) in par_piece.items():
        x0, y0, x1, y1 = _bbox(pc["poly"])
        lst.sort(key=lambda n: (ordre.get(n["type"], 9), n["nom"]))
        w, h = x1 - x0, y1 - y0
        m = min(w, h) * 0.12
        lab = pc.get("lab")
        haut = 0 if lab else min(46, h * 0.25)               # place du nom de la pièce, écrit en haut (ou à « lab »)
        hu = h - haut
        for extra in range(0, 12, 2):                         # assez de cases hors du nom de la pièce et dans la pièce
            n_c = len(lst) + extra
            cols = max(1, math.ceil(math.sqrt(n_c * w / max(hu, 1))))
            rows = math.ceil(n_c / cols)
            grille = [(x0 + m + (w - 2 * m) * (i + 0.5) / cols, y0 + haut + m * 0.6 + (hu - 1.6 * m) * (j + 0.5) / rows)
                      for j in range(rows) for i in range(cols)]
            cases = [c for c in grille if _dedans(pc["poly"], *c)
                     and not (lab and ((abs(c[0] - lab[0]) < 110 and abs(c[1] - lab[1]) < 38)          # nom à plat
                                       or (abs(c[0] - lab[0]) < 38 and abs(c[1] - lab[1]) < 110)))]      # plan tourné
            if len(cases) >= len(lst):
                break
        cases = cases or grille
        for i, n in enumerate(lst):
            cx, cy = cases[i % len(cases)]
            n.update(x=round(cx), y=round(cy))
    return noeuds


class Carte:
    def __init__(self):
        self.verrou = threading.Lock()
        self.positions = _lire(DIR / "positions.json", {})

    def plan(self):
        import reseau
        import sync
        p = plan_du_depot(sync.REPO)
        return p or plan_de_ha(reseau.config_ha())

    def construire(self, r, z):
        import reseau
        plan = self.plan()
        noeuds, liens = noeuds_et_liens(r, z, zones_des_appareils(reseau.config_ha()))
        with self.verrou:
            pos = dict(self.positions)
        placer(plan, noeuds, pos)
        cles = {n["cle"] for n in noeuds}
        liens = [l for l in liens if l["de"] in cles and l["a"] in cles]
        vide = None
        if not noeuds:
            vide = "; ".join(x for x in (
                "diagnostic Wi-Fi désactivé" if r is None else
                ("premier balayage du réseau en cours" if not (r.get("appareils") or r.get("points_acces")) else ""),
                "diagnostic Zigbee désactivé" if z is None else
                ("" if z.get("appareils") else f"Zigbee : pas encore d'appareil ({z.get('erreur') or 'connexion en cours'})")) if x) or None
        return {"plan": plan, "noeuds": noeuds, "liens": liens, "vide": vide,
                "resume": {"wifi": len([n for n in noeuds if n["reseau"] == "wifi"]), "zigbee": len([n for n in noeuds if n["reseau"] == "zigbee"]),
                           "a_placer": len([n for n in noeuds if n["place"] == "a_placer"]), "manuels": len([n for n in noeuds if n["place"] == "manuel"])}}

    def exporter(self, ex, r, z, log):
        """exports/reseau/carte.json : qui passe par quel point d'accès / relais, dans quelle pièce (noms seulement, sans adresse)."""
        c = self.construire(r, z)
        nom = {n["cle"]: n["nom"] for n in c["noeuds"]}
        out = {"resume": c["resume"], "vide": c["vide"], "plan": c["plan"].get("source"),
               "appareils": [{"nom": n["nom"], "reseau": n["reseau"], "type": n["type"], "etat": n["etat"], "piece": n.get("piece"),
                              "place": n["place"]} for n in c["noeuds"]],
               "liaisons": [{"de": nom[l["de"]], "vers": nom[l["a"]], "reseau": l["reseau"], "type": l["type"], "etat": l["etat"],
                             "texte": l.get("texte") or ""} for l in c["liens"]]}
        d = pathlib.Path(ex) / "reseau"
        d.mkdir(parents=True, exist_ok=True)
        (d / "carte.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        rs = c["resume"]
        log(f"🗺️ Carte exportée : {rs['wifi']} appareil(s) Wi-Fi, {rs['zigbee']} Zigbee, {rs['a_placer']} à placer.")
        return out

    def enregistrer(self, corps):
        """{cle, etage, x, y} : appareil déplacé ; {cle, retirer: true} : retour à sa pièce ; {tout_effacer: true}."""
        with self.verrou:
            if corps.get("tout_effacer"):
                self.positions = {}
            else:
                cle = str(corps.get("cle") or "")[:200]
                if not cle:
                    return {"message": "Appareil manquant."}
                if corps.get("retirer"):
                    self.positions.pop(cle, None)
                else:
                    try:
                        self.positions[cle] = {"etage": str(corps.get("etage"))[:40], "x": round(float(corps["x"])), "y": round(float(corps["y"]))}
                    except (KeyError, TypeError, ValueError):
                        return {"message": "Position invalide."}
            DIR.mkdir(parents=True, exist_ok=True)
            (DIR / "positions.json").write_text(json.dumps(self.positions, ensure_ascii=False), encoding="utf-8")
        return {"message": "Position enregistrée."}


CARTE = Carte()
