"""Interface Ingress de HA-maison Sync (bibliothèque standard uniquement)."""
import json
import os
import pathlib
import secrets
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import carte
import charge
import fiabilite
import remise
import reseau
import sync
import zigbee

HERE = pathlib.Path(__file__).resolve().parent
INGRESS_IP = "172.30.32.2"       # Supervisor : seule adresse autorisée à parler à l'add-on
DEV = os.environ.get("HA_MAISON_DEV") == "1"
LOCK = threading.Lock()
EN_COURS = {}                    # opération qui tient LOCK : {"quoi": chemin, "depuis": horodatage} (21/12 : « opération en cours » sans dire laquelle)
NOMS_OP = {"/api/export": "l'envoi vers GitHub", "/api/preview": "l'aperçu", "/api/apply": "l'application à HA",
           "/api/rollback": "le retour en arrière", "/api/wire_preview": "l'aperçu du branchement", "/api/wire": "le branchement",
           "/api/restart": "le redémarrage de HA", "/api/clean_preview": "l'analyse du nettoyage", "/api/clean_apply": "le nettoyage",
           "/api/status": "la lecture de l'état (GitHub / HA)"}
BLOQUEE_S = 15 * 60


def prendre(quoi, journal=True, attendre_s=0):
    """LOCK sans attendre (sauf `attendre_s` derrière une simple lecture de l'état, rafraîchie toutes les 2 min par
    l'interface) ; retient quelle opération le tient et depuis quand."""
    if not LOCK.acquire(blocking=False):
        if not (attendre_s and EN_COURS.get("quoi") == "/api/status" and LOCK.acquire(timeout=attendre_s)):
            return False
    EN_COURS.update(quoi=quoi, depuis=time.time(), journal=journal)
    if journal:
        print(f"▶ {NOMS_OP.get(quoi, quoi)} : début", flush=True)
    return True


def rendre():
    q, t, j = EN_COURS.get("quoi"), EN_COURS.get("depuis"), EN_COURS.get("journal")
    EN_COURS.clear()
    LOCK.release()
    if j and q and t:
        print(f"■ {NOMS_OP.get(q, q)} : fin en {round(time.time() - t)} s", flush=True)


# ───── opérations en tâche de fond (0.12.7) ─────
# 21/12 : « une opération est déjà en cours » à chaque clic. L'envoi tenait la requête HTTP ouverte pendant toute sa durée :
# si l'interface (Ingress, téléphone en veille) abandonnait la requête, l'envoi continuait, LOCK pris, et chaque nouveau clic
# était refusé sans rien montrer. Désormais l'opération tourne dans un fil, l'interface suit sa progression (api/job) ;
# un nouveau clic sur la même opération la RE-SUIT au lieu d'échouer.
JOB = {}                         # dernière opération lancée : id, quoi, debut, fin, lignes, etape, ok, erreur, resultat
JOB_VERROU = threading.Lock()
ATTENTE_JOB_S = 600              # au plus 10 min d'attente derrière une lecture de l'état (bornée par les délais de git)
STATUT = {}                      # dernier état complet (refresh=1), rendu pendant une opération


def vue_job(j=None, maintenant=None):
    j = JOB if j is None else j
    if not j:
        return None
    t = maintenant or time.time()
    return {"id": j["id"], "quoi": j["quoi"], "nom": NOMS_OP.get(j["quoi"], j["quoi"]), "debut": j["debut"], "fin": j.get("fin"),
            "duree": round((j.get("fin") or t) - j["debut"]), "etape": j.get("etape"), "attente": bool(j.get("attente")),
            "lignes": list(j["lignes"][-400:]), "ok": j.get("ok"), "erreur": j.get("erreur"),
            "resultat": j.get("resultat") if j.get("fin") else None, "bloquee": not j.get("fin") and t - j["debut"] >= BLOQUEE_S}


