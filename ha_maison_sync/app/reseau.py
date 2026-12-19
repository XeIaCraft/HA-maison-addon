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
fabricants (IEEE, téléchargée une fois par mois) et le test de débit (fichier de test téléchargé chez Cloudflare).
"""
import concurrent.futures as cf
import hashlib
import html
import ipaddress
import json
import os
import pathlib
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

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
DEBIT_URL = "https://speed.cloudflare.com/__down?bytes={n}"
DEBIT_OCTETS = 15_000_000
UA = {"User-Agent": "HA-maison-Sync"}
MAX_HOTES = 1024
GROUPE_S = 45               # coupures commencées à moins de 45 s d'écart = même événement
FAIBLE_DBM = -80
LAN = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # réseau local : jamais par un proxy

MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
REPETEUR_MOT = re.compile(r"repeat|r[ée]p[ée]t|extender|range ?ext|\bre\d{3}\b|\bdeco\b|mesh|powerline|\bcpl\b|devolo|"
                          r"\bex\d{4}\b|tl-wa|wifi ?booster|amplificateur|access ?point|point d.acc[eè]s", re.I)
FABRICANTS_RESEAU = re.compile(r"tp-?link|netgear|devolo|avm|linksys|d-link|asustek|tenda|mercusys|strong|edimax|wavlink|"
                               r"ubiquiti|zyxel|sagemcom|technicolor|huawei|zte|cudy|ruijie|fritz|proximus|telenet", re.I)
TELE = re.compile(r"\b(tv|t[ée]l[ée](vision)?)\b|bravia|webos", re.I)
PRIVES = {"mobile_app", "person", "device_tracker"}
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
    return a.get("role") not in ("box", "repeteur") and not a.get("ha")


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


def balayer(cidr, iface=None):
    """Un datagramme vers chaque adresse oblige le noyau à demander sa MAC (ARP) ; on relit la table 10 s plus tard
    (le temps que les anciennes entrées d'appareils partis soient déclarées en échec)."""
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return {}
    if net.num_addresses > MAX_HOTES + 2:                       # trop grand : le /24 autour de nous
        net = ipaddress.ip_network(f"{cidr.split('/')[0]}/24", strict=False)
    hotes = [str(h) for h in net.hosts()]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setblocking(False)
    for passe in range(2):
        for n, h in enumerate(hotes):
            try:
                s.sendto(b"\0", (h, 9))
            except OSError:
                pass
            if n % 64 == 63:
                time.sleep(0.02)
        time.sleep(2 if passe == 0 else 8)
    s.close()
    return table_arp(iface)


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

    def mesurer(self, ips, timeout_ms=800):
        ips = sorted(set(i for i in ips if i))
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


def test_debit(octets=DEBIT_OCTETS, limite_s=60):
    """Débit internet du Pi (par câble) : s'il est bon quand la télé rame, c'est le Wi-Fi ; sinon la box / l'opérateur."""
    req = urllib.request.Request(DEBIT_URL.format(n=int(octets)), headers=UA)
    t0 = time.monotonic()
    n, t1 = 0, None
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            while True:
                bloc = r.read(65536)
                if t1 is None:
                    t1 = time.monotonic()
                if not bloc or time.monotonic() - t0 > limite_s:
                    break
                n += len(bloc)
    except (OSError, ValueError) as e:
        return {"t": time.time(), "erreur": str(e)[:120]}
    dt = max(time.monotonic() - (t1 or t0), 0.001)
    return {"t": time.time(), "mbps": round(n * 8 / dt / 1e6, 1), "octets": n, "attente_ms": round(((t1 or t0) - t0) * 1000)}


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


def appareils_ha(cfg, etats, hotes=None):
    """Appareils connus de HA : nom, fabricant, modèle, vraies MAC, IP, point d'accès (BSSID) et signal s'ils les donnent.
    `hotes` = {entry_id: (ip, domaine)} (noms d'hôtes déjà résolus)."""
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
                               "ips": set(), "domaines": set(), "entrees": set(d.get("config_entries") or []), "bssid": None, "rssi": None}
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
            d["ips"], d["domaines"] = sorted(d["ips"]), sorted(x for x in d["domaines"] if x)
            del d["entrees"]
            out.append(d)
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
    """Nom du réseau de la maison : celui de la box (BSSID proche de sa MAC), sinon celui que donnent les appareils de HA."""
    for p in points:
        if mac_box and mac_proche(p.get("bssid"), mac_box) and p.get("ssid"):
            return p["ssid"]
    for s in ssids_ha:
        if s and any(p.get("ssid") == s for p in points):
            return s
    return ssids_ha[0] if ssids_ha else None


