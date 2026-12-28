"""Fiabilité de tous les appareils de la maison, d'après l'historique de Home Assistant (bibliothèque standard uniquement).

Lit la base de l'historique (SQLite, `home-assistant_v2.db`) en LECTURE SEULE : pour chaque appareil, les périodes où ses
entités étaient « indisponibles » sur 7 jours. Les redémarrages de HA sont écartés ; les appareils tombés ensemble sont
regroupés (coupure Wi-Fi générale, Zigbee2MQTT, broker MQTT…). Chaque appareil est rangé par liaison (Wi-Fi, Zigbee, MQTT,
Bluetooth, nuage) d'après son intégration.

Vie privée : les téléphones (mobile_app), personnes et traceurs sont exclus ; l'export ne contient que des noms d'appareils.
"""
import json
import os
import pathlib
import threading
import time
import traceback
from datetime import datetime, timezone

import remise  # noqa: E402 — date de la remise à zéro (0.12.14)

try:
    import sqlite3
except ImportError:          # Python sans SQLite : l'onglet le dit, le reste de l'application marche
    sqlite3 = None

DATA = pathlib.Path(os.environ.get("HA_MAISON_DATA", "/data"))
DIR = DATA / "fiabilite"
JOURS = 7
GROUPE_S = 60                 # appareils tombés à moins de 60 s d'écart = même événement
GENERAL = 3                   # à partir de 3 appareils : événement général
CHRONIQUE_PART = 0.25         # indisponible plus d'un quart du temps…
CHRONIQUE_JOUR = 30           # … ou plus de 30 coupures par jour : appareil « chronique », tenu hors des regroupements
                              # (sinon il tombe « avec » n'importe qui et fabrique de fausses coupures générales)
APRES_DEMARRAGE_S = 300       # indisponible jusqu'à 5 min après le démarrage de HA = normal
FIN_DEMARRAGE_S = 600
INTERVALLE_S = 3 * 3600
MAX_LIGNES = 200_000
EXCLUS = {"mobile_app", "person", "zone", "sun", "template", "group", "derivative", "utility_meter", "integration", "statistics",
          "history_stats", "threshold", "min_max", "trend", "local_calendar", "local_todo", "shopping_list", "backup", "hacs",
          "browser_mod", "input_boolean", "input_number", "input_select", "input_text", "input_datetime", "input_button",
          "counter", "timer", "schedule", "workday", "season", "moon", "uptime", "systemmonitor", "filter", "combined_energy",
          "energy", "tod", "random", "time_date", "generic_thermostat", "switch_as_x", "compensation", "mold_indicator", "bayesian"}
DOMAINES_EXCLUS = {"update", "button", "event", "scene", "device_tracker", "person", "image", "notify", "tts", "stt", "wake_word",
                   "conversation", "ai_task", "todo", "calendar"}
ORDRE = ("binary_sensor", "light", "switch", "fan", "cover", "climate", "lock", "media_player", "camera", "sensor", "select", "number")
WIFI = {"esphome", "wiz", "tplink", "tapo_control", "tapo", "cast", "samsungtv", "shelly", "tuya_local", "localtuya", "broadlink", "wled",
        "yeelight", "xiaomi_miio", "androidtv", "androidtv_remote", "sonos", "nanoleaf", "lifx", "elgato", "dlna_dmr", "dlna_dms", "upnp",
        "onvif", "generic", "webostv", "braviatv", "philips_js", "denonavr", "yamaha_musiccast", "reolink", "foscam", "amcrest",
        "synology_dsm", "ipp", "brother", "octoprint", "daikin", "hue", "nut", "unifiprotect", "kodi", "panasonic_viera", "vizio",
        "roku", "apple_tv", "homekit_controller", "wemo", "tasmota", "bosch_shc", "fully_kiosk", "fritz", "fritzbox"}
NUAGE = {"tuya", "smartlife", "google", "nest", "ring", "netatmo", "ecovacs", "roborock", "spotify", "met", "openweathermap",
         "smartthings", "ezviz", "blink", "arlo", "tado", "withings", "icloud", "tesla_fleet", "renault", "volvo", "accuweather",
         "anthropic", "openai_conversation", "google_generative_ai_conversation", "waze_travel_time", "google_travel_time",
         "remote_calendar", "caldav", "google_calendar", "meteo_france", "irm_kmi", "buienradar", "forecast_solar", "smhi", "dreame",
         "xiaomi_cloud", "tapo_cloud", "sensibo", "airthings", "somfy", "overkiz", "rss_feed_reader", "feedreader", "speedtestdotnet"}