def lancer_job(quoi, fn, body):
    """Lance l'opération dans un fil ; None si une opération lancée ainsi est déjà en cours."""
    global JOB
    with JOB_VERROU:
        if JOB and not JOB.get("fin"):
            return None
        JOB = j = {"id": secrets.token_hex(6), "quoi": quoi, "debut": time.time(), "lignes": []}
    threading.Thread(target=executer_job, args=(j, fn, body), daemon=True, name="operation").start()
    return j


def executer_job(j, fn, body):
    if not LOCK.acquire(blocking=False):
        j["attente"] = True      # derrière une lecture de l'état (ou une opération directe) : on attend son tour
        if not LOCK.acquire(timeout=ATTENTE_JOB_S):
            j.update(erreur=occupe(), ok=False, fin=time.time())
            return
        j["attente"] = False
    EN_COURS.update(quoi=j["quoi"], depuis=time.time(), journal=True)
    print(f"▶ {NOMS_OP.get(j['quoi'], j['quoi'])} : début", flush=True)
    sync.Run.ecouteur = j["lignes"].append
    sync.Etapes.ecouteur = lambda nom: j.__setitem__("etape", nom)
    try:
        j["resultat"] = fn(body)
        j["ok"] = True
    except sync.SyncError as e:
        j["erreur"], j["ok"] = str(e), False
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        j["erreur"], j["ok"] = f"Erreur inattendue : {type(e).__name__}: {e}", False
    finally:
        sync.Run.ecouteur = None
        sync.Etapes.ecouteur = None
        j["fin"] = time.time()
        if not j.get("ok"):
            print(f"✖ {NOMS_OP.get(j['quoi'], j['quoi'])} : {j.get('erreur')}"
                  + (f" (étape : {j['etape']})" if j.get("etape") else ""), flush=True)
        rendre()


def statut_occupe():
    """État rendu SANS toucher à git pendant qu'une opération tient LOCK (avant : erreur « opération en cours »)."""
    base = sync.status(False)
    res = dict(STATUT) if STATUT else dict(base)
    for k in ("last_applied", "last_export", "last_apply", "snapshots", "pubkey"):
        res[k] = base.get(k)
    q, t = EN_COURS.get("quoi"), EN_COURS.get("depuis")
    res["occupe"] = {"quoi": q, "nom": NOMS_OP.get(q, q), "depuis": t} if q else {"quoi": None, "nom": "une opération", "depuis": None}
    j = vue_job()
    res["job"] = j if j and not j.get("fin") else None
    return res


def occupe(maintenant=None):
    """Message quand LOCK est pris : quelle opération, depuis combien de temps, et quoi faire si elle semble bloquée."""
    q, t = EN_COURS.get("quoi"), EN_COURS.get("depuis")
    if not q or not t:
        return "Une opération est déjà en cours, réessaie dans un instant."
    d = max(0, (maintenant or time.time()) - t)
    duree = f"{int(d // 60)} min" if d >= 60 else "moins d'une minute"
    m = f"Une opération est déjà en cours : {NOMS_OP.get(q, q)}, depuis {duree}."
    if d >= BLOQUEE_S:
        m += (" Elle semble bloquée : redémarre l'application (Paramètres → Modules complémentaires → HA-maison Sync → Redémarrer),"
              " puis réessaie ; si ça recommence, copie la fin de son Journal.")
    else:
        m += " Réessaie dans un instant."
    return m
