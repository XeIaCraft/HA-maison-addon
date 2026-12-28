"""Diagnostic Zigbee / MQTT de HA-maison Sync (bibliothèque standard uniquement).

Écoute le broker MQTT (Mosquitto) en LECTURE : Zigbee2MQTT (pont, appareils, disponibilité, qualité de liaison, échecs
d'envoi, santé), les statistiques du broker ($SYS) et les « dernières volontés » des appareils MQTT (ESPHome, ebusd).
Seule écriture : la demande de carte du réseau Zigbee (bridge/request/networkmap), sur demande ou une fois par nuit.

Vie privée : les adresses IEEE / réseau ne quittent jamais la mémoire de l'add-on ; l'export ne contient que les noms.
Identifiants MQTT : demandés au Supervisor (service mqtt), jamais écrits sur le disque ni affichés. Si le Supervisor ne
les donne pas, les messages sont écoutés PAR Home Assistant (WebSocket « mqtt/subscribe », sans aucun identifiant).
"""
import json
import os
import pathlib
import re
import select
import socket
import struct
import threading
import time
import traceback

import remise  # noqa: E402 — date de la remise à zéro (0.12.14)
import urllib.error
import urllib.request

DATA = pathlib.Path(os.environ.get("HA_MAISON_DATA", "/data"))
DIR = DATA / "zigbee"
GARDE_S = 7 * 86400
SAUVE_S = 900
KEEPALIVE = 60
LQI_FAIBLE = 60                 # en dessous : liaison faible (sur 255)
LQI_ROUTEUR_FAIBLE = 80
BATTERIE_FAIBLE = 15
CARTE_HEURE = 3                 # carte du réseau lue chaque nuit vers 3 h (heure locale)
CARTE_DELAI_S = 300             # attente maximale de la réponse
ECHEC_RE = re.compile(r"(?i)failed|timeout|timed out|delivery|no network route|no ack|not respond|channel access failure")
CITE_RE = re.compile(r"['\"]([^'\"]{1,64})['\"]")
ADAPTATEUR_RE = re.compile(r"(?i)adapter|coordinator|ezsp|\bash\b|serial|watchdog|ncp|port closed|disconnected")
HEX_RE = re.compile(r"0x[0-9a-fA-F]{8,16}")
ZB_BAVARD_H = 360               # appareil : un message toutes les 10 s
ZB_CHARGE_H = 6000              # réseau : plus d'un message par seconde et demie en moyenne
ZB_SATURE_MIN = 900             # réseau : 15 messages par seconde pendant une minute
STATUT_TOPICS = ("+/status", "+/availability", "ebusd/global/running", "ebusd/global/signal")
EN_LIGNE = {"online", "true", "1", "on", "connected"}
HORS_LIGNE = {"offline", "false", "0", "off", "disconnected"}


# ───────────────────────── client MQTT 3.1.1 minimal ─────────────────────────
def _chaine(s):
    b = s.encode("utf-8")
    return struct.pack("!H", len(b)) + b


def _longueur(n):
    out = bytearray()
    while True:
        o, n = n % 128, n // 128
        out.append(o | (0x80 if n else 0))
        if not n:
            return bytes(out)


def paquet_connect(client_id, user=None, mot=None, keepalive=KEEPALIVE):
    drapeaux = 0x02 | (0x80 if user else 0) | (0x40 if user and mot is not None else 0)
    var = _chaine("MQTT") + bytes([4, drapeaux]) + struct.pack("!H", keepalive)
    corps = _chaine(client_id) + (_chaine(user) if user else b"") + (_chaine(mot) if user and mot is not None else b"")
    return bytes([0x10]) + _longueur(len(var) + len(corps)) + var + corps


def paquet_subscribe(pid, topics):
    corps = struct.pack("!H", pid) + b"".join(_chaine(t) + b"\x00" for t in topics)
    return bytes([0x82]) + _longueur(len(corps)) + corps


def paquet_publish(topic, charge):
    corps = _chaine(topic) + charge
    return bytes([0x30]) + _longueur(len(corps)) + corps


def lire_paquet(lire):
    """(type, drapeaux, corps) ; `lire(n)` renvoie exactement n octets ou lève ConnectionError."""
    h = lire(1)[0]
    n, mult = 0, 1
    for _ in range(4):
        o = lire(1)[0]
        n += (o & 0x7F) * mult
        if not o & 0x80:
            break
        mult *= 128
    return h >> 4, h & 0x0F, lire(n) if n else b""


def decoder_publish(drapeaux, corps):
    lt = struct.unpack("!H", corps[:2])[0]
    topic = corps[2:2 + lt].decode("utf-8", "replace")
    i = 2 + lt + (2 if (drapeaux >> 1) & 3 else 0)       # identifiant de paquet si QoS > 0
    return topic, corps[i:]


class ClientMQTT:
    def __init__(self, hote, port, user=None, mot=None, client_id=None, timeout=10):
        self.s = socket.create_connection((hote, port), timeout=timeout)
        self.s.settimeout(timeout)
        self.envoi = threading.Lock()
        self.pid = 0
        self._envoyer(paquet_connect(client_id or f"ha-maison-diag-{os.getpid()}", user, mot))
        t, _, corps = lire_paquet(self._lire)
        if t != 2 or len(corps) < 2:
            raise ConnectionError("réponse inattendue du broker")
        if corps[1] != 0:
            raise PermissionError({1: "protocole refusé", 2: "identifiant refusé", 3: "broker indisponible",
                                   4: "identifiants refusés", 5: "non autorisé"}.get(corps[1], f"refus {corps[1]}"))

    def _lire(self, n):
        b = bytearray()
        while len(b) < n:
            x = self.s.recv(n - len(b))
            if not x:
                raise ConnectionError("connexion fermée par le broker")
            b += x
        return bytes(b)

    def _envoyer(self, data):
        with self.envoi:
            self.s.sendall(data)

    def abonner(self, topics):
        self.pid = self.pid % 65535 + 1
        self._envoyer(paquet_subscribe(self.pid, topics))

    def publier(self, topic, charge):
        self._envoyer(paquet_publish(topic, charge if isinstance(charge, bytes) else json.dumps(charge).encode()))

    def ping(self):
        self._envoyer(b"\xc0\x00")

    def recevoir(self, attente):
        """(topic, charge) d'un message publié, ou None (rien pendant `attente` s, ou autre paquet).
        On attend le 1er octet avec select : un délai dépassé au milieu d'un paquet décalerait tout le flux."""
        if not select.select([self.s], [], [], attente)[0]:
            return None
        t, dr, corps = lire_paquet(self._lire)
        return decoder_publish(dr, corps) if t == 3 else None

    def fermer(self):
        try:
            self._envoyer(b"\xe0\x00")
        except OSError:
            pass
        try:
            self.s.close()
        except OSError:
            pass