BLUETOOTH = {"bluetooth", "xiaomi_ble", "bthome", "switchbot", "govee_ble", "inkbird", "sensorpush", "oralb", "ibeacon", "ld2410_ble",
             "led_ble", "yalexs_ble", "qingping", "thermobeacon", "bluemaestro", "moat", "sensirion_ble", "mopeka", "ruuvitag_ble"}
NOM_TRANSPORT = {"wifi": "Wi-Fi / réseau", "zigbee": "Zigbee", "ebus": "eBUS (ebusd)", "mqtt": "MQTT", "bluetooth": "Bluetooth",
                 "nuage": "nuage / internet", "frigate": "caméras (Frigate)", "addon": "add-ons", "autre": "autre"}


def _lire(path, defaut):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaut


def transport(domaine, identifiants):
    ids = " ".join(f"{a}:{b}" for a, b in identifiants or [] if isinstance(a, str))
    if domaine == "mqtt":
        if "zigbee2mqtt" in ids:
            return "zigbee"
        if "ebusd" in ids:
            return "ebus"
        return "mqtt"
    if domaine in ("zha", "deconz"):
        return "zigbee"
    if domaine == "frigate":
        return "frigate"
    if domaine == "hassio":
        return "addon"
    if domaine in WIFI:
        return "wifi"
    if domaine in BLUETOOTH:
        return "bluetooth"
    if domaine in NUAGE:
        return "nuage"
    return "autre"


def appareils(cfg):
    """{device_id: {nom, transport, integration, piece, entites:[entity_id…]}} depuis les registres de HA."""
    st = pathlib.Path(cfg) / ".storage"
    devs = (_lire(st / "core.device_registry", {}).get("data") or {}).get("devices") or []
    ents = (_lire(st / "core.entity_registry", {}).get("data") or {}).get("entities") or []
    entrees = {e.get("entry_id"): e.get("domain") for e in (_lire(st / "core.config_entries", {}).get("data") or {}).get("entries") or []}
    pieces = {a.get("id"): a.get("name") for a in (_lire(st / "core.area_registry", {}).get("data") or {}).get("areas") or []}
    out = {}
    for d in devs:
        if d.get("disabled_by"):
            continue
        ce = d.get("primary_config_entry") or d.get("config_entry_id") or next(iter(d.get("config_entries") or []), None)
        dom = entrees.get(ce)
        if not dom or dom in EXCLUS:
            continue
        out[d["id"]] = {"nom": (d.get("name_by_user") or d.get("name") or "?").strip(), "transport": transport(dom, d.get("identifiers")),
                        "integration": dom, "piece": pieces.get(d.get("area_id")), "service": d.get("entry_type") == "service",
                        "entites": [], "_area": d.get("area_id")}
    statuts = {}
    for e in ents:
        d = out.get(e.get("device_id"))
        eid = str(e.get("entity_id") or "")
        if not d or e.get("disabled_by") or eid.split(".")[0] in DOMAINES_EXCLUS:
            continue
        if est_statut(e):
            statuts[e.get("device_id")] = eid
        d["entites"].append((0 if e.get("entity_category") is None else 1,
                             ORDRE.index(eid.split(".")[0]) if eid.split(".")[0] in ORDRE else len(ORDRE), eid))
    for k, d in out.items():
        # 0.12.11 : ESPHome — son capteur « Connecté à Home Assistant » (status) dit seul s'il est joignable : « off » = déconnecté.
        # Avant : deux entités de diagnostic qui ne passent presque jamais « indisponibles » ensemble (23/12 : le badge
        # déconnecté des heures, 7 coupures « d'1 min » en 7 jours dans la fiabilité).
        d["entites"] = [statuts[k]] if k in statuts else [x[2] for x in sorted(d["entites"])[:2]]
        if k in statuts:
            d["statut"] = True
        d.pop("_area", None)
    return {k: v for k, v in out.items() if v["entites"]}


def est_statut(e):
    """Capteur « Connecté à Home Assistant » d'un ESPHome (plateforme status : connectivité, jamais « indisponible »)."""
    return (e.get("platform") == "esphome" and str(e.get("entity_id", "")).startswith("binary_sensor.")
            and (e.get("original_device_class") or e.get("device_class")) == "connectivity")