ACTIONS = {
    "/api/export": lambda body: sync.export(force=bool(body.get("force"))),
    "/api/preview": lambda body: sync.preview(),
    "/api/apply": lambda body: sync.apply(),
    "/api/rollback": lambda body: sync.rollback(),
    "/api/wire_preview": lambda body: sync.wire_preview(),
    "/api/wire": lambda body: sync.wire_apply(),
    "/api/restart": lambda body: sync.restart(),
    "/api/clean_preview": lambda body: sync.clean_preview(),
    "/api/clean_apply": lambda body: sync.clean_apply(body),
}
# Diagnostic réseau : fil de fond séparé, jamais bloqué par une synchronisation en cours (pas de LOCK).
RESEAU = {
    "/api/reseau/analyser": lambda body: reseau.DIAG.lancer("analyser"),
    "/api/reseau/debit": lambda body: reseau.DIAG.lancer("debit"),
    "/api/reseau/debit_frequence": lambda body: reseau.DIAG.regler_debit(body),
    "/api/reseau/choix": lambda body: reseau.DIAG.enregistrer_choix(body),
    "/api/zigbee/carte": lambda body: zigbee.ZB.demander_carte(),
    "/api/fiabilite/calculer": lambda body: fiabilite.FIAB.lancer(),
    "/api/carte/positions": lambda body: carte.CARTE.enregistrer(body),
    "/api/remise": lambda body: remise_a_zero(body),
}
NIVEAUX = {"important": 0, "conseil": 1, "info": 2}


def _actif(nom):
    return bool(sync.options().get(nom, True))


def remise_a_zero(body):
    """0.12.14 : « Repartir de zéro » après un changement du réseau (28/12 : point d'accès câblé, répéteur déplacé).
    Les compteurs des 7 derniers jours décrivaient l'ancien réseau. Réglages (noms, rôles, carte, test de débit) gardés."""
    t = remise.noter()
    faits = []
    if _actif("reseau_diagnostic"):
        reseau.DIAG.remettre_a_zero()
        faits.append("Wi-Fi (coupures, canaux, adresses, pertes par point d'accès)")
    if _actif("zigbee_diagnostic"):
        faits.append("Zigbee / MQTT (coupures, échecs d'envoi)")
    if _actif("fiabilite_diagnostic"):
        fiabilite.FIAB.lancer()
        faits.append("fiabilité (historique de HA compté à partir de maintenant)")
    ha = ""
    r = sync._call(f"http://supervisor/core/api/states/{remise.ENTITE_HA}")
    if r and r.get("status") == 200:
        r2 = sync._call("http://supervisor/core/api/services/input_button/press", "POST", {"entity_id": remise.ENTITE_HA})
        ha = (" Compteurs d'alertes de HA (coupures du jour et d'hier, réparations du jour) remis à zéro aussi."
              if r2 and r2.get("status") == 200 else " ⚠️ Compteurs d'alertes de HA : appui refusé (" + str((r2 or {}).get("status")) + ").")
    return {"message": f"🧹 Remise à zéro du {remise.heure(t)} : " + ", ".join(faits) + "." + ha
                       + " Tes réglages sont gardés ; les conclusions se refont au fil des mesures (compte quelques heures)."}


def lecture_reseau():
    return {"desactive": True} if not _actif("reseau_diagnostic") else reseau.DIAG.analyse()


def lecture_zigbee():
    return {"desactive": True} if not _actif("zigbee_diagnostic") else zigbee.ZB.analyse()


def lecture_fiabilite():
    return {"desactive": True} if not _actif("fiabilite_diagnostic") else fiabilite.FIAB.analyse()


def lecture_charge():
    return {"desactive": True} if not _actif("charge_diagnostic") else charge.CH.analyse()


def lecture_carte():
    r = lecture_reseau()
    z = lecture_zigbee()
    return carte.CARTE.construire(None if r.get("desactive") else r, None if z.get("desactive") else z)


def evenements_recents(duree):
    """[(début, libellé)] des coupures d'appareils récentes (sans les téléphones) : pour les rapprocher de la charge du Pi et du courant."""
    t, out = time.time(), []
    if _actif("reseau_diagnostic"):
        r = reseau.DIAG.analyse()
        fixes = {a["nom"] for a in r.get("appareils") or [] if not reseau.prive(a)}
        for e in r.get("evenements") or []:
            if e["debut"] < t - duree or e["nature"] == "internet":
                continue
            if e["nature"] == "seul" and not (e.get("appareils") and e["appareils"][0] in fixes):
                continue
            out.append((e["debut"], e["quoi"][:90]))
    if _actif("fiabilite_diagnostic"):
        for e in fiabilite.FIAB.analyse().get("evenements") or []:
            if e.get("debut", 0) >= t - duree:
                out.append((e["debut"], ", ".join((e.get("appareils") or [])[:4])))
    return sorted(out)