# ───────────────────────── accès au broker ─────────────────────────
def _supervisor(url):
    """(réponse JSON, None) ou (None, cause lisible) — la cause est affichée : ne jamais la taire."""
    tok = os.environ.get("SUPERVISOR_TOKEN")
    if not tok:
        return None, "pas de jeton Supervisor"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=15) as r:
            return json.loads(r.read() or b"{}"), None
    except urllib.error.HTTPError as e:
        try:
            msg = (json.loads(e.read() or b"{}") or {}).get("message")
        except (OSError, ValueError, AttributeError):
            msg = None
        return None, (f"HTTP {e.code}" + (f" : {msg}" if msg else ""))[:160]
    except (OSError, ValueError) as e:
        return None, f"Supervisor injoignable ({type(e).__name__})"


def service_mqtt():
    """({host, port, username, password}, None) du broker déclaré au Supervisor (option services: mqtt:want),
    sinon (None, cause)."""
    j, err = _supervisor("http://supervisor/services/mqtt")
    if err:
        return None, err
    d = j.get("data") if isinstance(j, dict) else None
    if isinstance(d, dict) and d.get("host"):
        return d, None
    if isinstance(d, dict) and d.get("available") is False:
        return None, "aucun broker déclaré au Supervisor"
    return None, "réponse inattendue du Supervisor"


class SourceHA:
    """Mêmes méthodes que ClientMQTT, mais les messages passent PAR Home Assistant (WebSocket « mqtt/subscribe » :
    HA relaie ce que son intégration MQTT reçoit du broker). Aucun identifiant du broker n'est nécessaire ; seule
    écriture : le service mqtt.publish (demande de carte du réseau)."""

    def __init__(self, timeout=15):
        import sync  # import tardif : sync importe ce module
        self._err = sync.SyncError
        try:
            self.ws = sync.HAWebSocket(timeout=timeout)
        except sync.SyncError as e:
            raise ConnectionError(str(e)) from e
        self.s = self.ws.sock
        self.envoi = threading.Lock()
        brut = self.ws._send_frame

        def envoyer(op, charge):           # le fil de lecture répond aux « ping » pendant qu'un autre fil publie
            with self.envoi:
                brut(op, charge)
        self.ws._send_frame = envoyer
        self.abos = {}                     # id de l'abonnement → sujet
        self.publications = set()
        self.resultats = {}
        self.file = []
        self.erreur_publication = None

    def _demande(self, **msg):
        with self.envoi:
            self.ws.next_id += 1
            msg["id"] = self.ws.next_id
        self.ws._send_json(msg)
        return msg["id"]

    def _message(self, attente):
        if not self.ws.buf and not select.select([self.s], [], [], max(0.0, attente))[0]:
            return None
        try:
            return self.ws._recv_json()
        except self._err as e:
            raise ConnectionError(f"Home Assistant : {e}") from e

    def _ranger(self, m):
        for x in (m if isinstance(m, list) else [m]):
            if not isinstance(x, dict):
                continue
            i = x.get("id")
            if x.get("type") == "event" and i in self.abos:
                ev = x.get("event") or {}
                if isinstance(ev.get("topic"), str):
                    pl = ev.get("payload")
                    self.file.append((ev["topic"], (pl if isinstance(pl, str) else json.dumps(pl)).encode("utf-8", "replace")))
            elif x.get("type") == "result":
                if i in self.publications:
                    self.publications.discard(i)
                    if not x.get("success"):
                        self.erreur_publication = str((x.get("error") or {}).get("message") or "refus")[:160]
                else:
                    self.resultats[i] = x

    def abonner(self, topics):
        for t in topics:
            i = self._demande(type="mqtt/subscribe", topic=t)
            self.abos[i] = t
            fin = time.time() + 20
            while i not in self.resultats:
                if time.time() > fin:
                    raise ConnectionError(f"Home Assistant ne répond pas à l'abonnement MQTT « {t} »")
                m = self._message(fin - time.time())
                if m is not None:
                    self._ranger(m)
            r = self.resultats.pop(i)
            if not r.get("success"):
                self.abos.pop(i, None)
                e = r.get("error") or {}
                raise ConnectionError(f"Home Assistant refuse l'écoute MQTT ({e.get('code') or ''} {e.get('message') or ''}".strip()
                                      + ") : l'intégration MQTT est-elle installée ?")

    def publier(self, topic, charge):
        txt = charge.decode() if isinstance(charge, bytes) else json.dumps(charge)
        i = self._demande(type="call_service", domain="mqtt", service="publish", service_data={"topic": topic, "payload": txt})
        self.publications.add(i)

    def ping(self):
        self._demande(type="ping")

    def recevoir(self, attente):
        fin = time.time() + attente
        while not self.file:
            m = self._message(fin - time.time())
            if m is None:
                return None
            self._ranger(m)
            if not self.file and time.time() >= fin:
                return None
        return self.file.pop(0)

    def fermer(self):
        self.ws.close()


