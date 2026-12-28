"""Diagnostic du réseau de la maison : box, répéteurs, Wi-Fi, appareils (bibliothèque standard uniquement).

L'add-on tourne sur le Pi (relié par câble) en réseau « hôte » ; il voit :
  - la table ARP du Pi après un balayage du sous-réseau : adresse IP ↔ adresse MAC de chaque appareil ;
  - un répéteur Wi-Fi classique REMPLACE l'adresse MAC de ses clients par la sienne : plusieurs IP derrière une même MAC
    = ces appareils passent par ce répéteur ; HA connaît la vraie MAC de beaucoup d'appareils (registre des appareils) :
    vraie MAC ≠ MAC vue sur le réseau → l'appareil passe par le répéteur dont c'est la MAC ;
  - les points d'accès que capte la puce Wi-Fi du Pi (API Supervisor) : canal, bande, signal, réseaux des voisins ;
  - les annonces UPnP (SSDP) : modèle de la box, des répéteurs, de la télé… ; le nom DNS donné par la box ;
  - une mesure continue (ping toutes les 15 s) de la box, des répéteurs, des appareils suivis et d'internet.
Rien ne quitte la maison, sauf : l'export vers le dépôt (adresses MAC tronquées + empreinte salée, noms des réseaux des
voisins retirés, appareils personnels réduits à des comptes : pas d'historique de présence des téléphones), la liste des
fabricants (IEEE, téléchargée une fois par mois) et le test de débit (fichier de test téléchargé chez Cloudflare, sinon
OVH ou Hetzner).
"""
import concurrent.futures as cf
import datetime as dt
import hashlib
import html
import ipaddress
import json
import math
import os
import pathlib
import re
import secrets
import shutil
import socket
import statistics
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import cameras  # noqa: E402 — module voisin (caméras de Frigate)
import remise  # noqa: E402 — date de la remise à zéro (0.12.14)

DATA = pathlib.Path(os.environ.get("HA_MAISON_DATA", "/data"))
DIR = DATA / "reseau"
PING_S = 15                 # mesure continue
SCAN_S = 900                # scan Wi-Fi du Pi + données de HA
DECOUVERTE_S = 3600         # balayage complet du réseau
SAUVE_S = 900               # écriture sur le disque (carte SD : pas trop souvent)
GARDE_S = 7 * 86400         # coupures gardées 7 jours
GARDE_SEAUX_S = 3 * 86400   # statistiques gardées 3 jours…
SEAU_S = 600                # … par tranches de 10 min
INTERNET = "1.1.1.1"
OUI_URL = "https://standards-oui.ieee.org/oui/oui.csv"
DEBIT_SOURCES = ("https://speed.cloudflare.com/__down?bytes=25000000",   # (Cloudflare refuse 15 000 000 pile : 403)
                 "https://proof.ovh.net/files/100Mb.dat",
                 "https://fsn1-speed.hetzner.com/100MB.bin")
DEBIT_OCTETS = 25_000_000   # au plus…
DEBIT_S = 15                # … ou 15 s de téléchargement
VUS_S = 86400               # appareil absent d'un balayage (micro-coupure, veille) : gardé 24 h
MUET_PCT = 50               # pertes au ping au-delà desquelles on essaie une connexion TCP
PORTS_TCP = (80, 443, 554, 2020, 8080, 8443, 9999, 6053)   # « refusé » prouve aussi que l'appareil est là
VEILLE = {"off", "standby", "unavailable"}
UA = {"User-Agent": "HA-maison-Sync"}
MAX_HOTES = 1024
BALAYAGE_PAQUET = 128       # adresses balayées à la fois (le noyau garde ~512 entrées ARP avant d'en effacer de valides)
BALAYAGE_ATTENTE_S = 9      # relecture de la table : entrées d'appareils partis passées en échec (5 s de délai + 3 essais)
GROUPE_S = 45               # coupures commencées à moins de 45 s d'écart = même événement
REDECOUVERTE_APRES_S = 120  # box / répéteur muet depuis 2 min : balayage anticipé (a-t-il changé d'adresse IP ?)…
REDECOUVERTE_S = 600        # … au plus toutes les 10 min
FAIBLE_DBM = -80
LAN = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # réseau local : jamais par un proxy

MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
REPETEUR_MOT = re.compile(r"repeat|r[ée]p[ée]t|extender|range ?ext|\bre\d{3}\b|\bdeco\b|mesh|powerline|\bcpl\b|devolo|"
                          r"\bex\d{4}\b|tl-wa|wifi ?booster|amplificateur|access ?point|point d.acc[eè]s", re.I)
FABRICANTS_RESEAU = re.compile(r"tp-?link|netgear|devolo|avm|linksys|d-link|asustek|tenda|mercusys|strong|edimax|wavlink|"
                               r"ubiquiti|zyxel|sagemcom|technicolor|huawei|zte|cudy|ruijie|fritz|proximus|telenet", re.I)
ECO_DOMAINES = {"wiz"}        # ampoules en économie d'énergie Wi-Fi : ratent des pings sans décrocher (21/12 : HA ne les voit jamais tomber)
ECO_SEUIL = 20                # … coupure comptée après 20 mesures perdues d'affilée (5 min) au lieu de 2
TELE_DOMAINES = {"samsungtv", "webostv", "braviatv", "philips_js", "androidtv", "androidtv_remote", "vizio", "panasonic_viera",
                 "hisense_aehdmi", "sharp_aquos"}
PRIVES = {"mobile_app", "person", "device_tracker"}
# équipements fixes de la maison que HA ne connaît pas comme appareils (pas personnels : détaillés dans l'export)
FIXES_MOT = re.compile(r"ebus", re.I)
SUFFIXES_SSID = ("_EXT", "-EXT", "_RPT", "-RPT", "_2GEXT", "_5GEXT", "-Repeater", "_Repeater", "_plus", "-plus")
NOMS_ROLE = {"box": "box", "repeteur": "répéteur", "appareil": "appareil", "ignorer": "ignoré"}


# ───────────────────────── petits outils ─────────────────────────
def norm_mac(m):
    m = str(m or "").strip().lower().replace("-", ":")
    return m if MAC_RE.match(m) else None


def mac_locale(mac):
    """Adresse « administrée localement » (bit 2 du 1er octet) : inventée par un répéteur, ou aléatoire (téléphones)."""
    return bool(int(mac[:2], 16) & 2)


def oui(mac):
    return mac.replace(":", "")[:6].upper()


def canal(freq):
    """Fréquence (MHz) → (canal, bande)."""
    try:
        f = int(freq or 0)
    except (TypeError, ValueError):
        return None, "?"
    if 2412 <= f <= 2472:
        return (f - 2407) // 5, "2,4 GHz"
    if f == 2484:
        return 14, "2,4 GHz"
    if 5160 <= f <= 5885:
        return (f - 5000) // 5, "5 GHz"
    if 5955 <= f <= 7115:
        return (f - 5950) // 5, "6 GHz"
    return None, "?"


def force_vers_dbm(force):
    """NetworkManager donne une « force » 0–100 : 100 = −40 dBm, 0 = −100 dBm (linéaire)."""
    try:
        return round(-40 - (100 - int(force)) * 0.6)
    except (TypeError, ValueError):
        return None


def mac_proche(a, b, ecart=15):
    """BSSID d'un point d'accès ↔ MAC de l'appareil sur le réseau : mêmes 5 premiers octets (bit « local » ignoré) et
    dernier octet proche, ou même fabricant et 3 derniers octets proches (box et répéteurs dérivent leurs adresses)."""
    a, b = norm_mac(a), norm_mac(b)
    if not a or not b:
        return False
    pa, pb = [int(x, 16) for x in a.split(":")], [int(x, 16) for x in b.split(":")]
    if (pa[0] & 0xFD) == (pb[0] & 0xFD) and pa[1:5] == pb[1:5] and abs(pa[5] - pb[5]) <= ecart:
        return True
    if pa[:3] == pb[:3]:
        return abs(int(a.replace(":", "")[6:], 16) - int(b.replace(":", "")[6:], 16)) <= ecart
    return False


def chevauche_zigbee(canal_wifi, canal_zigbee):
    """Canal Wi-Fi 2,4 GHz (≈ 20 MHz de large) et canal Zigbee (2 MHz) qui se recouvrent."""
    if not canal_wifi or not canal_zigbee:
        return False
    return abs((2407 + 5 * int(canal_wifi)) - (2405 + 5 * (int(canal_zigbee) - 11))) < 12


def parse_arp(texte, iface=None):
    """/proc/net/arp → {ip: mac} (entrées complètes seulement)."""
    out = {}
    for ligne in texte.splitlines()[1:]:
        p = ligne.split()
        if len(p) < 6 or p[2] == "0x0":
            continue
        if iface and p[5] != iface:
            continue
        m = norm_mac(p[3])
        if m and m != "00:00:00:00:00:00":
            out[p[0]] = m
    return out


def parse_fping(texte):
    """Sortie de `fping -C 1 -q` → {ip: rtt_ms ou None}."""
    out = {}
    for ligne in texte.splitlines():
        if " : " not in ligne:
            continue
        ip, v = ligne.split(" : ", 1)
        ip, v = ip.strip(), (v.split() or ["-"])[0]
        if not IPV4_RE.match(ip):
            continue
        try:
            out[ip] = float(v)
        except ValueError:
            out[ip] = None
    return out


def _lire(path, defaut):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return defaut


def _ecrire(path, obj, indent=None):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")
    tmp.replace(path)


def _heure(t):
    return time.strftime("%d/%m %H:%M", time.localtime(t)) if t else "—"


def prive(a):
    """Appareil personnel (téléphone, tablette, inconnu) : jamais détaillé dans l'export (sa présence est privée)."""
    if set(a.get("domaines") or []) & PRIVES:
        return True
    return a.get("role") not in ("box", "repeteur") and not a.get("ha") and not a.get("fixe")


# ───────────────────────── fabricants (liste IEEE) ─────────────────────────
OUI_FIXES = {"B827EB": "Raspberry Pi", "DCA632": "Raspberry Pi", "E45F01": "Raspberry Pi", "D83ADD": "Raspberry Pi", "2CCF67": "Raspberry Pi"}


class Fabricants:
    def __init__(self, fichier=None):
        self.table = dict(OUI_FIXES)
        self.fichier = fichier or DIR / "oui.txt"
        self._charge()

    def _charge(self):
        try:
            for ligne in self.fichier.read_text(encoding="utf-8").splitlines():
                k, _, v = ligne.partition("\t")
                if len(k) == 6:
                    self.table[k] = v
        except OSError:
            pass

    def a_jour(self):
        try:
            return time.time() - self.fichier.stat().st_mtime < 30 * 86400 and len(self.table) > 1000
        except OSError:
            return False

    def telecharger(self):
        import csv
        import io
        with urllib.request.urlopen(urllib.request.Request(OUI_URL, headers=UA), timeout=90) as r:
            brut = r.read(12 * 1024 * 1024).decode("utf-8", errors="replace")
        lignes = []
        for row in csv.reader(io.StringIO(brut)):
            if len(row) >= 3 and re.fullmatch(r"[0-9A-Fa-f]{6}", row[1] or ""):
                lignes.append(f"{row[1].upper()}\t{re.sub(r'\s+', ' ', row[2]).strip()[:60]}")
        if len(lignes) > 1000:
            self.fichier.parent.mkdir(parents=True, exist_ok=True)
            self.fichier.write_text("\n".join(lignes) + "\n", encoding="utf-8")
            self._charge()
        return len(lignes)

    def nom(self, mac):
        if not mac:
            return None
        if mac_locale(mac):
            return self.table.get(oui(mac)) or "adresse MAC locale (aléatoire ou inventée)"
        return self.table.get(oui(mac))


# ───────────────────────── réseau local, balayage, annonces ─────────────────────────
def _supervisor(url, methode="GET", corps=None, timeout=60):
    tok = os.environ.get("SUPERVISOR_TOKEN")
    if not tok:
        return None
    data = json.dumps(corps).encode() if corps is not None else None
    req = urllib.request.Request(url, data=data, method=methode,
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    try:
        with LAN.open(req, timeout=timeout) as r:
            return {"status": r.status, "json": json.loads(r.read().decode(errors="replace") or "null")}
    except urllib.error.HTTPError as e:
        try:
            return {"status": e.code, "json": json.loads(e.read().decode(errors="replace"))}
        except ValueError:
            return {"status": e.code, "json": {}}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"status": 0, "json": {"message": str(e)}}


def reseau_local():
    """Interface principale du Pi, son adresse, son sous-réseau, la passerelle (= la box), l'interface Wi-Fi."""
    info = {"iface": None, "ip": None, "cidr": None, "passerelle": None, "type": None, "wifi_iface": None, "wifi_active": None}
    r = _supervisor("http://supervisor/network/info")
    if r and r["status"] == 200:
        for i in ((r["json"] or {}).get("data") or {}).get("interfaces") or []:
            if i.get("type") == "wireless":
                info["wifi_iface"] = i.get("interface")
                info["wifi_active"] = bool(i.get("enabled"))
            v4 = i.get("ipv4") or {}
            if i.get("enabled") and v4.get("address") and (i.get("primary") or not info["iface"]):
                info.update(iface=i.get("interface"), type=i.get("type"), cidr=v4["address"][0], passerelle=v4.get("gateway"))
    if not info["cidr"]:                       # hors Supervisor (essais) : table de routage du noyau
        try:
            for ligne in pathlib.Path("/proc/net/route").read_text().splitlines()[1:]:
                p = ligne.split()
                if p[1] == "00000000":
                    info["iface"] = p[0]
                    info["passerelle"] = socket.inet_ntoa(int(p[2], 16).to_bytes(4, "little"))
                    break
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))
            info["cidr"] = s.getsockname()[0] + "/24"
            s.close()
        except (OSError, IndexError, ValueError):
            pass
    if info["cidr"]:
        info["ip"] = info["cidr"].split("/")[0]
    return info


def balayer(cidr, iface=None, vivants=None, paquet=BALAYAGE_PAQUET, attente=BALAYAGE_ATTENTE_S, lire=None, envoyer=None, dormir=time.sleep):
    """Un datagramme vers chaque adresse oblige le noyau à demander sa MAC (ARP) ; chaque paquet de 128 adresses est relu
    9 s plus tard (le temps que les entrées d'appareils partis passent en échec) et seules SES adresses sont retenues.
    Par paquets : au-delà de 512 entrées, le noyau efface des entrées valides (19/12 : le répéteur de la buanderie, la
    sonnette et le détecteur de la cuisine, pourtant mesurés toutes les 15 s, avaient « disparu » du balayage).
    `vivants` = {ip: heure de la dernière réponse à nos pings} : présents même si leur entrée a été effacée."""
    lire = lire or (lambda: table_arp(iface))
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return {}
    if net.num_addresses > MAX_HOTES + 2:                       # trop grand : le /24 autour de nous
        net = ipaddress.ip_network(f"{cidr.split('/')[0]}/24", strict=False)
    hotes = [str(h) for h in net.hosts()]
    avant = lire()
    s = None
    if envoyer is None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setblocking(False)

        def envoyer(h):
            try:
                s.sendto(b"\0", (h, 9))
            except OSError:
                pass
    out = {}
    try:
        for i in range(0, len(hotes), paquet):
            lot = hotes[i:i + paquet]
            for h in lot:
                envoyer(h)
            dormir(attente)
            table = lire()
            out.update({ip: table[ip] for ip in lot if ip in table})
    finally:
        if s:
            s.close()
    now = time.time()
    for ip, tv in (vivants or {}).items():
        if ip not in out and ip in avant and now - tv < 120:
            out[ip] = avant[ip]
    return out


def fusion_vus(vus, arp, t, garde=VUS_S):
    """ARP du moment + appareils vus dans les `garde` s (un appareil en micro-coupure pendant le balayage n'est pas oublié).
    → (arp fusionné, vus mis à jour, {ip: vu le} des absents). Un absent dont la MAC PROPRE (pas celle d'un répéteur,
    partagée) répond maintenant à une autre adresse a changé d'adresse : oublié."""
    vus = {ip: list(v) for ip, v in (vus or {}).items() if isinstance(v, (list, tuple)) and len(v) == 2}
    for ip, mac in arp.items():
        vus[ip] = [mac, t]
    actuelles = {}
    for ip, mac in arp.items():
        actuelles.setdefault(mac, []).append(ip)
    fusion, absents = dict(arp), {}
    for ip, (mac, tv) in sorted(vus.items()):
        if ip in arp:
            continue
        if t - tv > garde or len(actuelles.get(mac, [])) == 1:
            del vus[ip]
            continue
        fusion[ip], absents[ip] = mac, tv
    return fusion, vus, absents


def table_arp(iface=None):
    try:
        return parse_arp(pathlib.Path("/proc/net/arp").read_text(), iface)
    except OSError:
        return {}


def _xml_sans_ns(texte):
    racine = ET.fromstring(texte)
    for el in racine.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return racine


def _description_upnp(url):
    with LAN.open(urllib.request.Request(url, headers=UA), timeout=3) as r:
        brut = r.read(256 * 1024)
    racine = _xml_sans_ns(brut)
    dev = racine.find("device")
    if dev is None:
        return None
    d = {k: (dev.findtext(k) or "").strip()[:80] for k in ("friendlyName", "manufacturer", "modelName", "modelNumber", "deviceType")}
    d["services"] = []
    for sv in racine.iter("service"):
        st, ctrl = (sv.findtext("serviceType") or "").strip(), (sv.findtext("controlURL") or "").strip()
        if st and ctrl:
            d["services"].append({"type": st, "controle": urllib.parse.urljoin(url, ctrl)})
    return d


def ssdp(duree=3.0):
    """Annonces UPnP : {ip: {friendlyName, manufacturer, modelName, …, services}}."""
    msg = b'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\nMX: 2\r\nST: ssdp:all\r\n\r\n'
    lieux = {}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.settimeout(0.4)
        for _ in range(2):
            s.sendto(msg, ("239.255.255.250", 1900))
        fin = time.time() + duree
        while time.time() < fin:
            try:
                data, (ip, _) = s.recvfrom(65507)
            except socket.timeout:
                continue
            for ligne in data.decode(errors="replace").split("\r\n"):
                k, _, v = ligne.partition(":")
                if k.strip().lower() == "location" and v.strip().startswith("http"):
                    lieux.setdefault(ip, set()).add(v.strip())
        s.close()
    except OSError:
        return {}
    out = {}
    for ip, urls in lieux.items():
        for url in sorted(urls)[:4]:
            try:
                d = _description_upnp(url)
            except (OSError, ET.ParseError, ValueError):
                continue
            if not d:
                continue
            prev = out.get(ip)
            if prev is None:
                out[ip] = d
            else:
                for k, v in d.items():
                    if k == "services":
                        prev["services"] += v
                    elif v and not prev.get(k):
                        prev[k] = v
    return out


