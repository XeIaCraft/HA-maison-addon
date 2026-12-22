"""Caméras de Frigate (0.12.8) : adresse que Frigate attend pour chaque caméra, joignable ou non, images reçues, et
caméra qui a CHANGÉ D'ADRESSE (bail DHCP) retrouvée par sa MAC ou par son port RTSP.

22/12 : la caméra de l'entrée n'envoyait plus d'images depuis 01:49 (Frigate et HA redémarrés sans effet) ; son adresse
n'est que dans la config de Frigate, que l'add-on ne lisait pas → impossible de dire si elle avait changé d'adresse.

Lecture seule : API interne de Frigate (port 5000 de l'add-on, sans authentification) — /api/config (Frigate y masque
déjà les identifiants des caméras) et /api/stats. Des adresses des flux, on ne garde QUE l'hôte (IPv4 ou nom) et le
schéma (rtsp, tapo…) : jamais l'adresse complète (les flux go2rtc peuvent contenir un identifiant ou un mot de passe)."""
import json
import pathlib
import re
import socket
import time
import urllib.parse
import urllib.request

IPV4 = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
LOCAUX = ("127.0.0.1", "localhost", "0.0.0.0", "::1")
PORTS_RTSP = (554, 8554)
PORTS_VIE = (554, 80, 443, 8000, 2020, 8080)     # « refusé » prouve aussi que l'appareil est là
MEMO_S = 30 * 86400                               # MAC d'une caméra gardée 30 jours


def _lire(path, defaut):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaut


def url_frigate(cfg):
    """Adresse de Frigate d'après l'intégration Frigate de HA (core.config_entries), ou None."""
    if cfg is None:
        return None
    for e in (_lire(pathlib.Path(cfg) / ".storage" / "core.config_entries", {}).get("data") or {}).get("entries") or []:
        if e.get("domain") == "frigate" and not e.get("disabled_by"):
            u = (e.get("data") or {}).get("url")
            if isinstance(u, str) and u.startswith(("http://", "https://")):
                return u.rstrip("/"), e.get("entry_id")
    return None


def _get_json(url, timeout=8):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "ha-maison-sync"})
    with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310 — adresse locale de Frigate
        return json.loads(r.read(4_000_000).decode("utf-8", "replace"))


def hote_de(url):
    """(schéma, hôte) d'une adresse de flux, sans rien d'autre (ni identifiant, ni chemin).
    « ffmpeg:rtsp://… » → l'adresse intérieure ; « exec:ffmpeg -i rtsp://… » → la première adresse de la commande."""
    if not isinstance(url, str):
        return None
    u = url.strip().split("#", 1)[0]
    if u.lower().startswith("ffmpeg:") and not u.lower().startswith("ffmpeg://"):
        u = u[7:]
    if u.lower().startswith("exec:") or not re.match(r"^[a-z][a-z0-9+.-]*:", u, re.I):
        m = re.search(r"[a-z][a-z0-9+.-]*://\S+", u, re.I)
        if not m:
            return None
        u = m.group(0)
    sch, _, reste = u.partition(":")
    reste = reste[2:] if reste.startswith("//") else reste
    hote = reste.rpartition("@")[2] if "@" in reste else reste        # identifiant éventuel ignoré (mot de passe avec « / »)
    hote = re.split(r"[/?#]", hote, 1)[0]
    hote = hote[1:].split("]", 1)[0] if hote.startswith("[") else hote.rsplit(":", 1)[0] if hote.count(":") == 1 else hote
    hote = hote.strip().lower()
    return (sch.lower(), hote) if hote and re.match(r"^[a-z0-9._:-]+$", hote) else None


def cameras_frigate(conf):
    """{caméra: {"hotes": [...], "schemas": [...], "go2rtc": bool, "active": bool}} depuis /api/config.
    Entrée « rtsp://127.0.0.1:8554/<flux> » (re-diffusion go2rtc) → hôtes des flux go2rtc de ce nom."""
    streams = ((conf or {}).get("go2rtc") or {}).get("streams") or {}
    out = {}
    for nom, cam in ((conf or {}).get("cameras") or {}).items():
        if not isinstance(cam, dict):
            continue
        hotes, schemas, via = [], [], False
        for inp in ((cam.get("ffmpeg") or {}).get("inputs") or []):
            hs = hote_de((inp or {}).get("path"))
            if not hs:
                continue
            sch, h = hs
            if h in LOCAUX:
                via = True
                flux = urllib.parse.urlparse((inp or {}).get("path") or "").path.strip("/").split("/")[0].split("?")[0]
                srcs = streams.get(flux) or []
                for s in ([srcs] if isinstance(srcs, str) else srcs if isinstance(srcs, list) else []):
                    hs2 = hote_de(s)
                    if hs2 and hs2[1] not in LOCAUX:
                        schemas.append(hs2[0])
                        hotes.append(hs2[1])
            else:
                schemas.append(sch)
                hotes.append(h)
        out[str(nom)] = {"hotes": sorted(set(hotes)), "schemas": sorted(set(schemas)), "go2rtc": via,
                         "active": cam.get("enabled", True) is not False}
    return out


