"""Rapport lisible commun (exports/reseau/rapport.md) : réseau Wi-Fi, charge du Pi, Zigbee / MQTT, fiabilité des appareils."""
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
    L = ["", f"# Zigbee / MQTT — {_h(an.get('maj'))}", "", f"Compteurs de coupures et d'échecs : {an.get('periode_titre') or '7 jours'}.", ""]
    if not an.get("connecte") and not an.get("appareils"):
        return L + [f"Pas de données : {an.get('erreur') or 'connexion au broker en cours'}."]
    p, r = an.get("pont") or {}, an.get("resume") or {}
    L.append(f"Zigbee2MQTT {p.get('version') or '?'} · pont {p.get('etat') or '?'} · coordinateur {p.get('coordinateur') or '?'} "
             f"(firmware {p.get('firmware') or '?'}) · canal {p.get('canal') or '?'} · puissance {p.get('puissance') or '?'} dBm · "
             f"{r.get('en_ligne', 0)}/{r.get('total', 0)} en ligne · {r.get('routeurs', 0)} routeurs, {r.get('terminaux', 0)} sur pile · "
             f"arrêts du pont : {p.get('pannes_7j', 0)} · erreurs de l'adaptateur : {p.get('erreurs_adaptateur_7j', 0)} · "
             f"carte du réseau : {_h(an.get('carte_t'))}")
    src = {"broker": "broker MQTT (identifiants du Supervisor)", "ha": "écoute par Home Assistant (WebSocket)",
           "anonyme": "broker MQTT sans identifiants"}.get(an.get("source"))
    if src:
        L.append(f"Connexion : {src}" + (f" — identifiants du Supervisor : {an['service_mqtt']}" if an.get("service_mqtt") else ""))
    b = an.get("broker") or {}
    if b:
        L.append(f"Broker : {b.get('version') or '?'} · clients {b.get('clients/connected') or '?'} · redémarrages : "
                 f"{b.get('redemarrages_7j', 0)} · messages perdus : {b.get('publish/messages/dropped') or '0'}")
    L += ["", "## Conclusions", ""] + [f"- **{x['niveau']}** — {x['texte']}" for x in an.get("recommandations") or []]
    L += ["", "## Appareils Zigbee", "", "| Nom | Type | Modèle | État | LQI (moy. 24 h / min 7 j) | Pile | Coupures (période) | Hors ligne (période) | "
          "Échecs d'envoi (période) | Parent (LQI) | Relais | Dernier message |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    ordre = sorted(an.get("appareils") or [], key=lambda a: (a.get("dispo") != "offline", -a.get("coupures_7j", 0), -a.get("echecs_7j", 0), a["nom"]))
    for a in ordre:
        parent = (a.get("parent") or "—") + (f" ({a['lqi_parent']})" if a.get("lqi_parent") is not None else "")
        L.append(f"| {a['nom']} | {a.get('type') or '?'} | {a.get('modele') or '?'} | {a.get('dispo') or '?'} | "
                 f"{_fr(a.get('lqi_moy_24h'))} / {_fr(a.get('lqi_min_7j'))} | {_fr(a.get('batterie'))} | {a.get('coupures_7j', 0)} | "
                 f"{_duree(a.get('hors_ligne_7j_s')) if a.get('hors_ligne_7j_s') else '—'} | {a.get('echecs_7j', 0)} | "
                 f"{parent} | "
                 f"{a.get('profondeur') if a.get('profondeur') is not None else '—'} | {_h(a.get('dernier'))} |")
    tr = an.get("trafic") or {}
    if tr.get("mesure_h"):
        L += ["", f"## Trafic Zigbee ({_fr(tr['mesure_h'], 1)} h mesurées sur 24 h)", "",
              f"{tr.get('par_h')} messages par heure en moyenne · pire heure {tr.get('pire_h')} · pire minute {tr.get('pire_min')} ({_h(tr.get('pire_min_t'))})", "",
              "| Appareil | Messages / h (moy. 24 h) | Pire heure | Messages 24 h |", "|---|---|---|---|"]
        L += [f"| {x['nom']} | {x['par_h']} | {x['pire_h']} | {x['messages_24h']} |" for x in tr.get("appareils") or []]
    st = an.get("statuts") or []
    if st:
        L += ["", "## Autres appareils MQTT (dernière volonté)", "", "| Sujet | État | Coupures 24 h | Coupures (période) | Hors ligne (période) |", "|---|---|---|---|---|"]
        L += [f"| {s['sujet']} | {s.get('etat') or '?'} | {s.get('coupures_24h', 0)} | {s.get('coupures_7j', 0)} | {_duree(s.get('hors_ligne_7j_s'))} |" for s in st]
    return L


def fiabilite_md(an):
    if not an:
        return []
    L = ["", f"# Fiabilité des appareils (historique de HA, {an.get('periode_titre') or str(an.get('jours', 7)) + ' jours'}) — {_h(an.get('maj'))}", ""]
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


def charge_md(an):
    if not an:
        return []
    L = ["", f"# Charge du Raspberry Pi et de HA — {_h(an.get('maj'))}", ""]
    pi = an.get("pi") or {}
    c, m, t, f = pi.get("cpu") or {}, pi.get("memoire") or {}, pi.get("temperature") or {}, pi.get("frequence") or {}
    ch = pi.get("charge") or []
    L.append(f"{pi.get('coeurs') or '?'} cœurs · processeur {_fr(c.get('actuel'))} % (24 h : moyenne {_fr(c.get('moy_24h'))} %, 95 % du temps sous "
             f"{_fr(c.get('p95_24h'))} %, pointe {_fr(c.get('max_24h'))} %, {c.get('minutes_90', 0)} min au-dessus de 90 %) · charge moyenne "
             f"{' / '.join(_fr(x, 2) for x in ch) or '—'} · attente du disque {_fr(pi.get('iowait_moy_24h'), 1)} % · mémoire "
             f"{_fr(m.get('dispo_mo'))} Mo libres sur {_fr(m.get('total_mo'))} (au plus bas {_fr(m.get('dispo_min_24h_mo'))}), échange "
             f"{_fr(m.get('swap_utilise_mo'))}/{_fr(m.get('swap_mo'))} Mo · température {_fr(t.get('actuelle'), 1)} °C (max 24 h "
             f"{_fr(t.get('max_24h'), 1)}) · fréquence {_fr(f.get('actuelle'))}/{_fr(f.get('max'))} MHz"
             + (f" · ventilateur {pi['ventilateur_tr_min']} tr/min" if pi.get("ventilateur_tr_min") is not None else "")
             + (f" · disque {pi['disque']['utilise_go']}/{pi['disque']['total_go']} Go" if pi.get("disque") else ""))
    al = pi.get("alimentation") or {}
    L.append(f"Alimentation du Pi : {'SOUS-TENSION' if al.get('sous_tension') or al.get('etat_ha') == 'on' else 'correcte'}"
             f" · sous-tensions en 7 jours : {len(al.get('episodes_7j') or [])}")
    if an.get("conteneurs_erreur"):
        L.append(f"Statistiques des add-ons : {an['conteneurs_erreur']}")
    L += ["", "## Conclusions", ""] + [f"- **{x['niveau']}** — {x['texte']}" for x in an.get("recommandations") or []]
    if an.get("conteneurs"):
        L += ["", "## HA et add-ons (24 h)", "", "| Conteneur | Processeur moy. | Processeur max | Part de la charge | Mémoire (Mo, max) |", "|---|---|---|---|---|"]
        L += [f"| {x['nom']} | {_fr(x['cpu_moy'], 1)} % | {_fr(x['cpu_max'], 1)} % | {_fr(x['part_pct'])} % | {_fr(x['mem_mo'])} ({_fr(x['mem_max_mo'])}) |"
              for x in an["conteneurs"]]
    if an.get("pics"):
        L += ["", "## Pics du processeur (≥ 90 % pendant 3 min ou plus)", ""]
        L += [f"- {_h(p['debut'])} · {_duree(p['fin'] - p['debut'])} · max {_fr(p['cpu_max'])} % · {', '.join(p.get('conteneurs') or [])}" for p in an["pics"]]
    hs = an.get("heures") or []
    if hs:
        L += ["", "## Par heure (7 jours) : processeur moyen / max, température max, mémoire libre min", ""]
        L += [" · ".join(f"{_h(x[0])[6:8]}h {_fr(x[1] / x[2] if x[2] else None)}/{_fr(x[3])} %, {_fr(x[4])} °C, {_fr(x[5])} Mo" for x in hs[i:i + 6])
              for i in range(max(0, len(hs) - 48), len(hs), 6)]
    b = an.get("base") or {}
    if b:
        L += ["", f"## Historique de HA ({_h(b.get('t'))}) : base {_fr(b.get('taille_mo'))} Mo, {_fr(b.get('total_24h'))} états écrits en 24 h", "",
              "| Entité | Écritures / h |", "|---|---|"]
        L += [f"| {x['entite']} | {x['par_h']} |" for x in b.get("bavardes") or []]
        for nom, s in (b.get("tension") or {}).items():
            L += ["", f"Tension « {nom} » (7 j) : médiane {_fr(s['mediane'], 1)} V, min {_fr(s['min'], 1)}, max {_fr(s['max'], 1)} ; hors norme : "
                  + (", ".join(f"{_h(x[0])} {_fr(x[2], 1)} V" for x in s["hors_norme"][-8:]) or "jamais") + " ; chutes brutales : "
                  + (", ".join(f"{_h(x[0])} {_fr(x[1], 1)} V (au lieu de {_fr(x[2], 1)})" for x in s["chutes"][-8:]) or "aucune")]
        if b.get("tension_et_coupures"):
            L += ["Coupures au même moment : " + ", ".join(f"{_h(x['t'])} {x['quoi']}" for x in b["tension_et_coupures"][-10:])]
    if an.get("coupures_et_cpu"):
        L += ["", "Processeur pendant les coupures des dernières 24 h : " + ", ".join(f"{_h(x['t'])} {_fr(x['cpu_max'])} %" for x in an["coupures_et_cpu"])]
    return L


def complet(an_r, an_z, an_f, an_c=None):
    import reseau
    L = reseau.rapport_md(an_r).rstrip("\n").split("\n") if an_r else ["# Diagnostic réseau", "", "Pas encore d'analyse."]
    return "\n".join(L + charge_md(an_c) + zigbee_md(an_z) + fiabilite_md(an_f)) + "\n"