def igd_etat(services):
    """Box (UPnP IGD) : état de la connexion internet et durée depuis sa dernière (re)connexion."""
    for sv in services or []:
        if "WANIPConnection" in sv["type"] or "WANPPPConnection" in sv["type"]:
            corps = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                     's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                     f'<u:GetStatusInfo xmlns:u="{sv["type"]}"/></s:Body></s:Envelope>').encode()
            req = urllib.request.Request(sv["controle"], data=corps, method="POST",
                                         headers={**UA, "Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{sv["type"]}#GetStatusInfo"'})
            try:
                with LAN.open(req, timeout=4) as r:
                    racine = _xml_sans_ns(r.read(64 * 1024))
                up = (racine.findtext(".//NewUptime") or "").strip()
                return {"connexion": racine.findtext(".//NewConnectionStatus"), "depuis_s": int(up) if up.isdigit() else None}
            except (OSError, ET.ParseError, ValueError):
                continue
    return None


def _en_parallele(fn, elements, delai):
    """{élément: résultat} pour ceux qui ont répondu à temps (les autres sont abandonnés)."""
    out = {}
    if not elements:
        return out
    ex = cf.ThreadPoolExecutor(16)
    futs = {ex.submit(fn, x): x for x in elements}
    fait, _ = cf.wait(futs, timeout=delai)
    for f in fait:
        try:
            r = f.result()
            if r:
                out[futs[f]] = r
        except Exception:  # noqa: BLE001 — résolution facultative
            pass
    ex.shutdown(wait=False, cancel_futures=True)
    return out


def _nom_inverse(ip):
    nom = socket.gethostbyaddr(ip)[0]
    return nom if nom and not IPV4_RE.match(nom) else None


def noms_dns(ips, delai=4.0):
    return _en_parallele(_nom_inverse, list(ips), delai)


def resoudre(noms, delai=4.0):
    return _en_parallele(socket.gethostbyname, list(noms), delai)


def page_web(ip):
    """Titre de la page d'accueil (ou « realm » de connexion) : révèle souvent le modèle d'un répéteur."""
    try:
        with LAN.open(urllib.request.Request(f"http://{ip}/", headers=UA), timeout=2.5) as r:
            brut = r.read(65536).decode(errors="replace")
    except urllib.error.HTTPError as e:
        realm = re.search(r'realm="([^"]+)"', e.headers.get("WWW-Authenticate", "") or "")
        return realm.group(1)[:80] if realm else None
    except (OSError, ValueError):
        return None
    m = re.search(r"<title[^>]*>(.*?)</title>", brut, re.I | re.S)
    return (html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:80] or None) if m else None


# ───────────────────────── mesure (ping) ─────────────────────────
class Sonde:
    """fping (tous d'un coup) ; sinon ping de busybox ; sinon connexion TCP (un appareil vivant répond même « refusé »)."""

    def __init__(self):
        self.methode = "fping" if shutil.which("fping") else ("ping" if shutil.which("ping") else "tcp")

    def mesurer(self, ips, timeout_ms=800, tcp=None):
        """{ip: rtt ms ou None}. `tcp` = {ip: port} : appareils qui ne répondent pas au ping, mesurés par connexion TCP."""
        tcp = tcp or {}
        ips = sorted(set(i for i in ips if i))
        par_tcp = [i for i in ips if i in tcp]
        res = self._ping([i for i in ips if i not in tcp], timeout_ms)
        if par_tcp:
            with cf.ThreadPoolExecutor(min(16, len(par_tcp))) as ex:
                res.update(zip(par_tcp, ex.map(lambda ip: sonder_tcp(ip, tcp[ip]), par_tcp)))
        return res

    def rafale(self, ip, n=10):
        """% de pings perdus sur une rafale (fping seulement), None si impossible."""
        if self.methode != "fping":
            return None
        try:
            p = subprocess.run(["fping", "-c", str(n), "-p", "300", "-q", "-t", "800", ip], capture_output=True, text=True, timeout=30)
            m = re.search(r"=\s*\d+/\d+/(\d+)%", p.stderr)
            return int(m.group(1)) if m else None
        except (OSError, subprocess.SubprocessError):
            return None

    def _ping(self, ips, timeout_ms=800):
        if not ips:
            return {}
        if self.methode == "fping":
            try:
                p = subprocess.run(["fping", "-C", "1", "-q", "-t", str(timeout_ms), "-r", "0", *ips],
                                   capture_output=True, text=True, timeout=10 + len(ips) * 0.2)
                res = parse_fping(p.stderr)
                if res:
                    return {ip: res.get(ip) for ip in ips}
                self.methode = "ping"
            except (OSError, subprocess.SubprocessError):
                self.methode = "ping"
        with cf.ThreadPoolExecutor(min(32, len(ips))) as ex:
            return dict(zip(ips, ex.map(self._un, ips)))

    def _un(self, ip):
        if self.methode == "ping":
            try:
                p = subprocess.run(["ping", "-c", "1", "-W", "1", ip], capture_output=True, text=True, timeout=4)
                m = re.search(r"time[=<]([\d.]+)", p.stdout)
                if m:
                    return float(m.group(1))
                if not re.search(r"permi|denied|socket", p.stderr + p.stdout, re.I):
                    return None
                self.methode = "tcp"
            except (OSError, subprocess.SubprocessError):
                self.methode = "tcp"
        for port in (9, 80):
            t0 = time.monotonic()
            try:
                with socket.create_connection((ip, port), timeout=0.8):
                    return round((time.monotonic() - t0) * 1000, 1)
            except ConnectionRefusedError:
                return round((time.monotonic() - t0) * 1000, 1)
            except OSError:
                continue
        return None


def sonder_tcp(ip, port, timeout=0.8):
    """Temps de connexion TCP (ms) ; « refusé » compte : l'appareil a répondu. None = pas de réponse."""
    t0 = time.monotonic()
    try:
        with socket.create_connection((ip, int(port)), timeout=timeout):
            pass
    except ConnectionRefusedError:
        pass
    except OSError:
        return None
    return round((time.monotonic() - t0) * 1000, 1)


def choisir_port(ip, ports=PORTS_TCP, essais=3, sonde=sonder_tcp):
    """Premier port TCP qui répond à chaque essai (appareil qui ignore le ping : sonnette, caméra…)."""
    for port in ports:
        if all(sonde(ip, port, 1.0) is not None for _ in range(essais)):
            return port
    return None


def libelle_frequence(h):
    """6 → « toutes les 6 h », 72 → « tous les 3 jours »."""
    if not h:
        return "jamais"
    if h % 24 == 0:
        return "tous les jours" if h == 24 else f"tous les {h // 24} jours"
    return f"toutes les {h} h"


def test_debit(sources=DEBIT_SOURCES, octets=DEBIT_OCTETS, limite_s=DEBIT_S, ouvrir=None):
    """Débit internet du Pi (par câble) : s'il est bon quand la télé rame, c'est le Wi-Fi ; sinon la box / l'opérateur.
    Plusieurs sources : la suivante si l'une refuse (Cloudflare a déjà répondu 403)."""
    ouvrir = ouvrir or (lambda req: urllib.request.urlopen(req, timeout=15))
    erreurs = []
    for url in sources:
        hote = urllib.parse.urlparse(url).hostname
        t0 = time.monotonic()
        n, t1 = 0, None
        try:
            with ouvrir(urllib.request.Request(url, headers=UA)) as r:
                while n < octets:
                    bloc = r.read(65536)
                    if not bloc:
                        break
                    if t1 is None:                    # le chrono démarre au premier octet reçu
                        t1 = time.monotonic()
                        continue
                    n += len(bloc)
                    if time.monotonic() - t1 > limite_s:
                        break
        except (OSError, ValueError) as e:
            erreurs.append(f"{hote} : {str(e)[:60]}")
            continue
        if n < 1_000_000:
            erreurs.append(f"{hote} : {n} octets seulement")
            continue
        duree = max(time.monotonic() - t1, 0.001)
        return {"t": time.time(), "mbps": round(n * 8 / duree / 1e6, 1), "octets": n, "attente_ms": round((t1 - t0) * 1000),
                "source": hote}
    return {"t": time.time(), "erreur": " ; ".join(erreurs)[:200] or "aucune source"}


def _date(s):
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def etats_lecteurs(ids):
    """{media_player: (état, depuis)} — la télé éteinte ne répond plus au ping : ce n'est pas une coupure."""
    out = {}
    for e in sorted(ids):
        r = _supervisor(f"http://supervisor/core/api/states/{urllib.parse.quote(e)}", timeout=10)
        if r and r["status"] == 200 and isinstance(r["json"], dict):
            out[e] = (str(r["json"].get("state")), _date(r["json"].get("last_changed")))
    return out


# ───────────────────────── Chromecast / Google Home : adresse par mDNS ─────────────────────────
# HA ne garde pas leur adresse (découverts par zeroconf) : on la demande au réseau (_googlecast._tcp), et on les relie à
# l'appareil de HA par leur identifiant (TXT « id » = uuid de l'intégration cast).
MDNS = ("224.0.0.251", 5353)


def _nom_dns(buf, i, prof=0):
    """Nom DNS à la position i (compression comprise) → (nom, position après le nom)."""
    parts, apres = [], None
    while True:
        if prof > 20 or i >= len(buf):
            raise ValueError("nom DNS invalide")
        n = buf[i]
        if n == 0:
            i += 1
            break
        if n & 0xC0 == 0xC0:
            if i + 1 >= len(buf):
                raise ValueError("nom DNS invalide")
            suite, _ = _nom_dns(buf, ((n & 0x3F) << 8) | buf[i + 1], prof + 1)
            parts.append(suite)
            apres = i + 2 if apres is None else apres
            break
        parts.append(buf[i + 1:i + 1 + n].decode("utf-8", "replace"))
        i += 1 + n
    return ".".join(x for x in parts if x), (apres if apres is not None else i)


def requete_mdns(service="_googlecast._tcp.local"):
    q = struct.pack(">6H", 0, 0, 1, 0, 0, 0)
    for part in service.split("."):
        q += bytes([len(part)]) + part.encode()
    return q + b"\x00" + struct.pack(">HH", 12, 0x8001)          # PTR, classe IN + « réponse en unicast »


def lire_mdns(buf):
    """Réponse mDNS → {"a": {nom: ip}, "srv": {instance: cible}, "txt": {instance: {clé: valeur}}}."""
    _id, _fl, qd, an, ns, ar = struct.unpack(">6H", buf[:12])
    i, out = 12, {"a": {}, "srv": {}, "txt": {}}
    for _ in range(qd):
        _, i = _nom_dns(buf, i)
        i += 4
    for _ in range(an + ns + ar):
        nom, i = _nom_dns(buf, i)
        typ, _cl, _ttl, lg = struct.unpack(">HHIH", buf[i:i + 10])
        i += 10
        rd = buf[i:i + lg]
        if typ == 1 and lg == 4:
            out["a"][nom.lower()] = socket.inet_ntoa(rd)
        elif typ == 33 and lg > 6:
            out["srv"][nom.lower()] = _nom_dns(buf, i + 6)[0].lower()
        elif typ == 16:
            t, j = {}, 0
            while j < lg:
                n = rd[j]
                k, _, v = rd[j + 1:j + 1 + n].decode("utf-8", "replace").partition("=")
                t[k.lower()] = v
                j += 1 + n
            out["txt"][nom.lower()] = t
        i += lg
    return out


def casts_mdns(delai=2.5, iface_ip=None):
    """{uuid (32 hexa): ip} des Chromecast / Google Home qui répondent. Rien n'est gardé d'autre (ni nom, ni modèle)."""
    out = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        if iface_ip:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface_ip))
        s.settimeout(0.3)
        s.bind(("", 0))
        q = requete_mdns()
        fin, renvoi = time.time() + delai, time.time() + delai / 2
        s.sendto(q, MDNS)
        while time.time() < fin:
            if renvoi and time.time() >= renvoi:
                s.sendto(q, MDNS)                     # une seconde fois : le multicast se perd parfois en Wi-Fi
                renvoi = None
            try:
                buf, (ip, _) = s.recvfrom(9000)
            except socket.timeout:
                continue
            try:
                r = lire_mdns(buf)
            except (ValueError, struct.error, IndexError):
                continue
            for inst, t in r["txt"].items():
                uid = re.sub(r"[^0-9a-f]", "", (t.get("id") or "").lower())
                if len(uid) == 32:
                    a = r["a"].get(r["srv"].get(inst, ""))
                    out[uid] = a if a and IPV4_RE.match(a) else ip
    finally:
        s.close()
    return out


def uuid_cast(d):
    """uuid (32 hexa) d'un appareil cast du registre de HA, sinon None."""
    for ident in d.get("identifiers") or []:
        if isinstance(ident, (list, tuple)) and len(ident) == 2 and ident[0] == "cast":
            uid = re.sub(r"[^0-9a-f]", "", str(ident[1]).lower())
            if len(uid) == 32:
                return uid
    return None


# ───────────────────────── ce que HA sait des appareils ─────────────────────────
def config_ha():
    env = os.environ.get("HA_MAISON_CONFIG")
    for c in ([env] if env else []) + ["/homeassistant", "/config"]:
        if c and pathlib.Path(c, ".storage").is_dir():
            return pathlib.Path(c)
    return None


def etats_ha():
    r = _supervisor("http://supervisor/core/api/states")
    return r["json"] if r and r["status"] == 200 and isinstance(r["json"], list) else []


def hotes_entrees(cfg):
    """{entry_id: (hôte, domaine)} : adresse que HA utilise pour chaque intégration locale."""
    if cfg is None:
        return {}
    entrees = (_lire(cfg / ".storage" / "core.config_entries", {}).get("data") or {}).get("entries") or []
    out = {}
    for e in entrees:
        data = e.get("data") or {}
        h = data.get("host") or data.get("ip_address") or data.get("ip")
        if not h:
            for k in ("url", "location", "ssdp_location", "base_url"):
                if data.get(k):
                    h = urllib.parse.urlparse(str(data[k])).hostname
                    break
        if h and isinstance(h, str) and e.get("entry_id"):
            out[e["entry_id"]] = (h.strip(), e.get("domain"))
    return out


def entrees_appareil(d):
    """Intégrations (config entries) d'un appareil du registre : liste « config_entries » (HA ≤ 2026.11) ou
    « config_entry_id » / « primary_config_entry » (registre 3.4, HA 2026.12)."""
    e = {x for x in (d.get("config_entries") or []) if isinstance(x, str)}
    for k in ("config_entry_id", "primary_config_entry", "composite_primary_config_entry"):
        if isinstance(d.get(k), str):
            e.add(d[k])
    if isinstance(d.get("config_entries_subentries"), dict):
        e |= {x for x in d["config_entries_subentries"] if isinstance(x, str)}
    return e


def appareils_ha(cfg, etats, hotes=None, casts=None, cams=None):
    """Appareils connus de HA : nom, fabricant, modèle, vraies MAC, IP, point d'accès (BSSID) et signal s'ils les donnent.
    `hotes` = {entry_id: (ip, domaine)} (noms d'hôtes déjà résolus) ; `casts` = {uuid: ip} (Chromecast / Google Home, mDNS) ;
    `cams` = {caméra Frigate: ip} (0.12.8 : lue dans la config de Frigate ; sans elle, les caméras Frigate n'avaient que
    l'adresse du serveur Frigate et manquaient au diagnostic)."""
    if cfg is None:
        return []
    st = cfg / ".storage"
    devs = (_lire(st / "core.device_registry", {}).get("data") or {}).get("devices") or []
    ents = (_lire(st / "core.entity_registry", {}).get("data") or {}).get("entities") or []
    hotes = hotes if hotes is not None else hotes_entrees(cfg)
    par_id = {}
    for d in devs:
        if d.get("disabled_by"):
            continue
        par_id[d.get("id")] = {"nom": d.get("name_by_user") or d.get("name") or "?", "fabricant": d.get("manufacturer"),
                               "modele": d.get("model"), "macs": sorted({m for t, v in (d.get("connections") or [])
                                                                          if t == "mac" for m in [norm_mac(v)] if m}),
                               "ips": set(), "domaines": set(), "entrees": entrees_appareil(d), "bssid": None, "rssi": None, "lecteurs": []}
        for ident in d.get("identifiers") or []:
            if isinstance(ident, (list, tuple)) and len(ident) == 2 and ident[0] == "frigate":
                ip_cam = (cams or {}).get(str(ident[1]).split(":", 1)[-1])
                if ip_cam and IPV4_RE.match(ip_cam):
                    par_id[d.get("id")].update(cam_ip=ip_cam, entrees=set())     # pas l'adresse du serveur Frigate
                    par_id[d.get("id")]["ips"].add(ip_cam)
                    par_id[d.get("id")]["domaines"].add("frigate")
        uid = uuid_cast(d)
        if uid and (casts or {}).get(uid) and IPV4_RE.match(casts[uid]):
            par_id[d.get("id")]["ips"].add(casts[uid])
            par_id[d.get("id")]["domaines"].add("cast")
    for d in par_id.values():
        for eid in d["entrees"]:
            if eid in hotes:
                h, dom = hotes[eid]
                if IPV4_RE.match(h):
                    d["ips"].add(h)
                d["domaines"].add(dom)
    ent_dev = {e.get("entity_id"): e.get("device_id") for e in ents}
    ent_dom = {e.get("entity_id"): e.get("platform") for e in ents}
    for e, dev in ent_dev.items():
        if dev in par_id and ent_dom.get(e):
            par_id[dev]["domaines"].add(ent_dom[e])
        if dev in par_id and str(e).startswith("media_player."):
            par_id[dev]["lecteurs"].append(e)
    for s in etats:
        eid, val, a = s.get("entity_id", ""), str(s.get("state", "")), s.get("attributes") or {}
        d = par_id.get(ent_dev.get(eid))
        if d is None or eid.split(".")[0] in ("person", "device_tracker"):
            continue
        if IPV4_RE.match(val) and re.search(r"\bip|_ip|adresse_ip|ip_address", eid):
            d["ips"].add(val)
        elif norm_mac(val) and re.search(r"bssid|point_d_acces|access_point", eid):
            d["bssid"] = norm_mac(val)
        elif a.get("unit_of_measurement") == "dBm" and re.search(r"wifi|wi_fi|rssi|signal", eid):
            try:
                d["rssi"] = round(float(val))
            except ValueError:
                pass
    out = []
    for d in par_id.values():
        if d["ips"] or d["macs"]:
            d["ips"], d["domaines"], d["lecteurs"] = sorted(d["ips"]), sorted(x for x in d["domaines"] if x), sorted(d["lecteurs"])
            del d["entrees"]
            d.pop("cam_ip", None)
            out.append(d)
    return out