def episodes(lignes, depuis, maintenant, avant=None, bas=("unavailable",)):
    """[(état, horodatage)] triés → périodes « unavailable » [[début, fin ou None]] dans la fenêtre.
    `bas` : états qui comptent comme une coupure (capteur de connexion d'un ESPHome : « off » aussi)."""
    out, debut = [], None
    if avant in bas:
        debut = depuis
    for etat, ts in lignes:
        if etat in bas:
            if debut is None:
                debut = ts
        elif debut is not None:
            out.append([debut, ts])
            debut = None
    if debut is not None:
        out.append([debut, None])
    return out


def intersection(a, b, maintenant):
    """Périodes où les deux entités étaient indisponibles ensemble (l'appareil, pas une valeur)."""
    out = []
    for x0, x1 in a:
        for y0, y1 in b:
            d, f = max(x0, y0), min(x1 or maintenant, y1 or maintenant)
            if f > d or (f == d and x1 is None and y1 is None):
                out.append([d, None if (x1 is None and y1 is None) else f])
    return out


def fenetres_redemarrage(runs, debuts):
    """Fenêtres où « indisponible » est normal : de l'arrêt de HA à 5 min après son démarrage."""
    out = []
    runs = sorted(runs)
    for i, (start, end) in enumerate(runs):
        prec = runs[i - 1][1] if i else None
        out.append([(prec or start) - 60, start + APRES_DEMARRAGE_S, start])
    for s in debuts:
        if not any(a <= s <= b for a, b, _ in out):
            out.append([s - 60, s + APRES_DEMARRAGE_S, s])
    return sorted(out)


def filtrer_redemarrages(eps, fenetres):
    garde = []
    for d, f in eps:
        fen = next((w for w in fenetres if w[0] <= d <= w[1]), None)
        if fen and f is not None and f <= fen[2] + FIN_DEMARRAGE_S:
            continue
        garde.append([d, f])
    return garde


def _ts(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).replace(tzinfo=timezone.utc).timestamp() \
            if "+" not in str(v)[10:] else datetime.fromisoformat(str(v)).timestamp()
    except ValueError:
        return None


def lire_base(chemin, entites, depuis, maintenant, statuts=()):
    """{entity_id: [[début, fin]]} et (runs, démarrages) depuis la base SQLite, en lecture seule."""
    con = sqlite3.connect(f"file:{chemin}?mode=ro", uri=True, timeout=20)
    try:
        con.execute("PRAGMA query_only = 1")
        meta = {}
        ids = sorted(set(entites))
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            for mid, eid in con.execute(f"SELECT metadata_id, entity_id FROM states_meta WHERE entity_id IN ({','.join('?' * len(part))})", part):
                meta[eid] = mid
        res = {}
        for eid, mid in meta.items():
            av = con.execute("SELECT state FROM states WHERE metadata_id = ? AND last_updated_ts <= ? ORDER BY last_updated_ts DESC LIMIT 1",
                             (mid, depuis)).fetchone()
            lignes = con.execute("SELECT state, last_updated_ts FROM states WHERE metadata_id = ? AND last_updated_ts > ? "
                                 "ORDER BY last_updated_ts LIMIT ?", (mid, depuis, MAX_LIGNES)).fetchall()
            res[eid] = episodes(lignes, depuis, maintenant, av[0] if av else None,
                                bas=("unavailable", "off") if eid in statuts else ("unavailable",))
        runs, debuts = [], []
        try:
            for s, e in con.execute("SELECT start, end FROM recorder_runs ORDER BY start DESC LIMIT 200"):
                ts, te = _ts(s), _ts(e)
                if ts and ts > depuis - 86400:
                    runs.append((ts, te))
        except sqlite3.Error:
            pass
        try:
            for (t,) in con.execute("SELECT e.time_fired_ts FROM events e JOIN event_types y ON e.event_type_id = y.event_type_id "
                                    "WHERE y.event_type = 'homeassistant_start' AND e.time_fired_ts > ?", (depuis,)):
                debuts.append(t)
        except sqlite3.Error:
            pass
        return res, runs, debuts
    finally:
        con.close()


