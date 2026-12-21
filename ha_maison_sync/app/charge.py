"""Charge du Raspberry Pi et de Home Assistant, alimentation électrique (bibliothèque standard uniquement).

Toutes les minutes : processeur (/proc/stat), charge moyenne, mémoire (/proc/meminfo), température et fréquence du processeur,
ventilateur, alimentation du Pi (sous-tension). Toutes les 5 min : processeur et mémoire de HA, du Supervisor et de chaque
add-on (API du Supervisor). Toutes les 3 h, dans la base de l'historique de HA (lecture seule) : les entités qui écrivent le
plus (elles chargent HA et la carte SD), la tension du secteur (prises qui la mesurent) et les sous-tensions du Pi sur 7 jours,
rapprochées des coupures des appareils.

Rien ne quitte la maison, sauf l'export vers le dépôt (noms d'add-ons, d'entités et chiffres).
"""
import json
import os
import pathlib
import re
import statistics
import threading
import time
import traceback
import urllib.parse

try:
    import sqlite3
except ImportError:
    sqlite3 = None

DATA = pathlib.Path(os.environ.get("HA_MAISON_DATA", "/data"))
DIR = DATA / "charge"
PROC = pathlib.Path(os.environ.get("HA_MAISON_PROC", "/proc"))
SYS = pathlib.Path(os.environ.get("HA_MAISON_SYS", "/sys"))
ECHANTILLON_S = 60
CONTENEURS_S = 300
BASE_S = 3 * 3600
SAUVE_S = 900
GARDE_MIN_S = 86400          # échantillons minute par minute : 24 h
GARDE_S = 7 * 86400          # moyennes horaires : 7 jours
PIC_CPU = 90                 # processeur saturé…
PIC_MIN = 3                  # … pendant au moins 3 minutes d'affilée
CHAUD = 75
BRIDE = 80                   # Pi 5 : le processeur ralentit vers 80-85 °C
SECTEUR = (207.0, 253.0)     # 230 V ± 10 % (norme EN 50160)
CREUX_V = 8.0                # chute brutale : 8 V sous la tension de l'heure
BAVARD_H = 720               # une écriture toutes les 5 s


def _lire(path, defaut):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaut


def _texte(path):
    try:
        return pathlib.Path(path).read_text().strip()
    except OSError:
        return None


def _heure(t):
    return time.strftime("%d/%m %H:%M", time.localtime(t)) if t else "?"


def _fr(v, d=0):
    if v is None:
        return "?"
    return (f"{v:.{d}f}" if d else str(int(round(v)))).replace(".", ",")


# ───────────────────────── lectures du système ─────────────────────────
def lire_cpu(texte):
    """Première ligne de /proc/stat → (occupé, iowait, total) en tops d'horloge."""
    for ligne in (texte or "").splitlines():
        if ligne.startswith("cpu "):
            v = [int(x) for x in ligne.split()[1:]]
            v += [0] * (8 - len(v))
            total = sum(v[:8])
            idle, iowait = v[3], v[4]
            return total - idle - iowait, iowait, total
    return None


def pourcent_cpu(avant, apres):
    if not avant or not apres or apres[2] <= avant[2]:
        return None, None
    dt = apres[2] - avant[2]
    return round(100 * (apres[0] - avant[0]) / dt, 1), round(100 * (apres[1] - avant[1]) / dt, 1)


def lire_memoire(texte):
    """/proc/meminfo → Mo : total, disponible, échange total / utilisé."""
    v = {}
    for ligne in (texte or "").splitlines():
        m = re.match(r"(\w+):\s+(\d+)", ligne)
        if m:
            v[m.group(1)] = int(m.group(2)) / 1024
    if "MemTotal" not in v:
        return None
    dispo = v.get("MemAvailable", v.get("MemFree", 0) + v.get("Cached", 0))
    return {"total_mo": round(v["MemTotal"]), "dispo_mo": round(dispo),
            "swap_mo": round(v.get("SwapTotal", 0)), "swap_utilise_mo": round(v.get("SwapTotal", 0) - v.get("SwapFree", 0))}