def garder_ips(ha, memo, t):
    """Appareil de HA dont l'adresse vient d'une entité devenue indisponible (21/12 : détecteur de la cuisine en MQTT, son
    capteur « Adresse IP » indisponible à chaque décrochage → sorti du diagnostic) : sa dernière adresse est gardée 24 h.
    `memo` = {nom|macs: [appareil, vu le]} (modifié)."""
    out = []
    for d in ha:
        k = d["nom"] + "|" + ",".join(d.get("macs") or [])
        if d.get("ips"):
            memo[k] = [dict(d), t]
        elif k in memo and t - memo[k][1] < VUS_S:
            d = dict(d, ips=memo[k][0].get("ips") or [], ip_gardee=True)
        out.append(d)
    presents = {d["nom"] + "|" + ",".join(d.get("macs") or []) for d in ha}
    for k, (d, vu) in list(memo.items()):
        if t - vu >= VUS_S:
            del memo[k]
        elif k not in presents:                    # disparu de la liste (ni adresse ni MAC) : gardé tel quel 24 h
            out.append(dict(d, ip_gardee=True))
    return out


def canal_zigbee(cfg):
    if cfg is None:
        return None
    try:
        import yaml
        z = yaml.safe_load((cfg / "zigbee2mqtt" / "configuration.yaml").read_text(encoding="utf-8")) or {}
        c = (z.get("advanced") or {}).get("channel")
        return int(c) if c else None
    except Exception:  # noqa: BLE001 — facultatif
        return None


# ───────────────────────── déduction : qui est la box, qui sont les répéteurs, qui passe par qui ─────────────────────────
def ssid_maison(points, mac_box, ssids_ha):
    """Nom du réseau de la maison : celui que donnent les appareils de HA (la box émet aussi un réseau invité / hotspot),
    sinon celui de la box (BSSID proche de sa MAC) le plus vu."""
    for s in ssids_ha:
        if s and any(p.get("ssid") == s for p in points):
            return s
    box = [p["ssid"] for p in points if mac_box and mac_proche(p.get("bssid"), mac_box) and p.get("ssid")]
    if box:
        return max(box, key=box.count)
    return ssids_ha[0] if ssids_ha else None


def est_maison(ssid, maison):
    if not ssid or not maison:
        return False
    return ssid == maison or any(ssid == maison + suf for suf in SUFFIXES_SSID)


def _avec_canal(p):
    c, b = canal(p.get("frequence"))
    return dict(p, canal=p.get("canal") or c, bande=p.get("bande") or b)


def est_tele(a):
    return bool(set(a.get("domaines") or []) & TELE_DOMAINES)


def est_eco(a):
    return bool(set(a.get("domaines") or []) & ECO_DOMAINES)


def est_esphome(a):
    """ESPHome : domaine esphome, ou puce Espressif qui annonce son point d'accès (le détecteur de la cuisine parle MQTT)."""
    return "esphome" in (a.get("domaines") or []) or ("espressif" in str(a.get("fabricant") or "").lower() and bool(a.get("bssid")))


NOM_MAC = re.compile(r"^(?:[0-9a-f]{2}[:-]?){5}[0-9a-f]{2}$", re.I)
NOM_IP = re.compile(r"^(?:ip-?)?\d{1,3}(?:[.-]\d{1,3}){3}$", re.I)


NOM_GENERIQUE = re.compile(r"^(?:wps |wireless |wi-?fi |wlan )?(?:access ?point|ap|router|routeur|repeater|range extender|extender)$", re.I)


def fab_court(f):
    """« BrosTrend Technology LLC » → « BrosTrend » (premier mot utile du fabricant)."""
    m = re.match(r"\s*([A-Za-z0-9][\w&+-]*)", f or "")
    return m.group(1) if m and m.group(1).lower() not in ("the", "shenzhen", "guangdong", "zhejiang", "unknown") else None


def nom_utile(n):
    """26/12 : la box nommait l'adaptateur eBUS par sa MAC (« 34-cd-b0-… ») : un tel nom ne dit rien, on prend la suite."""
    return bool(n) and not NOM_MAC.match(n) and not NOM_IP.match(n)


def oublier_courtes(stat, seuil_s):
    """Coupures de moins de `seuil_s` effacées (appareil en économie d'énergie : mesurées avant le 21/12 avec le seuil normal)."""
    stat["pannes"] = [p for p in stat.get("pannes") or [] if p[1] is None or p[1] - p[0] >= seuil_s]


def deduire(arp, passerelle, ha, choix, ssdp_info, dns, pages, points, fab, ssids_ha=(), absents=None, cidr=None):
    """Construit la liste des appareils et des points d'accès (fonction pure, testable).
    `absents` = {ip: vu le} : appareils absents du dernier balayage mais vus dans les 24 h.
    `cidr` : réseau de la maison ; un appareil de HA dont l'adresse y est mais qui n'a jamais répondu au balayage (sonnette
    sur batterie qui dort) est listé quand même, sans MAC."""
    choix = choix or {}
    absents = absents or {}
    choix_app, choix_bssid = choix.get("appareils") or {}, choix.get("bssid") or {}
    mac_box = arp.get(passerelle)
    par_mac = {}
    for ip, mac in arp.items():
        par_mac.setdefault(mac, []).append(ip)
    partagees = {m for m, ips in par_mac.items() if len(ips) >= 2 and m != mac_box}
    ha_par_ip = {ip: d for d in ha for ip in d["ips"]}
    ha_par_mac = {m: d for d in ha for m in d["macs"]}

    def ha_de(ip, mac):
        d = ha_par_ip.get(ip)
        if d is None and mac not in partagees:
            d = ha_par_mac.get(mac)
        return d

    def identite(ip, mac):
        u = ssdp_info.get(ip) or {}
        return " ".join(x for x in (u.get("friendlyName"), u.get("manufacturer"), u.get("modelName"), u.get("modelNumber"),
                                    dns.get(ip), pages.get(ip), fab.nom(mac)) if x)

    def cle_de(ip, mac, d):
        return (d["macs"][0] if d and d["macs"] else None) or (mac if mac not in partagees else f"ip:{ip}")

    def choix_de(cle, mac):
        return choix_app.get(cle) or (choix_app.get(mac) if mac not in partagees else None) or {}

    # derrière chaque MAC partagée : quelle adresse est le répéteur lui-même ?
    rep_ip = {}
    for m in partagees:
        ips = par_mac[m]
        voulu = [ip for ip in ips if choix_de(cle_de(ip, m, ha_de(ip, m)), m).get("role") == "repeteur"]
        if voulu:
            rep_ip[m] = voulu[0]
            continue
        meilleur, score_max = None, 1
        for ip in ips:
            d = ha_de(ip, m)
            if choix_de(cle_de(ip, m, d), m).get("role") in ("appareil", "ignorer", "box"):
                continue
            idt = identite(ip, m)
            s = (5 if d and m in d["macs"] else -10 if d else 0) + (3 if REPETEUR_MOT.search(idt) else 0) \
                + (2 if pages.get(ip) else 0) + (1 if FABRICANTS_RESEAU.search(idt) else 0) \
                - (4 if absents.get(ip) else 0)        # 21/12 : l'ancienne adresse d'un répéteur (absente) ne l'emporte pas
            if s > score_max:
                meilleur, score_max = ip, s
        if meilleur:
            rep_ip[m] = meilleur

    apps = []
    for ip, mac in sorted(arp.items(), key=lambda kv: tuple(int(x) for x in kv[0].split("."))):
        d = ha_de(ip, mac)
        u = ssdp_info.get(ip) or {}
        nom, source = None, None
        if d:
            nom, source = d["nom"], "HA"
        elif u.get("friendlyName") and NOM_GENERIQUE.match(u["friendlyName"].strip()) and fab_court(u.get("manufacturer") or fab.nom(mac)):
            # 0.12.14 : « WPS Access Point » (BrosTrend en point d'accès, 28/12) ne dit pas de quel appareil il s'agit
            nom, source = "Point d'accès " + fab_court(u.get("manufacturer") or fab.nom(mac)), "UPnP + fabricant"
        elif u.get("friendlyName"):
            nom, source = u["friendlyName"], "UPnP"
        elif dns.get(ip) and nom_utile(dns[ip].split(".")[0]):
            nom, source = dns[ip].split(".")[0], "DNS"
        elif pages.get(ip):
            nom, source = pages[ip], "page web"
        if not nom and (ip == passerelle or mac == mac_box):
            nom, source = "Box", "déduit"
        cle = cle_de(ip, mac, d)
        a = {"cle": cle, "ip": ip, "mac": mac, "mac_reelle": (d["macs"][0] if d and d["macs"] else None), "nom": nom or ip,
             "source_nom": source, "fabricant": (d or {}).get("fabricant") or u.get("manufacturer") or fab.nom(mac),
             "modele": (d or {}).get("modele") or " ".join(x for x in (u.get("modelName"), u.get("modelNumber")) if x) or pages.get(ip),
             "ha": bool(d), "domaines": (d or {}).get("domaines", []), "bssid": (d or {}).get("bssid"), "rssi": (d or {}).get("rssi"),
             "role_auto": "appareil", "raison_role": "", "via": None, "raison_via": "", "vu_le": absents.get(ip),
             "lecteurs": (d or {}).get("lecteurs", [])}
        if ip == passerelle or mac == mac_box:
            a["role_auto"], a["raison_role"] = "box", "passerelle vers internet"
        elif rep_ip.get(mac) == ip:
            a["role_auto"], a["raison_role"] = "repeteur", f"sa MAC est aussi celle de {len(par_mac[mac]) - 1} autre(s) appareil(s) : il les relaie"
        elif not d and mac not in partagees and REPETEUR_MOT.search(identite(ip, mac)):
            a["role_auto"], a["raison_role"] = "repeteur", "son nom ou son modèle est celui d'un répéteur / point d'accès"
        elif not d and FIXES_MOT.search(identite(ip, mac)):
            a["fixe"] = True                          # adaptateur eBUS : équipement de la maison, pas un appareil personnel
            a["raison_role"] = "équipement fixe reconnu à son nom (adaptateur eBUS)"
        c = choix_de(cle, mac)
        a["role"] = c.get("role") or a["role_auto"]
        a["role_vous"] = bool(c.get("role"))
        if c.get("nom"):
            a["nom"], a["source_nom"] = c["nom"], "vous"
        a["surveille"] = c["surveille"] if isinstance(c.get("surveille"), bool) else defaut_surveille(a)
        apps.append(a)

    try:
        lan = ipaddress.ip_network(cidr, strict=False) if cidr else None
    except ValueError:
        lan = None
    deja = {a["ip"] for a in apps} | {a["cle"] for a in apps}
    for d in ha if lan else []:
        if set(d.get("domaines") or []) & PRIVES:
            continue
        for ip in d["ips"]:
            cle = d["macs"][0] if d["macs"] else f"ip:{ip}"
            if ip in deja or cle in deja or ip == passerelle or ipaddress.ip_address(ip) not in lan:
                continue
            deja |= {ip, cle}
            c = choix_de(cle, None)
            a = {"cle": cle, "ip": ip, "mac": None, "mac_reelle": d["macs"][0] if d["macs"] else None, "nom": c.get("nom") or d["nom"],
                 "source_nom": "vous" if c.get("nom") else "HA", "fabricant": d.get("fabricant"), "modele": d.get("modele"), "ha": True,
                 "domaines": d.get("domaines", []), "bssid": d.get("bssid"), "rssi": d.get("rssi"), "role_auto": "appareil",
                 "raison_role": "", "via": None, "raison_via": "", "vu_le": None, "lecteurs": d.get("lecteurs", []), "absent": True}
            a["role"] = c.get("role") or "appareil"
            a["role_vous"] = bool(c.get("role"))
            a["surveille"] = c["surveille"] if isinstance(c.get("surveille"), bool) else defaut_surveille(a)
            apps.append(a)

    # MAC partagée dont le répéteur n'a pas été reconnu : point d'accès « déduit », à préciser par l'utilisateur
    for m in sorted(partagees - set(rep_ip)):
        c = choix_app.get(m) or next((v for v in choix_app.values() if v.get("mac") == m and v.get("role") == "repeteur"), {})
        apps.append({"cle": m, "ip": None, "mac": m, "mac_reelle": None, "nom": c.get("nom") or f"Répéteur ({fab.nom(m) or 'inconnu'})",
                     "source_nom": "vous" if c.get("nom") else "déduit", "fabricant": fab.nom(m), "modele": None, "ha": False,
                     "domaines": [], "bssid": None, "rssi": None, "role_auto": "repeteur", "role": "repeteur", "role_vous": False,
                     "raison_role": f"{len(par_mac[m])} appareils partagent sa MAC ; lequel est le répéteur lui-même ? (choisis-le)",
                     "via": None, "raison_via": "", "surveille": False, "virtuel": True})

    aps = [a for a in apps if a["role"] in ("box", "repeteur")]
    box = next((a for a in aps if a["role"] == "box"), None)
    maison = ssid_maison(points, mac_box, list(ssids_ha))

    def ap_exact(b):
        return next((a for a in aps if b and b in (a["mac"], a["mac_reelle"])), None)

    def ap_de_bssid(b):
        """Point d'accès (box / répéteur) qui émet ce BSSID : MAC IDENTIQUE (sûr), sinon choix de l'utilisateur, sinon MAC voisine.
        (19/12 : un choix fait à la main envoyait le BSSID du répéteur de la cuisine — sa propre MAC — vers celui de la buanderie.)"""
        x = ap_exact(b)
        if x:
            return x
        if b in choix_bssid and choix_bssid[b].get("ap"):
            x = next((a for a in aps if a["cle"] == choix_bssid[b]["ap"]), None)
            if x:
                return x
        return next((a for a in aps if mac_proche(b, a["mac"]) or (a["mac_reelle"] and mac_proche(b, a["mac_reelle"]))), None)

    aps_bssid = {}                    # BSSID → point d'accès ; aussi les autres réseaux d'un même appareil (invités, hotspot de la box)
    for p in points:
        x = ap_de_bssid(p["bssid"])
        if x or est_maison(p.get("ssid"), maison):
            aps_bssid[p["bssid"]] = (x or {}).get("cle")
    traducteurs = {a["mac"] for a in aps if a["role"] == "repeteur" and a["mac"] in partagees}
    non_traducteurs = [a for a in aps if a["role"] == "repeteur" and a["mac"] not in partagees]
    par_mac_rep = {a["mac"]: a for a in aps if a["role"] == "repeteur"}
    # 0.12.13 : Wi-Fi de la box COUPÉ (28/12 : BrosTrend en point d'accès câblé, box sans Wi-Fi) — la box n'émet plus le réseau
    # de la maison, un autre point d'accès oui, et un seul garde les MAC → les appareils qui gardent leur MAC passent par lui.
    emet = {aps_bssid.get(p["bssid"]) for p in points if est_maison(p.get("ssid"), maison)} - {None}
    seul_ap = non_traducteurs[0] if (box and emet and box["cle"] not in emet and len(non_traducteurs) == 1) else None
    for a in apps:
        if a["role"] == "box" or a.get("virtuel"):
            continue
        if a["role"] == "repeteur":
            if seul_ap and a["cle"] == seul_ap["cle"]:
                # 0.12.14 : la box n'émet plus le réseau de la maison et il est le seul à garder les MAC → il est relié à la
                # box par CÂBLE (28/12 : BrosTrend en point d'accès) ; pas de « saut Wi-Fi » à lui reprocher.
                a["via"], a["cable"] = (box or {}).get("cle"), True
                a["raison_via"] = "relié à la box par câble (Wi-Fi de la box coupé : c'est lui qui émet le réseau de la maison)"
            elif seul_ap:
                a["via"], a["raison_via"] = seul_ap["cle"], f"répète « {seul_ap['nom']} » (Wi-Fi de la box coupé)"
            else:
                a["via"], a["raison_via"] = (box or {}).get("cle"), "liaison du répéteur vers la box"
            continue
        b = a["bssid"]
        x = ap_de_bssid(b) if b else None
        if x:
            a["via"], a["raison_via"] = x["cle"], "point d'accès annoncé par l'appareil lui-même"
        elif b:
            a["via"], a["raison_via"] = f"bssid:{b}", "point d'accès annoncé par l'appareil, pas encore relié à la box ni à un répéteur"
        elif a.get("absent"):
            a["raison_via"] = "jamais vu au balayage (adresse connue de HA) : point d'accès inconnu"
        elif a["mac"] in par_mac_rep and (a["mac"] in partagees or (a["mac_reelle"] and a["mac_reelle"] != a["mac"])):
            a["via"], a["raison_via"] = par_mac_rep[a["mac"]]["cle"], "sa MAC est remplacée par celle du répéteur"
        elif a["mac_reelle"] and a["mac_reelle"] != a["mac"]:
            a["via"], a["raison_via"] = f"mac:{a['mac']}", "sa vraie MAC (connue de HA) est remplacée : il passe par un répéteur"
        elif seul_ap:
            a["via"], a["raison_via"] = seul_ap["cle"], (f"Wi-Fi de la box coupé : « {seul_ap['nom']} » est le seul point d'accès qui garde "
                                                         "les MAC (sauf appareil branché par câble sur la box)")
        elif traducteurs and not non_traducteurs:
            a["via"], a["raison_via"] = (box or {}).get("cle"), "garde sa propre MAC alors que les répéteurs la remplacent : box (Wi-Fi ou câble)"
        elif traducteurs:
            a["raison_via"] = "box, ou « " + " », « ".join(r["nom"] for r in non_traducteurs) + " » (qui ne remplace pas les MAC)"
        else:
            a["raison_via"] = "inconnu : les répéteurs ne remplacent pas les MAC ; l'appareil doit donner son point d'accès (BSSID)"
    noms = {a["cle"]: a["nom"] for a in apps}
    for a in apps:
        v = a.get("via")
        a["via_nom"] = noms.get(v) if v in noms else ("point d'accès inconnu" if (v or "").startswith(("mac:", "bssid:")) else None)
    points_acces = []
    for ap in aps:
        clients = [a["cle"] for a in apps if a["via"] == ap["cle"] and a["role"] not in ("box", "repeteur")]
        points_acces.append({"cle": ap["cle"], "nom": ap["nom"], "role": ap["role"], "ip": ap["ip"], "mac": ap["mac"], "modele": ap["modele"],
                             "cable": bool(ap.get("cable")), "via": ap.get("via"), "via_nom": ap.get("via_nom"),
                             "fabricant": ap["fabricant"], "traduit_mac": ap["mac"] in partagees, "virtuel": bool(ap.get("virtuel")),
                             "bssids": [dict(_avec_canal(p), autre_reseau=not est_maison(p.get("ssid"), maison))
                                        for p in points if aps_bssid.get(p["bssid"]) == ap["cle"]], "clients": clients})
    orphelins = [_avec_canal(p) for p in points if p["bssid"] in aps_bssid and not aps_bssid[p["bssid"]]]
    return {"appareils": apps, "points_acces": points_acces, "bssid_sans_appareil": orphelins, "ssid_maison": maison,
            "mac_box": mac_box, "traduction_mac": bool(partagees),
            "bssid_surs": sorted(p["bssid"] for p in points if ap_exact(p["bssid"]))}