def grouper(eps_app, info):
    """Épisodes de tous les appareils → événements (appareils tombés ensemble)."""
    tous = sorted((d, f, k) for k, eps in eps_app.items() for d, f in eps)
    evs, cour = [], None
    for d, f, k in tous:
        if cour and d - cour["debut"] <= GROUPE_S:
            if k not in cour["cles"]:
                cour["cles"].append(k)
            cour["fins"].append(f)
            continue
        cour = {"debut": d, "cles": [k], "fins": [f]}
        evs.append(cour)
    out = []
    for e in evs:
        tr = {}
        for k in e["cles"]:
            tr[info[k]["transport"]] = tr.get(info[k]["transport"], 0) + 1
        n = len(e["cles"])
        maj = max(tr, key=tr.get)
        nature = "seul" if n == 1 else ("plusieurs" if n < GENERAL else
                                        ("wifi" if maj == "wifi" and tr[maj] * 2 >= n else "zigbee" if maj == "zigbee" and tr[maj] * 2 >= n
                                         else "mqtt" if tr.get("zigbee", 0) + tr.get("mqtt", 0) + tr.get("ebus", 0) >= n * 0.6
                                         else "nuage" if maj == "nuage" else "general"))
        fin = None if any(x is None for x in e["fins"]) else max(e["fins"])
        out.append({"debut": e["debut"], "fin": fin, "nature": nature, "transports": tr, "cles": e["cles"],
                    "appareils": sorted(info[k]["nom"] for k in e["cles"])})
    return out