def images_par_s(stats):
    """{caméra: images reçues par seconde} depuis /api/stats (Frigate ≥ 0.12 : stats["cameras"], avant : à la racine)."""
    src = (stats or {}).get("cameras") if isinstance((stats or {}).get("cameras"), dict) else (stats or {})
    out = {}
    for nom, v in (src or {}).items():
        if isinstance(v, dict) and "camera_fps" in v:
            try:
                out[str(nom)] = round(float(v["camera_fps"]), 1)
            except (TypeError, ValueError):
                pass
    return out


def port_ouvert(ip, port, timeout=0.7):
    """Vrai seulement si la connexion TCP aboutit (un port « refusé » n'est pas un serveur RTSP)."""
    try:
        with socket.create_connection((ip, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def repond(ip, timeout=0.7):
    """L'appareil est-il là ? Connexion aboutie OU refusée sur un port courant des caméras."""
    for p in PORTS_VIE:
        try:
            with socket.create_connection((ip, p), timeout=timeout):
                return True
        except ConnectionRefusedError:
            return True
        except OSError:
            continue
    return False


def options_rtsp(ip, port=554, timeout=2.0):
    """0.12.10 : le serveur RTSP de la caméra répond-il ? Requête OPTIONS SANS identifiant (rien n'est envoyé d'autre) →
    "répond" (200 ou 401 : serveur vivant), "muet" (port ouvert, pas de réponse : caméra figée), "fermé", "injoignable"."""
    try:
        so = socket.create_connection((ip, int(port)), timeout=timeout)
    except ConnectionRefusedError:
        return "fermé"
    except OSError:
        return "injoignable"
    try:
        with so:
            so.settimeout(timeout)
            so.sendall(f"OPTIONS rtsp://{ip}:{port}/ RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: ha-maison-sync\r\n\r\n".encode())
            rep = so.recv(256).decode("latin-1", "replace")
    except OSError:
        return "muet"                                  # connexion acceptée, aucune réponse : serveur figé
    return "répond" if rep.startswith("RTSP/") else "muet"


MASQUES = [
    (re.compile(r"([a-z][a-z0-9+.-]*://)[^/\s@]*@", re.I), r"\1<masqué>@"),                       # identifiant:mot de passe@
    (re.compile(r"((?:pass(?:word)?|pwd|user(?:name)?|token|key|secret|auth)[\w-]*=)[^&\s\"']+", re.I), r"\1<masqué>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"), "<mac>"),
    (re.compile(r"(tuya://)\S+", re.I), r"\1<masqué>"),
]


def masquer_ligne(ligne):
    for rx, rep in MASQUES:
        ligne = rx.sub(rep, ligne)
    return ligne


def journal_camera(url, nom, ips, get_text=None, n=8):
    """0.12.10 : dernières lignes des journaux de Frigate et de go2rtc qui parlent de la caméra (son nom ou son adresse),
    identifiants masqués → l'erreur réelle (« 401 Unauthorized », « Connection timed out », « No route to host »…)."""
    get_text = get_text or (lambda u: _get_json(u, timeout=8))
    out = []
    for service in ("frigate", "go2rtc"):
        try:
            r = get_text(f"{url}/api/logs/{service}")
        except Exception:  # noqa: BLE001 — journaux facultatifs (Frigate ancien)
            continue
        lignes = r.get("lines") if isinstance(r, dict) else r if isinstance(r, list) else str(r or "").splitlines()
        cles = [nom] + [ip for ip in ips if ip]
        sel = [str(x) for x in (lignes or [])[-2000:] if any(c in str(x) for c in cles)]
        out += [f"{service} : " + masquer_ligne(x.strip())[:240] for x in sel[-n:]]
    return out[-n:]


def lire_frigate(cfg, resoudre=None, supervisor=None, get_json=None):
    """→ {"etat": "ok" | "absent" | "erreur …", "cameras": {...}, "images": {...}, "entree": id de l'intégration}.
    Nom d'hôte de Frigate pas résolu (add-on « ccab4aaf-frigate ») → adresse de l'add-on donnée par le Supervisor."""
    get_json = get_json or _get_json
    uf = url_frigate(cfg)
    if not uf:
        return {"etat": "absent", "cameras": {}, "images": {}}
    url, entree = uf
    essais = [url]
    p = urllib.parse.urlparse(url)
    if supervisor and p.hostname and not IPV4.match(p.hostname):
        try:
            r = supervisor("http://supervisor/addons")
            for a in (((r or {}).get("json") or {}).get("data") or {}).get("addons") or []:
                slug = a.get("slug") or ""
                if slug.replace("_", "-") == p.hostname or (p.hostname.endswith("frigate") and "frigate" in slug and a.get("state") == "started"):
                    i = supervisor(f"http://supervisor/addons/{urllib.parse.quote(slug)}/info")
                    ip = (((i or {}).get("json") or {}).get("data") or {}).get("ip_address")
                    if ip:
                        essais.append(p._replace(netloc=f"{ip}:{p.port or 5000}").geturl())
                    break
        except Exception:  # noqa: BLE001 — le Supervisor est facultatif
            pass
    err = None
    for u in essais:
        try:
            conf = get_json(u + "/api/config")
            try:
                stats = get_json(u + "/api/stats")
            except Exception:  # noqa: BLE001
                stats = {}
            return {"etat": "ok", "cameras": cameras_frigate(conf), "images": images_par_s(stats), "entree": entree, "url": u}
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}"
    return {"etat": f"injoignable ({err})", "cameras": {}, "images": {}, "entree": entree}


