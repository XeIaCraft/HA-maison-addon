"""Rapport lisible commun (exports/reseau/rapport.md) : réseau Wi-Fi, Zigbee / MQTT, fiabilité des appareils."""
import time


def _h(t):
    return time.strftime("%d/%m %H:%M", time.localtime(t)) if t else "—"


def _fr(v, d=0):
    return f"{v:.{d}f}".replace(".", ",") if isinstance(v, (int, float)) else "—"


def _duree(s):
    s = int(s or 0)
    if s >= 86400:
        return f"{s // 86400} j {s % 86400 // 3600} h"
    return f"{s // 3600} h {s % 3600 // 60:02d}" if s >= 3600 else (f"{s // 60} min" if s >= 60 else f"{s} s")


def zigbee_md(an):
    if not an:
        return []
    L = ["", f"# Zigbee / MQTT — {_h(an.get('maj'))}", ""]
    if not an.get("connecte") and not an.get("appareils"):
        return L + [f"Pas de données : {an.get('erreur') or 'connexion au broker en cours'}."]
    p, r = an.get("pont") or {}, an.get("resume") or {}
    L.append(f"Zigbee2MQTT {p.get('version') or '?'} · pont {p.get('etat') or '?'} · coordinateur {p.get('coordinateur') or '?'} "
             f"(firmware {p.get('firmware') or '?'}) · canal {p.get('canal') or '?'} · puissance {p.get('puissance') or '?'} dBm · "
             f"{r.get('en_ligne', 0)}/{r.get('total', 0)} en ligne · {r.get('routeurs', 0)} routeurs, {r.get('terminaux', 0)} sur pile · "
             f"arrêts du pont 7 j : {p.get('pannes_7j', 0)} · erreurs de l'adaptateur 7 j : {p.get('erreurs_adaptateur_7j', 0)} · "
             f"carte du réseau : {_h(an.get('carte_t'))}")
    src = {"broker": "broker MQTT (identifiants du Supervisor)", "ha": "écoute par Home Assistant (WebSocket)",
           "anonyme": "broker MQTT sans identifiants"}.get(an.get("source"))
    if src:
        L.append(f"Connexion : {src}" + (f" — identifiants du Supervisor : {an['service_mqtt']}" if an.get("service_mqtt") else ""))
    b = an.get("broker") or {}
    if b:
        L.append(f"Broker : {b.get('version') or '?'} · clients {b.get('clients/connected') or '?'} · redémarrages 7 j : "
                 f"{b.get('redemarrages_7j', 0)} · messages perdus : {b.get('publish/messages/dropped') or '0'}")
    L += ["", "## Conclusions", ""] + [f"- **{x['niveau']}** — {x['texte']}" for x in an.get("recommandations") or []]
    L += ["", "## Appareils Zigbee", "", "| Nom | Type | Modèle | État | LQI (moy. 24 h / min 7 j) | Pile | Coupures 7 j | Hors ligne 7 j | "
          "Échecs d'envoi 7 j | Parent (LQI) | Relais | Dernier message |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    ordre = sorted(an.get("appareils") or [], key=lambda a: (a.get("dispo") != "offline", -a.get("coupures_7j", 0), -a.get("echecs_7j", 0), a["nom"]))
    for a in ordre:
        parent = (a.get("parent") or "—") + (f" ({a['lqi_parent']})" if a.get("lqi_parent") is not None else "")
        L.append(f"| {a['nom']} | {a.get('type') or '?'} | {a.get('modele') or '?'} | {a.get('dispo') or '?'} | "
                 f"{_fr(a.get('lqi_moy_24h'))} / {_fr(a.get('lqi_min_7j'))} | {_fr(a.get('batterie'))} | {a.get('coupures_7j', 0)} | "
                 f"{_duree(a.get('hors_ligne_7j_s')) if a.get('hors_ligne_7j_s') else '—'} | {a.get('echecs_7j', 0)} | "
                 f"{parent} | "
                 f"{a.get('profondeur') if a.get('profondeur') is not None else '—'} | {_h(a.get('dernier'))} |")
    st = an.get("statuts") or []
    if st:
        L += ["", "## Autres appareils MQTT (dernière volonté)", "", "| Sujet | État | Coupures 24 h | Coupures 7 j | Hors ligne 7 j |", "|---|---|---|---|---|"]
        L += [f"| {s['sujet']} | {s.get('etat') or '?'} | {s.get('coupures_24h', 0)} | {s.get('coupures_7j', 0)} | {_duree(s.get('hors_ligne_7j_s'))} |" for s in st]
    return L


def fiabilite_md(an):
    if not an:
        return []
    L = ["", f"# Fiabilité des appareils (historique de HA, {an.get('jours', 7)} jours) — {_h(an.get('maj'))}", ""]
    if not an.get("appareils"):
        return L + [f"Pas encore calculée : {an.get('erreur') or 'premier calcul 2 min après le démarrage'}."]
    r, b = an.get("resume") or {}, an.get("bilan") or {}
    L.append(f"{r.get('appareils')} appareils suivis · {r.get('stables')} sans aucune coupure · redémarrages de HA écartés : "
             f"{an.get('redemarrages_ha', 0)} · coupures générales : " + (", ".join(f"{k} {v}" for k, v in sorted(b.items())) or "aucune"))
    L += ["", "## Conclusions", ""] + [f"- **{x['niveau']}** — {x['texte']}" for x in an.get("recommandations") or []]
    L += ["", "## Par liaison", "", "| Liaison | Appareils | Avec coupure | Coupures | Durée totale |", "|---|---|---|---|---|"]
    L += [f"| {k} | {v['appareils']} | {v['avec_coupure']} | {v['coupures']} | {_duree(v['duree_s'])} |" for k, v in sorted((an.get("par_liaison") or {}).items())]
    if an.get("chroniques"):
        L += ["", "Appareils chroniques (indisponibles plus d'un quart du temps ou plus de 30 coupures par jour), tenus hors des "
              "regroupements : " + ", ".join(an["chroniques"])]
    L += ["", "## Appareils qui décrochent", "", "| Appareil | Liaison | Pièce | Coupures (seul / avec d'autres) | 24 h | Durée totale | Plus longue | "
          "Dernière | En cours depuis | Signal / LQI / via |", "|---|---|---|---|---|---|---|---|---|---|"]
    for a in an["appareils"]:
        if not a.get("coupures"):
            continue
        sig = " · ".join(x for x in (f"{a['rssi']} dBm" if a.get("rssi") is not None else "", f"LQI {a['lqi']}" if a.get("lqi") is not None else "",
                                     f"via {a['via']}" if a.get("via") else "") if x) or "—"
        chro = f" — chronique, {round((a.get('part_indisponible') or 0) * 100)} % du temps" + (f", cycle {_duree(a['cycle_s'])}" if a.get("cycle_s") else "") if a.get("chronique") else ""
        L.append(f"| {a['nom']} | {a['liaison']} ({a['integration']}) | {a.get('piece') or '—'} | {a['coupures']} ({a['seul']} / {a['avec_d_autres']}){chro} | "
                 f"{a.get('coupures_24h', '?')} | {_duree(a['duree_s'])} | {_duree(a['plus_longue_s'])} | {_h(a.get('derniere'))} | {_h(a.get('en_cours_depuis'))} | {sig} |")
    ev = an.get("evenements") or []
    gen = [e for e in ev if len(e["appareils"]) >= 3]
    ev = gen + [e for e in ev if len(e["appareils"]) < 3][-15:]
    if ev:
        L += ["", "## Appareils tombés ensemble (toutes les coupures générales, puis les dernières à deux)", ""]
        L += [f"- {_h(e['debut'])} · {_duree((e['fin'] or an['maj']) - e['debut'])}{'' if e['fin'] else ' (en cours)'} · {e['nature']} · "
              f"{len(e['appareils'])} appareils : {', '.join(e['appareils'][:12])}{' …' if len(e['appareils']) > 12 else ''}" for e in ev]
    return L


def complet(an_r, an_z, an_f):
    import reseau
    L = reseau.rapport_md(an_r).rstrip("\n").split("\n") if an_r else ["# Diagnostic réseau", "", "Pas encore d'analyse."]
    return "\n".join(L + zigbee_md(an_z) + fiabilite_md(an_f)) + "\n"