def capteurs_systeme(sys_=None):
    """Température (°C), fréquence (MHz) et fréquence maximale du processeur, ventilateur (tr/min), sous-tension (Pi)."""
    sys_ = pathlib.Path(sys_ or SYS)
    out = {"temp": None, "freq": None, "freq_max": None, "ventilateur": None, "sous_tension": None}
    zones = sorted(sys_.glob("class/thermal/thermal_zone*"))
    choix = next((z for z in zones if (_texte(z / "type") or "").startswith(("cpu", "soc"))), zones[0] if zones else None)
    t = _texte(choix / "temp") if choix else None
    if t and t.lstrip("-").isdigit():
        out["temp"] = round(int(t) / 1000, 1)
    f = _texte(sys_ / "devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
    fm = _texte(sys_ / "devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
    out["freq"] = int(f) // 1000 if f and f.isdigit() else None
    out["freq_max"] = int(fm) // 1000 if fm and fm.isdigit() else None
    for h in sorted(sys_.glob("class/hwmon/hwmon*")):
        nom = _texte(h / "name") or ""
        if "fan" in nom:
            v = _texte(h / "fan1_input")
            if v and v.isdigit():
                out["ventilateur"] = int(v)
        if nom == "rpi_volt":
            v = _texte(h / "in0_lcrit_alarm")
            if v in ("0", "1"):
                out["sous_tension"] = v == "1"
    return out


def _supervisor(url, timeout=20):
    import reseau
    return reseau._supervisor(url, timeout=timeout)


def stats_conteneurs(sup=None):
    """[{nom, slug, cpu, mem_mo, mem_pct}] : HA, Supervisor, add-ons démarrés (API du Supervisor) ; (liste, erreur)."""
    sup = sup or _supervisor
    out, err = [], None
    cibles = [("Home Assistant", "core", "http://supervisor/core/stats"), ("Supervisor", "supervisor", "http://supervisor/supervisor/stats")]
    r = sup("http://supervisor/addons")
    if r and r.get("status") == 200:
        for a in ((r.get("json") or {}).get("data") or {}).get("addons") or []:
            if a.get("state") == "started" and a.get("slug"):
                cibles.append((a.get("name") or a["slug"], a["slug"], f"http://supervisor/addons/{urllib.parse.quote(a['slug'])}/stats"))
    elif r is not None:
        err = f"liste des add-ons : réponse {r.get('status')} {((r.get('json') or {}).get('message') or '')}".strip()
    for nom, slug, url in cibles:
        x = sup(url)
        if not x or x.get("status") != 200:
            if x is not None and err is None:
                err = f"{nom} : réponse {x.get('status')} {((x.get('json') or {}).get('message') or '')}".strip()
            continue
        d = (x.get("json") or {}).get("data") or {}
        out.append({"nom": nom, "slug": slug, "cpu": d.get("cpu_percent"),
                    "mem_mo": round((d.get("memory_usage") or 0) / 1048576) if d.get("memory_usage") is not None else None,
                    "mem_pct": d.get("memory_percent")})
    return out, err


def etat_ha(entite, sup=None):
    sup = sup or _supervisor
    r = sup(f"http://supervisor/core/api/states/{urllib.parse.quote(entite)}")
    return (r.get("json") or {}).get("state") if r and r.get("status") == 200 and isinstance(r.get("json"), dict) else None


# ───────────────────────── base de l'historique ─────────────────────────
def entites_tension(cfg):
    """Capteurs de tension (V) et alimentation du Pi, d'après le registre des entités de HA."""
    st = pathlib.Path(cfg) / ".storage"
    ents = (_lire(st / "core.entity_registry", {}).get("data") or {}).get("entities") or []
    devs = {d.get("id"): (d.get("name_by_user") or d.get("name") or "") for d in
            (_lire(st / "core.device_registry", {}).get("data") or {}).get("devices") or []}
    tension, pi = {}, None
    for e in ents:
        eid = str(e.get("entity_id") or "")
        if e.get("disabled_by"):
            continue
        dc = e.get("device_class") or e.get("original_device_class")
        if eid.startswith("sensor.") and dc == "voltage" and (e.get("unit_of_measurement") or "V") == "V":
            orig = e.get("original_name")
            tension[eid] = e.get("name") or (f"{devs.get(e.get('device_id'), '')} {orig}".strip() if orig else None) \
                or devs.get(e.get("device_id")) or eid
        if eid.startswith("binary_sensor.") and (e.get("platform") == "rpi_power" or "rpi_power" in eid):
            pi = eid
    return tension, pi


PRIVES = ("device_tracker.", "person.")


def entites_privees(cfg):
    """Entités personnelles (téléphones : application mobile, position) : jamais nommées dans l'export."""
    ents = (_lire(pathlib.Path(cfg) / ".storage" / "core.entity_registry", {}).get("data") or {}).get("entities") or []
    return {str(e.get("entity_id")) for e in ents if e.get("platform") == "mobile_app" or str(e.get("entity_id") or "").startswith(PRIVES)}


def masquer(eid, privees):
    eid = str(eid)
    return f"{eid.split('.')[0]}.(appareil personnel)" if eid in privees or eid.startswith(PRIVES) else eid


def lire_historique(base, entites, depuis):
    """{entity_id: [(horodatage, état)]} depuis la base SQLite, en lecture seule."""
    con = sqlite3.connect(f"file:{base}?mode=ro", uri=True, timeout=20)
    try:
        con.execute("PRAGMA query_only = 1")
        out = {}
        for eid in entites:
            m = con.execute("SELECT metadata_id FROM states_meta WHERE entity_id = ?", (eid,)).fetchone()
            if not m:
                continue
            out[eid] = con.execute("SELECT last_updated_ts, state FROM states WHERE metadata_id = ? AND last_updated_ts > ? "
                                   "ORDER BY last_updated_ts LIMIT 200000", (m[0], depuis)).fetchall()
        return out
    finally:
        con.close()


def entites_bavardes(base, depuis, n=15):
    """Entités qui ont écrit le plus d'états depuis `depuis` : [(entity_id, lignes)], total."""
    con = sqlite3.connect(f"file:{base}?mode=ro", uri=True, timeout=30)
    try:
        con.execute("PRAGMA query_only = 1")
        rows = con.execute("SELECT m.entity_id, COUNT(*) FROM states s JOIN states_meta m ON s.metadata_id = m.metadata_id "
                           "WHERE s.last_updated_ts > ? GROUP BY s.metadata_id ORDER BY 2 DESC", (depuis,)).fetchall()
        return rows[:n], sum(r[1] for r in rows)
    finally:
        con.close()


def analyser_tension(lignes, maintenant, jours=7):
    """[(t, état)] d'une tension secteur → résumé, dépassements de la norme, chutes brutales."""
    v = []
    for t, e in lignes:
        try:
            x = float(e)
        except (TypeError, ValueError):
            continue
        if 50 <= x <= 300:
            v.append((t, x))
    if len(v) < 10:
        return None
    vals = [x for _, x in v]
    med = statistics.median(vals)
    if not 100 <= med <= 260:              # pile ou batterie, pas le secteur
        return None
    hors, chutes = [], []
    debut = None
    for t, x in v:
        dehors = x < SECTEUR[0] or x > SECTEUR[1]
        if dehors and debut is None:
            debut = (t, x)
        elif not dehors and debut is not None:
            hors.append([debut[0], t, debut[1]])
            debut = None
    if debut is not None:
        hors.append([debut[0], None, debut[1]])
    for i, (t, x) in enumerate(v):         # chute brutale : sous la médiane de l'heure précédente
        prec = [y for s, y in v[max(0, i - 400):i] if t - 3600 <= s < t]
        if len(prec) >= 5:
            m = statistics.median(prec)
            if m - x >= CREUX_V and (not chutes or t - chutes[-1][0] > 600):
                chutes.append([t, round(x, 1), round(m, 1)])
    jour = [x for t, x in v if t > maintenant - 86400]
    return {"mediane": round(med, 1), "min": round(min(vals), 1), "max": round(max(vals), 1),
            "min_24h": round(min(jour), 1) if jour else None, "max_24h": round(max(jour), 1) if jour else None,
            "mesures": len(v), "hors_norme": hors[-30:], "chutes": chutes[-30:]}


def episodes_on(lignes):
    """[(t, état)] d'un binary_sensor « problème » → [[début, fin]] des périodes « on »."""
    out, debut = [], None
    for t, e in lignes:
        if e == "on" and debut is None:
            debut = t
        elif e in ("off",) and debut is not None:
            out.append([debut, t])
            debut = None
    if debut is not None:
        out.append([debut, None])
    return out


# ───────────────────────── analyse ─────────────────────────
def pics(minutes, seuil=PIC_CPU, duree=PIC_MIN):
    """Échantillons [t, cpu, …] → périodes où le processeur reste au-dessus du seuil au moins `duree` minutes."""
    out, cur = [], []
    for m in minutes:
        if m[1] is not None and m[1] >= seuil:
            if cur and m[0] - cur[-1][0] > 2.5 * ECHANTILLON_S:
                if len(cur) >= duree:
                    out.append(cur)
                cur = []
            cur.append(m)
        else:
            if len(cur) >= duree:
                out.append(cur)
            cur = []
    if len(cur) >= duree:
        out.append(cur)
    return [{"debut": c[0][0], "fin": c[-1][0] + ECHANTILLON_S, "cpu_max": max(x[1] for x in c),
             "cpu_moy": round(sum(x[1] for x in c) / len(c), 1)} for c in out]


def _p95(vals):
    vals = sorted(v for v in vals if v is not None)
    return vals[min(len(vals) - 1, int(0.95 * len(vals)))] if vals else None


def resume_conteneurs(echantillons, t, duree=86400):
    """[[t, {slug: [cpu, mem_mo, nom]}]] → par conteneur : moyenne et maximum du processeur, mémoire, part de la charge."""
    par = {}
    for ts, d in echantillons:
        if ts < t - duree:
            continue
        for slug, (cpu, mem, nom) in d.items():
            x = par.setdefault(slug, {"nom": nom, "cpu": [], "mem": []})
            if cpu is not None:
                x["cpu"].append(cpu)
            if mem is not None:
                x["mem"].append(mem)
    tot = sum(sum(x["cpu"]) / len(x["cpu"]) for x in par.values() if x["cpu"]) or 0
    out = []
    for slug, x in par.items():
        moy = sum(x["cpu"]) / len(x["cpu"]) if x["cpu"] else None
        out.append({"nom": x["nom"], "slug": slug, "cpu_moy": round(moy, 1) if moy is not None else None,
                    "cpu_max": round(max(x["cpu"]), 1) if x["cpu"] else None,
                    "part_pct": round(100 * moy / tot) if moy is not None and tot else None,
                    "mem_mo": x["mem"][-1] if x["mem"] else None, "mem_max_mo": max(x["mem"]) if x["mem"] else None})
    return sorted(out, key=lambda c: -(c["cpu_moy"] or 0))


def qui_pendant(echantillons, debut, fin):
    """Conteneurs les plus gourmands pendant un pic."""
    par = {}
    for ts, d in echantillons:
        if debut - CONTENEURS_S <= ts <= fin + CONTENEURS_S:
            for slug, (cpu, _, nom) in d.items():
                if cpu is not None:
                    par.setdefault(nom, []).append(cpu)
    return [n for n, _ in sorted(((n, sum(v) / len(v)) for n, v in par.items()), key=lambda x: -x[1])[:3]]


def analyser(etat, t, evenements=None):
    mins = [m for m in etat.get("minutes", []) if m[0] > t - GARDE_MIN_S]
    cpu = [m[1] for m in mins if m[1] is not None]
    dern = mins[-1] if mins else None

    def col(i):
        return [m[i] for m in mins if len(m) > i and m[i] is not None]
    temps, dispos, iow = col(3), col(4), col(2)
    mem = etat.get("memoire") or {}
    sysv = etat.get("systeme") or {}
    pi = {"coeurs": etat.get("coeurs"),
          "cpu": {"actuel": dern[1] if dern else None, "moy_24h": round(sum(cpu) / len(cpu), 1) if cpu else None, "p95_24h": _p95(cpu),
                  "max_24h": max(cpu) if cpu else None, "minutes_80": len([c for c in cpu if c >= 80]),
                  "minutes_90": len([c for c in cpu if c >= 90])},
          "iowait_moy_24h": round(sum(iow) / len(iow), 1) if iow else None,
          "charge": etat.get("charge"),
          "memoire": dict(mem, dispo_min_24h_mo=round(min(dispos)) if dispos else None),
          "temperature": {"actuelle": sysv.get("temp"), "max_24h": max(temps) if temps else None,
                          "moy_24h": round(sum(temps) / len(temps), 1) if temps else None},
          "frequence": {"actuelle": sysv.get("freq"), "max": sysv.get("freq_max"),
                        # fréquence la plus basse quand il travaillait ET chauffait : sous CHAUD, un cœur à 1500 MHz est le
                        # régulateur de fréquence au repos (minimum du Pi 5), pas un bridage (21/12 : faux « il se bride » à 68 °C)
                        "min_occupe_24h": min((m[5] for m in mins if len(m) > 5 and m[5] and m[1] is not None and m[1] >= 50
                                               and m[3] is not None and m[3] >= CHAUD), default=None)},
          "ventilateur_tr_min": sysv.get("ventilateur"),
          "alimentation": {"sous_tension": sysv.get("sous_tension"), "entite": etat.get("pi_entite"), "etat_ha": etat.get("pi_etat"),
                           "episodes_7j": (etat.get("base") or {}).get("pi_episodes") or []},
          "disque": etat.get("disque")}
    cont = etat.get("conteneurs", [])
    pk = pics(mins)
    for p in pk:
        p["conteneurs"] = qui_pendant(cont, p["debut"], p["fin"])
    courbe = [[m[0], m[1], m[3] if len(m) > 3 else None] for m in mins[::5]]
    ev = []
    for te, label in (evenements or []):
        autour = [m[1] for m in mins if te - 300 <= m[0] <= te + 60 and m[1] is not None]
        if autour:
            ev.append({"t": te, "quoi": label, "cpu_max": max(autour)})
    an = {"maj": t, "pi": pi, "conteneurs": resume_conteneurs(cont, t), "conteneurs_erreur": etat.get("conteneurs_erreur"),
          "pics": pk[-20:], "courbe": courbe, "heures": etat.get("heures", [])[-24 * 7:], "base": etat.get("base"),
          "coupures_et_cpu": ev[-20:], "echantillons_24h": len(mins)}
    an["recommandations"] = recommandations(an)
    return an


def recommandations(an):
    out = []

    def dire(niveau, texte):
        out.append({"niveau": niveau, "texte": texte})
    pi = an.get("pi") or {}
    c = pi.get("cpu") or {}
    cont = an.get("conteneurs") or []
    gros = [x for x in cont if (x.get("part_pct") or 0) >= 25]
    qui = (" Le plus gourmand : " + ", ".join(f"{x['nom']} ({x['part_pct']} % de la charge)" for x in gros[:2]) + ".") if gros else ""
    frig = next((x for x in gros if "frigate" in (x.get("slug") or "").lower() or "frigate" in (x.get("nom") or "").lower()), None)
    conseil_frig = (" Frigate : une détection matérielle (Coral USB, Hailo) libère le processeur ; sinon moins d'images par seconde "
                    "ou une zone de détection plus petite.") if frig else ""
    pk = an.get("pics") or []
    if c.get("moy_24h") is not None:
        if (c.get("minutes_90") or 0) >= 30 or (c.get("p95_24h") or 0) >= 85:
            dire("important", f"Le processeur du Pi sature : {c['minutes_90']} min au-dessus de 90 % en 24 h"
                 + (f", {len(pk)} pic(s) de plus de {PIC_MIN} min (dernier : {_heure(pk[-1]['debut'])})" if pk else "")
                 + ". À ces moments HA répond en retard et les appareils peuvent décrocher." + qui + conseil_frig)
        elif c["moy_24h"] >= 60 or pk:
            dire("conseil", f"Processeur du Pi chargé : {_fr(c['moy_24h'])} % en moyenne sur 24 h, pointe à {_fr(c['max_24h'])} %"
                 + (f", {len(pk)} pic(s) de plus de {PIC_MIN} min au-dessus de {PIC_CPU} %" if pk else "") + "." + qui + conseil_frig)
        else:
            dire("info", f"Processeur du Pi : {_fr(c['moy_24h'])} % en moyenne sur 24 h, pointe à {_fr(c['max_24h'])} % : de la marge." + qui)
    m = pi.get("memoire") or {}
    if m.get("total_mo"):
        mn = m.get("dispo_min_24h_mo") if m.get("dispo_min_24h_mo") is not None else m.get("dispo_mo")
        if mn is not None and mn < 0.1 * m["total_mo"]:
            gm = sorted(cont, key=lambda x: -(x.get("mem_mo") or 0))[:2]
            dire("important", f"Mémoire du Pi presque pleine : il est descendu à {mn} Mo libres sur {m['total_mo']} Mo. HA ralentit, "
                 "des add-ons peuvent être arrêtés par le système." + (" Les plus gros : " + ", ".join(f"{x['nom']} ({x['mem_mo']} Mo)" for x in gm) + "." if gm else ""))
        elif m.get("swap_mo") and (m.get("swap_utilise_mo") or 0) > 0.5 * m["swap_mo"]:
            dire("conseil", f"Le Pi utilise {m['swap_utilise_mo']} Mo de mémoire d'échange (sur la carte SD / le disque) : c'est lent.")
        elif mn is not None:
            dire("info", f"Mémoire du Pi : au plus bas {mn} Mo libres sur {m['total_mo']} Mo en 24 h.")
    tp = pi.get("temperature") or {}
    if tp.get("max_24h") is not None:
        f = pi.get("frequence") or {}
        bride = f.get("min_occupe_24h") and f.get("max") and f["min_occupe_24h"] < 0.9 * f["max"]
        if tp["max_24h"] >= BRIDE or bride:
            dire("important", f"Le processeur du Pi chauffe : {_fr(tp['max_24h'], 1)} °C au plus haut en 24 h"
                 + (f", fréquence descendue à {f['min_occupe_24h']} MHz (sur {f['max']}) alors qu'il travaillait : il se bride" if bride else "")
                 + ". Ventilateur actif, boîtier aéré, pas dans un placard fermé.")
        elif tp["max_24h"] >= CHAUD:
            dire("conseil", f"Processeur du Pi à {_fr(tp['max_24h'], 1)} °C au plus haut : proche du bridage (≈ {BRIDE} °C). Aérer le boîtier.")
    al = pi.get("alimentation") or {}
    eps = al.get("episodes_7j") or []
    if al.get("sous_tension") or al.get("etat_ha") == "on" or eps:
        dire("important", "Alimentation du Pi insuffisante (sous-tension)" + (f" : {len(eps)} fois en 7 jours, dernière le {_heure(eps[-1][0])}" if eps else " en ce moment")
             + ". Le Pi et ses clés USB (Zigbee) peuvent planter : alimentation officielle 27 W (5 V 5 A), câble court.")
    if (pi.get("iowait_moy_24h") or 0) >= 10:
        dire("conseil", f"Le Pi attend son disque {_fr(pi['iowait_moy_24h'])} % du temps : carte SD lente ou usée ; un SSD est bien plus rapide et fiable.")
    d = pi.get("disque") or {}
    if d.get("total_go") and d.get("utilise_go") and d["utilise_go"] > 0.85 * d["total_go"]:
        dire("conseil", f"Disque du Pi rempli à {round(100 * d['utilise_go'] / d['total_go'])} % ({d['utilise_go']} Go sur {d['total_go']} Go).")
    b = an.get("base") or {}
    for x in (b.get("bavardes") or [])[:3]:
        if x.get("par_h", 0) >= BAVARD_H:
            dire("conseil", f"« {x['entite']} » écrit {x['par_h']} fois par heure dans l'historique (≈ une fois toutes les {max(1, round(3600 / x['par_h']))} s) : "
                 "elle charge HA et la carte SD. L'exclure de l'historique (recorder) ou réduire sa fréquence d'envoi.")
    if b.get("taille_mo") and b["taille_mo"] >= 2000:
        dire("conseil", f"La base de l'historique pèse {_fr(b['taille_mo'] / 1024, 1)} Go : la réduire (moins de jours gardés, entités bavardes exclues) allège HA.")
    for nom, s in (b.get("tension") or {}).items():
        h = s.get("hors_norme") or []
        ch = s.get("chutes") or []
        if h or ch:
            lien = [x for x in b.get("tension_et_coupures") or [] if x.get("capteur") == nom]
            dire("conseil" if not lien else "important",
                 f"Tension du secteur (« {nom} ») : médiane {_fr(s['mediane'])} V, de {_fr(s['min'])} à {_fr(s['max'])} V en 7 jours"
                 + (f" ; {len(h)} fois hors de la norme (207–253 V)" if h else "") + (f" ; {len(ch)} chute(s) brutale(s) (dernière : {_heure(ch[-1][0])}, "
                                                                                        f"{_fr(ch[-1][1])} V au lieu de {_fr(ch[-1][2])})" if ch else "")
                 + (". " + str(len(lien)) + " coupure(s) d'appareils au même moment (" + ", ".join(f"{_heure(x['t'])} {x['quoi']}" for x in lien[:3])
                    + ") : le courant peut faire redémarrer les répéteurs et les ESP." if lien else ". Aucune coupure d'appareil au même moment."))
        else:
            dire("info", f"Tension du secteur (« {nom} ») : médiane {_fr(s['mediane'])} V, de {_fr(s['min'])} à {_fr(s['max'])} V en 7 jours, toujours dans la norme : "
                 "le courant n'explique pas les coupures.")
    ce = an.get("coupures_et_cpu") or []
    if ce:
        hauts = [x for x in ce if x["cpu_max"] >= PIC_CPU]
        if hauts:
            dire("conseil", f"{len(hauts)} coupure(s) d'appareils sur {len(ce)} en 24 h sont tombées pendant un pic du processeur ("
                 + ", ".join(f"{_heure(x['t'])} : {_fr(x['cpu_max'])} %" for x in hauts[:3]) + ") : la charge du Pi peut y être pour quelque chose.")
        else:
            dire("info", f"Pendant les {len(ce)} coupure(s) d'appareils des dernières 24 h, le processeur du Pi n'était pas saturé "
                 f"(au plus {_fr(max(x['cpu_max'] for x in ce))} %) : ce n'est pas le Pi.")
    return out


# ───────────────────────── fil de fond ─────────────────────────
class Charge:
    def __init__(self):
        self.verrou = threading.Lock()
        self.etat = _lire(DIR / "etat.json", {})
        self.etat.setdefault("minutes", [])
        self.etat.setdefault("conteneurs", [])
        self.etat.setdefault("heures", [])
        self.actif = False
        self.evenements = None          # () → [(t, libellé)] : coupures récentes (diagnostics réseau / fiabilité)
        self._cpu = None
        self._prochain = {}
        self.travail = None
        self.erreur = None

    def demarrer(self, evenements=None):
        if self.actif:
            return
        self.actif, self.evenements = True, evenements
        now = time.time()
        self._prochain = {"conteneurs": now + 30, "base": now + 300, "sauve": now + SAUVE_S, "lent": now + 5}
        self.etat["coeurs"] = os.cpu_count()
        threading.Thread(target=self._boucle, name="charge", daemon=True).start()

    def _boucle(self):
        self._cpu = lire_cpu(_texte(PROC / "stat"))
        while self.actif:
            t0 = time.time()
            try:
                self.echantillon(t0)
                if t0 >= self._prochain["conteneurs"]:
                    self._prochain["conteneurs"] = t0 + CONTENEURS_S
                    self.conteneurs(t0)
                if t0 >= self._prochain["lent"]:
                    self._prochain["lent"] = t0 + 3600
                    self.lent()
                if t0 >= self._prochain["base"]:
                    self._prochain["base"] = t0 + BASE_S
                    self.base()
                if t0 >= self._prochain["sauve"]:
                    self._prochain["sauve"] = t0 + SAUVE_S
                    self.sauver()
            except Exception:  # noqa: BLE001 — le fil ne doit jamais mourir
                traceback.print_exc()
            time.sleep(max(5.0, ECHANTILLON_S - (time.time() - t0)))

    def echantillon(self, t):
        cpu = lire_cpu(_texte(PROC / "stat"))
        pc, iow = pourcent_cpu(self._cpu, cpu)
        self._cpu = cpu
        mem = lire_memoire(_texte(PROC / "meminfo"))
        sysv = capteurs_systeme()
        charge = (_texte(PROC / "loadavg") or "").split()[:3]
        pi_etat = etat_ha(self.etat["pi_entite"]) if self.etat.get("pi_entite") else None
        with self.verrou:
            e = self.etat
            e["memoire"], e["systeme"], e["pi_etat"] = mem, sysv, pi_etat
            e["charge"] = [float(x) for x in charge] if len(charge) == 3 else None
            if pc is not None:
                e["minutes"].append([round(t), pc, iow, sysv.get("temp"), (mem or {}).get("dispo_mo"), sysv.get("freq")])
            e["minutes"] = [m for m in e["minutes"] if m[0] > t - GARDE_MIN_S]
            h = int(t // 3600 * 3600)                     # moyennes horaires, 7 jours
            hs = e["heures"]
            if pc is not None:
                if not hs or hs[-1][0] != h:
                    hs.append([h, 0.0, 0, 0.0, None, None])
                x = hs[-1]
                x[1], x[2] = round(x[1] + pc, 1), x[2] + 1
                x[3] = max(x[3], pc)
                if sysv.get("temp") is not None:
                    x[4] = max(x[4] or 0, sysv["temp"])
                if mem:
                    x[5] = mem["dispo_mo"] if x[5] is None else min(x[5], mem["dispo_mo"])
            e["heures"] = [x for x in hs if x[0] > t - GARDE_S]

    def conteneurs(self, t):
        lst, err = stats_conteneurs()
        with self.verrou:
            if lst:
                self.etat["conteneurs"].append([round(t), {c["slug"]: [c["cpu"], c["mem_mo"], c["nom"]] for c in lst}])
            self.etat["conteneurs"] = [c for c in self.etat["conteneurs"] if c[0] > t - GARDE_MIN_S]
            self.etat["conteneurs_erreur"] = err

    def lent(self):
        r = _supervisor("http://supervisor/host/info")
        d = ((r or {}).get("json") or {}).get("data") or {} if r and r.get("status") == 200 else {}
        if d.get("disk_total"):
            with self.verrou:
                self.etat["disque"] = {"total_go": round(d["disk_total"], 1), "utilise_go": round(d.get("disk_used") or 0, 1),
                                       "libre_go": round(d.get("disk_free") or 0, 1)}

    def base(self):
        """Toutes les 3 h : entités bavardes, tension du secteur, sous-tensions du Pi (7 j), rapprochées des coupures."""
        import reseau
        cfg = reseau.config_ha()
        if cfg is None or sqlite3 is None:
            return
        db = pathlib.Path(cfg) / "home-assistant_v2.db"
        if not db.exists():
            return
        t = time.time()
        self.travail = "historique"
        try:
            tension, pi = entites_tension(cfg)
            privees = entites_privees(cfg)
            rows, total = entites_bavardes(db, t - 86400)
            hist = lire_historique(db, list(tension) + ([pi] if pi else []), t - GARDE_S)
            ts = {}
            for eid, nom in tension.items():
                s = analyser_tension(hist.get(eid) or [], t)
                if s:
                    ts[nom] = dict(s, entite=eid)
            ev = []
            try:
                ev = self.evenements(GARDE_S) if self.evenements else []
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            lien = []
            for nom, s in ts.items():
                moments = [x[0] for x in s["chutes"]] + [x[0] for x in s["hors_norme"]]
                for te, label in ev:
                    if any(abs(te - m) <= 120 for m in moments):
                        lien.append({"capteur": nom, "t": te, "quoi": label})
            b = {"t": t, "taille_mo": round(db.stat().st_size / 1048576), "total_24h": total,
                 "bavardes": [{"entite": masquer(e, privees), "lignes_24h": n, "par_h": round(n / 24)} for e, n in rows],
                 "tension": ts, "tension_et_coupures": lien[-30:],
                 "pi_episodes": episodes_on([(x[0], x[1]) for x in hist.get(pi) or []])[-30:] if pi else []}
            with self.verrou:
                self.etat["base"], self.etat["pi_entite"], self.erreur = b, pi, None
        except Exception as e:  # noqa: BLE001
            if not (sqlite3 and isinstance(e, sqlite3.Error)):
                traceback.print_exc()
            self.erreur = f"historique : {type(e).__name__}: {e}"[:200]
        finally:
            self.travail = None

    def sauver(self):
        with self.verrou:
            DIR.mkdir(parents=True, exist_ok=True)
            (DIR / "etat.json").write_text(json.dumps(self.etat, ensure_ascii=False), encoding="utf-8")

    def analyse(self):
        ev = []
        try:
            ev = self.evenements(86400) if self.evenements else []
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        with self.verrou:
            an = analyser(self.etat, time.time(), ev)
        an.update(actif=self.actif, travail=self.travail, erreur=self.erreur)
        return an

    def exporter(self, ex, log):
        an = self.analyse()
        if not an.get("echantillons_24h"):
            log("ℹ️ Charge du Pi : pas encore de mesure.")
            return None
        d = ex / "reseau"
        d.mkdir(parents=True, exist_ok=True)
        (d / "charge.json").write_text(json.dumps(an, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        c = an["pi"]["cpu"]
        log(f"🧮 Charge du Pi exportée : processeur {_fr(c.get('moy_24h'))} % en moyenne (pointe {_fr(c.get('max_24h'))} %), "
            f"{len(an['pics'])} pic(s), {len(an['conteneurs'])} conteneur(s).")
        return an


CH = Charge()