def est_maison(ssid, maison):
    if not ssid or not maison:
        return False
    return ssid == maison or any(ssid == maison + suf for suf in SUFFIXES_SSID)


def _avec_canal(p):
    c, b = canal(p.get("frequence"))
    return dict(p, canal=p.get("canal") or c, bande=p.get("bande") or b)


def deduire(arp, passerelle, ha, choix, ssdp_info, dns, pages, points, fab, ssids_ha=()):
    """Construit la liste des appareils et des points d'accès (fonction pure, testable)."""
    choix = choix or {}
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
                + (2 if pages.get(ip) else 0) + (1 if FABRICANTS_RESEAU.search(idt) else 0)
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
        elif u.get("friendlyName"):
            nom, source = u["friendlyName"], "UPnP"
        elif dns.get(ip):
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
             "role_auto": "appareil", "raison_role": "", "via": None, "raison_via": ""}
        if ip == passerelle or mac == mac_box:
            a["role_auto"], a["raison_role"] = "box", "passerelle vers internet"
        elif rep_ip.get(mac) == ip:
            a["role_auto"], a["raison_role"] = "repeteur", f"sa MAC est aussi celle de {len(par_mac[mac]) - 1} autre(s) appareil(s) : il les relaie"
        elif not d and mac not in partagees and REPETEUR_MOT.search(identite(ip, mac)):
            a["role_auto"], a["raison_role"] = "repeteur", "son nom ou son modèle est celui d'un répéteur / point d'accès"
        c = choix_de(cle, mac)
        a["role"] = c.get("role") or a["role_auto"]
        a["role_vous"] = bool(c.get("role"))
        if c.get("nom"):
            a["nom"], a["source_nom"] = c["nom"], "vous"
        a["surveille"] = c["surveille"] if isinstance(c.get("surveille"), bool) else defaut_surveille(a)
        apps.append(a)

    # MAC partagée dont le répéteur n'a pas été reconnu : point d'accès « déduit », à préciser par l'utilisateur
    for m in sorted(partagees - set(rep_ip)):
        c = choix_app.get(m) or {}
        apps.append({"cle": m, "ip": None, "mac": m, "mac_reelle": None, "nom": c.get("nom") or f"Répéteur ({fab.nom(m) or 'inconnu'})",
                     "source_nom": "vous" if c.get("nom") else "déduit", "fabricant": fab.nom(m), "modele": None, "ha": False,
                     "domaines": [], "bssid": None, "rssi": None, "role_auto": "repeteur", "role": "repeteur", "role_vous": False,
                     "raison_role": f"{len(par_mac[m])} appareils partagent sa MAC ; lequel est le répéteur lui-même ? (choisis-le)",
                     "via": None, "raison_via": "", "surveille": False, "virtuel": True})

    aps = [a for a in apps if a["role"] in ("box", "repeteur")]
    box = next((a for a in aps if a["role"] == "box"), None)
    maison = ssid_maison(points, mac_box, list(ssids_ha))

    def ap_de_bssid(b):
        """Point d'accès (box / répéteur) qui émet ce BSSID : choix de l'utilisateur, sinon MAC voisine."""
        if b in choix_bssid and choix_bssid[b].get("ap"):
            x = next((a for a in aps if a["cle"] == choix_bssid[b]["ap"]), None)
            if x:
                return x
        return next((a for a in aps if mac_proche(b, a["mac"]) or (a["mac_reelle"] and mac_proche(b, a["mac_reelle"]))), None)

    aps_bssid = {p["bssid"]: (ap_de_bssid(p["bssid"]) or {}).get("cle") for p in points if est_maison(p.get("ssid"), maison)}
    traducteurs = {a["mac"] for a in aps if a["role"] == "repeteur" and a["mac"] in partagees}
    non_traducteurs = [a for a in aps if a["role"] == "repeteur" and a["mac"] not in partagees]
    par_mac_rep = {a["mac"]: a for a in aps if a["role"] == "repeteur"}
    for a in apps:
        if a["role"] == "box" or a.get("virtuel"):
            continue
        if a["role"] == "repeteur":
            a["via"], a["raison_via"] = (box or {}).get("cle"), "liaison du répéteur vers la box"
            continue
        b = a["bssid"]
        x = ap_de_bssid(b) if b else None
        if x:
            a["via"], a["raison_via"] = x["cle"], "point d'accès annoncé par l'appareil lui-même"
        elif b:
            a["via"], a["raison_via"] = f"bssid:{b}", "point d'accès annoncé par l'appareil, pas encore relié à la box ni à un répéteur"
        elif a["mac"] in par_mac_rep and (a["mac"] in partagees or (a["mac_reelle"] and a["mac_reelle"] != a["mac"])):
            a["via"], a["raison_via"] = par_mac_rep[a["mac"]]["cle"], "sa MAC est remplacée par celle du répéteur"
        elif a["mac_reelle"] and a["mac_reelle"] != a["mac"]:
            a["via"], a["raison_via"] = f"mac:{a['mac']}", "sa vraie MAC (connue de HA) est remplacée : il passe par un répéteur"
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
                             "fabricant": ap["fabricant"], "traduit_mac": ap["mac"] in partagees, "virtuel": bool(ap.get("virtuel")),
                             "bssids": [_avec_canal(p) for p in points if aps_bssid.get(p["bssid"]) == ap["cle"]], "clients": clients})
    orphelins = [_avec_canal(p) for p in points if p["bssid"] in aps_bssid and not aps_bssid[p["bssid"]]]
    return {"appareils": apps, "points_acces": points_acces, "bssid_sans_appareil": orphelins, "ssid_maison": maison,
            "mac_box": mac_box, "traduction_mac": bool(partagees)}