def config_z2m(cfg):
    """Réglages utiles de Zigbee2MQTT (sujet de base, canal, puissance) — jamais la clé ni le PAN."""
    out = {"base_topic": "zigbee2mqtt", "canal": None, "puissance": None, "adaptateur": None}
    if cfg is None:
        return out
    try:
        import yaml
        z = yaml.safe_load((pathlib.Path(cfg) / "zigbee2mqtt" / "configuration.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 — facultatif
        return out
    out["base_topic"] = str(((z.get("mqtt") or {}).get("base_topic")) or "zigbee2mqtt").strip("/") or "zigbee2mqtt"
    adv, serie = z.get("advanced") or {}, z.get("serial") or {}
    out["canal"] = adv.get("channel")
    out["puissance"] = adv.get("transmit_power")
    out["adaptateur"] = serie.get("adapter")
    return out


def usb_rapides(base="/sys/bus/usb/devices"):
    """Appareils USB 3 (≥ 5 Gbit/s) branchés, hors concentrateurs : un disque USB 3 brouille le 2,4 GHz près d'une clé Zigbee."""
    out = []
    try:
        for d in sorted(pathlib.Path(base).iterdir()):
            try:
                vitesse = int((d / "speed").read_text().strip())
                classe = (d / "bDeviceClass").read_text().strip()
            except (OSError, ValueError):
                continue
            if vitesse >= 5000 and classe != "09":
                try:
                    nom = (d / "product").read_text().strip()
                except OSError:
                    nom = "appareil USB 3"
                out.append(nom)
    except OSError:
        pass
    return out


def _t_iso(v):
    """Date ISO 8601 (last_seen de Zigbee2MQTT) ou millisecondes → secondes."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e11 else float(v)
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _heure(t):
    return time.strftime("%d/%m %H:%M", time.localtime(t)) if t else "?"


def _fr(v, d=0):
    return f"{v:.{d}f}".replace(".", ",") if isinstance(v, (int, float)) else "?"


# ───────────────────────── état et analyse (fonctions pures, testables) ─────────────────────────
def etat_vide():
    return {"appareils": {}, "pont": {}, "pont_etats": [], "broker": {}, "broker_redemarrages": [], "statuts": {}, "carte": None,
            "echecs_pont": [], "sante": None}


def _appareil(etat, nom):
    return etat["appareils"].setdefault(nom, {"lqi_h": {}, "dispo": None, "transitions": [], "echecs": [], "dernier": None})


def traiter(etat, base, topic, charge, t):
    """Met à jour `etat` avec un message MQTT. Renvoie la réponse de carte du réseau si c'en est une."""
    try:
        txt = charge.decode("utf-8", "replace")
    except AttributeError:
        txt = str(charge)
    if topic.startswith("$SYS/broker/"):
        cle = topic[len("$SYS/broker/"):]
        if cle in ("uptime", "clients/connected", "clients/total", "publish/messages/dropped", "messages/received", "messages/sent",
                   "load/messages/received/1min", "heap/current", "version", "store/messages/count"):
            b = etat["broker"]
            if cle == "uptime":
                m = re.match(r"(\d+)", txt)
                if m:
                    up = int(m.group(1))
                    if b.get("uptime") is not None and up + 120 < b["uptime"] + (t - b.get("uptime_t", t)):
                        etat["broker_redemarrages"] = (etat["broker_redemarrages"] + [t - up])[-30:]
                    b["uptime"], b["uptime_t"] = up, t
            else:
                b[cle] = txt[:60]
        return None
    pre = base + "/"
    if not topic.startswith(pre):
        _statut(etat, topic, txt, t)
        return None
    reste = topic[len(pre):]
    if reste.startswith("bridge/"):
        return _pont(etat, reste[7:], txt, t)
    if reste.endswith("/availability"):
        nom = reste[:-len("/availability")]
        try:
            v = json.loads(txt)
            v = v.get("state") if isinstance(v, dict) else v
        except ValueError:
            v = txt
        v = str(v).lower()
        a = _appareil(etat, nom)
        if v in ("online", "offline") and v != a["dispo"]:
            if a["dispo"] is not None or v == "offline":
                a["transitions"].append([t, v])
            a["dispo"] = v
        return None
    if reste.endswith(("/set", "/get")) or "/set/" in reste or "/get/" in reste:
        return None
    try:
        v = json.loads(txt)
    except ValueError:
        return None
    if not isinstance(v, dict):
        return None
    a = _appareil(etat, reste)
    a["dernier"] = t
    h = str(int(t // 3600))                                   # trafic : messages par heure (appareil) et par minute (réseau)
    mh = a.setdefault("msg_h", {})
    mh[h] = mh.get(h, 0) + 1
    mm = etat.setdefault("msg_min", {})
    m = str(int(t // 60))
    mm[m] = mm.get(m, 0) + 1
    if isinstance(v.get("linkquality"), (int, float)):
        h = str(int(t // 3600))
        x = a["lqi_h"].setdefault(h, [v["linkquality"], v["linkquality"], 0, 0])     # min, max, somme, nombre
        x[0], x[1] = min(x[0], v["linkquality"]), max(x[1], v["linkquality"])
        x[2] += v["linkquality"]
        x[3] += 1
        a["lqi"] = v["linkquality"]
    if isinstance(v.get("battery"), (int, float)):
        a["batterie"] = v["battery"]
    if v.get("battery_low") is True:
        a["batterie_basse"] = True
    elif v.get("battery_low") is False:
        a.pop("batterie_basse", None)
    return None


def _statut(etat, topic, txt, t):
    v = txt.strip().lower()
    if v.startswith("{"):
        try:
            v = str((json.loads(txt) or {}).get("state", "")).lower()
        except (ValueError, AttributeError):
            return
    if v not in EN_LIGNE | HORS_LIGNE:
        return
    v = "online" if v in EN_LIGNE else "offline"
    s = etat["statuts"].setdefault(topic, {"etat": None, "transitions": []})
    if v != s["etat"]:
        if s["etat"] is not None or v == "offline":
            s["transitions"].append([t, v])
        s["etat"] = v
        s["depuis"] = t


def _pont(etat, quoi, txt, t):
    p = etat["pont"]
    try:
        v = json.loads(txt) if txt[:1] in "{[\"" else txt
    except ValueError:
        v = txt
    if quoi == "state":
        s = str(v.get("state") if isinstance(v, dict) else v).lower()
        if s in ("online", "offline") and s != p.get("etat"):
            etat["pont_etats"].append([t, s])
            p["etat"] = s
    elif quoi == "info" and isinstance(v, dict):
        co = v.get("coordinator") or {}
        net = v.get("network") or {}
        cfg = v.get("config") or {}
        p.update(version=v.get("version"), coordinateur=co.get("type"),
                 firmware=(co.get("meta") or {}).get("revision") if isinstance(co.get("meta"), dict) else None,
                 canal=net.get("channel"), permit_join=v.get("permit_join"),
                 puissance=((cfg.get("advanced") or {}).get("transmit_power")),
                 dispo_actif=bool((cfg.get("availability") or {}).get("enabled")) if isinstance(cfg.get("availability"), dict)
                 else bool(cfg.get("availability")), log_level=v.get("log_level"), redemarrage_requis=v.get("restart_required"))
    elif quoi == "devices" and isinstance(v, list):
        connus = {}
        for d in v:
            if not isinstance(d, dict) or d.get("type") == "Coordinator":
                continue
            nom = d.get("friendly_name") or "?"
            df = d.get("definition") or {}
            connus[nom] = {"type": d.get("type"), "modele": df.get("model") or d.get("model_id"), "fabricant": df.get("vendor") or d.get("manufacturer"),
                           "alimentation": d.get("power_source"), "interview": d.get("interview_completed", d.get("interview_state") == "SUCCESSFUL"),
                           "desactive": bool(d.get("disabled")), "supporte": d.get("supported", True), "ieee": d.get("ieee_address")}
        for nom, info in connus.items():
            _appareil(etat, nom).update(info)
        for nom in list(etat["appareils"]):
            if nom not in connus and etat["appareils"][nom].get("type"):
                etat["appareils"].pop(nom)          # appareil retiré du réseau
        p["devices_t"] = t
    elif quoi == "health" and isinstance(v, dict):
        app, par_ieee = {}, {a.get("ieee"): n for n, a in etat["appareils"].items() if a.get("ieee")}
        for k, x in (v.get("devices") or {}).items():
            nom = par_ieee.get(k) or (k if k in etat["appareils"] else None)
            if isinstance(x, dict) and nom:
                app[nom] = {"leave": x.get("leave_count", 0), "nwk": x.get("network_address_changes", 0), "msg": x.get("messages", 0)}
        etat["sante"] = {"t": t, "appareils": app, "process": v.get("process"), "os": v.get("os"), "mqtt": v.get("mqtt"),
                         "reponse_s": v.get("response_time")}
    elif quoi == "logging" and isinstance(v, dict) and str(v.get("level")) in ("error", "warning", "warn"):
        msg = str(v.get("message") or "")
        propre = HEX_RE.sub("0x…", msg)[:160]
        nom = next((n for n in CITE_RE.findall(msg) if n in etat["appareils"]), None)
        if nom and ECHEC_RE.search(msg):
            etat["appareils"][nom]["echecs"].append([t, propre])
        elif not nom and ADAPTATEUR_RE.search(msg):
            etat["echecs_pont"].append([t, propre])
    elif quoi == "response/networkmap" and isinstance(v, dict):
        return v
    return None


def lire_carte(rep, appareils):
    """Réponse brute de bridge/response/networkmap → {nom: {parent, lqi_parent, profondeur, voisins, enfants}} (noms seulement)."""
    val = ((rep or {}).get("data") or {}).get("value") or {}
    noeuds = {n.get("ieeeAddr"): n for n in val.get("nodes") or [] if isinstance(n, dict)}
    nom = {k: (n.get("friendlyName") or ("Coordinateur" if n.get("type") == "Coordinator" else "?")) for k, n in noeuds.items()}
    out = {nom[k]: {"type": n.get("type"), "parent": None, "lqi_parent": None, "profondeur": None, "voisins": 0, "enfants": 0,
                    "meilleur_lqi": None, "liens": []} for k, n in noeuds.items()}
    for l in val.get("links") or []:
        s = (l.get("source") or {}).get("ieeeAddr") or l.get("sourceIeeeAddr")
        c = (l.get("target") or {}).get("ieeeAddr") or l.get("targetIeeeAddr")
        lqi = l.get("linkquality", l.get("lqi"))
        rel = l.get("relationship")
        if s not in nom or c not in nom:
            continue
        a, b = out[nom[s]], out[nom[c]]
        a["voisins"] += 1
        if isinstance(lqi, (int, float)) and nom[c] != nom[s]:
            a["liens"].append([nom[c], lqi, rel])
        if isinstance(lqi, (int, float)) and (a["meilleur_lqi"] is None or lqi > a["meilleur_lqi"]):
            a["meilleur_lqi"] = lqi
        if rel == 1:                                  # s est l'enfant de c
            a["parent"], a["lqi_parent"] = nom[c], lqi
            b["enfants"] += 1
        if isinstance(l.get("depth"), int) and l["depth"] < 15:      # 15 et plus = profondeur inconnue (EmberZNet)
            a["profondeur"] = l["depth"] if a["profondeur"] is None else min(a["profondeur"], l["depth"])
    for v in out.values():                            # voisins les mieux reçus (carte du maillage)
        v["liens"] = sorted(v["liens"], key=lambda x: -x[1])[:5]
    return out


def nettoyer(etat, t, garde=GARDE_S):
    lim = t - garde
    for a in etat["appareils"].values():
        a["transitions"] = [x for x in a["transitions"] if x[0] > lim][-200:]
        a["echecs"] = [x for x in a["echecs"] if x[0] > lim][-200:]
        a["lqi_h"] = {h: v for h, v in a["lqi_h"].items() if int(h) * 3600 > lim}
        a["msg_h"] = {h: v for h, v in (a.get("msg_h") or {}).items() if int(h) * 3600 > lim}
    etat["msg_min"] = {m: v for m, v in (etat.get("msg_min") or {}).items() if int(m) * 60 > t - 86400}
    for s in etat["statuts"].values():
        s["transitions"] = [x for x in s["transitions"] if x[0] > lim][-300:]
    etat["pont_etats"] = [x for x in etat["pont_etats"] if x[0] > lim][-100:]
    etat["echecs_pont"] = [x for x in etat["echecs_pont"] if x[0] > lim][-100:]
    etat["broker_redemarrages"] = [x for x in etat["broker_redemarrages"] if x > lim]


def _coupures(trans, t, depuis):
    """Nombre et durée (s) des passages « offline » depuis `depuis`."""
    n, duree, debut = 0, 0.0, None
    for ts, v in sorted(trans):
        if ts < depuis:
            debut = ts if v == "offline" else None
            continue
        if v == "offline" and debut is None:
            n += 1
            debut = ts
        elif v == "online" and debut is not None:
            duree += ts - max(debut, depuis)
            debut = None
    if debut is not None:
        duree += t - max(debut, depuis)
    return n, round(duree)


def lqi_stats(lqi_h, t, duree=86400):
    vals = [v for h, v in lqi_h.items() if int(h) * 3600 > t - duree]
    if not vals:
        return None, None
    return min(v[0] for v in vals), round(sum(v[2] for v in vals) / max(1, sum(v[3] for v in vals)))


def analyser(etat, t, conf=None, usb3=None, connecte=None, erreur=None):
    conf = conf or {}
    deb = remise.debut(t, GARDE_S)            # 0.12.14 : 7 jours, ou depuis la remise à zéro si elle est plus récente
    carte = (etat.get("carte") or {}).get("noeuds") or {}
    sante = (etat.get("sante") or {}).get("appareils") or {}
    apps = []
    for nom, a in sorted(etat["appareils"].items()):
        if not a.get("type") or a.get("desactive"):
            continue
        n7, d7 = _coupures(a["transitions"], t, deb)
        n24, _ = _coupures(a["transitions"], t, t - 86400)
        mn, moy = lqi_stats(a["lqi_h"], t)
        mn7, moy7 = lqi_stats(a["lqi_h"], t, GARDE_S)
        c = carte.get(nom) or {}
        s = sante.get(nom) or {}
        apps.append({"nom": nom, "type": a.get("type"), "modele": a.get("modele"), "fabricant": a.get("fabricant"),
                     "alimentation": a.get("alimentation"), "dispo": a.get("dispo"), "dernier": a.get("dernier"),
                     "lqi": a.get("lqi"), "lqi_min_24h": mn, "lqi_moy_24h": moy, "lqi_min_7j": mn7, "lqi_moy_7j": moy7,
                     "batterie": a.get("batterie"), "batterie_basse": a.get("batterie_basse"), "coupures_24h": n24, "coupures_7j": n7,
                     "hors_ligne_7j_s": d7, "echecs_7j": len([x for x in a["echecs"] if x[0] > deb]), "dernier_echec": (a["echecs"][-1] if a["echecs"] else None),
                     "interview": a.get("interview"), "parent": c.get("parent"), "lqi_parent": c.get("lqi_parent"),
                     "profondeur": c.get("profondeur"), "enfants": c.get("enfants"), "departs": s.get("leave"), "changements_adresse": s.get("nwk")})
    p = etat.get("pont") or {}
    statuts = []
    for topic, s in sorted(etat["statuts"].items()):
        n7, d7 = _coupures(s["transitions"], t, deb)
        statuts.append({"sujet": topic, "etat": s["etat"], "depuis": s.get("depuis"), "coupures_7j": n7, "hors_ligne_7j_s": d7,
                        "coupures_24h": _coupures(s["transitions"], t, t - 86400)[0]})
    an = {"maj": t, "connecte": connecte, "erreur": erreur, "base_topic": conf.get("base_topic"),
          "periode": remise.periode(t, GARDE_S), "periode_titre": remise.titre(t, GARDE_S),
          "pont": {"etat": p.get("etat"), "version": p.get("version"), "coordinateur": p.get("coordinateur"), "firmware": p.get("firmware"),
                   "canal": p.get("canal") or conf.get("canal"), "puissance": p.get("puissance") or conf.get("puissance"),
                   "adaptateur": conf.get("adaptateur"), "permit_join": p.get("permit_join"), "disponibilite": p.get("dispo_actif"),
                   "redemarrages_7j": len([x for x in etat["pont_etats"] if x[1] == "online" and x[0] > deb]),
                   "pannes_7j": len([x for x in etat["pont_etats"] if x[1] == "offline" and x[0] > deb]),
                   "erreurs_adaptateur_7j": len([x for x in etat["echecs_pont"] if x[0] > deb]),
                   "derniere_erreur": next((x for x in reversed(etat["echecs_pont"]) if x[0] > deb), None),
                   "redemarrage_requis": p.get("redemarrage_requis")},
          "broker": dict({k: v for k, v in (etat.get("broker") or {}).items() if k != "uptime_t"},
                         redemarrages_7j=len([x for x in etat.get("broker_redemarrages") or [] if x > deb])),
          "appareils": apps, "statuts": statuts,
          "carte_t": (etat.get("carte") or {}).get("t"), "carte_en_cours": bool(etat.get("carte_demandee")),
          "usb3": usb3 or [], "sante_t": (etat.get("sante") or {}).get("t"),
          "liens": {n: v.get("liens") or [] for n, v in carte.items() if v.get("liens")},
          "coordinateur": next((n for n, v in carte.items() if v.get("type") == "Coordinator"), None)}
    an["trafic"] = trafic(etat, t)
    an["resume"] = {"total": len(apps), "en_ligne": len([a for a in apps if a["dispo"] != "offline"]),
                    "hors_ligne": [a["nom"] for a in apps if a["dispo"] == "offline"],
                    "routeurs": len([a for a in apps if a["type"] == "Router"]), "terminaux": len([a for a in apps if a["type"] == "EndDevice"]),
                    "lqi_faible": [a["nom"] for a in apps if _faible(a)], "instables": [a["nom"] for a in apps if a["coupures_7j"] >= 3 or a["echecs_7j"] >= 5],
                    "batterie_faible": [a["nom"] for a in apps if (a["batterie"] is not None and a["batterie"] <= BATTERIE_FAIBLE) or a["batterie_basse"]]}
    an["recommandations"] = recommandations(an)
    return an


def trafic(etat, t):
    """Messages reçus de Zigbee2MQTT : par appareil (moyenne horaire sur 24 h, pire heure), réseau entier (par heure, pire minute)."""
    h0 = int(t // 3600) - 24
    par = []
    for nom, a in etat["appareils"].items():
        mh = {int(h): v for h, v in (a.get("msg_h") or {}).items() if int(h) > h0}
        if mh:
            heures = max(1, min(24, len(mh)))
            par.append({"nom": nom, "messages_24h": sum(mh.values()), "par_h": round(sum(mh.values()) / heures), "pire_h": max(mh.values())})
    par.sort(key=lambda x: -x["par_h"])
    mm = {int(m): v for m, v in (etat.get("msg_min") or {}).items() if int(m) * 60 > t - 86400}
    if not mm:
        return {"appareils": par[:15], "mesure_h": 0}
    duree_h = max(1 / 60, (max(mm) - min(mm) + 1) / 60)
    pire = max(mm.items(), key=lambda kv: kv[1])
    par_h = {}
    for m, v in mm.items():
        par_h[m // 60] = par_h.get(m // 60, 0) + v
    return {"appareils": par[:15], "mesure_h": round(duree_h, 1), "total_24h": sum(mm.values()),
            "par_h": round(sum(mm.values()) / duree_h), "pire_h": max(par_h.values()), "pire_min": pire[1], "pire_min_t": pire[0] * 60}


def _faible(a):
    v = a["lqi_moy_24h"] if a["lqi_moy_24h"] is not None else a["lqi"]
    seuil = LQI_ROUTEUR_FAIBLE if a["type"] == "Router" else LQI_FAIBLE
    return v is not None and v < seuil


def _duree(s):
    s = int(s or 0)
    return f"{s // 3600} h {s % 3600 // 60:02d}" if s >= 3600 else f"{max(1, s // 60)} min"


def recommandations(an):
    rec = []

    def dire(niveau, texte):
        rec.append({"niveau": niveau, "texte": texte, "domaine": "zigbee"})

    if an.get("erreur") and not an.get("connecte"):
        dire("info", f"Broker MQTT injoignable : {an['erreur']}")
        return rec
    p, r, apps = an["pont"], an["resume"], an["appareils"]
    per = an.get("periode") or "en 7 jours"
    if p.get("etat") == "offline":
        dire("important", "Zigbee2MQTT est arrêté (pont hors ligne) : aucun appareil Zigbee ne répond.")
    if p.get("pannes_7j", 0) >= 2:
        dire("important", f"Zigbee2MQTT s'est arrêté {p['pannes_7j']} fois {per} : voir son journal (adaptateur USB, mémoire).")
    if p.get("erreurs_adaptateur_7j", 0) >= 3:
        dire("important", f"{p['erreurs_adaptateur_7j']} erreurs de l'adaptateur Zigbee {per} (dernière : « {p['derniere_erreur'][1][:90]} ») : "
                          "câble / port USB, rallonge USB 2, alimentation du Pi.")
    if p.get("redemarrage_requis"):
        dire("conseil", "Zigbee2MQTT demande un redémarrage pour appliquer un réglage.")
    if p.get("permit_join"):
        dire("conseil", "L'appairage Zigbee est ouvert (permit_join) : à fermer quand tu n'ajoutes pas d'appareil.")
    if p.get("disponibilite") is False:
        dire("conseil", "La disponibilité des appareils est désactivée dans Zigbee2MQTT : un appareil muet n'apparaît jamais « hors ligne ».")
    for a in apps:
        if a["dispo"] == "offline" and a["alimentation"] and "battery" not in str(a["alimentation"]).lower():
            dire("important", f"« {a['nom']} » (secteur, {'routeur' if a['type'] == 'Router' else 'terminal'}) est hors ligne : "
                              "prise coupée ou appareil planté ; ses voisins Zigbee perdent un relais.")
        elif a["dispo"] == "offline" and a.get("interview") is False:
            dire("important", f"« {a['nom']} » (pile) est hors ligne et son appairage n'a jamais abouti (interview Zigbee inachevée) : "
                              "le ré-appairer près d'un routeur (« Autoriser l'appairage » dans Zigbee2MQTT, puis le bouton de l'appareil "
                              "5 s, en le réveillant d'un appui toutes les quelques secondes jusqu'à la fin) ; une pile neuve n'y change rien.")
        elif a["dispo"] == "offline":
            dire("conseil", f"« {a['nom']} » (pile) est hors ligne : pile vide, trop loin d'un routeur, ou il a perdu le réseau "
                            "(pile neuve → le ré-appairer).")
    for a in sorted(apps, key=lambda a: -a["coupures_7j"]):
        if a["coupures_7j"] >= 3 and a["dispo"] != "offline":
            lien = f", liaison {a['lqi_moy_24h']}/255" if a["lqi_moy_24h"] is not None else ""
            par = f" via « {a['parent']} »" if a.get("parent") else ""
            dire("conseil", f"« {a['nom']} » a décroché {a['coupures_7j']} fois {per} ({_duree(a['hors_ligne_7j_s'])} hors ligne{lien}{par}) : "
                            + ("ajouter un routeur Zigbee (prise connectée Zigbee) à mi-chemin." if _faible(a) else
                               "liaison correcte : pile, ou routeur parent instable."))
    for a in sorted(apps, key=lambda a: -a["echecs_7j"]):
        if a["echecs_7j"] >= 5:
            dire("conseil", f"« {a['nom']} » : {a['echecs_7j']} commandes non délivrées {per}"
                            + (f" (parent « {a['parent']} », liaison {a['lqi_parent']})" if a.get("parent") else "") + ".")
    tr = an.get("trafic") or {}
    if tr.get("mesure_h", 0) >= 1:
        if (tr.get("pire_min") or 0) >= ZB_SATURE_MIN:
            dire("important", f"Réseau Zigbee encombré : jusqu'à {tr['pire_min']} messages en une minute (le {_heure(tr['pire_min_t'])}), "
                              f"{tr['par_h']} par heure en moyenne : les commandes partent en retard ou se perdent.")
        elif (tr.get("par_h") or 0) >= ZB_CHARGE_H:
            dire("conseil", f"Réseau Zigbee chargé : {tr['par_h']} messages par heure en moyenne (pointe {tr['pire_min']} par minute).")
        for x in tr.get("appareils") or []:
            if x["par_h"] >= ZB_BAVARD_H:
                dire("conseil", f"« {x['nom']} » envoie {x['par_h']} messages par heure (un toutes les {max(1, round(3600 / x['par_h']))} s) : il "
                                "encombre le Zigbee. Espacer ses rapports (Zigbee2MQTT → l'appareil → « Reporting », ou ses options), "
                                "ou retirer les valeurs inutiles qu'il publie.")
        if (tr.get("pire_min") or 0) < ZB_SATURE_MIN and (tr.get("par_h") or 0) < ZB_CHARGE_H:
            dire("info", f"Trafic Zigbee : {tr['par_h']} messages par heure en moyenne, au plus {tr['pire_min']} en une minute ({_fr(tr['mesure_h'], 1)} h "
                         "mesurées) : loin de l'encombrement (le Zigbee en écoule plusieurs dizaines par seconde).")
    faibles = [a for a in apps if _faible(a) and a["dispo"] != "offline" and a["coupures_7j"] < 3]
    if faibles:
        dire("info", "Liaison faible (sans coupure pour l'instant) : " + ", ".join(f"{a['nom']} ({a['lqi_moy_24h'] or a['lqi']})" for a in faibles[:8])
             + (" …" if len(faibles) > 8 else "") + ".")
    for a in apps:
        if (a["batterie"] is not None and a["batterie"] <= BATTERIE_FAIBLE) or a["batterie_basse"]:
            dire("conseil", f"Pile faible : « {a['nom']} » ({a['batterie'] if a['batterie'] is not None else 'basse'} %).")
        if a.get("departs") and a["departs"] >= 2:
            dire("conseil", f"« {a['nom']} » a quitté puis rejoint le réseau {a['departs']} fois : appareil instable (pile, firmware, ou appairé trop loin).")
    if apps and r["routeurs"] < 3 and r["terminaux"] >= 8:
        dire("conseil", f"Seulement {r['routeurs']} routeur(s) Zigbee pour {r['terminaux']} appareils sur pile : chaque prise Zigbee "
                        "branchée en permanence renforce le maillage (une par étage / grande pièce).")
    if an.get("carte_t"):
        enfants = sorted(((a["enfants"] or 0, a["nom"]) for a in apps if a["type"] == "Router"), reverse=True)
        if enfants and enfants[0][0] >= 12:
            dire("info", f"« {enfants[0][1]} » relaie {enfants[0][0]} appareils à lui seul : s'il tombe, ils décrochent tous.")
        profonds = [a["nom"] for a in apps if (a["profondeur"] or 0) >= 4]
        if profonds:
            dire("info", "Appareils à 4 relais ou plus du coordinateur : " + ", ".join(profonds[:6]) + ".")
    if an.get("usb3"):
        dire("conseil", "Un appareil USB 3 est branché sur le Pi (" + ", ".join(an["usb3"][:2]) + ") : il brouille le 2,4 GHz. "
                        "Éloigne la clé Zigbee avec une rallonge USB 2 (50 cm à 1 m), loin du disque et du Pi.")
    b = an.get("broker") or {}
    if b.get("redemarrages_7j"):
        dire("info", f"Le broker MQTT a redémarré {b['redemarrages_7j']} fois {per}.")
    try:
        if int(b.get("publish/messages/dropped") or 0) > 100:
            dire("conseil", f"Le broker MQTT a perdu {b['publish/messages/dropped']} messages depuis son démarrage (client trop lent ou file pleine).")
    except ValueError:
        pass
    for s in an.get("statuts") or []:
        if s["coupures_7j"] >= 5:
            dire("conseil", f"« {s['sujet']} » est passé hors ligne {s['coupures_7j']} fois {per} ({_duree(s['hors_ligne_7j_s'])}).")
        elif s["etat"] == "offline":
            dire("conseil", f"« {s['sujet']} » est hors ligne depuis {_duree(an['maj'] - (s['depuis'] or an['maj']))}.")
    return rec


def masquer(an):
    """Export : aucun identifiant IEEE / adresse réseau (l'analyse n'en contient pas), messages déjà nettoyés."""
    return dict(an, appareils=[{k: v for k, v in a.items() if k != "ieee"} for a in an["appareils"]])


# ───────────────────────── service de fond ─────────────────────────
class Zigbee:
    def __init__(self):
        self.verrou = threading.Lock()
        self.etat = etat_vide()
        self.conf = {}
        self.client = None
        self.connecte = False
        self.erreur = None
        self.actif = False
        self.usb3 = []
        self.source = None
        self.service_erreur = None
        self.dernier_sauve = 0
        self.carte_jour = None

    def demarrer(self, cfg=None):
        if self.actif:
            return
        self.actif = True
        try:
            e = json.loads((DIR / "etat.json").read_text(encoding="utf-8"))
            if isinstance(e, dict):
                self.etat.update({k: v for k, v in e.items() if k in self.etat})
        except (OSError, ValueError):
            pass
        self.conf = config_z2m(cfg)
        self.usb3 = usb_rapides()
        threading.Thread(target=self._boucle, name="zigbee", daemon=True).start()

    def sauver(self):
        DIR.mkdir(parents=True, exist_ok=True)
        with self.verrou:
            e = dict(self.etat)
            e["appareils"] = {n: {k: v for k, v in a.items() if k != "ieee"} for n, a in e["appareils"].items()}
            e.pop("carte_demandee", None)
            raw = json.dumps(e, ensure_ascii=False)
        tmp = DIR / "etat.json.tmp"
        tmp.write_text(raw, encoding="utf-8")
        tmp.replace(DIR / "etat.json")
        self.dernier_sauve = time.time()

    def _connecter(self, sujets):
        """Client connecté ET abonné, et sa source : « broker » (identifiants du Supervisor), « ha » (écoute par
        Home Assistant, sans identifiant) ou « anonyme » (broker local sans identifiants)."""
        srv, cause = service_mqtt()
        with self.verrou:
            self.service_erreur = cause
        essais = []
        if srv:
            vus = []
            for h, port in ((srv["host"], int(srv.get("port") or 1883)), ("127.0.0.1", 1883), ("core-mosquitto", 1883)):
                if (h, port) in vus:
                    continue
                vus.append((h, port))
                c = None
                try:
                    c = ClientMQTT(h, port, srv.get("username"), srv.get("password"))
                    c.abonner(sujets)
                    return c, "broker"
                except PermissionError as e:
                    essais.append(f"broker : identifiants du Supervisor refusés ({e})")
                except OSError as e:
                    essais.append(f"{h}:{port} injoignable ({type(e).__name__})")
                if c:
                    c.fermer()
        else:
            essais.append(f"identifiants MQTT du Supervisor indisponibles ({cause})")
        c = None
        try:
            c = SourceHA()
            c.abonner(sujets)
            return c, "ha"
        except (ConnectionError, OSError) as e:
            essais.append(f"écoute par Home Assistant impossible ({str(e)[:160]})")
            if c:
                c.fermer()
        for h, port in (("127.0.0.1", 1883), ("core-mosquitto", 1883)):
            try:
                c = ClientMQTT(h, port)
                c.abonner(sujets)
                return c, "anonyme"
            except PermissionError:
                essais.append("broker sans identifiants : refusé")
                break
            except OSError:
                continue
        raise ConnectionError(" ; ".join(essais) or "aucun broker")

    def _boucle(self):
        attente = 10
        while self.actif:
            c = None
            try:
                b = self.conf.get("base_topic") or "zigbee2mqtt"
                c, source = self._connecter([f"{b}/#", "$SYS/broker/#", *STATUT_TOPICS])
                with self.verrou:
                    self.client, self.connecte, self.erreur, self.source = c, True, None, source
                attente = 10
                c.s.settimeout(60)
                ping = time.time()
                while self.actif:
                    m = c.recevoir(KEEPALIVE / 4)
                    now = time.time()
                    if m:
                        with self.verrou:
                            rep = traiter(self.etat, b, m[0], m[1], now)
                            if rep is not None:
                                self._carte_recue(rep, now)
                    if now - ping > KEEPALIVE / 2:
                        c.ping()
                        ping = now
                        self._entretien(now)
            except Exception as e:  # noqa: BLE001 — on réessaie
                if c:
                    c.fermer()
                with self.verrou:
                    self.connecte, self.erreur, self.client, self.source = False, str(e)[:400], None, None
                if not isinstance(e, (ConnectionError, OSError)):
                    traceback.print_exc()
                time.sleep(attente)
                attente = min(attente * 2, 300)

    def _entretien(self, now):
        with self.verrou:
            nettoyer(self.etat, now)
            d = self.etat.get("carte_demandee")
            if d and now - d > CARTE_DELAI_S:
                self.etat.pop("carte_demandee", None)
        lt = time.localtime(now)
        if lt.tm_hour == CARTE_HEURE and self.carte_jour != lt.tm_yday:
            self.carte_jour = lt.tm_yday
            self.demander_carte()
        if now - self.dernier_sauve > SAUVE_S:
            try:
                self.sauver()
            except OSError:
                pass

    def _carte_recue(self, rep, now):
        if rep.get("status") != "ok":
            self.etat.pop("carte_demandee", None)
            self.etat["carte_erreur"] = str(rep.get("error") or "refus")[:160]
            return
        self.etat["carte"] = {"t": now, "noeuds": lire_carte(rep, self.etat["appareils"])}
        self.etat.pop("carte_demandee", None)
        self.etat.pop("carte_erreur", None)

    def demander_carte(self):
        with self.verrou:
            c = self.client
            if not c:
                return {"message": "Pas connecté au broker MQTT."}
            if self.etat.get("carte_demandee"):
                return {"message": "Lecture de la carte déjà en cours."}
            self.etat["carte_demandee"] = time.time()
        try:
            c.publier(f"{self.conf.get('base_topic') or 'zigbee2mqtt'}/bridge/request/networkmap", {"type": "raw", "routes": False})
        except OSError as e:
            with self.verrou:
                self.etat.pop("carte_demandee", None)
            return {"message": f"Envoi impossible : {e}"}
        return {"message": "Carte du réseau Zigbee demandée : réponse dans 1 à 3 minutes (Zigbee2MQTT interroge chaque routeur)."}

    def analyse(self):
        with self.verrou:
            an = analyser(self.etat, time.time(), self.conf, self.usb3, self.connecte, self.erreur)
            an["carte_erreur"] = self.etat.get("carte_erreur") or getattr(self.client, "erreur_publication", None)
            an["source"], an["service_mqtt"] = self.source, self.service_erreur
        return an

    def exporter(self, ex, log):
        an = masquer(self.analyse())
        if not an["appareils"] and not an["connecte"]:
            log(f"ℹ️ Diagnostic Zigbee : pas de données ({an.get('erreur') or 'connexion au broker en cours'}).")
            return an
        d = ex / "reseau"
        d.mkdir(parents=True, exist_ok=True)
        (d / "zigbee.json").write_text(json.dumps(an, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        r = an["resume"]
        log(f"🐝 Diagnostic Zigbee exporté : {r['en_ligne']}/{r['total']} en ligne, {len(r['instables'])} instable(s), "
            f"{len(an['recommandations'])} conclusion(s).")
        return an


ZB = Zigbee()