def deplacements(avant, apres, arp_avant=None):
    """Box / répéteurs qui ont changé d'adresse IP (redémarrage, nouveau bail DHCP) → {ancienne clé: nouvelle clé}.
    Même MAC, ancienne clé « ip:… » disparue, une seule NOUVELLE adresse avec cette MAC (20/12 : le répéteur de la cuisine
    est passé de .157 à .129.40 puis revenu : l'ancienne adresse ne répondait plus → 2 fausses coupures de 54 min)."""
    nouv = {a["cle"]: a for a in apres}
    deja_ips = set(arp_avant or ()) | {a.get("ip") for a in avant if a.get("ip")}
    out = {}
    for a in avant:
        k = a.get("cle") or ""
        if a.get("role") not in ("box", "repeteur") or a.get("virtuel") or not k.startswith("ip:") or not a.get("mac"):
            continue
        n = nouv.get(k)
        if n is not None and n.get("role") == a["role"] and not n.get("vu_le"):
            continue                                   # toujours là, même rôle
        # 21/12 : le répéteur de la cuisine ALTERNE entre deux adresses (.157 ↔ .129.40) : la nouvelle était déjà connue.
        # Même MAC, même rôle, présent au dernier balayage, une seule adresse → c'est lui.
        meme = [b for b in apres if b.get("mac") == a["mac"] and b.get("cle") != k and b.get("role") == a["role"] and not b.get("vu_le")
                and not b.get("virtuel") and str(b.get("cle", "")).startswith("ip:")]
        if len(meme) == 1 and (n is not None or meme[0].get("ip") in deja_ips):
            out[k] = meme[0]["cle"]
            continue
        if n is not None:
            continue
        cand = [b for b in apres if b.get("mac") == a["mac"] and b.get("ip") and b["ip"] not in deja_ips and str(b.get("cle", "")).startswith("ip:")
                and not b.get("ha") and not set(b.get("domaines") or []) & PRIVES]
        if len(cand) == 1:
            out[k] = cand[0]["cle"]
    return out


def groupes_changements_ip(chg, apps=()):
    """0.12.11 : changements d'adresse du MÊME répéteur réunis (chaîne .157 → .158 → .129.40), nommés d'après le répéteur
    qui a aujourd'hui l'une de ces adresses (23/12 : deux conclusions, l'une nommée par une MAC tronquée).
    → [(nom, [changements])]."""
    groupes = []                                      # [(ensemble d'adresses, [changements])]
    for c in sorted(chg, key=lambda c: c[0]):
        g = next((g for g in groupes if c[2] in g[0] or c[3] in g[0]), None)
        if g is None:
            g = (set(), [])
            groupes.append(g)
        g[0].update((c[2], c[3]))
        g[1].append(c)
    noms_ip = {a.get("ip"): a.get("nom") for a in apps if a.get("role") in ("box", "repeteur") and a.get("ip")}
    out = []
    for ips, lst in groupes:
        nom = next((noms_ip[ip] for ip in [lst[-1][3]] + sorted(ips) if noms_ip.get(ip)), None) \
            or next((c[1] for c in reversed(lst) if not norm_mac(c[1]) and not MAC_TRONQUEE.match(str(c[1]))), None) or lst[-1][1]
        out.append((nom, lst))
    return out


MAC_TRONQUEE = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){2}:…#", re.I)


def bascules_cle(avant, apres):
    """0.12.10 : appareil (hors HA, pas personnel) passé de la box — sa vraie MAC est sa clé — à un répéteur qui remplace les
    MAC — clé « ip:… » — ou l'inverse : même adresse IP, ancienne clé disparue → {ancienne clé: nouvelle clé}.
    22/12 : l'adaptateur eBUS coupé en deux (« esp-ebus » sur la box, « esp-eBus Adapter » derrière le répéteur de la buanderie)."""
    def simple(a):
        return a.get("role") == "appareil" and not a.get("ha") and not prive(a) and not a.get("virtuel") and a.get("ip")
    cles_apres = {a["cle"] for a in apres}
    par_ip = {a["ip"]: a for a in avant if simple(a)}
    out = {}
    for a in apres:
        v = par_ip.get(a.get("ip"))
        if (v and simple(a) and v["cle"] != a["cle"] and v["cle"] not in cles_apres
                and str(v["cle"]).startswith("ip:") != str(a["cle"]).startswith("ip:")):
            out[v["cle"]] = a["cle"]
    return out


def fusion_stats(vieux, neuf):
    """Historique d'un appareil sous deux clés → un seul (coupures, temps de réponse, pertes par point d'accès)."""
    if not neuf:
        return vieux
    out = dict(neuf)
    for champ in ("pannes", "seaux", "par_ap"):
        out[champ] = sorted((vieux.get(champ) or []) + (neuf.get(champ) or []), key=lambda x: x[0])
    return out


def defaut_surveille(a):
    """Suivis par défaut : box, répéteurs, et les appareils fixes connus de HA (pas les téléphones : leur présence est privée)."""
    if a["role_auto"] in ("box", "repeteur"):
        return True
    dom = set(a.get("domaines") or [])
    if dom & PRIVES:
        return False
    if a.get("fixe"):
        return True
    return bool(a.get("ha")) and bool(dom & {"esphome", "mqtt", "tplink", "wiz", "cast", "samsungtv", "tapo_control", "shelly",
                                              "tuya", "ipp", "dlna_dmr", "sonos", "hue", "onvif", "reolink", "yeelight", "broadlink",
                                              "frigate", "generic"})   # 0.12.10 : caméras (22/12 : celle de l'entrée pas mesurée)