def defaut_surveille(a):
    """Suivis par défaut : box, répéteurs, et les appareils fixes connus de HA (pas les téléphones : leur présence est privée)."""
    if a["role_auto"] in ("box", "repeteur"):
        return True
    dom = set(a.get("domaines") or [])
    if dom & PRIVES:
        return False
    return bool(a.get("ha")) and bool(dom & {"esphome", "mqtt", "tplink", "wiz", "cast", "samsungtv", "tapo_control", "shelly",
                                              "tuya", "ipp", "dlna_dmr", "sonos", "hue", "onvif", "reolink", "yeelight", "broadlink"})


# ───────────────────────── statistiques et événements ─────────────────────────
def ajouter_mesure(stat, t, rtt):
    """Une mesure (rtt en ms, ou None = pas de réponse) dans les seaux de 10 min et le suivi des coupures."""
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
        if stat["echecs"] == 2:                      # 2 mesures perdues d'affilée (≥ 15 s) = coupure
            pannes.append([stat["premier_echec"], None])
    stat["dernier"] = t
    stat["seaux"] = [x for x in s if x[0] >= t - GARDE_SEAUX_S]
    stat["pannes"] = [p for p in pannes if (p[1] or t) >= t - GARDE_S]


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
    tout = sorted((p[0], p[1], cle) for cle, st in mesures.items() for p in st.get("pannes", []) if (p[1] or t) >= t - duree)
    groupes = []
    for p in tout:
        if groupes and p[0] - groupes[-1][0][0] <= GROUPE_S:
            groupes[-1].append(p)
        else:
            groupes.append([p])
    out = []
    for g in groupes:
        cles = sorted({x[2] for x in g})
        info = [cibles.get(c, {"nom": c, "type": "appareil", "via": None}) for c in cles]
        types = {i["type"] for i in info}
        reps = [i for i in info if i["type"] == "repeteur"]
        apps = [i for i in info if i["type"] == "appareil"]
        vias = {i.get("via") for i in apps}
        via_seul = next(iter(vias)) if len(vias) == 1 else None
        type_via = (cibles.get(via_seul) or {}).get("type") if via_seul else None
        ap = None
        if "box" in types:
            nature, quoi = "box", "Box : coupure de la box elle-même (vue par câble)"
        elif types == {"internet"}:
            nature, quoi = "internet", "Internet seul (box joignable) : opérateur"
        elif len(reps) == 1 or (not reps and len(apps) >= 2 and via_seul and type_via != "box"):
            ap = reps[0]["nom"] if reps else ((cibles.get(via_seul) or {}).get("nom") or "point d'accès inconnu")
            nature, quoi = "repeteur", f"Répéteur « {ap} » : il décroche avec ses appareils"
        elif len(apps) >= 2 and type_via == "box":
            nature, quoi = "wifi_box", "Wi-Fi de la box : ses appareils décrochent, la box répond par câble"
        elif len(reps) + len(apps) >= 2:
            nature, quoi = "wifi", "Wi-Fi général : plusieurs points d'accès en même temps, box joignable"
        else:
            nature, quoi = "seul", f"Appareil seul : {info[0]['nom']}"
        fins = [x[1] for x in g]
        fin = None if None in fins else max(fins)
        out.append({"debut": g[0][0], "fin": fin, "nature": nature, "quoi": quoi, "ap": ap, "cles": cles,
                    "appareils": [i["nom"] for i in info], "duree_s": round((fin or t) - g[0][0])})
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
    pa = an.get("points_acces") or []
    apps = an.get("appareils") or []
    reps = [p for p in pa if p["role"] == "repeteur"]
    box = next((p for p in pa if p["role"] == "box"), None)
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
        dire("conseil", f"Internet coupé {bilan['internet']} fois en 7 jours alors que la box répondait : côté opérateur.")
    for p in reps:
        st = p.get("stat") or {}
        n_cli = len(p.get("clients") or [])
        ev = (bilan.get("repeteurs") or {}).get(p["nom"], 0)
        if (st.get("pertes_pct") or 0) >= 1 or (st.get("coupures") or 0) >= 3 or ev >= 3:
            dire("important", f"« {p['nom']} » est un maillon faible : {fr(st.get('pertes_pct'))} % de pertes et {st.get('coupures', 0)} "
                 f"coupure(s) en 24 h, {ev} coupure(s) avec ses appareils en 7 jours ({n_cli} appareil(s) passent par lui). Le relier à la "
                 "box par câble (mode « point d'accès ») ou le sortir du placard, à mi-chemin de la box, supprimerait le saut Wi-Fi "
                 "fragile entre lui et la box.")
        elif st.get("mesures"):
            dire("info", f"« {p['nom']} » : {fr(st.get('pertes_pct'))} % de pertes, {st.get('coupures', 0)} coupure(s) en 24 h, "
                 f"{n_cli} appareil(s) passent par lui.")
    ch = an.get("changements_canal") or []
    if bilan.get("wifi_box", 0) + bilan.get("wifi", 0) >= 3:
        dire("important", f"{bilan.get('wifi_box', 0) + bilan.get('wifi', 0)} coupures du Wi-Fi en 7 jours avec la box joignable par câble"
             + (f" ; les points d'accès de la maison ont changé de canal {len(ch)} fois" if ch else "") +
             ". Le canal de la box ne se règle pas : la solution durable est de relier un répéteur à la box par câble, en mode point "
             "d'accès, et de couper le Wi-Fi de la box. On choisit alors le canal soi-même.")
    elif ch:
        dire("conseil", f"Les points d'accès de la maison ont changé de canal {len(ch)} fois en 7 jours (dernier : {_heure(ch[-1][0])}) : "
             "à chaque changement, les appareils décrochent quelques secondes.")
    for nom, n in sorted((bilan.get("seuls") or {}).items(), key=lambda kv: -kv[1])[:4]:
        if n >= 5:
            dire("conseil", f"« {nom} » décroche souvent seul ({n} fois en 7 jours) : le problème est près de lui (emplacement, antenne, "
                 "alimentation), pas le réseau entier.")
    cle_box = (box or {}).get("cle")
    for a in apps:
        if a["role"] != "appareil":
            continue
        if a.get("rssi") is not None and a["rssi"] < FAIBLE_DBM:
            dire("conseil", f"« {a['nom']} » reçoit un signal trop faible ({a['rssi']} dBm ; il faut mieux que {FAIBLE_DBM}) : le "
                 "rapprocher d'un point d'accès, ou un point d'accès de lui.")
        if "samsungtv" in (a.get("domaines") or []) or TELE.search(f"{a.get('nom')} {a.get('modele')}"):
            st = a.get("stat") or {}
            mesure = f" (latence moyenne {fr(st['latence_ms'])} ms, {fr(st.get('pertes_pct'))} % de pertes)" if st.get("latence_ms") is not None else ""
            if a.get("via") and a["via"] != cle_box:
                dire("important", f"« {a['nom']} » passe par « {a['via_nom']} » et non par la box{mesure} : collée à la box, elle subit le "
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
    if w.get("meilleurs_canaux"):
        c = w["meilleurs_canaux"]
        dire("info", f"Pour un point d'accès que tu règles toi-même (répéteur relié par câble) : canal {c[0]} en 2,4 GHz"
             + (f", et {c[1]} pour le deuxième" if len(c) > 1 else "") + " (moins de voisins" + (f", loin du Zigbee canal {z}" if z else "")
             + "). Garde le MÊME nom de réseau et le MÊME mot de passe : les appareils se reconnecteront seuls.")
    d = [x for x in an.get("debit") or [] if x.get("mbps") is not None]
    if d:
        der = d[-1]
        if der["mbps"] < 20:
            dire("important", f"Débit internet mesuré par câble sur le Pi : {fr(der['mbps'])} Mbit/s seulement ({_heure(der['t'])}) : la box ou "
                 "l'abonnement limite déjà, avant même le Wi-Fi.")
        else:
            dire("info", f"Débit internet par câble sur le Pi : {fr(der['mbps'])} Mbit/s ({_heure(der['t'])}). Si la télé rame au même moment, "
                 "c'est le Wi-Fi (ou la télé), pas internet.")
    ordre = {"important": 0, "conseil": 1, "info": 2}
    rec.sort(key=lambda r: ordre[r["niveau"]])
    return rec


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

    def noter(self, msg):
        self.journal = ([f"{time.strftime('%d/%m %H:%M:%S')} {msg}"] + self.journal)[:40]

    def demarrer(self, debit_heures=6):
        if self._fil and self._fil.is_alive():
            return
        now = time.time()
        self.debit_h = int(debit_heures or 0)
        self.actif = True
        self._prochain = {"decouverte": now + 20, "scan": now + 60, "sauve": now + SAUVE_S,
                          "debit": now + 900 if self.debit_h else 0}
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
        arp = balayer(net["cidr"], net["iface"]) if net.get("cidr") else table_arp()
        info_ssdp = ssdp()
        dns = noms_dns(list(arp))
        cfg = config_ha()
        etats = etats_ha()
        hotes = hotes_entrees(cfg)
        a_resoudre = {h for h, _ in hotes.values() if not IPV4_RE.match(h)}
        ha_ips = resoudre(a_resoudre) if a_resoudre else {}
        ha = appareils_ha(cfg, etats, {k: (ha_ips.get(h, h), dom) for k, (h, dom) in hotes.items()})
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
            self.etat.update(reseau=net, arp=arp, dns=dns, pages=pages, ha=ha, ha_ips=ha_ips, ssids_ha=ssids_ha,
                             zigbee=canal_zigbee(cfg), decouverte=now,
                             ssdp={ip: dict({k: v for k, v in d.items() if k != "services"}, wan=any("WAN" in s["type"] for s in d["services"]))
                                   for ip, d in info_ssdp.items()})
            self._deduire()
        self.noter(f"Réseau analysé : {len(arp)} appareil(s), {len(info_ssdp)} annonce(s) UPnP, {len(ha)} appareil(s) connus de HA.")

    def _deduire(self):
        e = self.etat
        net = e.get("reseau") or {}
        res = deduire(e.get("arp") or {}, net.get("passerelle"), e.get("ha") or [], self.choix, e.get("ssdp") or {}, e.get("dns") or {},
                      e.get("pages") or {}, (e.get("wifi") or {}).get("points") or [], self.fab, e.get("ssids_ha") or [])
        avant = {a["cle"]: a.get("via") for a in (e.get("deduit") or {}).get("appareils", [])}
        for a in res["appareils"]:                    # appareil passé de la box à un répéteur (ou l'inverse) — pas les téléphones
            if not prive(a) and avant.get(a["cle"]) and a.get("via") and avant[a["cle"]] != a["via"]:
                e.setdefault("changements_ap", []).append([time.time(), a["nom"], avant[a["cle"]], a["via"]])
        e["changements_ap"] = [c for c in e.get("changements_ap", []) if c[0] > time.time() - GARDE_S][-60:]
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
        cfg = config_ha()
        etats = etats_ha()
        with self.verrou:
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
                self.etat["ha"] = appareils_ha(cfg, etats, hotes) or self.etat.get("ha")
            if self.etat.get("arp"):
                self._deduire()

    # — mesure continue —
    def cibles(self):
        out = {}
        for a in (self.etat.get("deduit") or {}).get("appareils", []):
            if a.get("ip") and a.get("surveille") and a["role"] != "ignorer":
                out[a["cle"]] = {"ip": a["ip"], "nom": a["nom"], "type": a["role"] if a["role"] in ("box", "repeteur") else "appareil",
                                 "via": a.get("via")}
        out["internet"] = {"ip": INTERNET, "nom": "Internet (1.1.1.1)", "type": "internet", "via": None}
        return out

    def mesurer(self):
        with self.verrou:
            cib = self.cibles()
        res = self.sonde.mesurer([c["ip"] for c in cib.values()])
        t = time.time()
        with self.verrou:
            for cle, c in cib.items():
                st = self.mesures.setdefault(cle, {})
                st.update(nom=c["nom"], type=c["type"], via=c["via"])
                ajouter_mesure(st, t, res.get(c["ip"]))
            for cle in [k for k in self.mesures if k not in cib]:
                v = self.mesures[cle]
                if v.get("pannes") and v["pannes"][-1][1] is None:          # plus suivi : coupure close
                    v["pannes"][-1][1] = v.get("dernier") or t
                v["pannes"] = [p for p in v.get("pannes", []) if p[1] >= t - GARDE_S]
                if not v["pannes"] and not any(x[0] > t - GARDE_SEAUX_S for x in v.get("seaux", [])):
                    del self.mesures[cle]

    def mesurer_debit(self):
        r = test_debit()
        with self.verrou:
            self.etat["debit"] = (self.etat.get("debit", []) + [r])[-60:]
        self.noter("Débit internet (par câble) : " + (f"{r['mbps']} Mbit/s" if "mbps" in r else f"échec ({r.get('erreur')})"))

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
            bilan = {"box": 0, "internet": 0, "wifi": 0, "wifi_box": 0, "repeteurs": {}, "seuls": {}}
            for x in ev:
                if x["nature"] == "repeteur":
                    bilan["repeteurs"][x["ap"]] = bilan["repeteurs"].get(x["ap"], 0) + 1
                elif x["nature"] == "seul":
                    bilan["seuls"][x["appareils"][0]] = bilan["seuls"].get(x["appareils"][0], 0) + 1
                else:
                    bilan[x["nature"]] += 1
            apps = [dict(a, stat=resume_stat(self.mesures[a["cle"]], t)) if a["cle"] in self.mesures else dict(a) for a in d["appareils"]]
            pa = [dict(p, stat=resume_stat(self.mesures[p["cle"]], t)) if p["cle"] in self.mesures else dict(p) for p in d["points_acces"]]
            w = dict(e.get("wifi") or {})
            w["points"] = [_avec_canal(p) for p in w.get("points", [])]
            maison = d.get("ssid_maison")
            voisins = [p for p in w.get("points", []) if not est_maison(p.get("ssid"), maison)]
            par_canal = {}
            for v in voisins:
                if v.get("canal"):
                    c = par_canal.setdefault((v["bande"], v["canal"]), {"bande": v["bande"], "canal": v["canal"], "reseaux": 0, "plus_fort_dbm": None})
                    c["reseaux"] += 1
                    if v.get("dbm") is not None and (c["plus_fort_dbm"] is None or v["dbm"] > c["plus_fort_dbm"]):
                        c["plus_fort_dbm"] = v["dbm"]
            w["voisins"] = [par_canal[k] for k in sorted(par_canal)]
            w["zigbee"] = e.get("zigbee")
            w["meilleurs_canaux"] = meilleurs_canaux(voisins, e.get("zigbee")) if w.get("points") else []
            w["maison"] = [_avec_canal(p) for p in w.get("points", []) if est_maison(p.get("ssid"), maison)]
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
            an = {"maj": t, "travail": self.travail, "actif": self.actif, "methode_mesure": self.sonde.methode, "reseau": net,
                  "decouverte": e.get("decouverte"), "ssid_maison": maison, "traduction_mac": d.get("traduction_mac"),
                  "points_acces": pa, "bssid_sans_appareil": d.get("bssid_sans_appareil", []), "appareils": apps, "wifi": w,
                  "internet": resume_stat(self.mesures.get("internet", {}), t), "hors_reseau": hors,
                  "evenements": ev[-80:], "bilan_7j": bilan, "changements_canal": e.get("changements_canal", []),
                  "changements_ap": e.get("changements_ap", [])[-30:], "box_internet": e.get("box_internet"),
                  "box_reconnexions": e.get("box_reconnexions", []), "debit": e.get("debit", [])[-20:], "journal": self.journal[:15]}
        an["recommandations"] = recommandations(an)
        return an

    # — export vers le dépôt (sans identifiants ni présence des personnes) —
    def exporter(self, ex, log):
        an = self.analyse()
        if not an.get("decouverte"):
            log("ℹ️ Diagnostic réseau : pas encore d'analyse (elle démarre 20 s après l'add-on).")
            return
        out = masquer(an, self._sel())
        dossier = ex / "reseau"
        dossier.mkdir(parents=True, exist_ok=True)
        (dossier / "diagnostic.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        (dossier / "rapport.md").write_text(rapport_md(out), encoding="utf-8")
        log(f"🌐 Diagnostic réseau exporté : {len(out['appareils'])} appareil(s) détaillé(s), {len(out['points_acces'])} point(s) "
            f"d'accès, {len(out['recommandations'])} conclusion(s).")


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
                                    "role_vous", "raison_role", "via_nom", "raison_via", "surveille", "stat", "virtuel")}
        b.update(cle=cle(a["cle"]), mac=mac(a.get("mac")), mac_reelle=mac(a.get("mac_reelle")), bssid=mac(a.get("bssid")), via=cle(a.get("via")))
        details.append(b)
    exportees = {a["cle"] for a in an["appareils"] if not prive(a)}

    def bss(lst):
        return [dict(b, bssid=mac(b["bssid"]), ssid="(maison)") for b in lst or []]

    pa = [dict(p, cle=cle(p["cle"]), mac=mac(p.get("mac")), clients=[cle(c) for c in p.get("clients", []) if c in exportees],
               autres_clients=len([c for c in p.get("clients", []) if c not in exportees]), bssids=bss(p.get("bssids")))
          for p in an["points_acces"]]
    ev = [dict(x, cles=None, appareils=[n if n not in caches else "appareil personnel" for n in x["appareils"]],
               quoi="Appareil personnel seul" if x["nature"] == "seul" and x["appareils"][0] in caches else x["quoi"])
          for x in an.get("evenements", [])]
    w = dict(an.get("wifi") or {}, maison=bss((an.get("wifi") or {}).get("maison")))
    return dict(an, appareils=details, appareils_personnels_par_point_d_acces=autres, points_acces=pa, evenements=ev, wifi=w,
                ssid_maison="(maison)" if an.get("ssid_maison") else None, bssid_sans_appareil=bss(an.get("bssid_sans_appareil")),
                changements_canal=[[c[0], mac(c[1]), c[2], c[3]] for c in an.get("changements_canal", [])],
                changements_ap=[[c[0], c[1], cle(c[2]), cle(c[3])] for c in an.get("changements_ap", [])], journal=[])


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
        wifi = ", ".join(f"{b.get('bande')} c.{b.get('canal')} {b.get('dbm')} dBm" for b in p.get("bssids") or []) or "—"
        n = len(p.get("clients") or []) + int(p.get("autres_clients") or 0)
        L.append(f"| {p['nom']} | {NOMS_ROLE.get(p['role'], p['role'])} | {p.get('ip') or '—'} | {p.get('modele') or p.get('fabricant') or '—'} | "
                 f"{wifi} | {n} | {st.get('pertes_pct', '—')} % | {st.get('coupures', '—')} |")
    L += ["", "## Appareils (box, répéteurs, appareils de HA)", "",
          "| Nom | IP | Fabricant | Passe par | Pourquoi | Signal | Pertes 24 h | Latence | Coupures 24 h |", "|---|---|---|---|---|---|---|---|---|"]
    for a in an.get("appareils") or []:
        st = a.get("stat") or {}
        L.append(f"| {a['nom']} | {a.get('ip') or '—'} | {a.get('fabricant') or '—'} | {a.get('via_nom') or ('—' if a['role'] != 'appareil' else '?')} | "
                 f"{a.get('raison_via') or a.get('raison_role') or ''} | {a.get('rssi') if a.get('rssi') is not None else '—'} | "
                 f"{st.get('pertes_pct', '—')} | {st.get('latence_ms', '—')} | {st.get('coupures', '—')} |")
    autres = an.get("appareils_personnels_par_point_d_acces") or {}
    if autres:
        L += ["", "Autres appareils (téléphones, ordinateurs… non détaillés) : " + ", ".join(f"{k} : {v}" for k, v in sorted(autres.items()))]
    L += ["", "## Coupures (7 jours, regroupées)", ""]
    L += [f"- {_heure(x['debut'])} · {round(x['duree_s'] / 60, 1)} min · {x['quoi']} ({', '.join(x['appareils'])})" for x in (an.get("evenements") or [])[-50:]]
    w = an.get("wifi") or {}
    L += ["", "## Canaux", "", f"Zigbee : canal {w.get('zigbee') or '?'} · canaux 2,4 GHz conseillés (du meilleur au moins bon) : "
          f"{w.get('meilleurs_canaux') or '?'}" + (f" · scan : {w['erreur']}" if w.get("erreur") else ""), ""]
    L += [f"- {v['bande']} canal {v['canal']} : {v['reseaux']} réseau(x) voisin(s), le plus fort {v.get('plus_fort_dbm')} dBm" for v in w.get("voisins") or []]
    if an.get("changements_canal"):
        L += ["", "Changements de canal (maison) : " + ", ".join(f"{_heure(c[0])} {c[2]}→{c[3]}" for c in an["changements_canal"])]
    if an.get("debit"):
        L += ["", "Débit internet (Pi, câble, Mbit/s) : " + ", ".join(f"{_heure(d['t'])} {d.get('mbps', 'échec')}" for d in an["debit"][-10:])]
    return "\n".join(L) + "\n"


DIAG = Diagnostic()