def resoudre_hotes(cams, resoudre):
    """Noms d'hôtes des caméras → IPv4 (les adresses IP restent telles quelles)."""
    noms = {h for c in cams.values() for h in c["hotes"] if not IPV4.match(h)}
    ips = resoudre(noms) if noms and resoudre else {}
    return {n: dict(c, ips=sorted({ips.get(h, h) for h in c["hotes"] if IPV4.match(ips.get(h, h))})) for n, c in cams.items()}


def analyser(frig, arp, memo, t, moi=None, fab=None, sonde_rtsp=None, sonde_vie=None, parallele=None, sonde_options=None, journal=None):
    """État de chaque caméra + caméras RTSP du réseau inconnues de Frigate + changements d'adresse.
    `arp` = {ip: mac} du balayage ; `memo` = {caméra: {"ip", "mac", "t"}} (MAC de la caméra quand elle répondait,
    gardé sur le Pi seulement) → (résultat, memo mis à jour)."""
    sonde_rtsp = sonde_rtsp or (lambda ip: any(port_ouvert(ip, p) for p in PORTS_RTSP))
    sonde_vie = sonde_vie or repond
    sonde_options = sonde_options or options_rtsp
    journal = journal or (lambda nom, ips: journal_camera(frig["url"], nom, ips) if frig.get("url") else [])
    fab = fab or (lambda mac: None)
    memo = {k: dict(v) for k, v in (memo or {}).items() if isinstance(v, dict) and t - v.get("t", 0) < MEMO_S}
    par_mac = {}
    for ip, mac in (arp or {}).items():
        par_mac.setdefault(mac, []).append(ip)
    attendues = {ip for c in frig.get("cameras", {}).values() for ip in c.get("ips", [])}
    hotes_lan = [ip for ip in (arp or {}) if ip != moi and ip not in attendues]
    rtsp = (parallele(sonde_rtsp, hotes_lan, 6.0) if parallele else {ip: True for ip in hotes_lan if sonde_rtsp(ip)})
    inconnues = sorted(ip for ip, ok in rtsp.items() if ok)
    cams = []
    for nom, c in sorted(frig.get("cameras", {}).items()):
        img = frig.get("images", {}).get(nom)
        d = {"nom": nom, "active": c.get("active", True), "images_s": img, "adresses": c.get("ips", []), "schemas": c.get("schemas", []),
             "go2rtc": c.get("go2rtc", False), "nom_hote": [h for h in c.get("hotes", []) if not IPV4.match(h)]}
        if not c.get("ips"):
            d["etat"] = "adresse inconnue" if not c.get("hotes") else "nom d'hôte non résolu"
            cams.append(d)
            continue
        joignables = [ip for ip in c["ips"] if ip in (arp or {}) or sonde_vie(ip)]
        d["joignable"] = bool(joignables)
        m = memo.get(nom) or {}
        if joignables:
            ip = joignables[0]
            mac = (arp or {}).get(ip)
            if mac:
                memo[nom] = {"ip": ip, "mac": mac, "t": t}
                d["fabricant"] = fab(mac)
            if img is None or img > 0.5:
                d["etat"] = "ok"
            else:
                # 0.12.10 : pourquoi pas d'images ? (22/12 : caméra de l'entrée joignable, 0 image/s, cause inconnue)
                rtsp = d["rtsp"] = sonde_options(ip) if "rtsp" in (c.get("schemas") or ["rtsp"]) else None
                d["etat"] = {
                    "répond": "joignable, son serveur vidéo (RTSP) répond, mais Frigate ne reçoit pas d'images : flux qui coupe "
                              "(Wi-Fi trop faible pour la vidéo) ou identifiant / mot de passe du flux refusé — voir le journal",
                    "muet": "joignable mais son serveur vidéo (RTSP) ne répond pas : caméra figée (la débrancher 30 s)",
                    "fermé": "joignable mais son port vidéo (RTSP 554) est FERMÉ : flux RTSP désactivé dans l'appli de la caméra, "
                             "ou caméra en train de redémarrer",
                }.get(rtsp, "joignable mais pas d'images (flux refusé ou caméra figée)")
                try:
                    d["journal"] = journal(nom, c.get("ips") or [])
                except Exception:  # noqa: BLE001
                    d["journal"] = []
        else:
            nouv = [x for x in par_mac.get(m.get("mac"), []) if x not in c["ips"]] if m.get("mac") else []
            if len(nouv) == 1:
                d["nouvelle_adresse"], d["preuve"] = nouv[0], "même MAC (certain)"
                d["etat"] = f"A CHANGÉ D'ADRESSE : {c['ips'][0]} → {nouv[0]} (Frigate cherche encore l'ancienne)"
            elif len(inconnues) == 1:
                d["nouvelle_adresse"], d["preuve"] = inconnues[0], "seule autre caméra RTSP du réseau (probable)"
                d["etat"] = (f"ne répond plus à {c['ips'][0]} ; une caméra RTSP inconnue de Frigate répond à {inconnues[0]} "
                             "(sans doute elle, nouvelle adresse)")
            elif inconnues:
                d["etat"] = (f"ne répond plus à {c['ips'][0]} ; caméras RTSP inconnues de Frigate sur le réseau : "
                             + ", ".join(inconnues[:6]))
            else:
                d["etat"] = (f"ne répond plus à {c['ips'][0]} et aucune autre caméra RTSP sur le réseau : éteinte, "
                             "hors du Wi-Fi ou figée (à débrancher / rebrancher)")
            if m.get("t"):
                d["vue_le"] = m["t"]
        cams.append(d)
    lan = [{"ip": ip, "fabricant": fab((arp or {}).get(ip))} for ip in inconnues]
    return {"maj": t, "frigate": frig.get("etat"), "cameras": cams, "rtsp_inconnues": lan}, memo