def extra_fiabilite():
    """Signal Wi-Fi et point d'accès (diagnostic réseau), liaison Zigbee : ajoutés aux appareils de la fiabilité, par nom."""
    out = {}
    if _actif("reseau_diagnostic"):
        for a in reseau.DIAG.analyse().get("appareils") or []:
            if a.get("ha") and not reseau.prive(a):
                out[a["nom"]] = {k: v for k, v in (("rssi", a.get("rssi")), ("via", a.get("via_nom"))) if v is not None}
    if _actif("zigbee_diagnostic"):
        for a in zigbee.ZB.analyse().get("appareils") or []:
            v = a.get("lqi_moy_24h") if a.get("lqi_moy_24h") is not None else a.get("lqi")
            if v is not None:
                out.setdefault(a["nom"], {})["lqi"] = v
            if a.get("interview") is False:
                out.setdefault(a["nom"], {})["interview"] = False
    return out


def apercu():
    """Vue d'ensemble : l'essentiel de chaque diagnostic + toutes les conclusions triées par importance."""
    r, z, f, c = lecture_reseau(), lecture_zigbee(), lecture_fiabilite(), lecture_charge()
    rec = []
    for dom, an in (("wifi", r), ("zigbee", z), ("fiabilite", f), ("charge", c)):
        for x in an.get("recommandations") or []:
            rec.append(dict(x, domaine=x.get("domaine") or dom))
    rec.sort(key=lambda x: NIVEAUX.get(x.get("niveau"), 3))
    deb = (r.get("debit") or [])[-1:] if not r.get("desactive") else []
    pa = [{"nom": p.get("nom"), "role": p.get("role"), "clients": len(p.get("clients") or []), "stat": p.get("stat")}
          for p in r.get("points_acces") or []]
    return {"recommandations": rec, "remise": remise.active(time.time()), "periode_titre": remise.titre(time.time()),
            "reseau": None if r.get("desactive") else {"internet": r.get("internet"), "bilan_7j": r.get("bilan_7j"), "points_acces": pa,
                                                       "decouverte": r.get("decouverte"), "debit": deb[0] if deb else None,
                                                       "faibles": [a["nom"] for a in r.get("appareils") or []
                                                                   if a.get("rssi") is not None and a["rssi"] <= reseau.FAIBLE_DBM and not reseau.prive(a)],
                                                       "travail": r.get("travail")},
            "zigbee": None if z.get("desactive") else {"connecte": z.get("connecte"), "erreur": z.get("erreur"), "pont": z.get("pont"),
                                                      "resume": z.get("resume")},
            "charge": None if c.get("desactive") else {"pi": c.get("pi"), "pics": len(c.get("pics") or []),
                                                      "gros": (c.get("conteneurs") or [])[:3], "echantillons": c.get("echantillons_24h")},
            "fiabilite": None if f.get("desactive") else {"resume": f.get("resume"), "bilan": f.get("bilan"), "maj": f.get("maj"),
                                                         "erreur": f.get("erreur"), "travail": f.get("travail"), "jours": f.get("jours"),
                                                         "pires": [{k: a.get(k) for k in ("nom", "liaison", "seul", "duree_s")}
                                                                   for a in (f.get("appareils") or []) if a.get("seul")][:4]}}



LECTURES = {"/api/reseau": lecture_reseau, "/api/zigbee": lecture_zigbee, "/api/fiabilite": lecture_fiabilite, "/api/apercu": apercu,
            "/api/charge": lecture_charge, "/api/carte": lecture_carte}