def cycle(eps):
    """Période (s) si les coupures reviennent comme une horloge (≥ 70 % des écarts à ± 10 % de la médiane), sinon None."""
    d = sorted(deb for deb, _ in eps)
    ec = sorted(b - a for a, b in zip(d, d[1:]) if b > a)
    if len(ec) < 20:
        return None
    m = ec[len(ec) // 2]
    return round(m) if m > 0 and len([e for e in ec if abs(e - m) <= m * 0.1]) >= 0.7 * len(ec) else None


def analyser(info, eps_app, maintenant, fenetres, extra=None, debut=None):
    """debut (0.12.14) : remise à zéro plus récente que 7 jours → seules comptent les coupures finies après elle ; une panne
    encore en cours garde sa vraie date de début (« indisponible depuis 6 j »), mais sa durée n'est comptée que depuis la remise."""
    extra = extra or {}
    debut = debut if debut and debut > maintenant - JOURS * 86400 else maintenant - JOURS * 86400
    eps_app = {k: [(d, f) for d, f in eps if f is None or f > debut] for k, eps in eps_app.items()}
    fenetre = max(3600.0, maintenant - debut)
    jours = fenetre / 86400
    chroniques = set()
    for k, eps in eps_app.items():
        dur = sum(((f or maintenant) - max(deb, debut)) for deb, f in eps)
        if not info[k].get("service") and ((len(eps) >= 10 and dur >= CHRONIQUE_PART * fenetre) or len(eps) >= CHRONIQUE_JOUR * max(1.0, jours)):
            chroniques.add(k)
    evs = grouper({k: v for k, v in eps_app.items() if k not in chroniques}, info)
    general = {}
    for e in evs:
        if len(e["cles"]) >= GENERAL:
            for k in e["cles"]:
                general[k] = general.get(k, 0) + 1
    apps = []
    for k, d in info.items():
        eps = eps_app.get(k) or []
        dur = [((f or maintenant) - max(deb, debut)) for deb, f in eps]
        en_cours = next((deb for deb, f in eps if f is None), None)
        apps.append({"nom": d["nom"], "transport": d["transport"], "liaison": NOM_TRANSPORT.get(d["transport"], d["transport"]),
                     "integration": d["integration"], "piece": d.get("piece"), "coupures": len(eps), "avec_d_autres": general.get(k, 0),
                     "seul": len(eps) - general.get(k, 0), "duree_s": round(sum(dur)), "plus_longue_s": round(max(dur)) if dur else 0,
                     "coupures_24h": len([1 for deb, _ in eps if deb > maintenant - 86400]),
                     "coupures_6h": len([1 for deb, _ in eps if deb > maintenant - 6 * 3600]),
                     "part_indisponible": round(sum(dur) / fenetre, 3), "chronique": k in chroniques,
                     "cycle_s": cycle(eps) if k in chroniques else None,
                     "derniere": max((deb for deb, _ in eps), default=None), "en_cours_depuis": en_cours, "service": d.get("service"),
                     **({k2: v for k2, v in (extra.get(d["nom"]) or {}).items()})})
    apps.sort(key=lambda a: (-a["seul"], -a["duree_s"], a["nom"]))
    par_tr = {}
    for a in apps:
        x = par_tr.setdefault(a["liaison"], {"appareils": 0, "avec_coupure": 0, "coupures": 0, "duree_s": 0})
        x["appareils"] += 1
        x["coupures"] += a["coupures"]
        x["duree_s"] += a["duree_s"]
        x["avec_coupure"] += 1 if a["coupures"] else 0
    bilan = {}
    for e in evs:
        if len(e["cles"]) >= GENERAL:
            bilan[e["nature"]] = bilan.get(e["nature"], 0) + 1
    generaux = [e for e in evs if len(e["cles"]) >= GENERAL]
    paires = [e for e in evs if len(e["cles"]) == 2][-40:]
    an = {"maj": maintenant, "jours": JOURS if jours >= JOURS - 0.01 else round(jours, 1), "debut": debut,
          "periode": remise.periode(maintenant, JOURS * 86400), "periode_titre": remise.titre(maintenant, JOURS * 86400), "appareils": apps, "par_liaison": par_tr, "bilan": bilan,
          "evenements": [{k: v for k, v in e.items() if k != "cles"} for e in sorted(generaux + paires, key=lambda e: e["debut"])],
          "chroniques": sorted(info[k]["nom"] for k in chroniques),
          "redemarrages_ha": len([w for w in fenetres if w[2] > debut]),
          "resume": {"appareils": len(apps), "stables": len([a for a in apps if not a["coupures"]]),
                     "hors_ligne": [a["nom"] for a in apps if a["en_cours_depuis"] and maintenant - a["en_cours_depuis"] > 600 and not a["service"]],
                     "instables": [a["nom"] for a in apps if a["seul"] >= 5 and not a["service"]],
                     "generaux": sum(bilan.values())}}
    an["recommandations"] = recommandations(an)
    return an


def _per(an):
    """« en 7 jours », ou « depuis la remise à zéro du … » (0.12.14)."""
    return an.get("periode") or f"en {an.get('jours', JOURS)} jours"


def _h(t):
    return time.strftime("%d/%m %H:%M", time.localtime(t)) if t else "?"


def _duree(s):
    s = int(s or 0)
    if s >= 86400:
        return f"{s // 86400} j {s % 86400 // 3600} h"
    return f"{s // 3600} h {s % 3600 // 60:02d}" if s >= 3600 else f"{max(1, s // 60)} min"


def conseil(a):
    """Piste selon la liaison de l'appareil (et le signal / répéteur / LQI quand on les connaît)."""
    t = a["transport"]
    if t == "wifi":
        if a.get("rssi") is not None and a["rssi"] <= -80:
            return f"signal Wi-Fi très faible ({a['rssi']} dBm) : rapprocher l'appareil ou le point d'accès, ou antenne externe"
        if a.get("via") and "buanderie" in str(a["via"]).lower():
            return f"passe par « {a['via']} », le maillon faible : lui imposer un autre point d'accès"
        return "Wi-Fi : vérifier son alimentation, son signal et son point d'accès (onglet Wi-Fi)"
    if t == "zigbee":
        if a.get("interview") is False:
            return ("son appairage n'a jamais abouti (interview Zigbee inachevée) : le ré-appairer près d'un routeur — "
                    "« Autoriser l'appairage » dans Zigbee2MQTT, puis le bouton de l'appareil 5 s ; une pile neuve n'y change rien")
        if a.get("en_cours_depuis") and a.get("maj", 0) - a["en_cours_depuis"] > 2 * 86400:
            return ("il ne parle plus du tout depuis plus de 2 jours : pile vide, ou il a perdu le réseau (pile neuve → le ré-appairer "
                    "près d'un routeur)")
        if a.get("lqi") is not None and a["lqi"] < 60:
            return f"liaison Zigbee faible ({a['lqi']}/255) : ajouter un routeur Zigbee (prise) entre lui et le reste du réseau"
        return "Zigbee : pile, ou routeur parent instable (onglet Zigbee)"
    if t == "nuage":
        return "dépend d'internet et du serveur du fabricant : une intégration locale serait plus fiable"
    if t == "bluetooth":
        return "Bluetooth : portée courte depuis le Pi ; un proxy Bluetooth ESPHome près de l'appareil aide"
    if t in ("mqtt", "ebus"):
        return "passe par le broker MQTT : voir son service (ebusd, ESPHome MQTT…)"
    return "voir le journal de son intégration"


def recommandations(an):
    rec = []

    def dire(niveau, texte):
        rec.append({"niveau": niveau, "texte": texte, "domaine": "fiabilite"})

    b, r = an["bilan"], an["resume"]
    gens = [e for e in an.get("evenements") or [] if len(e["appareils"]) >= GENERAL]

    def detail(nature):
        ev = [e for e in gens if e["nature"] == nature]
        if not ev:
            return ""
        freq = {}
        for e in ev:
            for n in e["appareils"]:
                freq[n] = freq.get(n, 0) + 1
        top = sorted(freq.items(), key=lambda x: -x[1])[:4]
        return (" Dernières : " + ", ".join(_h(e["debut"]) for e in ev[-3:]) + " ; appareils le plus souvent touchés : "
                + ", ".join(f"{n} ({c})" for n, c in top) + ".")

    if b.get("wifi", 0) >= 2:
        dire("important", f"{b['wifi']} coupures Wi-Fi générales {_per(an)} (3 appareils Wi-Fi ou plus tombés ensemble, "
                          "appareils chroniques mis à part) : c'est le réseau (box / répéteurs), pas les appareils — voir l'onglet Wi-Fi."
                          + detail("wifi"))
    if b.get("zigbee", 0) >= 2:
        dire("important", f"{b['zigbee']} décrochages généraux du Zigbee {_per(an)} : Zigbee2MQTT ou la clé Zigbee "
                          "(rallonge USB 2, loin du Pi et des disques USB 3)." + detail("zigbee"))
    if b.get("mqtt", 0) >= 2:
        dire("conseil", f"{b['mqtt']} pertes générales des appareils MQTT {_per(an)} : broker Mosquitto redémarré ou surchargé."
                        + detail("mqtt"))
    if b.get("general", 0) >= 2:
        dire("conseil", f"{b['general']} coupures touchant des appareils de toutes sortes {_per(an)} (Pi, alimentation, réseau)."
                        + detail("general"))
    for a in an["appareils"]:
        if a["nom"] in r["hors_ligne"]:
            dire("important", f"« {a['nom']} » ({a['liaison']}) est indisponible depuis {_duree(an['maj'] - a['en_cours_depuis'])} : "
                              + conseil(dict(a, maj=an["maj"])) + ".")
    for a in an["appareils"]:
        if a.get("chronique") and a["nom"] not in r["hors_ligne"]:
            cyc = (f" ; les coupures reviennent comme une horloge, toutes les {_duree(a['cycle_s'])} : l'appareil perd sa connexion et "
                   "se reconnecte sans cesse (redémarrer l'appareil, vérifier son signal Wi-Fi)") if a.get("cycle_s") else ""
            dire("important" if a["coupures_24h"] else "info",
                 f"« {a['nom']} » ({a['liaison']}) est indisponible {round(a['part_indisponible'] * 100)} % du temps "
                 f"({a['coupures']} coupures {_per(an)}, dont {a['coupures_24h']} ces dernières 24 h et {a['coupures_6h']} ces "
                 f"6 dernières heures){cyc} — {conseil(a)}.")
    n = 0
    for a in an["appareils"]:
        if a["seul"] >= 5 and a["nom"] not in r["hors_ligne"] and not a.get("service") and not a.get("chronique") and n < 10:
            n += 1
            recent = (f" ; dont {a['coupures_24h']} ces dernières 24 h ({a['coupures_6h']} ces 6 dernières heures)" if a["coupures_24h"]
                      else " ; aucune ces dernières 24 h")
            dire("conseil" if a["coupures_24h"] else "info",
                 f"« {a['nom']} » ({a['liaison']}) : {a['seul']} coupures à lui seul {_per(an)} "
                 f"({_duree(a['duree_s'])} au total, la plus longue {_duree(a['plus_longue_s'])}{recent}) — {conseil(a)}.")
    nuage = [a for a in an["appareils"] if a["transport"] == "nuage" and a["seul"] >= 3 and not a.get("chronique")]
    if nuage:
        dire("info", "Appareils « nuage » qui décrochent : " + ", ".join(a["nom"] for a in nuage[:6])
             + " — ils dépendent d'internet et du serveur du fabricant.")
    if an.get("redemarrages_ha", 0) >= 5:
        dire("info", f"Home Assistant a redémarré {an['redemarrages_ha']} fois {_per(an)}.")
    if not rec and an["appareils"]:
        dire("info", f"Aucun appareil instable : {r['stables']} sur {r['appareils']} sans aucune coupure {_per(an)}.")
    return rec


# ───────────────────────── service de fond ─────────────────────────
class Fiabilite:
    def __init__(self):
        self.verrou = threading.Lock()
        self.dernier = _lire(DIR / "derniere.json", None)
        self.travail = None
        self.erreur = None
        self.actif = False
        self.extra = None              # () → {nom: {rssi, via, lqi}} fourni par le serveur (Wi-Fi, Zigbee)

    def demarrer(self, extra=None):
        if self.actif:
            return
        self.actif, self.extra = True, extra
        threading.Thread(target=self._boucle, name="fiabilite", daemon=True).start()

    def _boucle(self):
        time.sleep(120)                # laisser HA et le diagnostic réseau démarrer
        while self.actif:
            self.calculer()
            time.sleep(INTERVALLE_S)

    def lancer(self):
        with self.verrou:
            if self.travail:
                return {"message": "Calcul déjà en cours…"}
            self.travail = "calcul"
        threading.Thread(target=self.calculer, args=(True,), daemon=True).start()
        return {"message": "Calcul de la fiabilité lancé (quelques secondes à une minute)."}

    def calculer(self, deja=False):
        if not deja:
            with self.verrou:
                if self.travail:
                    return
                self.travail = "calcul"
        try:
            import reseau
            cfg = reseau.config_ha()
            if cfg is None:
                raise FileNotFoundError("dossier de configuration de HA introuvable")
            if sqlite3 is None:
                raise FileNotFoundError("module SQLite absent de Python : historique illisible")
            base = pathlib.Path(cfg) / "home-assistant_v2.db"
            if not base.exists():
                raise FileNotFoundError("base de l'historique introuvable (home-assistant_v2.db : recorder sur MariaDB ?)")
            info = appareils(cfg)
            maintenant = time.time()
            depuis = maintenant - JOURS * 86400
            t0 = time.time()
            par_ent, runs, debuts = lire_base(base, [e for d in info.values() for e in d["entites"]], depuis, maintenant,
                                              statuts={d["entites"][0] for d in info.values() if d.get("statut")})
            fen = fenetres_redemarrage(runs, debuts)
            eps = {}
            for k, d in info.items():
                listes = [par_ent.get(e) for e in d["entites"] if e in par_ent]
                if not listes:
                    continue
                x = listes[0] if len(listes) == 1 else intersection(listes[0], listes[1], maintenant)
                eps[k] = filtrer_redemarrages(x, fen)
            info = {k: v for k, v in info.items() if k in eps}
            extra = {}
            try:
                extra = self.extra() if self.extra else {}
            except Exception:  # noqa: BLE001 — facultatif
                traceback.print_exc()
            an = analyser(info, eps, maintenant, fen, extra, debut=remise.active(maintenant, JOURS * 86400))
            an["calcul_s"] = round(time.time() - t0, 1)
            DIR.mkdir(parents=True, exist_ok=True)
            (DIR / "derniere.json").write_text(json.dumps(an, ensure_ascii=False), encoding="utf-8")
            with self.verrou:
                self.dernier, self.erreur = an, None
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, (FileNotFoundError, *((sqlite3.Error,) if sqlite3 else ()))):
                traceback.print_exc()
            with self.verrou:
                self.erreur = f"{type(e).__name__}: {e}"[:200]
        finally:
            with self.verrou:
                self.travail = None

    def analyse(self):
        with self.verrou:
            an = dict(self.dernier or {})
            an.update(travail=self.travail, erreur=self.erreur)
        return an

    def exporter(self, ex, log):
        an = self.analyse()
        if not an.get("appareils"):
            log(f"ℹ️ Fiabilité des appareils : pas encore calculée ({an.get('erreur') or 'premier calcul 2 min après le démarrage'}).")
            return an
        d = ex / "reseau"
        d.mkdir(parents=True, exist_ok=True)
        (d / "fiabilite.json").write_text(json.dumps(an, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        r = an["resume"]
        log(f"🩺 Fiabilité exportée : {r['appareils']} appareils, {r['stables']} sans coupure, {len(r['instables'])} instable(s), "
            f"{r['generaux']} coupure(s) générale(s) {_per(an)}.")
        return an


FIAB = Fiabilite()