def ips_par_camera(res):
    """{caméra: ip} à donner aux appareils Frigate de HA (identifiant « <entrée>:<caméra> ») : la nouvelle adresse si elle
    est certaine, sinon celle que Frigate attend."""
    out = {}
    for c in (res or {}).get("cameras") or []:
        if c.get("nouvelle_adresse") and c.get("preuve", "").startswith("même MAC"):
            out[c["nom"]] = c["nouvelle_adresse"]
        elif c.get("adresses"):
            out[c["nom"]] = c["adresses"][0]
    return out


def conclusions(res):
    """[(niveau, texte)] pour les conclusions du diagnostic réseau."""
    out = []
    if not res:
        return out
    if str(res.get("frigate", "")).startswith("injoignable"):
        out.append(("info", f"Frigate : API {res['frigate']} — adresses des caméras inconnues."))
    for c in res.get("cameras") or []:
        if not c.get("active", True) or c.get("etat") == "ok":
            continue
        nom = c["nom"]
        if c.get("nouvelle_adresse") and c.get("preuve", "").startswith("même MAC"):
            out.append(("important", f"Caméra « {nom} » : {c['etat']}. Corriger l'adresse dans la config de Frigate puis la rendre "
                                  "FIXE (réservation DHCP dans la box ou IP fixe dans l'appli de la caméra)."))
        elif c.get("nouvelle_adresse"):
            out.append(("important", f"Caméra « {nom} » : {c['etat']}. Vérifier dans la box (liste des appareils) ou l'appli de la "
                                  "caméra, corriger l'adresse dans Frigate, puis la rendre fixe."))
        else:
            out.append(("important" if c.get("joignable") is False else "conseil", f"Caméra « {nom} » : {c['etat']}."))
    return out


def rapport(res):
    """Lignes Markdown."""
    if not res:
        return []
    L = ["", "## Caméras (Frigate)", f"Frigate : {res.get('frigate')}"]
    for c in res.get("cameras") or []:
        img = "" if c.get("images_s") is None else f" · {c['images_s']} image(s)/s"
        adr = ", ".join(c.get("adresses") or c.get("nom_hote") or []) or "?"
        L.append(f"- {c['nom']} ({adr}{', via go2rtc' if c.get('go2rtc') else ''}{img}) : {c.get('etat')}")
        L += [f"  - journal : {x}" for x in c.get("journal") or []]
    if res.get("rtsp_inconnues"):
        L.append("- Caméras RTSP inconnues de Frigate : " + ", ".join(f"{x['ip']} ({x.get('fabricant') or 'fabricant ?'})"
                                                                   for x in res["rtsp_inconnues"]))
    return L