# ───────────────────────── statistiques et événements ─────────────────────────
def ajouter_mesure(stat, t, rtt, seuil=2):
    """Une mesure (rtt en ms, ou None = pas de réponse) dans les seaux de 10 min et le suivi des coupures.
    `seuil` : mesures perdues d'affilée qui font une coupure (2 ; ECO_SEUIL pour un appareil en économie d'énergie)."""
    seau = int(t // SEAU_S * SEAU_S)
    s = stat.setdefault("seaux", [])
    if not s or s[-1][0] != seau:
        s.append([seau, 0, 0, 0.0, 0.0])
    b = s[-1]
    b[1] += 1
    pannes = stat.setdefault("pannes", [])
    if rtt is not None:
        b[2] += 1
        b[3] = round(b[3] + rtt, 2)
        b[4] = max(b[4], rtt)
        if pannes and pannes[-1][1] is None:
            pannes[-1][1] = t
        stat["echecs"], stat["premier_echec"] = 0, None
    else:
        stat["echecs"] = stat.get("echecs", 0) + 1
        if stat["echecs"] == 1:
            stat["premier_echec"] = t
        if stat["echecs"] == seuil:                  # 2 mesures perdues d'affilée (≥ 15 s) = coupure
            pannes.append([stat["premier_echec"], None])
    stat["dernier"] = t
    stat["seaux"] = [x for x in s if x[0] >= t - GARDE_SEAUX_S]
    stat["pannes"] = [p for p in pannes if (p[1] or t) >= t - GARDE_S]


def appliquer_veille(stat, depuis, t):
    """Télé éteinte d'après HA : pas de mesure. Une coupure commencée moins de 3 min avant l'extinction (ou après) était
    l'extinction elle-même : effacée ; plus ancienne : close à l'extinction."""
    p = stat.get("pannes") or []
    if p and p[-1][1] is None:
        if depuis is None or p[-1][0] >= depuis - 180:
            p.pop()
        else:
            p[-1][1] = max(p[-1][0], depuis)
    stat["echecs"], stat["premier_echec"], stat["veille"], stat["dernier"] = 0, None, t, t


def compter_ap(stat, t, ap, rtt, nouvelle_coupure):
    """Par jour et par point d'accès : mesures, pertes, coupures (un appareil qui change de répéteur : où décroche-t-il ?)."""
    jour = int(t // 86400 * 86400)
    lst = stat.setdefault("par_ap", [])
    x = next((x for x in lst if x[0] == jour and x[1] == ap), None)
    if x is None:
        x = [jour, ap, 0, 0, 0]
        lst.append(x)
    x[2] += 1
    x[3] += rtt is None
    x[4] += bool(nouvelle_coupure)
    stat["par_ap"] = [x for x in lst if x[0] >= t - GARDE_S - 86400]


def taux_par_ap(mesures, noms, t, duree=GARDE_S, min_h=1.0):
    """{"appareils": {nom: {point d'accès: chiffres}}, "points": {point d'accès: chiffres de tous ses appareils}} sur 7 jours."""
    def chiffres(m, pe, co):
        h = m * PING_S / 3600
        return {"heures": round(h, 1), "pertes_pct": round(100 * pe / m, 1) if m else None, "coupures": co,
                "coupures_h": round(co / h, 2) if h else None}
    par_app, par_ap = {}, {}
    for cle, st in mesures.items():
        if st.get("type") != "appareil" or st.get("prive"):
            continue
        tot = {}
        for jour, ap, m, pe, co in st.get("par_ap") or []:
            if jour >= t - duree - 86400:
                x = tot.setdefault(ap, [0, 0, 0])
                x[0], x[1], x[2] = x[0] + m, x[1] + pe, x[2] + co
        for ap, (m, pe, co) in tot.items():
            nom_ap = noms.get(ap) or "point d'accès inconnu"
            if m * PING_S / 3600 >= min_h:
                par_app.setdefault(st.get("nom") or cle, {})[nom_ap] = chiffres(m, pe, co)
            y = par_ap.setdefault(nom_ap, [0, 0, 0])
            y[0], y[1], y[2] = y[0] + m, y[1] + pe, y[2] + co
    return {"appareils": par_app, "points": {k: chiffres(*v) for k, v in par_ap.items() if v[0] * PING_S / 3600 >= min_h}}


def fermer_pannes(mesures):
    """Au démarrage : une coupure restée ouverte s'arrête à la dernière mesure (l'add-on était arrêté, pas l'appareil)."""
    for st in mesures.values():
        p = st.get("pannes") or []
        if p and p[-1][1] is None:
            p[-1][1] = max(p[-1][0], st.get("dernier") or p[-1][0])
        st["echecs"], st["premier_echec"] = 0, None


def resume_stat(stat, t, duree=86400):
    s = [x for x in stat.get("seaux", []) if x[0] >= t - duree]
    env, rec = sum(x[1] for x in s), sum(x[2] for x in s)
    pannes = [p for p in stat.get("pannes", []) if (p[1] or t) >= t - duree]
    return {"mesures": env, "pertes_pct": round(100 * (env - rec) / env, 1) if env else None,
            "latence_ms": round(sum(x[3] for x in s) / rec, 1) if rec else None,
            "latence_max_ms": round(max((x[4] for x in s), default=0), 1) if rec else None,
            "coupures": len(pannes), "coupure_min": round(sum(((p[1] or t) - max(p[0], t - duree)) for p in pannes) / 60, 1),
            "en_panne": bool(stat.get("pannes")) and stat["pannes"][-1][1] is None}


def evenements(mesures, cibles, t, duree=GARDE_S):
    """Regroupe les coupures commencées ensemble et dit d'où elles viennent."""
    # 0.12.9 : clé de tri sans None — deux coupures commencées à la même mesure (même seconde), l'une finie et l'autre
    # encore en cours (caméra muette suivie depuis la 0.12.8), comparaient None et un nombre → TypeError, analyse et carte en panne.
    tout = sorted(((p[0], p[1], cle, len(p) > 2 and p[2] == "ip") for cle, st in mesures.items() for p in st.get("pannes", [])
                   if (p[1] or t) >= t - duree), key=lambda x: (x[0], math.inf if x[1] is None else x[1], x[2]))
    groupes = []
    for p in tout:
        if groupes and p[0] - groupes[-1][0][0] <= GROUPE_S:
            groupes[-1].append(p)
        else:
            groupes.append([p])
    out = []
    for g in groupes:
        cles = sorted({x[2] for x in g})
        info = [dict(cibles.get(c, {"nom": c, "type": "appareil", "via": None}), cle=c) for c in cles]
        types = {i["type"] for i in info}
        locaux = [i for i in info if i["type"] != "internet"]
        reps = [i for i in info if i["type"] == "repeteur"]
        apps = [i for i in info if i["type"] == "appareil"]
        vias = {i.get("via") for i in apps}
        via_seul = next(iter(vias)) if len(vias) == 1 else None
        type_via = (cibles.get(via_seul) or {}).get("type") if via_seul else None
        ap = None
        if "box" in types:
            nature, quoi = "box", "Box : coupure de la box elle-même (vue par câble)"
        elif not locaux:
            nature, quoi = "internet", "Internet seul (box joignable) : opérateur"
        elif len(reps) == 1 or (not reps and len(apps) >= 2 and via_seul and type_via != "box"):
            ap = reps[0]["nom"] if reps else ((cibles.get(via_seul) or {}).get("nom") or "point d'accès inconnu")
            nature, quoi = "repeteur", f"Point d'accès « {ap} » : il décroche avec ses appareils"
        elif len(apps) >= 2 and type_via == "box":
            nature, quoi = "wifi_box", "Wi-Fi de la box : ses appareils décrochent, la box répond par câble"
        elif len(locaux) >= 3:
            nature, quoi = "wifi", "Wi-Fi général : plusieurs points d'accès en même temps, box joignable"
        elif len(locaux) == 2:
            nature, quoi = "plusieurs", "Deux appareils en même temps (peut-être un hasard) : " + " et ".join(i["nom"] for i in locaux)
        else:
            nature, quoi = "seul", f"Appareil seul : {locaux[0]['nom']}"
        fins = [x[1] for x in g]
        fin = None if None in fins else max(fins)
        ip = sorted({(cibles.get(x[2]) or {}).get("nom") or x[2] for x in g if x[3]})
        if ip:
            quoi += " — " + ", ".join(ip) + " a ensuite répondu à une autre adresse IP (redémarré ?) : durée réelle inconnue, au plus celle-ci"
        out.append({"debut": g[0][0], "fin": fin, "nature": nature, "quoi": quoi, "ap": ap, "cles": cles, "changement_ip": bool(ip),
                    "appareils": [i["nom"] for i in (locaux if nature == "seul" else info)], "duree_s": round((fin or t) - g[0][0])})
    return out


def _local_h(t):
    return time.localtime(t).tm_hour


def encombrement(mesures, cibles, t, duree=GARDE_SEAUX_S):
    """Saturation du Wi-Fi vue par la latence (seaux de 10 min) :
    - liaison d'un répéteur vers la box : latence du répéteur lui-même (il ne dort jamais) ;
    - appareils d'un même point d'accès en retard EN MÊME TEMPS par rapport à leur propre habitude (un ESP qui économise
      l'énergie répond toujours lentement : seule compte sa latence inhabituelle).
    → {point d'accès: {...}}"""
    def moyennes(st):
        return {b[0]: b[3] / b[2] for b in st.get("seaux", []) if b[0] >= t - duree and b[2]}
    out = {}
    for cle, c in cibles.items():
        st = mesures.get(cle) or {}
        if c.get("type") != "repeteur" or not st:
            continue
        m = moyennes(st)
        if len(m) < 12:
            continue
        med = statistics.median(m.values())
        lents = {k: v for k, v in m.items() if v >= max(20.0, 3 * med)}
        par_h = {}
        for k, v in m.items():
            par_h.setdefault(_local_h(k), []).append(v)
        pire = max(par_h.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))
        out.setdefault(c["nom"], {})["liaison"] = {"latence_mediane_ms": round(med, 1), "seaux": len(m),
                                                   "part_lente_pct": round(100 * len(lents) / len(m), 1),
                                                   "pire_heure": pire[0], "pire_heure_ms": round(sum(pire[1]) / len(pire[1]), 1)}
    par_ap = {}
    for cle, c in cibles.items():
        if c.get("type") != "appareil" or c.get("prive") or not c.get("via"):
            continue
        m = moyennes(mesures.get(cle) or {})
        if len(m) < 12:
            continue
        med = statistics.median(m.values())
        ap = (cibles.get(c["via"]) or {}).get("nom") or c["via"]
        for k, v in m.items():
            x = par_ap.setdefault(ap, {}).setdefault(k, [0, 0])
            x[0] += 1
            x[1] += v >= max(3 * med, med + 50)
    for ap, seaux in par_ap.items():
        mesurables = {k: v for k, v in seaux.items() if v[0] >= 2}
        if len(mesurables) < 12:
            continue
        charges = sorted(k for k, v in mesurables.items() if v[1] >= 2 and v[1] >= 0.5 * v[0])
        heures = {}
        for k in charges:
            heures[_local_h(k)] = heures.get(_local_h(k), 0) + 1
        out.setdefault(ap, {})["appareils"] = {"seaux": len(mesurables), "part_chargee_pct": round(100 * len(charges) / len(mesurables), 1),
                                               "heures": sorted(heures.items(), key=lambda kv: -kv[1])[:3], "derniers": charges[-5:]}
    return out


SURVEY_RE = re.compile(r"frequency:\s*(\d+)\s*MHz(.*?)(?=frequency:|\Z)", re.S)


def lire_survey(texte):
    """Sortie de « iw dev wlan0 survey dump » → {fréquence: {bruit, actif_ms, occupe_ms, en_cours}}."""
    out = {}
    for m in SURVEY_RE.finditer(texte or ""):
        bloc = m.group(2)

        def val(motif):
            x = re.search(motif + r":\s*(-?\d+)", bloc)
            return int(x.group(1)) if x else None
        out[int(m.group(1))] = {"bruit": val("noise"), "actif_ms": val("channel active time"), "occupe_ms": val("channel busy time"),
                                "en_cours": "[in use]" in bloc}
    return out


def occupation(avant, apres):
    """Deux relevés successifs (compteurs cumulés) → {fréquence: % du temps où le canal était occupé, bruit}."""
    out = {}
    for f, b in apres.items():
        a = (avant or {}).get(f) or {}
        if b.get("actif_ms") is None or b.get("occupe_ms") is None:
            continue
        da, do = b["actif_ms"] - (a.get("actif_ms") or 0), b["occupe_ms"] - (a.get("occupe_ms") or 0)
        if da <= 0 or do < 0:                 # compteurs remis à zéro : relevé seul
            da, do = b["actif_ms"], b["occupe_ms"]
        if da > 0:
            c, bande = canal(f)
            out[str(f)] = {"canal": c, "bande": bande, "occupe_pct": round(100 * do / da, 1), "bruit": b.get("bruit"), "mesure_ms": da}
    return out


def survey(iface, executer=None):
    """Occupation des canaux mesurée par la puce Wi-Fi du Pi (si elle le permet) : (relevé, erreur)."""
    if not iface:
        return None, "pas de puce Wi-Fi"
    if executer is None and not shutil.which("iw"):
        return None, "outil iw absent"
    try:
        p = (executer or subprocess.run)(["iw", "dev", iface, "survey", "dump"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)[:120]
    r = lire_survey(p.stdout)
    if not r or all(x.get("actif_ms") is None for x in r.values()):
        return None, ((p.stderr or "").strip()[:120] or "la puce Wi-Fi du Pi ne donne pas l'occupation des canaux")
    return r, None


def resume_occupation(releves, t, duree=86400):
    """Relevés d'occupation → par canal : moyenne, maximum, pire heure, bruit (24 h)."""
    par = {}
    for ts, occ in releves:
        if ts < t - duree:
            continue
        for f, o in occ.items():
            x = par.setdefault(f, {"canal": o["canal"], "bande": o["bande"], "vals": [], "bruit": [], "heures": {}})
            x["vals"].append(o["occupe_pct"])
            if o.get("bruit") is not None:
                x["bruit"].append(o["bruit"])
            x["heures"].setdefault(_local_h(ts), []).append(o["occupe_pct"])
    out = []
    for f, x in sorted(par.items(), key=lambda kv: int(kv[0])):
        ph = max(x["heures"].items(), key=lambda kv: sum(kv[1]) / len(kv[1]))
        out.append({"frequence": int(f), "canal": x["canal"], "bande": x["bande"], "releves": len(x["vals"]),
                    "occupe_moy_pct": round(sum(x["vals"]) / len(x["vals"]), 1), "occupe_max_pct": max(x["vals"]),
                    "pire_heure": ph[0], "pire_heure_pct": round(sum(ph[1]) / len(ph[1]), 1),
                    "bruit_dbm": round(statistics.median(x["bruit"])) if x["bruit"] else None})
    return out


def meilleurs_canaux(voisins, zigbee):
    """Canaux 1 / 6 / 11 classés : peu de voisins forts et pas sur le Zigbee."""
    scores = []
    for c in (1, 6, 11):
        s = 0
        for v in voisins:
            if v.get("bande") == "2,4 GHz" and v.get("canal") and abs(v["canal"] - c) < 5:
                dbm = v.get("dbm") if v.get("dbm") is not None else -90
                s += 3 if dbm > -70 else 2 if dbm > -80 else 1
        if chevauche_zigbee(c, zigbee):
            s += 100
        scores.append((s, c))
    return [c for _, c in sorted(scores)]


def fr(v):
    """Nombre à la française (virgule), « ? » si inconnu."""
    if v is None:
        return "?"
    return (f"{v:g}" if isinstance(v, float) else str(v)).replace(".", ",")


def recommandations(an):
    """Conclusions en français, de la plus importante à la plus légère."""
    rec = []

    def dire(niveau, texte):
        if not any(r["texte"] == texte for r in rec):
            rec.append({"niveau": niveau, "texte": texte})

    w = an.get("wifi") or {}
    bilan = an.get("bilan_7j") or {}
    per = an.get("periode") or "en 7 jours"          # 0.12.14 : « depuis la remise à zéro du … » après un changement du réseau
    pa = an.get("points_acces") or []
    apps = an.get("appareils") or []
    reps = [p for p in pa if p["role"] == "repeteur"]
    box = next((p for p in pa if p["role"] == "box"), None)
    par_nom = {p["nom"]: p for p in pa}
    cables = [p for p in pa if p.get("cable")]
    cles_cable = {p.get("cle") for p in cables} - {None}

    def amont(p):
        """Ce que le répéteur répète : la box, ou le point d'accès câblé quand le Wi-Fi de la box est coupé (0.12.14)."""
        q = next((x for x in pa if p.get("via") and x.get("cle") == p.get("via")), None)
        return f"« {q['nom']} »" if q and q.get("role") != "box" else "la box"

    if w.get("erreur"):
        dire("info", "Canaux Wi-Fi inconnus : le Pi ne peut pas scanner (" + w["erreur"] + "). Active sa puce Wi-Fi "
             "(Paramètres → Système → Réseau → wlan0) — inutile de la connecter : elle sert seulement à écouter les réseaux.")
    if an.get("decouverte") and not reps:
        dire("important", "Aucun répéteur reconnu pour l'instant : dans la liste des appareils, donne le rôle « répéteur » "
             "à tes répéteurs. Je pourrai alors dire quels appareils passent par chacun.")
    for p in reps:
        if p.get("virtuel"):
            dire("important", f"« {p['nom']} » relaie {len(p.get('clients') or [])} appareil(s) (ils partagent sa MAC) mais je ne sais pas "
                 "lequel est le répéteur lui-même : choisis-le dans la liste (rôle « répéteur »).")
    if box and (box.get("stat") or {}).get("coupures"):
        dire("important", f"La box elle-même a décroché {box['stat']['coupures']} fois en 24 h alors que le Pi lui est relié par câble : "
             "c'est la box (redémarrage, surchauffe dans le placard, mise à jour de l'opérateur), pas le Wi-Fi.")
    if an.get("box_reconnexions"):
        r = an["box_reconnexions"]
        dire("conseil", f"La connexion internet de la box a redémarré {len(r)} fois (dernière : {_heure(r[-1])}).")
    if bilan.get("internet"):
        dire("conseil", f"Internet coupé {bilan['internet']} fois {per} alors que la box répondait : côté opérateur.")
    sat = an.get("saturation") or {}
    canaux_box = {b.get("canal") for p in pa for b in p.get("bssids") or [] if not b.get("autre_reseau")}
    for o in sat.get("occupation") or []:
        if o["releves"] < 4:
            continue
        chez_nous = " (canal de la maison)" if o["canal"] in canaux_box else ""
        if o["occupe_moy_pct"] >= 60 or o["pire_heure_pct"] >= 75:
            dire("important", f"Canal Wi-Fi {o['canal']}{chez_nous} saturé : occupé {fr(o['occupe_moy_pct'])} % du temps en moyenne, "
                 f"{fr(o['pire_heure_pct'])} % vers {o['pire_heure']} h (mesuré par la puce du Pi) : tout ralentit sur ce canal.")
        elif o["occupe_moy_pct"] >= 35:
            dire("conseil", f"Canal Wi-Fi {o['canal']}{chez_nous} chargé : occupé {fr(o['occupe_moy_pct'])} % du temps en moyenne "
                 f"(pire : {fr(o['pire_heure_pct'])} % vers {o['pire_heure']} h).")
        if o.get("bruit_dbm") is not None and o["bruit_dbm"] > -80 and o["canal"] in canaux_box:
            dire("conseil", f"Bruit radio élevé sur le canal {o['canal']} ({o['bruit_dbm']} dBm, normal : -90 à -95) : appareil qui brouille "
                 "près du Pi (micro-ondes, disque USB 3, babyphone…).")
    occ_maison = [o for o in sat.get("occupation") or [] if o["canal"] in canaux_box and o["releves"] >= 4]
    if occ_maison and all(o["occupe_moy_pct"] < 35 and o["pire_heure_pct"] < 75 for o in occ_maison):
        dire("info", "Canaux Wi-Fi de la maison peu occupés (" + ", ".join(f"canal {o['canal']} : {fr(o['occupe_moy_pct'])} % en moyenne"
                                                                         for o in occ_maison) + ") : pas de saturation de l'air.")
    for ap, x in (sat.get("latence") or {}).items():
        li, cl = x.get("liaison") or {}, x.get("appareils") or {}
        if li and li["part_lente_pct"] >= 10 and ap in par_nom:      # 0.12.14 : point d'accès disparu (remis à zéro) → rien
            q = par_nom[ap]
            if q.get("cable"):
                dire("conseil", f"« {ap} » (relié par câble) répond lentement {fr(li['part_lente_pct'])} % du temps (habituellement "
                     f"{fr(li['latence_mediane_ms'])} ms, la pire vers {li['pire_heure']} h : {fr(li['pire_heure_ms'])} ms) : il est très "
                     "chargé à ces heures-là (beaucoup d'appareils ou de streaming).")
            else:
                dire("conseil", f"Liaison « {ap} » ↔ {amont(q)} encombrée {fr(li['part_lente_pct'])} % du temps (latence du répéteur "
                     f"habituellement {fr(li['latence_mediane_ms'])} ms, la pire vers {li['pire_heure']} h : {fr(li['pire_heure_ms'])} ms) : "
                     f"beaucoup de trafic passe par lui, ou le signal vers {amont(q)} faiblit.")
        if cl and cl["part_chargee_pct"] >= 5:
            h = ", ".join(f"{k} h" for k, _ in cl["heures"])
            dire("conseil", f"Appareils de « {ap} » ralentis ensemble {fr(cl['part_chargee_pct'])} % du temps (surtout vers {h}) : son Wi-Fi "
                 "sature à ces heures-là (streaming, sauvegardes, caméras…).")
    if sat.get("latence") and not any((x.get("liaison") or {}).get("part_lente_pct", 0) >= 10 or (x.get("appareils") or {}).get("part_chargee_pct", 0) >= 5
                                      for x in sat["latence"].values()):
        dire("info", "Pas de saturation du Wi-Fi visible dans les temps de réponse : ni les répéteurs ni leurs appareils ne ralentissent ensemble.")
    chip = {}
    for nom, lst in groupes_changements_ip(an.get("changements_ip") or [], apps):
        chip[nom] = lst
    for nom, lst in chip.items():
        dire("conseil", f"« {nom} » a changé d'adresse IP {len(lst)} fois {per} (dernière : {_heure(lst[-1][0])}, {lst[-1][2]} → "
             f"{lst[-1][3]}) : il a sans doute redémarré (coupure de courant, surchauffe dans un placard, plantage) ; ses appareils "
             "décrochent alors 1 à 2 min. S'il recommence, vérifie qu'il ne chauffe pas et débranche-le 30 s.")
    faibles = set()
    for p in reps:
        st = p.get("stat") or {}
        n_cli = len(p.get("clients") or [])
        ev = (bilan.get("repeteurs") or {}).get(p["nom"], 0)
        if (st.get("pertes_pct") or 0) >= 1 or (st.get("coupures") or 0) >= 3 or ev >= 3:
            faibles.add(p["nom"])
            debut = (f"« {p['nom']} » est un maillon faible : {ev} coupure(s) avec ses appareils {per}, "
                     f"{fr(st.get('pertes_pct'))} % de pertes et {st.get('coupures', 0)} coupure(s) de lui-même ces dernières 24 h "
                     f"({n_cli} appareil(s) passent par lui).")
            if p.get("cable"):                      # 0.12.14 : relié par câble → pas de saut Wi-Fi à lui reprocher
                dire("important", debut + " Il est relié à la box par câble : ce n'est pas le Wi-Fi entre eux, mais lui-même "
                     "(alimentation, chauffe dans un placard, câble ou port de la box) : débranche-le 30 s, essaie un autre câble.")
            else:
                am = amont(p)
                dire("important", debut + f" Le relier à {am} par câble (mode « point d'accès ») ou le rapprocher de {am} "
                     f"(à mi-chemin, hors d'un placard) supprimerait le saut Wi-Fi fragile entre lui et {am}.")
        elif st.get("mesures"):
            dire("info", f"« {p['nom']} » : {fr(st.get('pertes_pct'))} % de pertes, {st.get('coupures', 0)} coupure(s) en 24 h, "
                 f"{n_cli} appareil(s) passent par lui.")
    taux = an.get("par_point_d_acces") or {}
    tp = taux.get("points") or {}
    for p in reps:                                  # répéteur qui répond bien mais perd ses appareils
        x, st = tp.get(p["nom"]), p.get("stat") or {}
        autres = [v for k, v in tp.items() if k != p["nom"] and v.get("heures", 0) >= 6]
        if not x or x["heures"] < 6 or not st.get("mesures") or (st.get("pertes_pct") or 0) >= 1 or p["nom"] in faibles:
            continue                                # 0.12.10 : déjà « maillon faible » → pas « répond sans faute » en même temps
        ref = min(autres, key=lambda v: v["pertes_pct"] or 0) if autres else None
        mauvais = (x["pertes_pct"] or 0) >= 2 or (x["coupures_h"] or 0) >= 1
        if mauvais and (ref is None or (x["pertes_pct"] or 0) >= 3 * max(ref["pertes_pct"] or 0, 0.3)):
            comp = f", contre {fr(ref['pertes_pct'])} % sur les autres points d'accès" if ref else ""
            dire("important", f"« {p['nom']} » répond lui-même sans faute mais perd ses appareils : {fr(x['pertes_pct'])} % de pertes chez "
                 f"eux ({fr(x['coupures_h'])} coupure(s) par heure){comp}, sur {fr(x['heures'])} h de mesures. Ce n'est pas sa liaison "
                 "vers la box : c'est sa gestion des appareils" + (" (répéteur qui remplace les MAC)" if p.get("traduit_mac") else "")
                 + ". Éloigne-lui ses appareils (point d'accès imposé dans le firmware des ESPHome) ou remplace-le.")
    for nom, par in sorted((taux.get("appareils") or {}).items()):   # appareil qui décroche plus sur un point d'accès
        ok_ = {k: v for k, v in par.items() if v["heures"] >= 2 and k != "point d'accès inconnu"}
        if len(ok_) < 2:
            continue
        pire, meilleur = max(ok_.items(), key=lambda kv: kv[1]["pertes_pct"] or 0), min(ok_.items(), key=lambda kv: kv[1]["pertes_pct"] or 0)
        if (pire[1]["pertes_pct"] or 0) >= 2 and (pire[1]["pertes_pct"] or 0) >= 3 * max(meilleur[1]["pertes_pct"] or 0, 0.3):
            # 0.12.10 : seul un ESPHome peut se voir IMPOSER un point d'accès (BSSID dans son firmware) ; une prise Tapo,
            # l'adaptateur eBUS, une télé… choisissent seuls (22/12 : « impose-lui » conseillé pour la hotte et l'adaptateur eBUS).
            moi = [a for a in apps if a.get("nom") == nom]
            if any(a.get("via_nom") == meilleur[0] for a in moi):
                continue                            # 0.12.11 : déjà sur le meilleur (23/12 : détecteur épinglé depuis le 19/12)
            # ESPHome : domaine esphome, ou puce Espressif qui annonce son point d'accès (le détecteur parle MQTT depuis le 07/12)
            esph = any(est_esphome(a) for a in moi)
            debut = (f"« {nom} » perd {fr(pire[1]['pertes_pct'])} % des mesures sur « {pire[0]} » ({fr(pire[1]['heures'])} h) contre "
                     f"{fr(meilleur[1]['pertes_pct'])} % sur « {meilleur[0]} » ({fr(meilleur[1]['heures'])} h)")
            dire("conseil", debut + (f" : impose-lui « {meilleur[0]} » (BSSID dans son firmware ESPHome, itinérance automatique coupée)."
                                     if esph else
                                     " : il choisit seul son point d'accès (pas réglable sur ce type d'appareil) ; le rapprocher de "
                                     f"« {meilleur[0]} », ou éloigner « {pire[0]} », l'y aidera."))
    for a in apps:
        if a.get("mesure") == "impossible":
            dire("info", f"« {a['nom']} » ne répond ni au ping ni en TCP alors qu'il est sur le réseau : il n'est pas mesuré "
                 "(ses « coupures » n'en étaient pas).")
        elif a.get("mesure") == "absent":
            dire("info", f"« {a['nom']} » : HA le connaît à l'adresse {a.get('ip')}, mais il n'y répond plus depuis au moins 1 h et "
                 "n'apparaît pas sur le réseau (éteint, ou nouvelle adresse que HA ignore).")
    ch = an.get("changements_canal") or []
    if bilan.get("wifi_box", 0) + bilan.get("wifi", 0) >= 3:
        dire("important", f"{bilan.get('wifi_box', 0) + bilan.get('wifi', 0)} coupures du Wi-Fi {per} avec la box joignable par câble"
             + (f" ; les points d'accès de la maison ont changé de canal {len(ch)} fois" if ch else "")
             + (f". « {cables[0]['nom']} » est déjà relié à la box par câble : vérifie qu'il garde un canal FIXE (pas « auto ») et "
                "20 MHz en 2,4 GHz (onglet Wi-Fi), et son alimentation." if cables else
                ". Le canal de la box ne se règle pas : la solution durable est de relier un répéteur à la box par câble, en mode point "
                "d'accès, et de couper le Wi-Fi de la box. On choisit alors le canal soi-même."))
    elif ch:
        dire("conseil", f"Les points d'accès de la maison ont changé de canal {len(ch)} fois {per} (dernier : {_heure(ch[-1][0])}) : "
             "à chaque changement, les appareils décrochent quelques secondes.")
    for nom, n in sorted((bilan.get("seuls") or {}).items(), key=lambda kv: -kv[1])[:4]:
        if n >= 5:
            dire("conseil", f"« {nom} » décroche souvent seul ({n} fois {per}) : le problème est près de lui (emplacement, antenne, "
                 "alimentation), pas le réseau entier.")
    cle_box = (box or {}).get("cle")
    for a in apps:
        if a["role"] != "appareil":
            continue
        if a.get("rssi") is not None and a["rssi"] < FAIBLE_DBM:
            dire("conseil", f"« {a['nom']} » reçoit un signal trop faible ({a['rssi']} dBm ; il faut mieux que {FAIBLE_DBM}) : le "
                 "rapprocher d'un point d'accès, ou un point d'accès de lui.")
        if est_tele(a):
            st = a.get("stat") or {}
            mesure = f" (latence moyenne {fr(st['latence_ms'])} ms, {fr(st.get('pertes_pct'))} % de pertes)" if st.get("latence_ms") is not None else ""
            if a.get("via") and a["via"] in cles_cable:
                dire("conseil", f"« {a['nom']} » passe par « {a.get('via_nom') or '?'} », relié à la box par câble{mesure} : pas de saut "
                     "Wi-Fi entre eux. Pour le streaming, un câble Ethernet direct vers la box reste le plus sûr.")
            elif a.get("via") and a["via"] != cle_box:
                dire("important", f"« {a['nom']} » passe par « {a.get('via_nom') or '?'} » et non par la box{mesure} : collée à la box, elle subit le "
                     "saut Wi-Fi du répéteur. Un câble Ethernet vers la box règle le problème ; à défaut, éteindre et rallumer la télé "
                     "pour qu'elle se reconnecte à la box.")
            elif a.get("via") == cle_box:
                dire("conseil", f"« {a['nom']} » est sur la box{mesure}. Si elle est en Wi-Fi, un câble Ethernet d'un mètre vers la box "
                     "est la solution la plus fiable pour le streaming : le Wi-Fi de la box partage l'antenne avec tous les appareils.")
            else:
                dire("conseil", f"« {a['nom']} » : point d'accès inconnu{mesure}. Un câble Ethernet vers la box, juste à côté, "
                     "supprime toute question de Wi-Fi pour elle.")
    if an.get("hors_reseau"):
        dire("conseil", f"{len(an['hors_reseau'])} appareil(s) de HA ont une adresse hors du réseau de la box ("
             + ", ".join(an["hors_reseau"][:5]) + ") : un répéteur en mode « routeur » ? Il doit être en mode « répéteur » ou « point d'accès ».")
    z = w.get("zigbee")
    for p in pa:
        for b in p.get("bssids") or []:
            if b.get("bande") == "2,4 GHz" and chevauche_zigbee(b.get("canal"), z):
                dire("conseil", f"« {p['nom']} » émet sur le canal Wi-Fi {b['canal']}, qui recouvre le canal Zigbee {z} : ils se gênent.")
    canaux_maison = {b.get("canal") for p in pa for b in p.get("bssids") or [] if b.get("bande") == "2,4 GHz" and b.get("canal")}
    for v in w.get("voisins") or []:
        if v.get("bande") == "2,4 GHz" and (v.get("plus_fort_dbm") or -100) >= -50 and any(abs(v["canal"] - c) <= 2 for c in canaux_maison):
            qui = ", ".join(v.get("fabricants") or []) or "inconnu"
            dire("conseil", f"Un réseau Wi-Fi capté très fort ({v['plus_fort_dbm']} dBm, fabricant : {qui}) émet sur le canal {v['canal']}, "
                 "celui de la maison : c'est sans doute un appareil de la maison (imprimante en « Wi-Fi Direct », caméra, prise…) qui "
                 "crée son propre réseau. S'il ne sert pas, désactive ce réseau dans les réglages de l'appareil : il occupe le même canal.")
    if w.get("meilleurs_canaux"):
        c = w["meilleurs_canaux"]
        genes = [str(k) for k in range(1, 14) if chevauche_zigbee(k, z)]
        zig = (f" ; le Zigbee (son canal {z}, numéroté à part du Wi-Fi) recouvre le canal Wi-Fi " + " et ".join(genes) + ", évité") if z and genes else ""
        bons = sorted(k for k in canaux_maison if k in c[:2] and not chevauche_zigbee(k, z))
        if bons and all(not chevauche_zigbee(k, z) for k in canaux_maison):
            # 0.12.13 : le réseau de la maison est déjà sur un des meilleurs canaux (28/12 : BrosTrend réglé sur 11) → le dire
            dire("info", f"Canal 2,4 GHz de la maison : {', '.join(map(str, bons))}, l'un des meilleurs ici (moins de voisins{zig}). "
                 "Largeur conseillée : 20 MHz en 2,4 GHz (40 MHz y gêne les voisins et le Zigbee, et les petits appareils comme les "
                 "ESP32 s'y accrochent moins bien), 80 MHz en 5 GHz.")
        else:
            dire("info", f"Pour un point d'accès que tu règles toi-même (répéteur relié par câble) : canal Wi-Fi {c[0]} en 2,4 GHz"
                 + (f", et {c[1]} pour le deuxième" if len(c) > 1 else "") + " (moins de voisins" + zig
                 + "), largeur 20 MHz (80 MHz en 5 GHz). Garde le MÊME nom de réseau et le MÊME mot de passe : les appareils se "
                 "reconnecteront seuls.")
    d = [x for x in an.get("debit") or [] if x.get("mbps") is not None]
    if d:
        der = d[-1]
        if der["mbps"] < 20:
            dire("important", f"Débit internet mesuré par câble sur le Pi : {fr(der['mbps'])} Mbit/s seulement ({_heure(der['t'])}) : la box ou "
                 "l'abonnement limite déjà, avant même le Wi-Fi.")
        else:
            dire("info", f"Débit internet par câble sur le Pi : {fr(der['mbps'])} Mbit/s ({_heure(der['t'])}). Si la télé rame au même moment, "
                 "c'est le Wi-Fi (ou la télé), pas internet.")
    elif an.get("debit"):
        dire("info", "Test de débit impossible (" + str(an["debit"][-1].get("erreur") or "?")[:120] + ").")
    ordre = {"important": 0, "conseil": 1, "info": 2}
    rec.sort(key=lambda r: ordre[r["niveau"]])
    cam = [{"niveau": n, "texte": t} for n, t in cameras.conclusions(an.get("cameras")) if not any(r["texte"] == t for r in rec)]
    return [r for r in cam if r["niveau"] == "important"] + rec + [r for r in cam if r["niveau"] != "important"]


# ───────────────────────── le service (fil de fond) ─────────────────────────
class Diagnostic:
    def __init__(self):
        self.verrou = threading.Lock()
        self.etat = _lire(DIR / "etat.json", {})
        self.mesures = _lire(DIR / "mesures.json", {})
        fermer_pannes(self.mesures)
        self.choix = _lire(DIR / "choix.json", {"appareils": {}, "bssid": {}})
        self.fab = Fabricants()
        self.sonde = Sonde()
        self.actif = False
        self.travail = None              # « analyse » / « débit » en cours
        self.journal = []
        self._fil = None
        self._prochain = {}
        self.debit_h = 6
        self.debit_option = 6
        self.veille = {}                 # {media_player: (état, depuis)} des télés suivies
        self.vivants = {}                # {ip: dernière réponse à nos mesures}
        self._veille_t = 0
        self._redecouverte = 0

    def noter(self, msg):
        self.journal = ([f"{time.strftime('%d/%m %H:%M:%S')} {msg}"] + self.journal)[:40]

    def demarrer(self, debit_heures=6):
        if self._fil and self._fil.is_alive():
            return
        now = time.time()
        self.debit_option = int(debit_heures or 0)
        self.debit_h = self.debit_heures()
        self.actif = True
        self._prochain = {"decouverte": now + 20, "scan": now + 60, "sauve": now + SAUVE_S, "debit": self.prochain_debit(now)}
        self._fil = threading.Thread(target=self._boucle, name="reseau", daemon=True)
        self._fil.start()
        self.noter("Diagnostic réseau démarré (mesure : " + self.sonde.methode + ").")

    def _boucle(self):
        while self.actif:
            t0 = time.time()
            try:
                if t0 >= self._prochain["decouverte"] and not self.travail:
                    self._prochain["decouverte"] = t0 + DECOUVERTE_S
                    self._travail("analyse", self.decouvrir)
                if t0 >= self._prochain["scan"]:
                    self._prochain["scan"] = t0 + SCAN_S
                    self.scanner()
                if self.debit_h and self._prochain["debit"] and t0 >= self._prochain["debit"] and not self.travail:
                    self._prochain["debit"] = t0 + self.debit_h * 3600
                    self._travail("débit", self.mesurer_debit)
                self.mesurer()
                if t0 >= self._prochain["sauve"]:
                    self._prochain["sauve"] = t0 + SAUVE_S
                    self.sauver()
            except Exception as e:  # noqa: BLE001 — le fil ne doit jamais mourir
                self.noter(f"⚠️ {type(e).__name__}: {e}")
            time.sleep(max(1.0, PING_S - (time.time() - t0)))

    def _travail(self, nom, fn):
        self.travail = nom
        try:
            fn()
        finally:
            self.travail = None

    def sauver(self):
        with self.verrou:
            _ecrire(DIR / "etat.json", self.etat)
            _ecrire(DIR / "mesures.json", self.mesures)

    # — 0.12.14 : remise à zéro après un changement du réseau (28/12 : point d'accès câblé, Wi-Fi de la box coupé) —
    # Effacé : mesures (pertes, latences, coupures, pertes par point d'accès), changements de canal / d'adresse / de point
    # d'accès, reconnexions de la box, occupation des canaux, appareils vus seulement dans les 24 h (répéteur « fantôme »),
    # appareils classés « ne se laisse pas mesurer ». Gardé : choix de l'utilisateur (noms, rôles, carte), tests de débit
    # (la ligne n'a pas changé), MAC des caméras, adresses des appareils de HA.
    HISTORIQUE = ("vus", "absents", "methodes", "changements_canal", "changements_ap", "changements_ip", "box_reconnexions",
                  "occupation", "survey_brut", "survey_t", "survey_erreur")

    def remettre_a_zero(self):
        with self.verrou:
            for k in self.HISTORIQUE:
                self.etat.pop(k, None)
            self.etat["arp_avant"] = sorted(self.etat.get("arp") or {})
            self.mesures = {}
            self.vivants = {}
            self.veille = {}
        self.sauver()
        if self._prochain:
            self._prochain["decouverte"] = time.time()     # nouvelle analyse tout de suite : le répéteur fantôme disparaît
        self.noter("🧹 Remise à zéro : historique des coupures, canaux et adresses effacé (réglages gardés).")

    def _sel(self):
        f = DIR / "sel"
        try:
            s = f.read_text().strip()
            if s:
                return s
        except OSError:
            pass
        s = secrets.token_hex(16)
        DIR.mkdir(parents=True, exist_ok=True)
        f.write_text(s)
        return s

    # — découverte complète (toutes les heures, ou sur demande) —
    def decouvrir(self):
        if not self.fab.a_jour():
            try:
                self.noter(f"Liste des fabricants mise à jour ({self.fab.telecharger()}).")
            except (OSError, ValueError) as e:
                self.noter(f"Liste des fabricants non téléchargée ({e}).")
        net = reseau_local()
        brut = balayer(net["cidr"], net["iface"], dict(self.vivants)) if net.get("cidr") else table_arp()
        with self.verrou:
            arp, vus, absents = fusion_vus(self.etat.get("vus"), brut, time.time())
        info_ssdp = ssdp()
        dns = noms_dns(list(arp))
        cfg = config_ha()
        etats = etats_ha()
        hotes = hotes_entrees(cfg)
        a_resoudre = {h for h, _ in hotes.values() if not IPV4_RE.match(h)}
        ha_ips = resoudre(a_resoudre) if a_resoudre else {}
        try:
            frig = cameras.lire_frigate(cfg, supervisor=_supervisor)
            frig["cameras"] = cameras.resoudre_hotes(frig["cameras"], resoudre)
            with self.verrou:
                memo = self.etat.get("cameras_memo")
            cam_res, memo = cameras.analyser(frig, brut, memo, time.time(), moi=net.get("ip"), fab=self.fab.nom, parallele=_en_parallele)
        except Exception as e:  # noqa: BLE001 — facultatif
            cam_res, memo = {"frigate": f"erreur ({type(e).__name__})", "cameras": [], "rtsp_inconnues": []}, None
        cam_ips = cameras.ips_par_camera(cam_res)
        ha = appareils_ha(cfg, etats, {k: (ha_ips.get(h, h), dom) for k, (h, dom) in hotes.items()}, cams=cam_ips)
        ssids_ha = sorted({str(s.get("state")) for s in etats if s.get("entity_id", "").startswith("sensor.")
                           and re.search(r"ssid|wifi_connection", s.get("entity_id", ""))
                           and str(s.get("state")) not in ("unknown", "unavailable", "", "<not connected>")})
        vals = list(arp.values())
        candidats = [ip for ip, mac in arp.items() if ip != net.get("passerelle") and
                     (vals.count(mac) >= 2 or mac_locale(mac) or FABRICANTS_RESEAU.search(self.fab.nom(mac) or "")
                      or REPETEUR_MOT.search(dns.get(ip, "")))]
        pages = _en_parallele(page_web, candidats[:40], 8.0)
        box_igd = igd_etat(info_ssdp[net["passerelle"]].get("services")) if net.get("passerelle") in info_ssdp else None
        now = time.time()
        with self.verrou:
            ancien = self.etat.get("box_internet")
            if box_igd and ancien and box_igd.get("depuis_s") is not None and ancien.get("depuis_s") is not None:
                attendu = ancien["depuis_s"] + (now - ancien.get("t", now))
                if box_igd["depuis_s"] < attendu - 120:
                    self.etat["box_reconnexions"] = (self.etat.get("box_reconnexions", []) + [now - box_igd["depuis_s"]])[-30:]
            if box_igd:
                self.etat["box_internet"] = dict(box_igd, t=now)
            self.etat.update(cameras=cam_res, cameras_ips=cam_ips)
            if memo is not None:
                self.etat["cameras_memo"] = memo          # MAC des caméras : gardées sur le Pi (etat.json), jamais exportées
            self.etat.update(reseau=net, arp=arp, vus=vus, absents=absents, dns=dns, pages=pages, ha=ha, ha_ips=ha_ips, ssids_ha=ssids_ha,
                             zigbee=canal_zigbee(cfg), decouverte=now,
                             ssdp={ip: dict({k: v for k, v in d.items() if k != "services"}, wan=any("WAN" in s["type"] for s in d["services"]))
                                   for ip, d in info_ssdp.items()})
            self._deduire()
        self.noter(f"Réseau analysé : {len(brut)} appareil(s)" + (f" (+ {len(absents)} vu(s) dans les 24 h)" if absents else "")
                   + f", {len(info_ssdp)} annonce(s) UPnP, {len(ha)} appareil(s) connus de HA.")
        self.regler_mesures(set(arp))

    def regler_mesures(self, presents, choisir=None):
        """Appareils suivis qui ne répondent (presque) pas au ping alors qu'ils sont sur le réseau (sonnette, caméra…) :
        mesurés par connexion TCP, sinon plus mesurés — leurs « coupures » n'en étaient pas. Ping ré-essayé chaque semaine.
        `presents` = adresses vues dans les 24 h ; « plus mesuré » seulement s'il a répondu à QUELQUES pings (pertes < 100 %) :
        un appareil vraiment éteint reste mesuré."""
        choisir = choisir or choisir_port
        now = time.time()
        with self.verrou:
            cib = self.cibles(tous=True)
            meth = dict(self.etat.get("methodes") or {})
            stats = {k: resume_stat(self.mesures.get(k, {}), now, 6 * 3600) for k in cib}
        chg = {}
        for cle, c in cib.items():
            if c["type"] != "appareil":
                continue
            m, r = meth.get(cle), stats[cle]
            pertes, n = r.get("pertes_pct") or 0, r.get("mesures") or 0
            # 0.12.12 : un ESPHome répond toujours au ping quand il est connecté. Le 26/12, le badge (signal −82 à −93 dBm,
            # déconnecté des heures) était classé « ne se laisse pas mesurer » et ses vraies coupures disparaissaient.
            if c.get("esphome") and m and m.get("methode") in ("aucune", "tcp"):
                chg[cle] = None
                continue
            if m:
                if m.get("methode") == "absent" and not c.get("absent"):
                    chg[cle] = None                     # vu au balayage : de nouveau mesuré
                elif now - m.get("t", now) > (86400 if m.get("methode") == "aucune" else 7 * 86400):
                    # 0.12.13 : « ne se laisse pas mesurer » ré-essayé chaque JOUR (28/12 : la hotte classée ainsi pendant la bascule
                    # du BrosTrend en point d'accès, alors qu'elle répond au ping)
                    perte = self.sonde.rafale(c["ip"])
                    chg[cle] = None if perte is not None and perte <= 20 else dict(m, t=now)
                elif m.get("methode") == "tcp" and n >= 40 and pertes >= 90 and c["ip"] in presents:
                    chg[cle] = {"methode": "aucune", "t": now}
                continue
            if c.get("absent") and n >= 240 and pertes >= 100:      # 1 h sans aucune réponse, jamais vu : adresse périmée
                chg[cle] = {"methode": "absent", "t": now}
                continue
            if n < 40 or pertes < MUET_PCT or (c["ip"] not in presents and not c.get("absent")) or c.get("esphome"):
                continue
            port = choisir(c["ip"])
            if port:
                chg[cle] = {"methode": "tcp", "port": port, "t": now}
            elif 90 <= pertes < 100:               # répond parfois : il est là, mais ne se laisse pas mesurer
                chg[cle] = {"methode": "aucune", "t": now}
        if not chg:
            return chg
        with self.verrou:
            meth = dict(self.etat.get("methodes") or {})
            for cle, m in chg.items():
                avant = (meth.get(cle) or {}).get("methode")
                if m is None:
                    meth.pop(cle, None)
                    self.noter(f"{cib[cle]['nom']} répond de nouveau : mesuré au ping.")
                    continue
                meth[cle] = m
                if m["methode"] != avant:
                    self.mesures.pop(cle, None)        # ses anciennes « coupures » étaient fausses
                    self.noter(f"{cib[cle]['nom']} : " + {"tcp": f"ne répond pas au ping, mesuré en TCP (port {m.get('port')}).",
                                                            "aucune": "ne répond ni au ping ni en TCP, plus mesuré.",
                                                            "absent": "absent depuis 1 h (adresse connue de HA), plus mesuré."}[m["methode"]])
            self.etat["methodes"] = meth
        return chg

    def _deduire(self):
        e = self.etat
        net = e.get("reseau") or {}
        arp = e.get("arp") or {}
        retenu = False
        for k, v in (self.choix.get("appareils") or {}).items():     # répéteur choisi par son adresse : retenir aussi sa MAC
            if k.startswith("ip:") and v.get("role") == "repeteur" and arp.get(k[3:]) and v.get("mac") != arp[k[3:]]:
                v["mac"], retenu = arp[k[3:]], True
        if retenu:
            _ecrire(DIR / "choix.json", self.choix, indent=1)
        def calcul():
            return deduire(e.get("arp") or {}, net.get("passerelle"), e.get("ha") or [], self.choix, e.get("ssdp") or {}, e.get("dns") or {},
                           e.get("pages") or {}, (e.get("wifi") or {}).get("points") or [], self.fab, e.get("ssids_ha") or [],
                           e.get("absents") or {}, net.get("cidr"))
        res = calcul()
        anciens = (e.get("deduit") or {}).get("appareils", [])
        depl = deplacements(anciens, res["appareils"], e.get("arp_avant"))
        if depl:
            t = time.time()
            ch = self.choix.setdefault("appareils", {})
            migre = False
            for k, k2 in depl.items():
                a = next((x for x in anciens if x["cle"] == k), {})
                nom = a.get("nom") or k
                if norm_mac(nom) or nom.startswith("ip:"):          # nom de secours (MAC / adresse) : celui du changement précédent
                    nom = next((c[1] for c in reversed(e.get("changements_ip", [])) if c[3] == k[3:] and not norm_mac(c[1])),
                               None) or ("répéteur " + (a.get("fabricant") or "") if a.get("role") == "repeteur" else "box").strip()
                e.setdefault("changements_ip", []).append([t, nom, k[3:], k2[3:]])
                for champ in ("ssdp", "pages", "dns"):              # 0.12.10 : son nom UPnP / sa page / son nom DNS le suivent
                    m = e.get(champ)
                    if isinstance(m, dict) and k[3:] in m and k2[3:] not in m:
                        m[k2[3:]] = m.pop(k[3:])
                if k in ch and k2 not in ch:                       # nom / rôle choisis : suivent le répéteur
                    ch[k2] = ch.pop(k)
                    migre = True
                st = self.mesures.pop(k, None)
                if st is not None:                                 # historique gardé ; la « coupure » en cours = changement d'adresse
                    p = st.get("pannes") or []
                    if p and p[-1][1] is None:
                        p[-1][1] = t
                        p[-1].append("ip")
                    st["echecs"], st["premier_echec"] = 0, None
                    self.mesures[k2] = st
            for st in self.mesures.values():                       # pertes par point d'accès : nouvelle clé
                for x in st.get("par_ap") or []:
                    x[1] = depl.get(x[1], x[1])
                if st.get("via") in depl:                          # 0.12.10 : sinon « appareils de ip:… » dans la saturation
                    st["via"] = depl[st["via"]]
            if migre:
                _ecrire(DIR / "choix.json", self.choix, indent=1)
                res = calcul()
            self.noter("Adresse IP changée : " + ", ".join(f"{k[3:]} → {v[3:]}" for k, v in depl.items()) + " (redémarrage ?)")
        e["changements_ip"] = [c for c in e.get("changements_ip", []) if c[0] > time.time() - GARDE_S][-30:]
        bas = bascules_cle(anciens, res["appareils"])
        if bas:                                       # appareil passé box ↔ répéteur : son historique et son nom le suivent
            ch = self.choix.setdefault("appareils", {})
            migre = False
            for k, k2 in bas.items():
                if k in ch and k2 not in ch:
                    ch[k2] = ch.pop(k)
                    migre = True
                st = self.mesures.pop(k, None)
                if st is not None:
                    p = st.get("pannes") or []
                    if p and p[-1][1] is None:
                        p[-1][1] = st.get("dernier") or time.time()
                    self.mesures[k2] = fusion_stats(st, self.mesures.get(k2))
            if migre:
                _ecrire(DIR / "choix.json", self.choix, indent=1)
                res = calcul()
            self.noter("Appareil passé de la box à un répéteur (ou l'inverse), historique gardé : "
                       + ", ".join(next((a["nom"] for a in res["appareils"] if a["cle"] == k2), k2) for k2 in bas.values()))
        avant = {a["cle"]: a.get("via") for a in anciens}
        for a in res["appareils"]:                    # appareil passé de la box à un répéteur (ou l'inverse) — pas les téléphones
            if not prive(a) and avant.get(a["cle"]) and a.get("via") and avant[a["cle"]] != a["via"] and depl.get(avant[a["cle"]]) != a["via"]:
                e.setdefault("changements_ap", []).append([time.time(), a["nom"], avant[a["cle"]], a["via"]])
        e["changements_ap"] = [c for c in e.get("changements_ap", []) if c[0] > time.time() - GARDE_S][-60:]
        e["arp_avant"] = sorted(e.get("arp") or {})
        e["deduit"] = res

    # — scan Wi-Fi et données de HA (toutes les 15 min) —
    def scanner(self):
        net = self.etat.get("reseau") or reseau_local()
        iface = net.get("wifi_iface")
        w = {"t": time.time(), "points": [], "erreur": None}
        if not iface:
            w["erreur"] = "le Supervisor ne signale aucune puce Wi-Fi" if os.environ.get("SUPERVISOR_TOKEN") else "hors de Home Assistant"
        else:
            r = _supervisor(f"http://supervisor/network/interface/{iface}/accesspoints", timeout=40)
            if r and r["status"] == 200:
                for p in ((r["json"] or {}).get("data") or {}).get("accesspoints") or []:
                    b = norm_mac(p.get("mac"))
                    if b:
                        c, bande = canal(p.get("frequency"))
                        w["points"].append({"bssid": b, "ssid": str(p.get("ssid") or "")[:64], "frequence": p.get("frequency"),
                                            "canal": c, "bande": bande, "dbm": force_vers_dbm(p.get("signal")), "force": p.get("signal")})
                if not w["points"]:
                    w["erreur"] = "aucun réseau capté (puce Wi-Fi désactivée ?)"
            else:
                w["erreur"] = str(((r or {}).get("json") or {}).get("message") or f"réponse {(r or {}).get('status')}")[:120]
        brut, err_s = (None, "désactivé") if self.etat.get("survey_impossible", 0) > time.time() else survey(iface)
        cfg = config_ha()
        etats = etats_ha()
        casts = {}
        if cfg:
            try:
                casts = casts_mdns(iface_ip=net.get("ip"))
            except OSError as e:
                self.noter(f"mDNS (Chromecast / Google Home) impossible : {e}")
        with self.verrou:
            self.etat["casts"] = dict(self.etat.get("casts") or {}, **casts)
            if brut:
                occ = occupation(self.etat.get("survey_brut"), brut)
                self.etat["survey_brut"] = brut
                if occ and self.etat.get("survey_t"):
                    self.etat.setdefault("occupation", []).append([w["t"], occ])
                self.etat["survey_t"] = w["t"]
                self.etat["survey_erreur"] = None
            else:
                self.etat["survey_erreur"] = err_s
                if err_s != "désactivé":
                    self.etat["survey_impossible"] = time.time() + 86400        # ré-essayé chaque jour
            self.etat["occupation"] = [o for o in self.etat.get("occupation", []) if o[0] > time.time() - GARDE_SEAUX_S]
            maison = (self.etat.get("deduit") or {}).get("ssid_maison")
            ancien = {p["bssid"]: p.get("canal") for p in (self.etat.get("wifi") or {}).get("points", [])}
            if w["points"]:
                for p in w["points"]:
                    if est_maison(p["ssid"], maison) and ancien.get(p["bssid"]) and p["canal"] and ancien[p["bssid"]] != p["canal"]:
                        self.etat.setdefault("changements_canal", []).append([w["t"], p["bssid"], ancien[p["bssid"]], p["canal"]])
                self.etat["wifi"] = w
            else:                                      # garder le dernier scan réussi, signaler l'erreur
                self.etat["wifi"] = dict(self.etat.get("wifi") or {}, erreur=w["erreur"], t_erreur=w["t"])
            self.etat["changements_canal"] = [c for c in self.etat.get("changements_canal", []) if c[0] > time.time() - GARDE_S]
            if etats and cfg:
                ips = self.etat.get("ha_ips") or {}
                hotes = {k: (ips.get(h, h), dom) for k, (h, dom) in hotes_entrees(cfg).items()}
                ha_l = appareils_ha(cfg, etats, hotes, self.etat.get("casts"), self.etat.get("cameras_ips")) or self.etat.get("ha") or []
                self.etat["ha"] = garder_ips(ha_l, self.etat.setdefault("ha_vus", {}), time.time())
            if self.etat.get("arp"):
                self._deduire()

    # — mesure continue —
    def cibles(self, tous=False):
        """Appareils mesurés ; `tous` : y compris ceux qui ne se laissent pas mesurer (pour les ré-essayer)."""
        out = {}
        meth = self.etat.get("methodes") or {}
        for a in (self.etat.get("deduit") or {}).get("appareils", []):
            if a.get("ip") and a.get("surveille") and a["role"] != "ignorer":
                m = meth.get(a["cle"]) or {}
                if m.get("methode") in ("aucune", "absent") and not tous:
                    continue
                out[a["cle"]] = {"ip": a["ip"], "nom": a["nom"], "type": a["role"] if a["role"] in ("box", "repeteur") else "appareil",
                                 "via": a.get("via"), "port": m.get("port") if m.get("methode") == "tcp" else None,
                                 "veille": (a.get("lecteurs") or []) if est_tele(a) else [], "prive": prive(a), "absent": bool(a.get("absent")),
                                 "eco": est_eco(a), "esphome": est_esphome(a)}
        out["internet"] = {"ip": INTERNET, "nom": "Internet (1.1.1.1)", "type": "internet", "via": None}
        return out

    def mesurer(self):
        with self.verrou:
            cib = self.cibles()
        t = time.time()
        lecteurs = {e for c in cib.values() for e in c.get("veille") or []}
        if lecteurs and t - self._veille_t >= 60:          # télés : éteintes d'après HA ? (une fois par minute)
            self._veille_t = t
            self.veille = etats_lecteurs(lecteurs)
        eteints = {}
        for cle, c in cib.items():
            ls = [self.veille.get(e) for e in c.get("veille") or []]
            if ls and all(x and x[0] in VEILLE for x in ls):
                eteints[cle] = min((x[1] for x in ls if x[1]), default=None)
        a_mesurer = [c for k, c in cib.items() if k not in eteints]
        res = self.sonde.mesurer([c["ip"] for c in a_mesurer], tcp={c["ip"]: c["port"] for c in a_mesurer if c.get("port")})
        t = time.time()
        with self.verrou:
            for cle, c in cib.items():
                st = self.mesures.setdefault(cle, {})
                if c.get("veille") and not st.get("v2"):   # 0.10.1 : les « coupures » d'une télé en veille, mesurées avant, effacées
                    st.clear()
                    st["v2"] = True
                if c.get("eco") and not st.get("eco"):     # 0.12.5 : ampoule WiZ, les micro-« coupures » d'avant effacées
                    oublier_courtes(st, ECO_SEUIL * PING_S)
                    st["eco"] = True
                st.update(nom=c["nom"], type=c["type"], via=c["via"], prive=c.get("prive", False))
                if cle in eteints:
                    appliquer_veille(st, eteints[cle], t)
                    continue
                st.pop("veille", None)
                rtt = res.get(c["ip"])
                if rtt is not None:
                    self.vivants[c["ip"]] = t
                seuil = ECO_SEUIL if c.get("eco") else 2
                ajouter_mesure(st, t, rtt, seuil)
                if c["type"] == "appareil" and c.get("via") and not c.get("prive"):
                    compter_ap(st, t, c["via"], rtt, rtt is None and st.get("echecs") == seuil)
            if any(c["type"] in ("box", "repeteur") and (self.mesures.get(k) or {}).get("echecs", 0) * PING_S >= REDECOUVERTE_APRES_S
                   for k, c in cib.items()) and t - self._redecouverte >= REDECOUVERTE_S:
                self._redecouverte = t                    # répéteur redémarré à une autre adresse ? le retrouver vite
                self._prochain["decouverte"] = t
            for cle in [k for k in self.mesures if k not in cib]:
                v = self.mesures[cle]
                if v.get("pannes") and v["pannes"][-1][1] is None:          # plus suivi : coupure close
                    v["pannes"][-1][1] = v.get("dernier") or t
                v["pannes"] = [p for p in v.get("pannes", []) if p[1] >= t - GARDE_S]
                if not v["pannes"] and not any(x[0] > t - GARDE_SEAUX_S for x in v.get("seaux", [])):
                    del self.mesures[cle]

    # — test de débit automatique (0.12.10) : fréquence réglée dans l'onglet Wi-Fi (sinon l'option de l'add-on) ; le prochain
    #   test part du DERNIER test enregistré : un redémarrage de l'add-on n'en relance plus un 15 min après (22/12 : 4 tests en
    #   7 h à cause des mises à jour, alors que la fréquence voulue était de quelques jours).
    def debit_heures(self):
        h = (self.choix or {}).get("debit_h")
        return int(h) if isinstance(h, int) and 0 <= h <= 168 else int(getattr(self, "debit_option", 6) or 0)

    def prochain_debit(self, now):
        if not self.debit_h:
            return 0
        der = max((x.get("t") or 0 for x in self.etat.get("debit") or []), default=0)
        return max(now + 900, der + self.debit_h * 3600) if der else now + 900

    def regler_debit(self, corps):
        try:
            h = int(corps.get("heures"))
        except (TypeError, ValueError):
            return {"message": "Fréquence invalide."}
        if not 0 <= h <= 168:
            return {"message": "Fréquence invalide (0 à 168 h)."}
        with self.verrou:
            self.choix["debit_h"] = h
            _ecrire(DIR / "choix.json", self.choix, indent=1)
            self.debit_h = h
            self._prochain["debit"] = self.prochain_debit(time.time())
        if not h:
            return {"message": "Test de débit automatique coupé (le bouton « Tester le débit » marche toujours)."}
        return {"message": f"Test de débit : {libelle_frequence(h)} (prochain : {_heure(self._prochain['debit'])})."}

    def mesurer_debit(self):
        r = test_debit()
        with self.verrou:
            self.etat["debit"] = (self.etat.get("debit", []) + [r])[-60:]
        self.noter("Débit internet (par câble) : " + (f"{r['mbps']} Mbit/s ({r.get('source')})" if "mbps" in r else f"échec ({r.get('erreur')})"))

    # — actions de l'interface —
    def lancer(self, quoi):
        if self.travail:
            return {"message": f"Déjà en cours : {self.travail}."}
        if quoi == "analyser":
            fn, nom, msg = (lambda: (self.decouvrir(), self.scanner())), "analyse", "Analyse lancée (≈ 30 s)."
        else:
            fn, nom, msg = self.mesurer_debit, "débit", "Test de débit lancé (≈ 20 s)."
        self.travail = nom

        def tache():
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                self.noter(f"⚠️ {nom} : {type(e).__name__}: {e}")
            finally:
                self.travail = None
        threading.Thread(target=tache, daemon=True).start()
        return {"message": msg}

    def enregistrer_choix(self, corps):
        propre = {}
        for cle, c in (corps.get("appareils") or {}).items():
            if not isinstance(c, dict):
                continue
            d = {}
            if c.get("role") in ("box", "repeteur", "appareil", "ignorer"):
                d["role"] = c["role"]
            elif c.get("role") == "":
                d["role"] = None                     # retour au choix automatique
            if isinstance(c.get("nom"), str):
                d["nom"] = c["nom"].strip()[:60] or None
            if isinstance(c.get("surveille"), bool):
                d["surveille"] = c["surveille"]
            if d:
                propre[str(cle)[:64]] = d
        bss = {}
        for b, c in (corps.get("bssid") or {}).items():
            if norm_mac(b) and isinstance(c, dict) and isinstance(c.get("ap"), str):
                bss[norm_mac(b)] = {"ap": c["ap"][:64]}
        with self.verrou:
            app = dict(self.choix.get("appareils") or {})
            for cle, d in propre.items():
                fusion = {k: v for k, v in {**app.get(cle, {}), **d}.items() if v is not None}
                if set(fusion) <= {"mac"}:
                    fusion = {}
                if fusion:
                    app[cle] = fusion
                else:
                    app.pop(cle, None)
            self.choix = {"appareils": app, "bssid": {**(self.choix.get("bssid") or {}), **bss}}
            _ecrire(DIR / "choix.json", self.choix, indent=1)
            if self.etat.get("arp"):
                self._deduire()
        return {"message": f"{len(propre) + len(bss)} choix enregistré(s)."}

    # — synthèse —
    def analyse(self):
        with self.verrou:
            e = self.etat
            d = e.get("deduit") or {"appareils": [], "points_acces": [], "bssid_sans_appareil": []}
            t = time.time()
            cib = self.cibles()
            infos = {k: {"nom": v.get("nom", k), "type": v.get("type", "appareil"), "via": v.get("via")} for k, v in self.mesures.items()}
            infos.update({k: {"nom": v["nom"], "type": v["type"], "via": v["via"]} for k, v in cib.items()})
            ev = evenements(self.mesures, infos, t)
            bilan = {"box": 0, "internet": 0, "wifi": 0, "wifi_box": 0, "plusieurs": 0, "repeteurs": {}, "seuls": {}}
            for x in ev:
                if x["nature"] == "repeteur":
                    bilan["repeteurs"][x["ap"]] = bilan["repeteurs"].get(x["ap"], 0) + 1
                elif x["nature"] == "seul":
                    bilan["seuls"][x["appareils"][0]] = bilan["seuls"].get(x["appareils"][0], 0) + 1
                else:
                    bilan[x["nature"]] += 1
            meth = e.get("methodes") or {}

            def mesure(a):
                m, st = meth.get(a["cle"]) or {}, self.mesures.get(a["cle"]) or {}
                if m.get("methode") == "aucune":
                    return "impossible"
                if m.get("methode") == "absent":
                    return "absent"
                if st.get("veille"):
                    return "télé éteinte (pas mesurée)"
                if est_eco(a):
                    return "économie d'énergie Wi-Fi : coupure comptée après 5 min sans réponse"
                return f"TCP port {m['port']}" if m.get("methode") == "tcp" else None
            apps = [dict(a, mesure=mesure(a), stat=resume_stat(self.mesures[a["cle"]], t)) if a["cle"] in self.mesures
                    else dict(a, mesure=mesure(a)) for a in d["appareils"]]
            noms_ap = {a["cle"]: a["nom"] for a in d["appareils"] if a["role"] in ("box", "repeteur")}
            pa = [dict(p, stat=resume_stat(self.mesures[p["cle"]], t)) if p["cle"] in self.mesures else dict(p) for p in d["points_acces"]]
            w = dict(e.get("wifi") or {})
            w["points"] = [_avec_canal(p) for p in w.get("points", [])]
            maison = d.get("ssid_maison")
            propres = {b["bssid"] for p in d["points_acces"] for b in p.get("bssids") or []}   # y compris réseau invité de la box
            voisins = [p for p in w.get("points", []) if not est_maison(p.get("ssid"), maison) and p.get("bssid") not in propres]
            par_canal = {}
            for v in voisins:
                if v.get("canal"):
                    c = par_canal.setdefault((v["bande"], v["canal"]), {"bande": v["bande"], "canal": v["canal"], "reseaux": 0, "plus_fort_dbm": None,
                                                                        "fabricants": set()})
                    c["reseaux"] += 1
                    c["fabricants"].add(self.fab.nom(v.get("bssid")) or "inconnu")
                    if v.get("dbm") is not None and (c["plus_fort_dbm"] is None or v["dbm"] > c["plus_fort_dbm"]):
                        c["plus_fort_dbm"] = v["dbm"]
            w["voisins"] = [dict(par_canal[k], fabricants=sorted(par_canal[k]["fabricants"])[:6]) for k in sorted(par_canal)]
            w["zigbee"] = e.get("zigbee")
            w["meilleurs_canaux"] = meilleurs_canaux(voisins, e.get("zigbee")) if w.get("points") else []
            surs = set(d.get("bssid_surs") or [])
            w["maison"] = [dict(_avec_canal(p), sur=p.get("bssid") in surs) for p in w.get("points", []) if est_maison(p.get("ssid"), maison)]
            w.pop("points", None)
            net = e.get("reseau") or {}
            hors = []
            try:
                reseau = ipaddress.ip_network(net["cidr"], strict=False) if net.get("cidr") else None
                for h in e.get("ha") or []:
                    for ip in h["ips"]:
                        a = ipaddress.ip_address(ip)
                        if reseau and a.is_private and a not in reseau and not ip.startswith(("172.30.", "127.")):
                            hors.append(f"{h['nom']} ({ip})")
            except ValueError:
                pass
            ha_l = [h for h in e.get("ha") or [] if not set(h.get("domaines") or []) & PRIVES]
            listes = {a["nom"] for a in apps if a.get("ha")}
            ha_bilan = {"connus": len(ha_l), "avec_ip": len([h for h in ha_l if h["ips"]]), "dans_le_tableau": len(listes),
                        "non_retrouves": sorted(h["nom"] for h in ha_l if h["nom"] not in listes)[:40]}
            an = {"maj": t, "travail": self.travail, "ha_bilan": ha_bilan, "actif": self.actif, "methode_mesure": self.sonde.methode, "reseau": net,
                  "decouverte": e.get("decouverte"), "ssid_maison": maison, "traduction_mac": d.get("traduction_mac"),
                  "points_acces": pa, "bssid_sans_appareil": d.get("bssid_sans_appareil", []), "appareils": apps, "wifi": w,
                  "internet": resume_stat(self.mesures.get("internet", {}), t), "hors_reseau": hors,
                  "periode": remise.periode(t), "periode_titre": remise.titre(t), "remise": remise.active(t),
                  "evenements": ev[-80:], "bilan_7j": bilan, "par_point_d_acces": taux_par_ap(self.mesures, noms_ap, t), "changements_canal": e.get("changements_canal", []),
                  "changements_ap": e.get("changements_ap", [])[-30:], "changements_ip": e.get("changements_ip", []),
                  "saturation": {"latence": encombrement(self.mesures, infos, t), "occupation": resume_occupation(e.get("occupation") or [], t),
                                 "occupation_erreur": e.get("survey_erreur"),
                                 "clients": {p["nom"]: len(p.get("clients") or []) for p in d["points_acces"]}},
                  "box_internet": e.get("box_internet"),
                  "box_reconnexions": e.get("box_reconnexions", []), "debit": e.get("debit", [])[-20:], "journal": self.journal[:15],
                  "debit_auto": {"heures": self.debit_h, "prochain": self._prochain.get("debit") or None,
                                 "source": "interface" if isinstance((self.choix or {}).get("debit_h"), int) else "configuration"},
                  "cameras": e.get("cameras")}
        an["recommandations"] = recommandations(an)
        return an

    # — export vers le dépôt (sans identifiants ni présence des personnes) —
    def exporter(self, ex, log):
        an = self.analyse()
        if not an.get("decouverte"):
            log("ℹ️ Diagnostic réseau : pas encore d'analyse (elle démarre 20 s après l'add-on).")
            return None
        out = masquer(an, self._sel())
        dossier = ex / "reseau"
        dossier.mkdir(parents=True, exist_ok=True)
        (dossier / "diagnostic.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        (dossier / "rapport.md").write_text(rapport_md(out), encoding="utf-8")
        log(f"🌐 Diagnostic réseau exporté : {len(out['appareils'])} appareil(s) détaillé(s), {len(out['points_acces'])} point(s) "
            f"d'accès, {len(out['recommandations'])} conclusion(s).")
        return out


MAC_TEXTE = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")


def masquer(an, sel):
    """Version exportable : MAC tronquées + empreinte salée, réseaux des voisins anonymes, appareils personnels comptés seulement."""
    def mac(m):
        m = norm_mac(m) if m else None
        return m[:8] + ":…#" + hashlib.sha256((sel + m).encode()).hexdigest()[:6] if m else None

    def cle(c):
        if not c:
            return c
        if c.startswith(("mac:", "bssid:")):
            k, _, v = c.partition(":")
            return k + ":" + (mac(v) or "?")
        return mac(c) if norm_mac(c) else c

    details, autres, caches = [], {}, set()
    for a in an["appareils"]:
        if prive(a):
            caches.add(a["nom"])
            k = a.get("via_nom") or "inconnu"
            autres[k] = autres.get(k, 0) + 1
            continue
        b = {k: a.get(k) for k in ("ip", "nom", "source_nom", "fabricant", "modele", "ha", "domaines", "rssi", "role", "role_auto",
                                    "role_vous", "raison_role", "via_nom", "raison_via", "surveille", "stat", "virtuel", "vu_le", "mesure", "fixe")}
        b.update(cle=cle(a["cle"]), mac=mac(a.get("mac")), mac_reelle=mac(a.get("mac_reelle")), bssid=mac(a.get("bssid")), via=cle(a.get("via")))
        details.append(b)
    exportees = {a["cle"] for a in an["appareils"] if not prive(a)}

    def bss(lst):
        return [dict(b, bssid=mac(b["bssid"]), ssid="(autre réseau du même appareil)" if b.get("autre_reseau") else "(maison)") for b in lst or []]

    pa = [dict(p, cle=cle(p["cle"]), mac=mac(p.get("mac")), clients=[cle(c) for c in p.get("clients", []) if c in exportees],
               autres_clients=len([c for c in p.get("clients", []) if c not in exportees]), bssids=bss(p.get("bssids")))
          for p in an["points_acces"]]
    ev = [dict(x, cles=None, appareils=[n if n not in caches else "appareil personnel" for n in x["appareils"]],
               quoi="Appareil personnel seul" if x["nature"] == "seul" and x["appareils"][0] in caches else x["quoi"])
          for x in an.get("evenements", [])]
    w = dict(an.get("wifi") or {}, maison=bss((an.get("wifi") or {}).get("maison")))
    out = dict(an, appareils=details, appareils_personnels_par_point_d_acces=autres, points_acces=pa, evenements=ev, wifi=w,
               ssid_maison="(maison)" if an.get("ssid_maison") else None, bssid_sans_appareil=bss(an.get("bssid_sans_appareil")),
               changements_canal=[[c[0], mac(c[1]), c[2], c[3]] for c in an.get("changements_canal", [])],
               changements_ap=[[c[0], c[1], cle(c[2]), cle(c[3])] for c in an.get("changements_ap", [])], journal=[])
    # 0.12.10 : filet de sécurité — une MAC COMPLÈTE restée dans un texte (nom de secours d'un répéteur, conclusion…) est
    # tronquée partout (22/12 : « c4:e9:84:…:c6 a changé d'adresse IP » en clair dans rapport.md).
    def net(o):
        if isinstance(o, str):
            return MAC_TEXTE.sub(lambda m: mac(m.group(0)), o)
        if isinstance(o, list):
            return [net(x) for x in o]
        if isinstance(o, dict):
            return {(net(k) if isinstance(k, str) else k): net(v) for k, v in o.items()}
        return o
    return net(out)


def series_coupures(evs, ecart_s=900):
    """0.12.11 : coupures « appareil seul » du même appareil à moins de 15 min d'écart → une SÉRIE (23/12 : 50 lignes du
    badge en 5 h noyaient tout le reste du rapport, coupé aux 50 dernières lignes). → [(début, fin, durée totale, n, ev)]."""
    out = []
    for x in sorted(evs, key=lambda x: x.get("debut") or 0):
        fin = (x.get("debut") or 0) + (x.get("duree_s") or 0)
        seul = len(x.get("appareils") or []) == 1 and str(x.get("quoi", "")).startswith("Appareil seul")
        d = out[-1] if out else None
        if (seul and d and d[5] and d[4]["appareils"] == x["appareils"] and (x.get("debut") or 0) - d[1] <= ecart_s):
            d[1], d[2], d[3] = max(d[1], fin), d[2] + (x.get("duree_s") or 0), d[3] + 1
        else:
            out.append([x.get("debut") or 0, fin, x.get("duree_s") or 0, 1, x, seul])
    return out


def lignes_coupures(evs, n=60):
    lignes = []
    for debut, fin, tot, nb, x, _ in series_coupures(evs)[-n:]:
        if nb == 1:
            lignes.append(f"- {_heure(debut)} · {round(tot / 60, 1)} min · {x['quoi']} ({', '.join(x['appareils'])})")
        else:
            lignes.append(f"- {_heure(debut)} → {time.strftime('%H:%M', time.localtime(fin))} · {nb} coupures ({round(tot / 60)} min au "
                          f"total) · {x['quoi']} ({', '.join(x['appareils'])})")
    return lignes


def rapport_md(an):
    """Rapport lisible (Markdown) joint à l'export."""
    L = [f"# Diagnostic réseau — {_heure(an.get('maj'))}", ""]
    net = an.get("reseau") or {}
    L.append(f"Pi : {net.get('ip') or '?'} ({net.get('type') or '?'}, {net.get('iface') or '?'}) · box (passerelle) : "
             f"{net.get('passerelle') or '?'} · mesure : {an.get('methode_mesure')} toutes les {PING_S} s · "
             f"répéteurs qui remplacent les MAC : {'oui' if an.get('traduction_mac') else 'non vus'}")
    L += ["", "## Conclusions", ""]
    L += [f"- **{r['niveau']}** — {r['texte']}" for r in an.get("recommandations") or []]
    L += ["", "## Points d'accès", "", "| Nom | Rôle | IP | Modèle | Wi-Fi (bande, canal, signal vu par le Pi) | Appareils | Pertes 24 h | Coupures 24 h |",
          "|---|---|---|---|---|---|---|---|"]
    for p in an.get("points_acces") or []:
        st = p.get("stat") or {}
        wifi = ", ".join(f"{b.get('bande')} c.{b.get('canal')} {b.get('dbm')} dBm" + (" (autre réseau)" if b.get("autre_reseau") else "")
                         for b in p.get("bssids") or []) or "—"
        n = len(p.get("clients") or []) + int(p.get("autres_clients") or 0)
        L.append(f"| {p['nom']} | {NOMS_ROLE.get(p['role'], p['role'])} | {p.get('ip') or '—'} | {p.get('modele') or p.get('fabricant') or '—'} | "
                 f"{wifi} | {n} | {fr(st.get('pertes_pct'))} % | {st.get('coupures', '—')} |")
    L += ["", "## Appareils (box, répéteurs, appareils de HA)", "",
          "| Nom | IP | Fabricant | Passe par | Pourquoi | Signal | Mesure | Pertes 24 h | Latence | Coupures 24 h |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for a in an.get("appareils") or []:
        st = a.get("stat") or {}
        vu = f" (absent du dernier balayage, vu {_heure(a['vu_le'])})" if a.get("vu_le") else ""
        L.append(f"| {a['nom']} | {a.get('ip') or '—'}{vu} | {a.get('fabricant') or '—'} | {a.get('via_nom') or ('—' if a['role'] != 'appareil' else '?')} | "
                 f"{a.get('raison_via') or a.get('raison_role') or ''} | {a.get('rssi') if a.get('rssi') is not None else '—'} | "
                 f"{a.get('mesure') or ('ping' if st else '—')} | {fr(st.get('pertes_pct')) if st else '—'} | "
                 f"{fr(st.get('latence_ms')) if st else '—'} | {st.get('coupures', '—')} |")
    autres = an.get("appareils_personnels_par_point_d_acces") or {}
    if autres:
        L += ["", "Autres appareils (téléphones, ordinateurs… non détaillés) : " + ", ".join(f"{k} : {v}" for k, v in sorted(autres.items()))]
    taux = an.get("par_point_d_acces") or {}
    if taux.get("points") or taux.get("appareils"):
        L += ["", "## Pertes par point d'accès (" + (an.get("periode_titre") or "7 jours") + ", appareils suivis)", "", "| Appareil | Point d'accès | Heures | Pertes | Coupures | Coupures / h |",
              "|---|---|---|---|---|---|"]
        for nom, par in sorted((taux.get("appareils") or {}).items()):
            for ap, x in sorted(par.items()):
                L.append(f"| {nom} | {ap} | {fr(x['heures'])} | {fr(x['pertes_pct'])} % | {x['coupures']} | {fr(x['coupures_h'])} |")
        for ap, x in sorted((taux.get("points") or {}).items()):
            L.append(f"| **tous** | {ap} | {fr(x['heures'])} | {fr(x['pertes_pct'])} % | {x['coupures']} | {fr(x['coupures_h'])} |")
    L += ["", "## Coupures (" + (an.get("periode_titre") or "7 jours") + ", regroupées)", ""]
    L += lignes_coupures(an.get("evenements") or [])
    w = an.get("wifi") or {}
    L += ["", "## Canaux", "", f"Zigbee : canal {w.get('zigbee') or '?'} · canaux 2,4 GHz conseillés (du meilleur au moins bon) : "
          f"{w.get('meilleurs_canaux') or '?'}" + (f" · scan : {w['erreur']}" if w.get("erreur") else ""), ""]
    L += [f"- {v['bande']} canal {v['canal']} : {v['reseaux']} réseau(x) voisin(s), le plus fort {v.get('plus_fort_dbm')} dBm"
          + (f" ({', '.join(v['fabricants'])})" if v.get("fabricants") else "") for v in w.get("voisins") or []]
    if an.get("changements_canal"):
        L += ["", "Changements de canal (maison) : " + ", ".join(f"{_heure(c[0])} {c[2]}→{c[3]}" for c in an["changements_canal"])]
    if an.get("changements_ip"):
        # 0.12.12 : un nom par répéteur (26/12 : le même WA850RE listé sous trois noms, dont une MAC tronquée)
        L += ["", "Changements d'adresse IP (box / répéteurs) : " + " ; ".join(
            f"{nom} : " + ", ".join(f"{_heure(c[0])} {c[2]} → {c[3]}" for c in lst)
            for nom, lst in groupes_changements_ip(an["changements_ip"], an.get("appareils") or []))]
    sat = an.get("saturation") or {}
    if sat:
        L += ["", "## Saturation du Wi-Fi", ""]
        if sat.get("clients"):
            L.append("Appareils par point d'accès : " + ", ".join(f"{k} {v}" for k, v in sat["clients"].items()))
        L.append("Occupation des canaux (puce Wi-Fi du Pi, 24 h) : " + ("; ".join(
            f"canal {o['canal']} ({o['bande']}) {fr(o['occupe_moy_pct'])} % en moyenne, max {fr(o['occupe_max_pct'])} %, pire vers {o['pire_heure']} h"
            + (f", bruit {o['bruit_dbm']} dBm" if o.get("bruit_dbm") is not None else "") for o in sat.get("occupation") or [])
            or f"non mesurée ({sat.get('occupation_erreur') or 'pas encore de relevé'})"))
        for ap, x in (sat.get("latence") or {}).items():
            li, cl = x.get("liaison") or {}, x.get("appareils") or {}
            if li:
                L.append(f"- {ap} ↔ box : latence habituelle {fr(li['latence_mediane_ms'])} ms, lente {fr(li['part_lente_pct'])} % du temps, "
                         f"pire vers {li['pire_heure']} h ({fr(li['pire_heure_ms'])} ms)")
            if cl:
                L.append(f"- appareils de {ap} ralentis ensemble {fr(cl['part_chargee_pct'])} % du temps"
                         + (" (surtout vers " + ", ".join(f"{k} h" for k, _ in cl["heures"]) + ")" if cl.get("heures") else ""))
    if an.get("debit"):
        L += ["", "Débit internet (Pi, câble, Mbit/s) : " + ", ".join(f"{_heure(d['t'])} " + (fr(d["mbps"]) + (f" ({d['source']})" if d.get("source") else "") if d.get("mbps") is not None
                                                                                            else "échec (" + str(d.get("erreur"))[:80] + ")")
                                                                     for d in an["debit"][-10:])]
    L += cameras.rapport(an.get("cameras"))
    return "\n".join(L) + "\n"


DIAG = Diagnostic()