class Handler(BaseHTTPRequestHandler):
    server_version = "HAmaisonSync/0.1"

    def log_message(self, *a):        # pas de bruit
        pass

    def _allowed(self):
        if DEV or self.client_address[0] == INGRESS_IP:
            return True
        self._json({"ok": False, "error": "Accès refusé (Ingress uniquement)."}, 403)
        return False

    def _json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._allowed():
            return
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            raw = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif u.path in LECTURES:
            try:
                self._json({"ok": True, **LECTURES[u.path]()})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self._json({"ok": False, "error": f"{type(e).__name__}: {e}"})
        elif u.path == "/api/job":
            self._json({"ok": True, "job": vue_job()})
        elif u.path == "/api/status":
            refresh = parse_qs(u.query).get("refresh", ["0"])[0] == "1"
            if not prendre("/api/status", journal=False):
                return self._json({"ok": True, **statut_occupe()})
            try:
                res = sync.status(refresh)
                if refresh and not res.get("error"):
                    STATUT.clear()
                    STATUT.update(res)
            finally:
                rendre()
            self._json({"ok": True, **res})
        else:
            self._json({"ok": False, "error": "Introuvable"}, 404)

    def do_POST(self):
        if not self._allowed():
            return
        path = urlparse(self.path).path
        fn = ACTIONS.get(path) or RESEAU.get(path)
        if not fn:
            return self._json({"ok": False, "error": "Introuvable"}, 404)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 1_000_000)) or b"{}") if n else {}
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if path in RESEAU:
            try:
                return self._json({"ok": True, **fn(body)})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                return self._json({"ok": False, "error": f"{type(e).__name__}: {e}"})
        if body.pop("suivi", False):                 # interface 0.12.7 : opération en tâche de fond, progression par api/job
            j = lancer_job(path, fn, body)
            if j is not None:
                return self._json({"ok": True, "job": vue_job(j)})
            cur = vue_job()
            if cur["quoi"] == path:
                return self._json({"ok": True, "deja": True, "job": cur})
            return self._json({"ok": False, "job": cur, "error": f"{cur['nom'][0].upper() + cur['nom'][1:]} est déjà en cours "
                               f"(depuis {cur['duree']} s) : elle est suivie ci-dessous ; relance ton action quand elle sera finie."}, 409)
        if not prendre(path, attendre_s=90):
            return self._json({"ok": False, "error": occupe(), "occupe": dict(EN_COURS)}, 409)
        try:
            self._json({"ok": True, **fn(body)})
        except sync.SyncError as e:
            self._json({"ok": False, "error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._json({"ok": False, "error": f"Erreur inattendue : {type(e).__name__}: {e}"})
        finally:
            rendre()


def serveur():
    """Adresse et port donnés par run.sh (Ingress, réseau hôte) ; sinon 0.0.0.0:8099 (essais, anciennes versions)."""
    host = (os.environ.get("HA_MAISON_HOST") or "").strip() or "0.0.0.0"
    port = (os.environ.get("HA_MAISON_PORT") or "").strip()
    port = int(port) if port.isdigit() and int(port) > 0 else 8099
    try:
        return ThreadingHTTPServer((host, port), Handler)
    except OSError as e:
        print(f"Écoute sur {host}:{port} impossible ({e}) : 0.0.0.0:{port}", flush=True)
        return ThreadingHTTPServer(("0.0.0.0", port), Handler)


if __name__ == "__main__":
    o = sync.options()
    for nom, demarrer in (("reseau_diagnostic", lambda: reseau.DIAG.demarrer(o.get("reseau_test_debit_heures", 6))),
                          ("zigbee_diagnostic", lambda: zigbee.ZB.demarrer(reseau.config_ha())),
                          ("fiabilite_diagnostic", lambda: fiabilite.FIAB.demarrer(extra_fiabilite)),
                          ("charge_diagnostic", lambda: charge.CH.demarrer(evenements_recents))):
        if o.get(nom, True):
            try:
                demarrer()
            except Exception:  # noqa: BLE001 — l'interface doit démarrer quoi qu'il arrive
                traceback.print_exc()
    serveur().serve_forever()
