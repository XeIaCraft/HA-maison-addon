#!/usr/bin/env python3
"""Tests de l'application HA-maison Sync (aucun Home Assistant requis) : python tests/run_tests.py"""
import json, os, pathlib, subprocess, sys, tempfile
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ha_maison_sync" / "app"))
fails = []


def ok(c, m):
    print("OK  " if c else "FAIL", m)
    if not c:
        fails.append(m)


def sh(*a, cwd=None):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


# ───────── 1) branchement de configuration.yaml ─────────
tmp = pathlib.Path(tempfile.mkdtemp())
os.environ.update(HA_MAISON_DATA=str(tmp / "data"), HA_MAISON_CONFIG=str(tmp / "cfg"), HA_MAISON_OPTIONS=str(tmp / "options.json"))
(tmp / "cfg" / ".storage").mkdir(parents=True)
import sync  # noqa: E402


def load(t):
    return yaml.load(t, Loader=sync._CfgLoader)


def full(d):
    return ("packages" in (d.get("homeassistant") or {}) and "themes" in (d.get("frontend") or {})
            and all(n in ((d.get("lovelace") or {}).get("dashboards") or {}) for n in sync.WIRE_DASHBOARDS))


default = "default_config:\n\nfrontend:\n  themes: !include_dir_merge_named themes\n\nautomation: !include automations.yaml\n"
new, add, man = sync.plan_wiring(default)
ok(full(load(new)) and len(add) == 2 and not man and new.startswith(default.rstrip("\n")), "config par défaut : 2 ajouts, contenu conservé")
ok(sync.plan_wiring(new)[1] == [], "idempotent")
new, add, man = sync.plan_wiring("")
ok(full(load(new)) and len(add) == 3, "fichier vide : 3 blocs")
new, add, man = sync.plan_wiring("homeassistant:\n    name: Maison   # c\n    time_zone: Europe/Brussels\n")
ok("    packages: !include_dir_named packages" in new and "# c" in new and full(load(new)), "bloc existant : indentation + commentaires conservés")
new, add, man = sync.plan_wiring("lovelace:\n  mode: storage\n  resources:\n    - url: /x.js\n      type: module\n")
d = load(new)
ok(full(d) and len(d["lovelace"]["resources"]) == 1, "lovelace existant : resources intactes")
new, add, man = sync.plan_wiring("frontend: !include frontend.yaml\n")
ok(any("frontend" in m for m in man) and "frontend: !include frontend.yaml" in new, "include : consigne manuelle")
new, add, man = sync.plan_wiring("homeassistant:\n  packages:\n    p:\n      sensor: []\n")
ok(any("packages" in m for m in man) and "sensor: []" in new, "packages personnalisés : rien écrasé")
ok(sync.plan_wiring("homeassistant: [oups\n") == ("homeassistant: [oups\n", [], sync.plan_wiring("homeassistant: [oups\n")[2]), "fichier illisible : inchangé")
ok("\n" not in sync.plan_wiring("default_config:\r\n")[0].replace("\r\n", ""), "CRLF conservé")

# ───────── 2) envoi / application / retour arrière / sécurité ─────────
cfg, remote = tmp / "cfg", tmp / "remote.git"
(cfg / "configuration.yaml").write_text("homeassistant:\n  latitude: 50.1\n  longitude: 4.6\n  external_url: https://x.example\nmqtt:\n  broker: 10.0.0.5\n  password: hunter2\n  username: bob\n")
(cfg / "secrets.yaml").write_text("api_key: SUPERSECRET123\n")
(cfg / "automations.yaml").write_text("- alias: test\n  trigger: []\n  action: []\n")
(cfg / "scripts.yaml").write_text("s:\n  sequence:\n    - data:\n        api_key: sk-abcdefghijklmnopqrstuvwxyz123456\n")
(cfg / ".storage" / "lovelace.x").write_text('{"data":{"config":{"views":[]}}}')
(cfg / ".storage" / "core.config_entries").write_text('{"data":{"entries":[{"domain":"template","title":"Hum abs","data":{"api_key":"TOPSECRETKEY"},"options":{"state":"{{ states(\'sensor.a\') }}","token":{"access_token":"ATOK123456789"}}}]}}')
(cfg / ".storage" / "auth").write_text('{"data":{"refresh_tokens":[{"token":"REFRESHTOKEN-ADMIN"}]}}')
(cfg / ".storage" / "cloud").write_text('{"data":{"cloudhook":"CLOUDSECRET"}}')
(cfg / "zigbee2mqtt").mkdir()
(cfg / "zigbee2mqtt" / "coordinator_backup.json").write_text('{"pan_id":"A1B2","extended_pan_id":"DEADBEEF","network_key":{"key":[1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16],"frame_counter":99},"channel":11}')
(cfg / "esphome").mkdir()
(cfg / "esphome" / "det.yaml").write_text("api:\n  encryption:\n    key: Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MDEyMzQ1Njc4OTA=\nwifi:\n  ssid: Maison\n  psk: wifipass123\n")
(cfg / "go2rtc.yaml").write_text("streams:\n  CamArriere:\n    - tuya://protect-eu.example.me?device_id=abc123&email=bob%40example.com&password=SuperPwd99\n  Entree:\n    - rtsp://admin:camPass12@192.168.1.9:554/stream1\n")
(cfg / "custom").mkdir()
(cfg / "custom" / "extra.yaml").write_text("sensor:\n  - name: X\n    password: p4ss\n    value: 42\n")
(cfg / "home-assistant_v2.db").write_text("DBDATA")
seed = tmp / "seed"
for f, t in {"themes/maison/maison.yaml": "Maison:\n  ha-card-border-radius: 24px\n  modes:\n    light: {primary-color: '#fff'}\n    dark: {primary-color: '#000'}\n",
             "dashboards/d.yaml": "views:\n  - title: A\n    path: a\n    cards: []\n",
             "packages/p.yaml": "input_select:\n  tab_x:\n    options: [A, B]\n"}.items():
    (seed / f).parent.mkdir(parents=True, exist_ok=True)
    (seed / f).write_text(t)
sh("git", "init", "-q", "-b", "main", str(seed))
sh("git", "-C", str(seed), "add", "-A")
sh("git", "-C", str(seed), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed")
sh("git", "clone", "-q", "--bare", str(seed), str(remote))
(tmp / "options.json").write_text(json.dumps({"repository": f"file://{remote}"}))

r = sync.export()
alltext = "\n".join(f.read_text(errors="ignore") for f in sync.REPO.rglob("*") if f.is_file() and ".git" not in f.parts)
ok("SUPERSECRET123" not in alltext and "TOPSECRETKEY" not in alltext and "50.1" not in alltext, "export : aucun secret ni coordonnée")
ok("scripts.yaml" in r["skipped"], "export : fichier avec clé en clair signalé")
red = (sync.REPO / "exports/redacted/scripts.yaml")
ok(red.exists() and "api_key: <masqué>" in red.read_text() and "sequence:" in red.read_text() and not (sync.REPO / "scripts.yaml").exists(),
   "export : copie masquée lisible dans exports/redacted (jamais au chemin géré)")
cf = (sync.REPO / "exports/configuration.yaml").read_text()
ok("hunter2" not in alltext and "password: <masqué>" in cf and "broker: 10.0.0.5" in cf and "mqtt:" in cf, "configuration.yaml envoyé (valeurs sensibles masquées, reste lisible)")
ok(not (sync.REPO / "exports/total").exists(), "mode standard : pas de dossier exports/total")
ok((sync.REPO / "automations.yaml").exists() and (sync.REPO / "exports/lovelace/lovelace.x").exists(), "export : automations + dashboards interface")
a = sync.apply()
ok((cfg / "themes/maison/maison.yaml").exists() and (cfg / "packages/p.yaml").exists(), "application : fichiers copiés")
ok((cfg / "secrets.yaml").read_text().startswith("api_key: SUPER"), "application : secrets.yaml intact")
w = tmp / "claude"
sh("git", "clone", "-q", str(remote), str(w))
th = w / "themes/maison/maison.yaml"
th.write_text(th.read_text().replace("24px", "32px"))
g = lambda *x: sh("git", "-c", "user.name=c", "-c", "user.email=c@c", "-C", str(w), *x)
g("commit", "-qam", "m"); g("push", "-q", "origin", "main")
p = sync.preview()
ok(p["modify"] == ["themes/maison/maison.yaml"], "aperçu : modification détectée")
sync.apply(); sync.rollback()
ok("24px" in (cfg / "themes/maison/maison.yaml").read_text(), "retour arrière")
(w / "dashboards/d.yaml").write_text("views: [ {oops")
g("commit", "-qam", "x"); g("push", "-q", "origin", "main")
before = (cfg / "dashboards/d.yaml").read_text()
try:
    sync.apply(); ok(False, "YAML cassé accepté")
except sync.SyncError:
    ok((cfg / "dashboards/d.yaml").read_text() == before, "YAML cassé refusé, HA inchangé")
for bad in (["../etc"], ["secrets.yaml"], ["/etc/passwd"], [".storage"]):
    (tmp / "options.json").write_text(json.dumps({"repository": f"file://{remote}", "apply_paths": bad}))
    try:
        sync.apply(); ok(False, f"{bad} accepté")
    except sync.SyncError:
        ok(True, f"chemin {bad} refusé")
# un fichier contenant des valeurs masquées ne doit jamais être réappliqué
(w / "dashboards/d.yaml").write_text(before)
(w / "packages/p.yaml").write_text("input_select:\n  tab_x:\n    options: [A, B]\n    password: <masqué>\n")
g("commit", "-qam", "masqué"); g("push", "-q", "origin", "main")
(tmp / "options.json").write_text(json.dumps({"repository": f"file://{remote}"}))
before_p = (cfg / "packages/p.yaml").read_text()
try:
    sync.apply(); ok(False, "fichier masqué appliqué !")
except sync.SyncError as e:
    ok("masquées" in str(e) and (cfg / "packages/p.yaml").read_text() == before_p, "fichier avec <masqué> refusé à l'application")
(w / "packages/p.yaml").write_text(before_p); g("commit", "-qam", "ok"); g("push", "-q", "origin", "main")

# envoi bloqué SEULEMENT s'il reste vraiment des fichiers à appliquer (pas pour des notes / scripts / docs)
# ici : le thème (32px) est sur GitHub mais HA a été remis à 24px par le retour arrière → vraiment en attente
try:
    sync.export(); ok(False, "envoi accepté alors qu'un fichier attend d'être appliqué")
except sync.SyncError as e:
    ok("themes/maison/maison.yaml" in str(e) and "pas encore été appliquées" in str(e), "envoi refusé : le fichier en attente est nommé")
stt = sync.status(refresh=True)
ok(stt["nb_attente"] == 1 and stt["attente"] == ["themes/maison/maison.yaml"] and stt["pending"] and all(" m" in x or x.endswith(" m") for x in stt["pending"]),
   "statut : seul le commit qui touche le fichier en attente est listé")
sync.apply()
(w / "AGENTS.md").write_text("notes\n"); (w / "scripts").mkdir(exist_ok=True); (w / "scripts" / "outil.py").write_text("print(1)\n")
g("add", "-A"); g("commit", "-qm", "notes seulement"); g("push", "-q", "origin", "main")
avant = sync.load_state()["last_applied"]
stt = sync.status(refresh=True)
ok(stt["nb_attente"] == 0 and not stt["pending"] and sync.load_state()["last_applied"] != avant,
   "statut : GitHub a avancé sans rien à appliquer → HA reste « à jour », sans clic sur Appliquer")
(w / "AGENTS.md").write_text("notes 2\n"); g("commit", "-qam", "notes encore"); g("push", "-q", "origin", "main")
r = sync.export()
ok(any("ne concernent pas HA" in x for x in r["log"]) and (sync.REPO / "AGENTS.md").read_text() == "notes 2\n",
   "envoi accepté après des commits de notes seules (et les notes de GitHub conservées)")
g("pull", "-q", "--rebase", "origin", "main")
(w / "packages/p.yaml").write_text(before_p + "    initial: A\n"); g("commit", "-qam", "paquet"); g("push", "-q", "origin", "main")
try:
    sync.export(); ok(False, "envoi accepté alors qu'un paquet attend")
except sync.SyncError as e:
    ok("packages/p.yaml" in str(e), "envoi refusé après une modification d'un paquet")
(w / "packages/p.yaml").write_text(before_p); g("commit", "-qam", "paquet annulé"); g("push", "-q", "origin", "main")
r = sync.export()
ok(any("ne concernent pas HA" in x for x in r["log"]), "paquet revenu identique à HA : plus rien en attente, envoi accepté")

# mode accès total
(tmp / "options.json").write_text(json.dumps({"repository": f"file://{remote}", "full_access": True}))
r = sync.export(force=True)
tot = sync.REPO / "exports/total"
tracked = subprocess.run(["git", "-C", str(sync.REPO), "ls-tree", "-r", "HEAD", "--name-only"], capture_output=True, text=True).stdout
allt = "\n".join(f.read_text(errors="ignore") for f in sync.REPO.rglob("*") if f.is_file() and ".git" not in f.parts)
ok((tot / "custom/extra.yaml").exists() and "value: 42" in (tot / "custom/extra.yaml").read_text(), "accès total : fichiers de toute l'arborescence")
ok("p4ss" not in allt and "TOPSECRETKEY" not in allt and "ATOK123456789" not in allt and "hunter2" not in allt, "accès total : valeurs de mots de passe / jetons masquées")
ce = (tot / ".storage/core.config_entries").read_text()
ok("sensor.a" in ce and "template" in ce, "accès total : configuration des intégrations lisible (modèles, options)")
zb = json.loads((tot / "zigbee2mqtt/coordinator_backup.json").read_text())
es = (tot / "esphome/det.yaml").read_text()
ok(zb["network_key"] == "<masqué>" and zb["channel"] == 11 and "Zm9vYmFy" not in es and "key: <masqué>" in es and "wifipass123" not in es and "ssid: Maison" in es,
   "accès total : clé réseau Zigbee et clé de chiffrement ESPHome masquées, le reste lisible")
g2 = (tot / "go2rtc.yaml").read_text()
ok("SuperPwd99" not in allt and "camPass12" not in allt and "bob%40example" not in allt and "device_id=abc123" in g2 and "554/stream1" in g2,
   "accès total : mot de passe / e-mail / identifiants dans une URL masqués, le reste de l'adresse lisible")
ok(not (tot / ".storage/auth").exists() and not (tot / ".storage/cloud").exists() and "REFRESHTOKEN" not in allt and "CLOUDSECRET" not in allt, "accès total : jetons d'authentification jamais exportés")
ok(not list(tot.rglob("*.db")) and "SUPERSECRET123" not in allt, "accès total : ni base de données ni valeurs de secrets.yaml")
ok("50.1" in (sync.REPO / "exports/configuration.yaml").read_text() and "exports/total/custom/extra.yaml" in tracked and any(x.startswith("exports/total/.storage/") for x in tracked.splitlines()), "accès total : coordonnées lisibles, dossier .storage bien versionné")
(tmp / "options.json").write_text(json.dumps({"repository": f"file://{remote}"}))
sync.export(force=True)
ok(not (sync.REPO / "exports/total").exists(), "retour au mode standard : exports/total supprimé")

# branchement de bout en bout + restauration si HA refuse
(tmp / "options.json").write_text(json.dumps({"repository": f"file://{remote}"}))
orig = (cfg / "configuration.yaml").read_text()
real = sync.core_check
sync.core_check = lambda log: False
try:
    sync.wire_apply(); ok(False, "wire aurait dû échouer")
except sync.SyncError:
    ok((cfg / "configuration.yaml").read_text() == orig, "branchement refusé par HA : configuration.yaml restauré")
sync.core_check = real
ok(sync.wire_apply()["changed"] == ["configuration.yaml"] and sync.wire_apply()["changed"] == [], "branchement appliqué puis idempotent")

# ───────── nettoyage : détection + client WebSocket (faux serveur local) ─────────
import base64, hashlib, socket, struct, threading  # noqa: E402

reg = [{"entity_id": f"input_boolean.maison_h_{i}"} for i in range(3)] + [{"entity_id": "input_boolean.camdetect_alarme"}, {"entity_id": "input_boolean.maison_r_cuisine"}]
sts = [{"entity_id": "input_boolean.maison_h_0", "attributes": {"restored": True}}, {"entity_id": "input_boolean.maison_h_1", "attributes": {}},
       {"entity_id": "input_boolean.maison_h_2", "attributes": {"restored": True}}, {"entity_id": "input_boolean.camdetect_alarme", "attributes": {"restored": True}},
       {"entity_id": "input_boolean.maison_r_cuisine", "attributes": {}}]
ok(sync.orphan_helpers(reg, sts) == ["input_boolean.maison_h_0", "input_boolean.maison_h_2"],
   "orphelins : seulement nos aides « maison_ » à l'état restauré (une aide encore définie et un helper à toi sont épargnés)")
res = [{"id": "1", "url": "/local/community/button-card/button-card.js?v=1", "type": "module"}, {"id": "2", "url": "/local/community/apexcharts-card/apexcharts-card.js", "type": "module"},
       {"id": "3", "url": "/local/community/lovelace-card-mod/card-mod.js", "type": "module"}, {"id": "4", "url": "/local/autre/mystere.js", "type": "module"},
       {"id": "5", "url": "/local/community/lovelace-layout-card/layout-card.js", "type": "module"}]
cl = {r["id"]: r for r in sync.classify_resources(res, "type: custom:button-card\nlayout: responsive\n".lower())}
ok(cl["1"]["used"] is True and cl["2"]["used"] is False and cl["3"]["protected"] and cl["4"]["used"] is None,
   "ressources : utilisée / inutilisée / protégée (card-mod) / inconnue (non analysée)")
ok(cl["5"]["used"] is True, "ressources : layout-card reconnue par « layout: » (précaution : on ne la propose pas à tort)")
(cfg / "dashboards").mkdir(exist_ok=True)
(cfg / "dashboards" / "d.yaml").write_text("views:\n- cards:\n  - type: custom:swipe-card\n")
(cfg / ".storage" / "lovelace.test").write_text('{"type": "custom:stack-in-card"}')
corpus = sync.dashboards_text(cfg)
ok("custom:swipe-card" in corpus and "custom:stack-in-card" in corpus, "texte des dashboards : YAML appliqués + dashboards de l'interface")


class FakeHA(threading.Thread):
    """Faux WebSocket HA : authentification + 3 commandes (registre, ressources, suppression)."""
    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket(); self.srv.bind(("127.0.0.1", 0)); self.srv.listen(1)
        self.port = self.srv.getsockname()[1]; self.removed = []; self.resources = [dict(r) for r in res]

    def send(self, c, obj):
        raw = json.dumps(obj).encode(); n = len(raw)
        c.sendall(bytes([0x81]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else bytes([127]) + struct.pack(">Q", n)) + raw)

    def recv(self, c):
        def rd(k):
            b = b""
            while len(b) < k:
                x = c.recv(k - len(b))
                if not x:
                    raise EOFError
                b += x
            return b
        b0, b1 = rd(2); n = b1 & 0x7F
        n = struct.unpack(">H", rd(2))[0] if n == 126 else struct.unpack(">Q", rd(8))[0] if n == 127 else n
        mask = rd(4); data = bytes(x ^ mask[i % 4] for i, x in enumerate(rd(n)))
        return (b0 & 0x0F), data

    def run(self):
        c, _ = self.srv.accept()
        req = b""
        while b"\r\n\r\n" not in req:
            req += c.recv(1024)
        key = [l.split(b": ")[1] for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")][0]
        acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n")
        self.send(c, {"type": "auth_required"})
        _, d = self.recv(c)
        self.send(c, {"type": "auth_ok"} if json.loads(d).get("access_token") == "TOKEN" else {"type": "auth_invalid"})
        try:
            while True:
                op, d = self.recv(c)
                if op == 8:
                    break
                m = json.loads(d)
                t = m["type"]
                if t == "config/entity_registry/list":
                    r = {"id": m["id"], "type": "result", "success": True, "result": [{"entity_id": f"input_boolean.maison_h_{i}"} for i in range(300)]}
                elif t == "lovelace/resources":
                    r = {"id": m["id"], "type": "result", "success": True, "result": self.resources}
                elif t == "config/entity_registry/update":
                    self.updated = getattr(self, "updated", []) + [(m["entity_id"], m.get("disabled_by"))]
                    r = {"id": m["id"], "type": "result", "success": True, "result": {}}
                elif t in ("config/entity_registry/remove", "lovelace/resources/delete"):
                    self.removed.append(m.get("entity_id") or m.get("resource_id"))
                    r = {"id": m["id"], "type": "result", "success": True, "result": None}
                else:
                    r = {"id": m["id"], "type": "result", "success": False, "error": {"message": "inconnu"}}
                self.send(c, r)
        except EOFError:
            pass


fh = FakeHA(); fh.start()
os.environ["HA_MAISON_WS_URL"] = f"ws://127.0.0.1:{fh.port}/websocket"; os.environ["HA_MAISON_WS_TOKEN"] = "TOKEN"
w = sync.HAWebSocket()
ok(len(w.call(type="config/entity_registry/list")) == 300, "WebSocket : authentification + réponse de grande taille (trames > 125 octets)")
try:
    w.call(type="n_importe_quoi"); ok(False, "une commande refusée aurait dû lever une erreur")
except sync.SyncError as e:
    ok("inconnu" in str(e), "WebSocket : erreur de HA remontée clairement")
w.close()
os.environ["HA_MAISON_WS_TOKEN"] = "MAUVAIS"
fh2 = FakeHA(); fh2.start(); os.environ["HA_MAISON_WS_URL"] = f"ws://127.0.0.1:{fh2.port}/websocket"
try:
    sync.HAWebSocket(); ok(False, "mauvais jeton accepté")
except sync.SyncError:
    ok(True, "WebSocket : mauvais jeton refusé")
os.environ["HA_MAISON_WS_TOKEN"] = "TOKEN"
fh3 = FakeHA(); fh3.start(); os.environ["HA_MAISON_WS_URL"] = f"ws://127.0.0.1:{fh3.port}/websocket"
sync.fetch_states = lambda: [{"entity_id": f"input_boolean.maison_h_{i}", "attributes": {"restored": i < 250}} for i in range(300)]
out = sync.clean_apply({"entities": True, "resources": ["2", "3", "999"]})
txt = "\n".join(out["log"])
ok(len([x for x in fh3.removed if str(x).startswith("input_boolean")]) == 250, "nettoyage : 250 orphelins supprimés, les 50 encore définis conservés")
ok("2" in fh3.removed and "3" not in fh3.removed and "protégée" in txt and "introuvable" in txt, "nettoyage : ressource retirée, card-mod protégée, id inconnu signalé")
ok(json.loads((sync.DATA / "deleted_resources.json").read_text())[0]["url"].endswith("apexcharts-card.js"), "nettoyage : ressource retirée notée pour pouvoir la remettre")

# ── anciennes automatisations remplacées (cleanup.json) ──
import tempfile as _tf, pathlib as _pl
_repo = _pl.Path(_tf.mkdtemp())
(_repo / "cleanup.json").write_text(json.dumps({"automations": [
    {"alias": "Vieille A", "remplace_par": "n1"},
    {"alias": "Vieille B", "remplace_par": "n2"},      # remplaçante absente -> on garde l'ancienne
    {"alias": "Vieille C", "remplace_par": "n3"}]}))   # remplaçante indisponible -> on garde
_st = [
    {"entity_id": "automation.vieille_a", "state": "on", "attributes": {"friendly_name": "Vieille A", "id": "111"}},
    {"entity_id": "automation.nouvelle_a", "state": "on", "attributes": {"friendly_name": "Nouvelle A", "id": "n1"}},
    {"entity_id": "automation.vieille_b", "state": "on", "attributes": {"friendly_name": "Vieille B", "id": "222"}},
    {"entity_id": "automation.vieille_c", "state": "on", "attributes": {"friendly_name": "Vieille C", "id": "333"}},
    {"entity_id": "automation.nouvelle_c", "state": "unavailable", "attributes": {"friendly_name": "Nouvelle C", "id": "n3"}},
]
_r = sync.replaced_automations(_st, _repo)
ok([a["id"] for a in _r] == ["111"], "automatisations : seule celle dont la remplaçante est chargée est proposée")
_calls = []
_orig = sync._call
sync._call = lambda url, method="GET", body=None, timeout=60, raw=False: (_calls.append((method, url)) or {"status": 200, "json": {"alias": "x"}})
sync.REPO, _old_repo = _repo, sync.REPO
_lg = []
n = sync.delete_replaced_automations(_st, _lg.append)
sync.REPO, sync._call = _old_repo, _orig
ok(n == 1 and ("DELETE", "http://supervisor/core/api/config/automation/config/111") in _calls and not any("222" in u or "333" in u for _, u in _calls),
   "automatisations : suppression via l'API HA, les autres intactes")
ok(json.loads((sync.DATA / "deleted_automations.json").read_text())[0]["alias"] == "Vieille A", "automatisations : copie gardée pour pouvoir la restaurer")

# ── désactivation d'entités par règles (cleanup.json) ──
_repo2 = _pl.Path(_tf.mkdtemp())
(_repo2 / "cleanup.json").write_text(json.dumps({"disable_entities": ["number.a", "re:sensor\\.eb_.*timer.*", "re:.*"]}))
_reg = [{"entity_id": "number.a"}, {"entity_id": "number.b", "disabled_by": "user"}, {"entity_id": "sensor.eb_x_timer_1"}, {"entity_id": "sensor.eb_x_val"}]
_ids = sync.entities_to_disable(_reg, _repo2)
ok(_ids == ["number.a", "sensor.eb_x_timer_1", "sensor.eb_x_val"], "désactivation : règles exactes et « re: » appliquées, entité déjà désactivée ignorée")
(_repo2 / "cleanup.json").write_text(json.dumps({"disable_entities": ["number.a", "re:sensor\\.eb_.*timer.*"]}))
_ids = sync.entities_to_disable(_reg, _repo2)
ok(_ids == ["number.a", "sensor.eb_x_timer_1"], "désactivation : seules les entités visées")
_lg2 = []
fh2 = FakeHA(); fh2.start()
os.environ["HA_MAISON_WS_URL"] = f"ws://127.0.0.1:{fh2.port}/websocket"
_ws = sync.HAWebSocket()
n2 = sync.disable_entities(_ws, _ids, _lg2.append); _ws.close()
ok(n2 == 2 and fh2.updated == [("number.a", "user"), ("sensor.eb_x_timer_1", "user")], "désactivation : appel HA config/entity_registry/update avec disabled_by=user")
ok(sync.disable_entities(None, ["x"] * 401, _lg2.append) == 0, "désactivation : garde-fou au-delà de 400 entités")

# ── historique d'observation ──
import time as _time
_repo3 = _pl.Path(_tf.mkdtemp()); _ex3 = _pl.Path(_tf.mkdtemp())
(_repo3 / "observation.json").write_text(json.dumps({"days": 1, "step_minutes": 60, "series": {"depart": "sensor.depart"}, "events": ["select.mode"]}))
_now = 1_800_000_000.0; _end = _now - _now % 3600; _st = _end - 86400
def _iso2(t): return _time.strftime("%Y-%m-%dT%H:%M:%S+00:00", _time.gmtime(t))
_calls3 = []
def _fake_call(url, method="GET", body=None, timeout=60, raw=False):
    _calls3.append(url)
    return {"status": 200, "json": [
        [{"entity_id": "sensor.depart", "state": "50", "last_changed": _iso2(_st - 100)},
         {"state": "60", "last_changed": _iso2(_st + 1800)}, {"state": "unavailable", "last_changed": _iso2(_st + 7300)}],
        [{"entity_id": "select.mode", "state": "auto", "last_changed": _iso2(_st + 10)}, {"state": "auto", "last_changed": _iso2(_st + 20)},
         {"state": "summer", "last_changed": _iso2(_st + 50)}]]}
_orig3 = sync._call; sync._call = _fake_call
_lg3 = []
sync.export_history(_ex3, _lg3.append, repo=_repo3, now=_now)
sync._call = _orig3
_rows = (_ex3 / "history" / "observation_60min.csv").read_text().splitlines()
ok(_rows[0] == "utc,depart" and _rows[1].endswith(",50") and _rows[2].endswith(",60") and _rows[3].endswith(",60") and _rows[4].endswith(",") and len(_rows) == 26,
   "historique : rééchantillonnage (dernière valeur connue, indisponible = vide)")
_evs = (_ex3 / "history" / "observation_evenements.csv").read_text().splitlines()
ok(len(_evs) == 3 and _evs[1].endswith(",select.mode,auto") and _evs[2].endswith(",select.mode,summer"), "historique : changements d'état sans doublons")
ok("filter_entity_id=select.mode%2Csensor.depart" in _calls3[0] and "no_attributes" in _calls3[0], "historique : seules les entités listées sont demandées")
_lg4 = []; sync.export_history(_ex3, _lg4.append, repo=_pl.Path(_tf.mkdtemp()), now=_now)
ok(not (_ex3 / "history").exists(), "historique : sans observation.json, rien n'est exporté (et l'ancien export est retiré)")

# ── fichiers supplémentaires demandés par le dépôt (apply_extra.json) ──
_repo5 = _pl.Path(_tf.mkdtemp())
(_repo5 / "apply_extra.json").write_text(json.dumps({"paths": ["esphome/nspanel.yaml", "www/nspanel", "esphome", "esphome/secrets.yaml",
                                                              "../etc/passwd", "configuration.yaml", "www/.cache/x", "esphome/sous/x.yaml"]}))
ok(sync.extra_apply_paths(_repo5) == ["esphome/nspanel.yaml", "www/nspanel"],
   "apply_extra : seuls esphome/<fichier>.yaml et www/… sont acceptés (ni dossier esphome entier, ni secrets, ni chemin sortant)")
ok(sync.extra_apply_paths(_pl.Path(_tf.mkdtemp())) == [], "apply_extra : absent → rien de plus")

# ── diagnostic réseau (reseau.py) ──
import re as _re
import reseau  # noqa: E402

ok(reseau.canal(2437) == (6, "2,4 GHz") and reseau.canal(5180) == (36, "5 GHz") and reseau.canal(0) == (None, "?"), "réseau : fréquence → canal")
ok(reseau.force_vers_dbm(100) == -40 and reseau.force_vers_dbm(0) == -100 and reseau.force_vers_dbm(50) == -70, "réseau : force NetworkManager → dBm")
ok(reseau.chevauche_zigbee(1, 11) and not reseau.chevauche_zigbee(6, 11) and reseau.chevauche_zigbee(13, 25) and not reseau.chevauche_zigbee(11, 25),
   "réseau : recouvrement canal Wi-Fi / canal Zigbee")
ok(reseau.mac_proche("52:c7:bf:11:11:12", "50:c7:bf:11:11:11") and reseau.mac_proche("aa:bb:cc:00:00:02", "aa:bb:cc:00:00:01")
   and not reseau.mac_proche("50:c7:bf:11:11:11", "50:c7:bf:22:22:22") and not reseau.mac_proche("24:0a:c4:aa:aa:aa", "50:c7:bf:11:11:11"),
   "réseau : BSSID ↔ MAC voisine du même appareil")
_arp_txt = ("IP address       HW type     Flags       HW address            Mask     Device\n"
            "192.168.1.1      0x1         0x2         AA:BB:CC:00:00:01     *        end0\n"
            "192.168.1.9      0x1         0x0         00:00:00:00:00:00     *        end0\n"
            "192.168.1.10     0x1         0x2         50:c7:bf:11:11:11     *        end0\n"
            "172.30.32.5      0x1         0x2         02:42:ac:1e:20:05     *        hassio\n")
ok(reseau.parse_arp(_arp_txt, "end0") == {"192.168.1.1": "aa:bb:cc:00:00:01", "192.168.1.10": "50:c7:bf:11:11:11"},
   "réseau : table ARP (entrées incomplètes et autres interfaces ignorées)")
ok(reseau.parse_fping("192.168.1.1 : 0.53\n192.168.1.2 : -\nICMP Host Unreachable from 192.168.1.5 for ICMP Echo sent to 192.168.1.2\n")
   == {"192.168.1.1": 0.53, "192.168.1.2": None}, "réseau : sortie de fping")
ok(reseau.meilleurs_canaux([{"bande": "2,4 GHz", "canal": 6, "dbm": -55}, {"bande": "2,4 GHz", "canal": 7, "dbm": -65}], 11) == [11, 6, 1],
   "réseau : canaux conseillés (voisins forts évités, canal du Zigbee en dernier)")

_fab = reseau.Fabricants(_pl.Path(_tf.mkdtemp()) / "oui.txt")
_fab.table.update({"50C7BF": "TP-LINK TECHNOLOGIES", "AABBCC": "Sagemcom", "240AC4": "Espressif", "8C79F5": "Samsung"})
_ARP = {"192.168.1.1": "aa:bb:cc:00:00:01",                                        # box
        "192.168.1.10": "50:c7:bf:11:11:11", "192.168.1.20": "50:c7:bf:11:11:11", "192.168.1.21": "50:c7:bf:11:11:11",   # répéteur A + 2 clients
        "192.168.1.11": "50:c7:bf:22:22:22", "192.168.1.30": "50:c7:bf:22:22:22", "192.168.1.31": "50:c7:bf:22:22:22",   # répéteur B + 2 clients
        "192.168.1.40": "24:0a:c4:bb:bb:bb", "192.168.1.50": "da:11:22:33:44:55"}                                          # sur la box
_HA = [{"nom": "Cuisine", "fabricant": "Espressif", "modele": "ESP32", "macs": ["24:0a:c4:aa:aa:aa"], "ips": ["192.168.1.20"], "domaines": ["esphome"], "bssid": None, "rssi": -59},
       {"nom": "Télé salon", "fabricant": "Samsung", "modele": "QE55", "macs": ["8c:79:f5:33:33:33"], "ips": ["192.168.1.30"], "domaines": ["samsungtv"], "bssid": None, "rssi": None},
       {"nom": "Badge", "fabricant": "Espressif", "modele": "ESP32", "macs": ["24:0a:c4:bb:bb:bb"], "ips": [], "domaines": ["esphome"], "bssid": None, "rssi": -85},
       {"nom": "Téléphone A", "fabricant": "Samsung", "modele": "SM-S911B", "macs": [], "ips": ["192.168.1.31"], "domaines": ["mobile_app"], "bssid": None, "rssi": None}]
_d = reseau.deduire(_ARP, "192.168.1.1", _HA, {}, {}, {}, {"192.168.1.10": "TP-Link RE450"}, [], _fab)
_by = {a["nom"]: a for a in _d["appareils"]}
_repA = next(a for a in _d["appareils"] if a["ip"] == "192.168.1.10")
_virt = [a for a in _d["appareils"] if a.get("virtuel")]
ok(_by.get("192.168.1.1", {}).get("role") == "box" or any(a["role"] == "box" and a["ip"] == "192.168.1.1" for a in _d["appareils"]), "réseau : la passerelle est la box")
ok(_repA["role"] == "repeteur" and _repA["role_auto"] == "repeteur", "réseau : répéteur reconnu (MAC partagée + page « RE450 »)")
ok(_by["Cuisine"]["via"] == _repA["cle"] and "remplacée" in _by["Cuisine"]["raison_via"], "réseau : appareil de HA dont la vraie MAC est remplacée → passe par ce répéteur")
ok(len(_virt) == 1 and _virt[0]["mac"] == "50:c7:bf:22:22:22" and _by["Télé salon"]["via"] == _virt[0]["cle"],
   "réseau : MAC partagée sans répéteur identifiable → point d'accès déduit, la télé passe par lui")
ok(_by["Badge"]["via"] == "aa:bb:cc:00:00:01" and "box" in _by["Badge"]["raison_via"], "réseau : garde sa MAC alors que les répéteurs la remplacent → box")
ok(not _by["Téléphone A"]["surveille"] and _by["Cuisine"]["surveille"] and _repA["surveille"], "réseau : suivi par défaut (pas les téléphones)")
_an = {"decouverte": 1, "points_acces": _d["points_acces"], "appareils": _d["appareils"], "wifi": {}, "bilan_7j": {}}
_rec = " ".join(r["texte"] for r in reseau.recommandations(_an))
ok("Télé salon" in _rec and "Ethernet" in _rec and "choisis-le" in _rec, "réseau : conclusions (télé derrière un répéteur, répéteur à identifier)")

_ch = {"appareils": {"ip:192.168.1.11": {"role": "repeteur", "nom": "Répéteur buanderie"}}}
_pts = [{"bssid": "aa:bb:cc:00:00:02", "ssid": "MaisonWifi", "frequence": 2437, "dbm": -50},
        {"bssid": "52:c7:bf:11:11:12", "ssid": "MaisonWifi", "frequence": 2462, "dbm": -70},
        {"bssid": "11:22:33:44:55:66", "ssid": "Voisin", "frequence": 2412, "dbm": -60}]
_HA[0] = dict(_HA[0], bssid="52:c7:bf:11:11:12")
_d2 = reseau.deduire(_ARP, "192.168.1.1", _HA, _ch, {}, {}, {"192.168.1.10": "TP-Link RE450"}, _pts, _fab)
_by2 = {a["nom"]: a for a in _d2["appareils"]}
ok(not any(a.get("virtuel") for a in _d2["appareils"]) and _by2["Télé salon"]["via_nom"] == "Répéteur buanderie", "réseau : le choix de l'utilisateur désigne le répéteur")
ok(_d2["ssid_maison"] == "MaisonWifi" and _by2["Cuisine"]["raison_via"].startswith("point d'accès annoncé"), "réseau : nom du réseau de la maison + BSSID annoncé par l'appareil")
_pa2 = {p["nom"]: p for p in _d2["points_acces"]}
ok([b["canal"] for b in _pa2[_repA["nom"]]["bssids"]] == [11] and len(_d2["bssid_sans_appareil"]) == 0, "réseau : BSSID du scan rattachés à la box / au répéteur")

# mesures et regroupement des coupures
_m = {}
_cib = {"box": {"nom": "Box", "type": "box", "via": None}, "A": {"nom": "Rép A", "type": "repeteur", "via": "box"},
        "c1": {"nom": "Cuisine", "type": "appareil", "via": "A"}, "b1": {"nom": "Badge", "type": "appareil", "via": "box"},
        "b2": {"nom": "Prise", "type": "appareil", "via": "box"}, "internet": {"nom": "Internet", "type": "internet", "via": None}}
def _serie(cle, pannes, t0=1000, fin=6000):
    st = _m.setdefault(cle, {})
    for t in range(t0, fin, 15):
        reseau.ajouter_mesure(st, t, None if any(a <= t < b for a, b in pannes) else 5.0)
_serie("box", [(3000, 3060)]); _serie("A", [(1500, 1560), (3005, 3060)]); _serie("c1", [(1510, 1600), (3000, 3060)])
_serie("b1", [(2000, 2100), (4000, 4100), (5000, 5016)]); _serie("b2", [(4010, 4100)]); _serie("internet", [(4500, 4600)])
_ev = reseau.evenements(_m, _cib, 6000)
_nat = [(e["nature"], e["appareils"]) for e in _ev]
ok(_nat == [("repeteur", ["Rép A", "Cuisine"]), ("seul", ["Badge"]), ("box", ["Rép A", "Box", "Cuisine"]), ("wifi_box", ["Badge", "Prise"]),
            ("internet", ["Internet"])] and _ev[0]["ap"] == "Rép A" and _ev[0]["fin"] == 1600,
   "réseau : coupures regroupées et classées (répéteur, appareil seul, box, Wi-Fi de la box, internet ; 1 essai perdu ≠ coupure)")
_rs = reseau.resume_stat(_m["b1"], 6000)
ok(_rs["coupures"] == 2 and 0 < _rs["pertes_pct"] < 10 and _rs["latence_ms"] == 5.0, "réseau : résumé (coupures, pertes, latence)")
_m2 = {"x": {"pannes": [[100, None]], "dernier": 160, "echecs": 5}}
reseau.fermer_pannes(_m2)
ok(_m2["x"]["pannes"] == [[100, 160]] and _m2["x"]["echecs"] == 0, "réseau : coupure ouverte fermée au redémarrage de l'add-on")

# appareils connus de HA (registres)
_cfgr = _pl.Path(_tf.mkdtemp()); (_cfgr / ".storage").mkdir()
(_cfgr / ".storage" / "core.device_registry").write_text(json.dumps({"data": {"devices": [
    {"id": "d1", "name": "Détecteur", "manufacturer": "Espressif", "model": "ESP32", "connections": [["mac", "24:0A:C4:AA:AA:AA"]], "config_entries": ["e1"]},
    {"id": "d2", "name": "Télé", "manufacturer": "Samsung", "connections": [], "config_entries": ["e2"]},
    {"id": "d3", "name": "Éteint", "connections": [["mac", "00:11:22:33:44:55"]], "config_entries": [], "disabled_by": "user"}]}}))
(_cfgr / ".storage" / "core.config_entries").write_text(json.dumps({"data": {"entries": [
    {"entry_id": "e1", "domain": "esphome", "data": {"host": "detecteur.local"}}, {"entry_id": "e2", "domain": "samsungtv", "data": {"host": "192.168.1.30"}}]}}))
(_cfgr / ".storage" / "core.entity_registry").write_text(json.dumps({"data": {"entities": [
    {"entity_id": "sensor.detecteur_adresse_ip", "device_id": "d1", "platform": "esphome"},
    {"entity_id": "sensor.detecteur_point_d_acces_wi_fi", "device_id": "d1", "platform": "esphome"},
    {"entity_id": "sensor.detecteur_signal_wi_fi", "device_id": "d1", "platform": "esphome"},
    {"entity_id": "media_player.tele", "device_id": "d2", "platform": "samsungtv"}]}}))
_et = [{"entity_id": "sensor.detecteur_adresse_ip", "state": "192.168.1.20"}, {"entity_id": "sensor.detecteur_point_d_acces_wi_fi", "state": "52:C7:BF:11:11:12"},
       {"entity_id": "sensor.detecteur_signal_wi_fi", "state": "-61.0", "attributes": {"unit_of_measurement": "dBm"}}]
_h = reseau.hotes_entrees(_cfgr)
_ha = {d["nom"]: d for d in reseau.appareils_ha(_cfgr, _et, _h)}
ok(set(_ha) == {"Détecteur", "Télé"} and _ha["Détecteur"]["ips"] == ["192.168.1.20"] and _ha["Détecteur"]["bssid"] == "52:c7:bf:11:11:12"
   and _ha["Détecteur"]["rssi"] == -61 and _ha["Détecteur"]["macs"] == ["24:0a:c4:aa:aa:aa"] and _ha["Télé"]["ips"] == ["192.168.1.30"]
   and "samsungtv" in _ha["Télé"]["domaines"], "réseau : appareils de HA (vraie MAC, IP, BSSID, signal ; appareils désactivés ignorés)")
ok(_ha["Télé"]["lecteurs"] == ["media_player.tele"] and _ha["Détecteur"]["lecteurs"] == [], "réseau : lecteurs (media_player) de chaque appareil")

# service complet sans réseau : déduction, choix, synthèse, export masqué
_dg = reseau.Diagnostic()
_dg.etat = {"reseau": {"ip": "192.168.1.5", "cidr": "192.168.1.5/24", "passerelle": "192.168.1.1", "type": "ethernet", "iface": "end0"},
            "arp": dict(_ARP, **{"192.168.1.60": "de:ad:be:ef:00:01"}), "ha": _HA, "dns": {"192.168.1.60": "iPhone-de-Test.home"},
            "pages": {"192.168.1.10": "TP-Link RE450"}, "ssdp": {}, "wifi": {"t": 1, "points": _pts}, "zigbee": 11, "decouverte": 1, "ssids_ha": []}
_dg.choix = {"appareils": {}, "bssid": {}}
_dg._deduire()
_r = _dg.enregistrer_choix({"appareils": {"ip:192.168.1.11": {"role": "repeteur", "nom": "  Répéteur buanderie  "}, "x": {"role": "pirate"}}})
ok(_dg.choix["appareils"] == {"ip:192.168.1.11": {"role": "repeteur", "nom": "Répéteur buanderie", "mac": "50:c7:bf:22:22:22"}},
   "réseau : choix enregistrés (rôle inconnu ignoré, nom nettoyé, MAC du répéteur retenue)")
_dg.enregistrer_choix({"appareils": {"ip:192.168.1.11": {"role": "", "nom": ""}}})
ok("ip:192.168.1.11" not in _dg.choix["appareils"], "réseau : rôle « auto » et nom vide = retour au choix automatique")
_dg.enregistrer_choix({"appareils": {"ip:192.168.1.11": {"role": "repeteur", "nom": "Répéteur buanderie"}}, "bssid": {"AA:BB:CC:00:00:02": {"ap": "aa:bb:cc:00:00:01"}}})
_dg.mesures = {k: v for k, v in _m.items()}
_full = _dg.analyse()
ok(_full["wifi"]["meilleurs_canaux"][-1] == 1 and any(v["canal"] == 1 for v in _full["wifi"]["voisins"]) and _full["recommandations"],
   "réseau : synthèse (canaux, voisins, conclusions)")
_ex6 = _pl.Path(_tf.mkdtemp()); _lg6 = []
_dg.exporter(_ex6, _lg6.append)
_js = (_ex6 / "reseau" / "diagnostic.json").read_text(); _md = (_ex6 / "reseau" / "rapport.md").read_text()
ok(not _re.search(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", _js.lower()) and not _re.search(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", _md.lower()),
   "réseau : export sans aucune adresse MAC complète")
ok("Voisin" not in _js and "MaisonWifi" not in _js and "MaisonWifi" not in _md and "(maison)" in _js, "réseau : export sans nom de réseau (voisins ni maison)")
ok("iPhone" not in _js and "Téléphone A" not in _js and "192.168.1.60" not in _js and json.loads(_js)["appareils_personnels_par_point_d_acces"],
   "réseau : téléphones et appareils inconnus seulement comptés (pas de présence dans l'historique Git)")
ok("Télé salon" in _js and "Répéteur buanderie" in _md and "## Conclusions" in _md and _lg6 and "🌐" in _lg6[0], "réseau : export lisible (rapport.md)")
_o = sync.options(); _ex7 = _pl.Path(_tf.mkdtemp()); (_ex7 / "reseau").mkdir()
sync.export_reseau(dict(_o, reseau_diagnostic=False, zigbee_diagnostic=False, fiabilite_diagnostic=False, charge_diagnostic=False), _ex7, _lg6.append)
_ex8 = _pl.Path(_tf.mkdtemp()); (_ex8 / "reseau").mkdir(); (_ex8 / "reseau" / "diagnostic.json").write_text("{}")
sync.export_reseau(dict(_o, reseau_diagnostic=False, zigbee_diagnostic=False), _ex8, _lg6.append)
ok(not (_ex7 / "reseau").exists() and not (_ex8 / "reseau" / "diagnostic.json").exists(),
   "réseau : diagnostics désactivés → anciens exports retirés")

# 0.10.1 : mémoire des appareils, télés en veille, appareils muets au ping, classement, taux par point d'accès, débit
_vus = {"192.168.1.20": ["24:0a:c4:aa:aa:aa", 1000.0], "192.168.1.21": ["50:c7:bf:11:11:11", 1000.0],
        "192.168.1.22": ["24:0a:c4:cc:cc:cc", 1000.0], "192.168.1.23": ["24:0a:c4:dd:dd:dd", 1000.0 - 90000]}
_arpN = {"192.168.1.10": "50:c7:bf:11:11:11", "192.168.1.30": "50:c7:bf:11:11:11", "192.168.1.25": "24:0a:c4:aa:aa:aa"}
_fu, _vu, _abs = reseau.fusion_vus(_vus, _arpN, 2000.0)
ok(set(_abs) == {"192.168.1.21", "192.168.1.22"} and _fu["192.168.1.21"] == "50:c7:bf:11:11:11" and "192.168.1.20" not in _fu
   and "192.168.1.23" not in _vu and _vu["192.168.1.25"] == ["24:0a:c4:aa:aa:aa", 2000.0],
   "réseau : appareil absent d'un balayage gardé 24 h (oublié s'il a changé d'adresse ou après 24 h)")
_dA = reseau.deduire({"192.168.1.1": "aa:bb:cc:00:00:01", "192.168.1.40": "24:0a:c4:bb:bb:bb"}, "192.168.1.1", _HA, {}, {}, {}, {},
                     [{"bssid": "aa:bb:cc:00:00:05", "ssid": "Proximus-Public", "frequence": 5180, "dbm": -40},
                      {"bssid": "aa:bb:cc:00:00:02", "ssid": "MaisonWifi", "frequence": 2437, "dbm": -60}], _fab, ["MaisonWifi"],
                     {"192.168.1.40": 1500.0})
_boxA = next(p for p in _dA["points_acces"] if p["role"] == "box")
ok(next(a for a in _dA["appareils"] if a["ip"] == "192.168.1.40")["vu_le"] == 1500.0
   and sorted((b["canal"], b["autre_reseau"]) for b in _boxA["bssids"]) == [(6, False), (36, True)],
   "réseau : absent marqué « vu le » ; autre réseau de la box (invités, hotspot) rattaché à elle")
ok(reseau.est_tele({"domaines": ["samsungtv"]}) and not reseau.est_tele({"nom": "Lumière TV", "domaines": ["wiz"]}),
   "réseau : télé reconnue à son intégration (pas « Lumière TV »)")

_cibE = {"box": {"nom": "Box", "type": "box", "via": None}, "R": {"nom": "Rép", "type": "repeteur", "via": "box"},
         "a": {"nom": "A", "type": "appareil", "via": "box"}, "b": {"nom": "B", "type": "appareil", "via": "R"},
         "c": {"nom": "C", "type": "appareil", "via": None}, "d": {"nom": "D", "type": "appareil", "via": None},
         "internet": {"nom": "Internet", "type": "internet", "via": None}}
def _evs(pannes):
    m = {k: {"pannes": [list(x) for x in v]} for k, v in pannes.items()}
    return [(e["nature"], e["appareils"]) for e in reseau.evenements(m, _cibE, 9000)]
ok(_evs({"c": [(100, 200)], "d": [(110, 200)]}) == [("plusieurs", ["C", "D"])]
   and _evs({"a": [(100, 200)], "b": [(110, 200)]})[0][0] == "plusieurs"
   and _evs({"a": [(100, 200)], "c": [(105, 200)], "d": [(110, 200)]})[0][0] == "wifi"
   and _evs({"internet": [(100, 200)], "c": [(110, 200)]}) == [("seul", ["C"])],
   "réseau : « Wi-Fi général » seulement à partir de 3 appareils ; deux appareils (même sur deux points d'accès) = « peut-être un hasard »")

# balayage par paquets : seules les adresses du paquet sont lues ; un appareil qui répond à nos pings reste présent
_tables = iter([{"192.168.1.70": "68:15:79:00:00:01", "192.168.1.9": "aa:aa:aa:aa:aa:09"},           # avant (entrées anciennes)
                {"192.168.1.2": "aa:aa:aa:aa:aa:02", "192.168.1.200": "aa:aa:aa:aa:aa:c8"},          # après le paquet 1 (.1–.128)
                {"192.168.1.200": "aa:aa:aa:aa:aa:c8", "192.168.1.130": "aa:aa:aa:aa:aa:82"}])      # après le paquet 2 (.129–.254)
_env = []
_bal = reseau.balayer("192.168.1.5/24", lire=lambda: next(_tables), envoyer=_env.append, dormir=lambda s: None,
                      vivants={"192.168.1.70": _time.time() - 20, "192.168.1.9": _time.time() - 900})
ok(_bal == {"192.168.1.2": "aa:aa:aa:aa:aa:02", "192.168.1.200": "aa:aa:aa:aa:aa:c8", "192.168.1.130": "aa:aa:aa:aa:aa:82",
            "192.168.1.70": "68:15:79:00:00:01"} and len(_env) == 254,
   "réseau : balayage par paquets (entrée effacée par le noyau gardée si l'appareil répond à nos pings ; vieille entrée ignorée)")
_dV = reseau.deduire({"192.168.1.1": "aa:bb:cc:00:00:01", "192.168.1.30": "50:c7:bf:22:22:22", "192.168.1.31": "50:c7:bf:22:22:22"},
                     "192.168.1.1", [], {"appareils": {"ip:192.168.1.11": {"role": "repeteur", "nom": "Répéteur buanderie", "mac": "50:c7:bf:22:22:22"}}},
                     {}, {}, {}, [], _fab)
ok(any(a.get("virtuel") and a["nom"] == "Répéteur buanderie" for a in _dV["appareils"]), "réseau : répéteur nommé retrouvé par sa MAC même si son adresse manque")
_dH = reseau.deduire({"192.168.1.1": "aa:bb:cc:00:00:01"}, "192.168.1.1",
                     [{"nom": "Sonnette", "fabricant": "TP-Link", "modele": "D230", "macs": [], "ips": ["192.168.1.70"], "domaines": ["tapo_control"], "bssid": None, "rssi": -69},
                      {"nom": "Hors réseau", "macs": [], "ips": ["172.30.32.1"], "domaines": ["hassio"], "bssid": None, "rssi": None},
                      {"nom": "Tél", "macs": [], "ips": ["192.168.1.80"], "domaines": ["mobile_app"], "bssid": None, "rssi": None}],
                     {}, {}, {}, {}, [], _fab, (), {}, "192.168.1.5/24")
_sH = next((a for a in _dH["appareils"] if a["nom"] == "Sonnette"), {})
ok(_sH.get("absent") and _sH.get("ip") == "192.168.1.70" and _sH.get("surveille") and _sH.get("mac") is None and "jamais vu" in _sH.get("raison_via", "")
   and not any(a["nom"] in ("Hors réseau", "Tél") for a in _dH["appareils"]),
   "réseau : appareil de HA absent du balayage listé et mesuré quand même (pas les téléphones ni hors du réseau)")
_recV = " ".join(r["texte"] for r in reseau.recommandations({"points_acces": [{"nom": "Box", "role": "box", "bssids": [{"bande": "2,4 GHz", "canal": 5}]}],
    "wifi": {"voisins": [{"bande": "2,4 GHz", "canal": 5, "reseaux": 1, "plus_fort_dbm": -40, "fabricants": ["Hewlett Packard"]}]}, "bilan_7j": {}}))
ok("Wi-Fi Direct" in _recV and "Hewlett Packard" in _recV, "réseau : réseau voisin très proche sur le canal de la maison (imprimante…)")

_sv = {"pannes": [[1000, None]], "echecs": 9}
reseau.appliquer_veille(_sv, 1100, 1200)
_sv2 = {"pannes": [[500, None]], "echecs": 9}
reseau.appliquer_veille(_sv2, 1100, 1200)
ok(_sv["pannes"] == [] and _sv["echecs"] == 0 and _sv2["pannes"] == [[500, 1100]], "réseau : télé éteinte → coupure de l'extinction effacée")

_mt = {"x": {"type": "appareil", "nom": "Cuisine"}, "y": {"type": "appareil", "nom": "Prise"}, "p": {"type": "appareil", "nom": "Tél", "prive": True}}
for i in range(240 * 4):                       # 4 h sur chaque point d'accès
    tt = 100000 + i * 15
    reseau.compter_ap(_mt["x"], tt, "R", None if i % 10 == 0 else 3.0, i % 40 == 0)
    reseau.compter_ap(_mt["x"], tt + 30000, "K", 3.0 if i % 200 else None, False)
    reseau.compter_ap(_mt["y"], tt, "K", 3.0, False)
    reseau.compter_ap(_mt["p"], tt, "R", None, False)
_tx = reseau.taux_par_ap(_mt, {"R": "Répéteur buanderie", "K": "Répéteur cuisine"}, 140000)
ok(_tx["appareils"]["Cuisine"]["Répéteur buanderie"]["pertes_pct"] == 10.0 and _tx["appareils"]["Cuisine"]["Répéteur buanderie"]["coupures_h"] == 6.0
   and "Tél" not in _tx["appareils"] and _tx["points"]["Répéteur buanderie"]["heures"] == 4.0,
   "réseau : pertes et coupures par appareil et par point d'accès (appareils personnels exclus)")
_anT = {"points_acces": [{"nom": "Répéteur buanderie", "role": "repeteur", "ip": "192.168.1.11", "clients": ["x"], "stat": {"mesures": 5000, "pertes_pct": 0.0, "coupures": 0}},
                         {"nom": "Répéteur cuisine", "role": "repeteur", "ip": "192.168.1.10", "clients": ["x"], "stat": {"mesures": 5000, "pertes_pct": 0.0, "coupures": 0}}],
        "appareils": [{"nom": "Cuisine", "domaines": ["esphome"], "role": "appareil"}], "wifi": {}, "bilan_7j": {}, "par_point_d_acces": dict(_tx, points=dict(_tx["points"], **{"Répéteur buanderie": dict(_tx["points"]["Répéteur buanderie"], heures=8.0)}))}
_recT = " ".join(r["texte"] for r in reseau.recommandations(_anT))
ok("« Répéteur buanderie » répond lui-même sans faute mais perd ses appareils" in _recT and "impose-lui « Répéteur cuisine »" in _recT,
   "réseau : conclusions « répéteur qui perd ses appareils » et « imposer le bon point d'accès »")
_recZ = " ".join(r["texte"] for r in reseau.recommandations({"wifi": {"zigbee": 11, "meilleurs_canaux": [11, 6, 1]}, "bilan_7j": {}}))
ok("canal Wi-Fi 11" in _recZ and "recouvre le canal Wi-Fi 1," in _recZ, "réseau : conseil de canal sans confusion Wi-Fi / Zigbee")

class _Rep:
    def __init__(self, n): self.n = n
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self, k):
        k = min(k, self.n); self.n -= k; return b"\0" * k
def _ouvrir(req):
    if "cloudflare" in req.full_url:
        raise _ur.HTTPError(req.full_url, 403, "Forbidden", {}, None)
    return _Rep(3_000_000)
import urllib.request as _ur  # noqa: E402
_db = reseau.test_debit(ouvrir=_ouvrir)
_db0 = reseau.test_debit(ouvrir=lambda req: (_ for _ in ()).throw(OSError("pas de réseau")))
ok(_db.get("source") == "proof.ovh.net" and _db["mbps"] > 0 and _db["octets"] >= 2_900_000 and "erreur" in _db0 and "speed.cloudflare.com" in _db0["erreur"],
   "réseau : test de débit, source suivante si Cloudflare refuse (403)")
ok(reseau.choisir_port("x", sonde=lambda ip, port, to: 5.0 if port == 443 else None) == 443
   and reseau.choisir_port("x", sonde=lambda ip, port, to: None) is None, "réseau : port TCP d'un appareil qui ignore le ping")

_dgM = reseau.Diagnostic()
_dgM.etat = {"deduit": {"appareils": [
    {"cle": "s", "ip": "192.168.1.70", "nom": "Sonnette", "role": "appareil", "surveille": True, "via": "box", "domaines": ["tapo_control"], "ha": True},
    {"cle": "k", "ip": "192.168.1.71", "nom": "Caméra", "role": "appareil", "surveille": True, "via": "box", "domaines": ["onvif"], "ha": True},
    {"cle": "tv", "ip": "192.168.1.72", "nom": "Télé", "role": "appareil", "surveille": True, "via": "box", "domaines": ["samsungtv"], "ha": True,
     "lecteurs": ["media_player.tele"]},
    {"cle": "e", "ip": "192.168.1.73", "nom": "Éteint", "role": "appareil", "surveille": True, "via": "box", "domaines": ["esphome"], "ha": True}], "points_acces": [], "bssid_sans_appareil": []}}
_now = _time.time()
for _k, _rt in (("s", lambda i: 3.0 if i % 50 == 0 else None), ("k", lambda i: 3.0 if i % 50 == 0 else None), ("e", lambda i: None)):
    _dgM.mesures[_k] = {}
    for _i in range(200):
        reseau.ajouter_mesure(_dgM.mesures[_k], _now - 3000 + _i * 15, _rt(_i))
_chg = _dgM.regler_mesures({"192.168.1.70", "192.168.1.71", "192.168.1.73"}, choisir=lambda ip: 443 if ip.endswith(".70") else None)
_cM = _dgM.cibles()
ok(_chg == {"s": _chg["s"], "k": _chg["k"]} and _chg["s"]["methode"] == "tcp" and _chg["k"]["methode"] == "aucune" and "s" not in _dgM.mesures
   and _cM["s"]["port"] == 443 and "k" not in _cM and "e" in _cM and "e" in _dgM.mesures,
   "réseau : appareil muet au ping → TCP, sinon plus mesuré ; un appareil vraiment éteint reste mesuré (vraie coupure)")
_dgA = reseau.Diagnostic()
_dgA.etat = {"deduit": {"appareils": [{"cle": "ip:192.168.1.90", "ip": "192.168.1.90", "nom": "Ancien", "role": "appareil", "surveille": True,
                                         "via": None, "domaines": ["esphome"], "ha": True, "absent": True}], "points_acces": []}}
_dgA.mesures["ip:192.168.1.90"] = {}
for _i in range(300):
    reseau.ajouter_mesure(_dgA.mesures["ip:192.168.1.90"], _now - 4600 + _i * 15, None)
_chgA = _dgA.regler_mesures(set(), choisir=lambda ip: None)
ok(_chgA.get("ip:192.168.1.90", {}).get("methode") == "absent" and "ip:192.168.1.90" not in _dgA.cibles() and _dgA.analyse()["appareils"][0]["mesure"] == "absent",
   "réseau : adresse connue de HA qui ne répond jamais → « absent », plus mesurée")
_appels = []
reseau.etats_lecteurs = lambda ids: {"media_player.tele": ("off", _now - 30)}
class _SondeF:
    methode = "fping"
    def mesurer(self, ips, timeout_ms=800, tcp=None):
        _appels.append((sorted(ips), dict(tcp or {}))); return {ip: None for ips_ in [ips] for ip in ips_}
_dgM.sonde = _SondeF()
_dgM.mesures["tv"] = {"pannes": [[_now - 60, None]], "v2": True}
_dgM.mesurer()
ok("192.168.1.72" not in _appels[-1][0] and _appels[-1][1] == {"192.168.1.70": 443} and _dgM.mesures["tv"]["pannes"] == []
   and _dgM.mesures["tv"].get("veille"), "réseau : télé éteinte d'après HA pas mesurée ; sonnette mesurée en TCP")
_anM = _dgM.analyse()
_mes = {a["nom"]: a.get("mesure") for a in _anM["appareils"]}
ok(_mes == {"Sonnette": "TCP port 443", "Caméra": "impossible", "Télé": "télé éteinte (pas mesurée)", "Éteint": None}
   and "ne répond ni au ping ni en TCP" in " ".join(r["texte"] for r in _anM["recommandations"]), "réseau : mode de mesure affiché")

# interface : routes du diagnostic hors du verrou global
os.environ["HA_MAISON_DEV"] = "1"
import urllib.request as _ur  # noqa: E402
import server  # noqa: E402
server.reseau.DIAG = _dg
_srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
_base = f"http://127.0.0.1:{_srv.server_address[1]}/"
_op = _ur.build_opener(_ur.ProxyHandler({}))
server.LOCK.acquire()            # une synchronisation en cours ne bloque pas le diagnostic
_g = json.loads(_op.open(_base + "api/reseau", timeout=10).read())
_p = json.loads(_op.open(_ur.Request(_base + "api/reseau/choix", data=json.dumps({"appareils": {"192.168.1.40": {"surveille": False}}}).encode(),
                                    headers={"Content-Type": "application/json"}), timeout=10).read())
server.LOCK.release()
ok(_g["ok"] and _g["points_acces"] and _p["ok"] and "enregistré" in _p["message"], "réseau : API de l'interface (lecture, choix) même pendant une synchronisation")
_srv.shutdown()
os.environ["HA_MAISON_PORT"] = ""; os.environ["HA_MAISON_HOST"] = "203.0.113.7"
_s2 = server.serveur(); _addr = _s2.server_address; _s2.server_close()
ok(_addr[1] == 8099 and _addr[0] == "0.0.0.0", "interface : port vide → 8099, adresse impossible → 0.0.0.0")
html_ = (ROOT / "ha_maison_sync" / "app" / "index.html").read_text()
ok("api/reseau" in html_ and "'/api/reseau" not in html_ and "netDevs" in html_, "interface : carte Réseau (chemins relatifs pour Ingress)")

# ───────── 0.11 : registre 2026.12, BSSID identique, Zigbee / MQTT, fiabilité, masquage, API ─────────
_cfg4 = _pl.Path(_tf.mkdtemp()); (_cfg4 / ".storage").mkdir()
(_cfg4 / ".storage" / "core.device_registry").write_text(json.dumps({"version": 3, "minor_version": 4, "data": {"devices": [
    {"id": "s1", "name": "Sonnette entrée ", "manufacturer": "TP-Link", "model": "D205", "connections": [["mac", "AA:11:22:33:44:55"]],
     "config_entry_id": "t1", "primary_config_entry": "t1", "identifiers": [["tapo_control", "x"]]}]}}))
(_cfg4 / ".storage" / "core.config_entries").write_text(json.dumps({"data": {"entries": [
    {"entry_id": "t1", "domain": "tapo_control", "data": {"ip_address": "192.168.1.70"}}]}}))
(_cfg4 / ".storage" / "core.entity_registry").write_text(json.dumps({"data": {"entities": [
    {"entity_id": "camera.sonnette", "device_id": "s1", "platform": "tapo_control"}]}}))
_ha4 = reseau.appareils_ha(_cfg4, [], reseau.hotes_entrees(_cfg4))
ok(len(_ha4) == 1 and _ha4[0]["ips"] == ["192.168.1.70"] and "tapo_control" in _ha4[0]["domaines"],
   "réseau : registre des appareils 2026.12 (config_entry_id) → adresse de l'intégration retrouvée (sonnette)")
_ptsX = _pts + [{"bssid": "50:c7:bf:11:11:11", "ssid": "MaisonWifi", "frequence": 2432, "dbm": -74}]
_chX = dict(_ch, bssid={"50:c7:bf:11:11:11": {"ap": "aa:bb:cc:00:00:01"}})
_dX = reseau.deduire(_ARP, "192.168.1.1", _HA, _chX, {}, {}, {"192.168.1.10": "TP-Link RE450"}, _ptsX, _fab)
_paX = {p["cle"]: p for p in _dX["points_acces"]}
_repX = next(a for a in _dX["appareils"] if a["ip"] == "192.168.1.10")
ok(any(b["bssid"] == "50:c7:bf:11:11:11" for b in _paX[_repX["cle"]]["bssids"]) and "50:c7:bf:11:11:11" in _dX["bssid_surs"]
   and not any(b["bssid"] == "50:c7:bf:11:11:11" for b in _paX["aa:bb:cc:00:00:01"]["bssids"]),
   "réseau : BSSID identique à la MAC d'un répéteur prioritaire sur un choix fait à la main")

import zigbee, fiabilite, rapport, socket as _so  # noqa: E402
# protocole MQTT : faux broker
_srvS = _so.socket(); _srvS.bind(("127.0.0.1", 0)); _srvS.listen(1)
_recu = {}
def _broker():
    c, _ = _srvS.accept()
    lire = lambda n: (lambda b: b)(c.recv(n, _so.MSG_WAITALL))
    t, _, corps = zigbee.lire_paquet(lire); _recu["connect"] = (t, corps)
    c.sendall(b"\x20\x02\x00\x00")
    t, _, corps = zigbee.lire_paquet(lire); _recu["sub"] = (t, corps)
    c.sendall(b"\x90\x03" + corps[:2] + b"\x00")
    c.sendall(zigbee.paquet_publish("zigbee2mqtt/Lampe", json.dumps({"linkquality": 120, "x": "é" * 200}).encode()))
    _time.sleep(0.5); c.close()
threading.Thread(target=_broker, daemon=True).start()
_cl = zigbee.ClientMQTT("127.0.0.1", _srvS.getsockname()[1], "utilisateur", "motdepasse", "test")
_cl.abonner(["zigbee2mqtt/#", "$SYS/broker/#"])
_m1 = None
for _ in range(5):
    _m1 = _m1 or _cl.recevoir(2)
_cl.fermer(); _srvS.close()
ok(_recu["connect"][0] == 1 and b"MQTT" in _recu["connect"][1] and b"utilisateur" in _recu["connect"][1] and _recu["sub"][0] == 8
   and b"$SYS/broker/#" in _recu["sub"][1] and _m1 and _m1[0] == "zigbee2mqtt/Lampe" and json.loads(_m1[1])["linkquality"] == 120,
   "zigbee : client MQTT (connexion avec identifiants, abonnement, message long reçu)")
# état Zigbee2MQTT
_ez, _t = zigbee.etat_vide(), 1_000_000.0
_dev = [{"type": "Coordinator", "ieee_address": "0x00124b0000000001", "friendly_name": "Coordinator"},
        {"type": "Router", "ieee_address": "0x00124b0000000002", "friendly_name": "Prise salon", "power_source": "Mains (single phase)",
         "definition": {"model": "TS011F", "vendor": "Tuya"}, "interview_completed": True},
        {"type": "EndDevice", "ieee_address": "0x00124b0000000003", "friendly_name": "Fenêtre toilettes", "power_source": "Battery",
         "definition": {"model": "MCCGQ11LM", "vendor": "Aqara"}, "interview_completed": True},
        {"type": "EndDevice", "ieee_address": "0x00124b0000000004", "friendly_name": "Sonde chambre", "power_source": "Battery",
         "definition": {"model": "WSDCGQ11LM", "vendor": "Aqara"}, "interview_completed": True}]
Z = lambda topic, obj, t: zigbee.traiter(_ez, "zigbee2mqtt", topic, (json.dumps(obj) if not isinstance(obj, str) else obj).encode(), t)
Z("zigbee2mqtt/bridge/devices", _dev, _t)
Z("zigbee2mqtt/bridge/info", {"version": "2.7.1", "coordinator": {"type": "EmberZNet", "meta": {"revision": "7.4.4"}, "ieee_address": "0x1"},
                               "network": {"channel": 11, "pan_id": 1234, "extended_pan_id": "0xdd"}, "config": {"availability": {"enabled": True},
                               "advanced": {"transmit_power": 20, "network_key": [1, 2]}}, "permit_join": False}, _t)
Z("zigbee2mqtt/bridge/state", {"state": "online"}, _t)
for n in ("Prise salon", "Fenêtre toilettes", "Sonde chambre"):
    Z(f"zigbee2mqtt/{n}/availability", {"state": "online"}, _t)
for i in range(4):                       # la fenêtre décroche 4 fois
    Z("zigbee2mqtt/Fenêtre toilettes/availability", {"state": "offline"}, _t + 1000 + i * 3600)
    Z("zigbee2mqtt/Fenêtre toilettes/availability", {"state": "online"}, _t + 1600 + i * 3600)
Z("zigbee2mqtt/Fenêtre toilettes", {"linkquality": 40, "battery": 9, "contact": True}, _t + 20000)
Z("zigbee2mqtt/Fenêtre toilettes", {"linkquality": 50}, _t + 20100)
Z("zigbee2mqtt/Prise salon", {"linkquality": 160, "state": "ON"}, _t + 20000)
Z("zigbee2mqtt/Prise salon/availability", {"state": "offline"}, _t + 21000)
Z("zigbee2mqtt/Prise salon/set", {"state": "OFF"}, _t + 21001)
for i in range(6):
    Z("zigbee2mqtt/bridge/logging", {"level": "error", "message": "Publish 'set' 'state' to 'Sonde chambre' failed: 'Error: Delivery failed for 0x00124b0000000004'"}, _t + 21100 + i)
Z("zigbee2mqtt/bridge/logging", {"level": "error", "message": "Adapter disconnected, port closed"}, _t + 21200)
Z("zigbee2mqtt/bridge/health", {"devices": {"0x00124b0000000004": {"leave_count": 3, "network_address_changes": 2, "messages": 50}}}, _t + 21300)
Z("$SYS/broker/uptime", "5000 seconds", _t + 21300); Z("$SYS/broker/uptime", "30 seconds", _t + 30000)
Z("cuisine_detecteur/status", "online", _t); Z("cuisine_detecteur/status", "offline", _t + 22000)
_rep = Z("zigbee2mqtt/bridge/response/networkmap", {"status": "ok", "data": {"type": "raw", "value": {
    "nodes": [{"ieeeAddr": "0x1", "friendlyName": "Coordinator", "type": "Coordinator"}, {"ieeeAddr": "0x00124b0000000002", "friendlyName": "Prise salon", "type": "Router"},
              {"ieeeAddr": "0x00124b0000000003", "friendlyName": "Fenêtre toilettes", "type": "EndDevice"}],
    "links": [{"source": {"ieeeAddr": "0x00124b0000000003"}, "target": {"ieeeAddr": "0x00124b0000000002"}, "linkquality": 45, "depth": 2, "relationship": 1},
              {"source": {"ieeeAddr": "0x00124b0000000002"}, "target": {"ieeeAddr": "0x1"}, "linkquality": 150, "depth": 1, "relationship": 1}]}}}, _t + 22100)
_ez["carte"] = {"t": _t + 22100, "noeuds": zigbee.lire_carte(_rep, _ez["appareils"])}
_az = zigbee.analyser(_ez, _t + 23000, {"base_topic": "zigbee2mqtt"}, ["Samsung T7 SSD"], True, None)
_ap = {a["nom"]: a for a in _az["appareils"]}
_rz = " ".join(r["texte"] for r in _az["recommandations"])
ok(set(_ap) == {"Prise salon", "Fenêtre toilettes", "Sonde chambre"} and _ap["Fenêtre toilettes"]["coupures_7j"] == 4
   and _ap["Fenêtre toilettes"]["lqi_moy_24h"] == 45 and _ap["Fenêtre toilettes"]["parent"] == "Prise salon" and _ap["Fenêtre toilettes"]["lqi_parent"] == 45
   and _ap["Prise salon"]["dispo"] == "offline" and _ap["Sonde chambre"]["echecs_7j"] == 6 and _ap["Sonde chambre"]["departs"] == 3
   and _az["pont"]["canal"] == 11 and _az["pont"]["erreurs_adaptateur_7j"] == 1 and _az["broker"]["redemarrages_7j"] == 1
   and _az["statuts"][0]["etat"] == "offline", "zigbee : disponibilité, LQI, carte (parent), échecs d'envoi, santé (IEEE → nom), broker, dernières volontés")
ok("« Prise salon » (secteur, routeur) est hors ligne" in _rz and "décroché 4 fois" in _rz and "ajouter un routeur" in _rz
   and "6 commandes non délivrées" in _rz and "Pile faible : « Fenêtre toilettes » (9 %)" in _rz and "USB 3" in _rz
   and "quitté puis rejoint le réseau 3 fois" in _rz and "cuisine_detecteur/status" in _rz, "zigbee : conclusions")
_ez_txt = json.dumps(zigbee.masquer(_az), ensure_ascii=False) + json.dumps({n: {k: v for k, v in a.items() if k != "ieee"} for n, a in _ez["appareils"].items()})
ok("0x00124b" not in json.dumps(zigbee.masquer(_az)) and "pan" not in json.dumps(_ez["pont"]) and "network_key" not in json.dumps(_ez),
   "zigbee : export sans adresse IEEE, ni PAN, ni clé du réseau")
zigbee.nettoyer(_ez, _t + 9 * 86400)
ok(_ez["appareils"]["Fenêtre toilettes"]["transitions"] == [] and not _ez["appareils"]["Fenêtre toilettes"]["lqi_h"], "zigbee : historique limité à 7 jours")

# fiabilité : fausse base de l'historique
import sqlite3 as _sq  # noqa: E402
_cf = _pl.Path(_tf.mkdtemp()); (_cf / ".storage").mkdir()
(_cf / ".storage" / "core.config_entries").write_text(json.dumps({"data": {"entries": [
    {"entry_id": "m", "domain": "mqtt"}, {"entry_id": "e", "domain": "esphome"}, {"entry_id": "w", "domain": "wiz"}, {"entry_id": "p", "domain": "mobile_app"},
    {"entry_id": "t", "domain": "tuya"}]}}))
(_cf / ".storage" / "core.area_registry").write_text(json.dumps({"data": {"areas": [{"id": "cu", "name": "Cuisine"}]}}))
(_cf / ".storage" / "core.device_registry").write_text(json.dumps({"data": {"devices": [
    {"id": "z1", "name": "Fenêtre toilettes", "primary_config_entry": "m", "identifiers": [["mqtt", "zigbee2mqtt_0x00124b0000000003"]]},
    {"id": "z2", "name": "Prise salon", "primary_config_entry": "m", "identifiers": [["mqtt", "zigbee2mqtt_0x00124b0000000002"]]},
    {"id": "e1", "name": "Badge entrée", "primary_config_entry": "e", "identifiers": [["esphome", "x"]], "area_id": "cu"},
    {"id": "w1", "name": "Lampe 1", "primary_config_entry": "w"}, {"id": "w2", "name": "Lampe 2", "primary_config_entry": "w"},
    {"id": "w3", "name": "Lampe 3", "primary_config_entry": "w"}, {"id": "p1", "name": "Téléphone", "primary_config_entry": "p"},
    {"id": "t1", "name": "Radiateur véranda", "primary_config_entry": "t"}]}}))
(_cf / ".storage" / "core.entity_registry").write_text(json.dumps({"data": {"entities": [
    {"entity_id": "binary_sensor.fenetre", "device_id": "z1"}, {"entity_id": "sensor.fenetre_batterie", "device_id": "z1", "entity_category": "diagnostic"},
    {"entity_id": "switch.prise", "device_id": "z2"}, {"entity_id": "update.prise", "device_id": "z2"},
    {"entity_id": "binary_sensor.badge", "device_id": "e1"}, {"entity_id": "light.l1", "device_id": "w1"}, {"entity_id": "light.l2", "device_id": "w2"},
    {"entity_id": "light.l3", "device_id": "w3"}, {"entity_id": "sensor.tel_batterie", "device_id": "p1"}, {"entity_id": "climate.radiateur", "device_id": "t1"}]}}))
_now = 2_000_000_000.0; _dep = _now - 7 * 86400
_db = _cf / "home-assistant_v2.db"
_c = _sq.connect(_db)
_c.executescript("""CREATE TABLE states_meta (metadata_id INTEGER PRIMARY KEY, entity_id TEXT);
CREATE TABLE states (state_id INTEGER PRIMARY KEY, metadata_id INTEGER, state TEXT, last_updated_ts FLOAT, old_state_id INTEGER);
CREATE INDEX ix_m ON states (metadata_id, last_updated_ts);
CREATE TABLE recorder_runs (run_id INTEGER PRIMARY KEY, start DATETIME, end DATETIME);
CREATE TABLE event_types (event_type_id INTEGER PRIMARY KEY, event_type TEXT);
CREATE TABLE events (event_id INTEGER PRIMARY KEY, event_type_id INTEGER, time_fired_ts FLOAT);""")
_ids = {}
for e in ("binary_sensor.fenetre", "sensor.fenetre_batterie", "switch.prise", "binary_sensor.badge", "light.l1", "light.l2", "light.l3", "sensor.tel_batterie", "climate.radiateur"):
    _ids[e] = _c.execute("INSERT INTO states_meta (entity_id) VALUES (?)", (e,)).lastrowid
def _st(e, etat, ts):
    _c.execute("INSERT INTO states (metadata_id, state, last_updated_ts) VALUES (?,?,?)", (_ids[e], etat, ts))
for e in _ids:
    _st(e, "on", _dep - 100)
_st("binary_sensor.badge", "unavailable", _dep - 50)                # badge : déjà indisponible au début de la fenêtre…
_st("binary_sensor.badge", "on", _dep + 600)
for i in range(6):                                                    # … puis 6 coupures à lui seul
    _st("binary_sensor.badge", "unavailable", _dep + 10000 + i * 20000); _st("binary_sensor.badge", "on", _dep + 10120 + i * 20000)
for e in ("light.l1", "light.l2", "light.l3", "binary_sensor.badge"):   # coupure Wi-Fi générale (4 appareils Wi-Fi)
    _st(e, "unavailable", _dep + 300000 + (5 if e == "light.l2" else 0)); _st(e, "on", _dep + 300400)
for e in ("light.l1", "light.l2", "light.l3"):                         # 2e coupure générale
    _st(e, "unavailable", _dep + 400000); _st(e, "on", _dep + 400200)
_hs = _dep + 500000                                                    # redémarrage de HA : tout indisponible 2 min → ignoré
_c.execute("INSERT INTO recorder_runs (start, end) VALUES (?, ?)", (_iso2(_dep - 200000).replace("T", " ")[:19], _iso2(_hs - 30).replace("T", " ")[:19]))
_c.execute("INSERT INTO recorder_runs (start, end) VALUES (?, NULL)", (_iso2(_hs).replace("T", " ")[:19],))
for e in ("light.l1", "switch.prise", "binary_sensor.fenetre"):
    _st(e, "unavailable", _hs + 2); _st(e, "on", _hs + 120)
_st("binary_sensor.fenetre", "unavailable", _dep + 200000)            # fenêtre : l'entité principale décroche…
_st("sensor.fenetre_batterie", "unavailable", _dep + 200010)         # … et la batterie aussi : l'appareil est tombé
_st("binary_sensor.fenetre", "on", _dep + 203600); _st("sensor.fenetre_batterie", "80", _dep + 203600)
_st("sensor.fenetre_batterie", "unavailable", _dep + 250000); _st("sensor.fenetre_batterie", "80", _dep + 250500)   # valeur seule : pas l'appareil
_st("switch.prise", "unavailable", _now - 7200)                       # prise : indisponible depuis 2 h
_c.commit(); _c.close()
_inf = fiabilite.appareils(_cf)
ok(set(d["nom"] for d in _inf.values()) == {"Fenêtre toilettes", "Prise salon", "Badge entrée", "Lampe 1", "Lampe 2", "Lampe 3", "Radiateur véranda"}
   and _inf["z1"]["transport"] == "zigbee" and _inf["z1"]["entites"] == ["binary_sensor.fenetre", "sensor.fenetre_batterie"]
   and _inf["z2"]["entites"] == ["switch.prise"] and _inf["e1"]["piece"] == "Cuisine" and _inf["t1"]["transport"] == "nuage",
   "fiabilité : appareils des registres (téléphones exclus, liaison, entités représentatives)")
_pe, _runs, _deb = fiabilite.lire_base(_db, [e for d in _inf.values() for e in d["entites"]], _dep, _now)
_fen = fiabilite.fenetres_redemarrage(_runs, _deb)
_eps = {}
for k, d in _inf.items():
    L_ = [_pe[e] for e in d["entites"] if e in _pe]
    _eps[k] = fiabilite.filtrer_redemarrages(L_[0] if len(L_) == 1 else fiabilite.intersection(L_[0], L_[1], _now), _fen)
_af = fiabilite.analyser(_inf, _eps, _now, _fen, {"Badge entrée": {"rssi": -87, "via": "Sagem"}, "Fenêtre toilettes": {"lqi": 45}})
_fa = {a["nom"]: a for a in _af["appareils"]}
_rf = " ".join(r["texte"] for r in _af["recommandations"])
ok(_fa["Badge entrée"]["coupures"] == 8 and _fa["Badge entrée"]["seul"] == 7 and _fa["Badge entrée"]["avec_d_autres"] == 1
   and _fa["Fenêtre toilettes"]["coupures"] == 1 and _fa["Fenêtre toilettes"]["duree_s"] == 3590 and _fa["Lampe 1"]["coupures"] == 2
   and _fa["Prise salon"]["en_cours_depuis"] == _now - 7200 and _fa["Radiateur véranda"]["coupures"] == 0
   and _af["bilan"] == {"wifi": 2} and _af["redemarrages_ha"] >= 1, "fiabilité : coupures par appareil (redémarrage de HA écarté, valeur seule ignorée, coupures générales)")
ok("2 coupures Wi-Fi générales" in _rf and "« Prise salon » (Zigbee) est indisponible depuis 2 h" in _rf
   and "« Badge entrée » (Wi-Fi / réseau) : 7 coupures à lui seul" in _rf and "-87 dBm" in _rf, "fiabilité : conclusions (Wi-Fi général, hors ligne, signal faible)")
_md = rapport.complet(None, zigbee.masquer(_az), _af)
ok("# Zigbee / MQTT" in _md and "| Fenêtre toilettes |" in _md and "# Fiabilité des appareils" in _md and "Badge entrée" in _md and "0x00124b" not in _md,
   "rapport : sections Zigbee et fiabilité, sans adresse IEEE")

# masquage des identifiants du réseau Zigbee dans l'export total
_zd = _pl.Path(_tf.mkdtemp()) / "zigbee2mqtt"; _zd.mkdir()
(_zd / "configuration.yaml").write_text("mqtt:\n  user: addons\n  password: x\nadvanced:\n  pan_id: 6754\n  ext_pan_id: [221, 221]\n  channel: 11\n")
(_zd / "coordinator_backup.json").write_text(json.dumps({"coordinator_ieee": "00124b00", "pan_id": "1a62", "extended_pan_id": "dd", "channel": 11,
                                                          "network_key": {"key": "abc"}, "devices": []}))
_y = sync.redacted_bytes(_zd / "configuration.yaml").decode(); _j = json.loads(sync.redacted_bytes(_zd / "coordinator_backup.json"))
ok("6754" not in _y and "221" not in _y and "addons" not in _y and "channel: 11" in _y and _j["coordinator_ieee"] == _j["pan_id"] == _j["extended_pan_id"] == "<masqué>"
   and _j["channel"] == 11, "export total : PAN, PAN étendu, IEEE du coordinateur et utilisateur MQTT de Zigbee2MQTT masqués")

# API des nouveaux diagnostics
server.zigbee.ZB.etat = _ez; server.zigbee.ZB.connecte = True
server.fiabilite.FIAB.dernier = _af
_srv3 = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=_srv3.serve_forever, daemon=True).start()
_b3 = f"http://127.0.0.1:{_srv3.server_address[1]}/"
_gz = json.loads(_op.open(_b3 + "api/zigbee", timeout=10).read()); _gf = json.loads(_op.open(_b3 + "api/fiabilite", timeout=10).read())
_ga = json.loads(_op.open(_b3 + "api/apercu", timeout=10).read())
_srv3.shutdown()
ok(_gz["ok"] and _gz["appareils"] and _gf["ok"] and _gf["resume"]["appareils"] == 7 and _ga["ok"] and _ga["fiabilite"]["resume"]
   and any(x["domaine"] == "fiabilite" for x in _ga["recommandations"]) and _ga["recommandations"][0]["niveau"] == "important",
   "interface : API Zigbee, fiabilité et vue d'ensemble (conclusions triées par importance)")
ok(all(t in html_ for t in ('data-tab="zigbee"', 'data-tab="fiab"', "api/apercu", "api/zigbee", "api/fiabilite")) and "'/api/" not in html_,
   "interface : onglets et vue d'ensemble (chemins relatifs)")


# 0.11.2 : appareils chroniques tenus hors des regroupements, coupures récentes, cycle régulier, ré-appairage
_n2 = 2_000_000_000.0; _d2 = _n2 - 7 * 86400
_inf2 = {"r": {"nom": "Radiateur Wi-Fi", "transport": "nuage", "integration": "tuya"},
         "h": {"nom": "Hotte", "transport": "wifi", "integration": "tplink"}, "t": {"nom": "Télé", "transport": "wifi", "integration": "samsungtv"},
         "g": {"nom": "Google Home", "transport": "wifi", "integration": "cast"}, "w": {"nom": "Fenêtre WC", "transport": "zigbee", "integration": "mqtt"},
         "c": {"nom": "Détecteur", "transport": "mqtt", "integration": "mqtt"}}
_eps2 = {"r": [(_d2 + i * 360, _d2 + i * 360 + 300) for i in range(7 * 240)],                    # 5 min sur 6, comme une horloge
         "h": [(_d2 + 1000 + i * 86400, _d2 + 1100 + i * 86400) for i in range(6)],               # 6 coupures : chacune « avec » le radiateur
         "t": [(_d2 + 1010 + i * 86400, _d2 + 1050 + i * 86400) for i in range(6)],
         "g": [(_d2 + 300000, _d2 + 300030), (_d2 + 400000, _d2 + 400030)],
         "w": [(_n2 - 7 * 86400 + 5, None)],
         "c": [(_d2 + 2000 + i * 3000, _d2 + 2030 + i * 3000) for i in range(150)]}               # coupé souvent… mais plus depuis 2 jours
for _k in ("h", "t"):
    _eps2[_k] += [(_d2 + 300005, _d2 + 300060), (_d2 + 400003, _d2 + 400040)]                     # 2 vraies coupures Wi-Fi générales
_af2 = fiabilite.analyser(_inf2, _eps2, _n2, [], {"Fenêtre WC": {"interview": False}})
_fa2 = {a["nom"]: a for a in _af2["appareils"]}
_rf2 = " ".join(r["texte"] for r in _af2["recommandations"])
ok(_af2["chroniques"] == ["Radiateur Wi-Fi"] and _fa2["Radiateur Wi-Fi"]["chronique"] and _fa2["Radiateur Wi-Fi"]["cycle_s"] == 360
   and _af2["bilan"] == {"wifi": 2} and _fa2["Hotte"]["avec_d_autres"] == 2 and _fa2["Hotte"]["seul"] == 6
   and not any("Radiateur Wi-Fi" in e["appareils"] for e in _af2["evenements"]),
   "fiabilité : appareil chronique (radiateur 5 min sur 6) tenu hors des regroupements → plus de fausses coupures générales")
ok("indisponible 83 % du temps" in _rf2 and "toutes les 6 min" in _rf2 and "2 coupures Wi-Fi générales" in _rf2 and "Dernières :" in _rf2
   and "Hotte (2)" in _rf2 and "son appairage n'a jamais abouti" in _rf2 and "une pile neuve n'y change rien" in _rf2
   and "« Détecteur » (MQTT) : 150 coupures à lui seul" in _rf2 and "aucune ces dernières 24 h" in _rf2,
   "fiabilité : conclusions (chronique et son cycle, dates des coupures générales, ré-appairage, appareil calmé)")
_md3 = rapport.fiabilite_md(_af2)
ok(any("Appareils chroniques" in l and "Radiateur Wi-Fi" in l for l in _md3) and any("chronique, 83 % du temps, cycle 6 min" in l for l in _md3),
   "rapport : appareils chroniques et colonne 24 h")
_ap3 = {"0x1": {"ieeeAddr": "0x1", "friendlyName": "Coordinator", "type": "Coordinator"}, "0x2": {"ieeeAddr": "0x2", "friendlyName": "Lampe", "type": "Router"}}
_c3 = zigbee.lire_carte({"data": {"value": {"nodes": list(_ap3.values()), "links": [
    {"source": {"ieeeAddr": "0x2"}, "target": {"ieeeAddr": "0x1"}, "linkquality": 100, "depth": 15, "relationship": 2}]}}}, {})
ok(_c3["Lampe"]["profondeur"] is None, "zigbee : profondeur 15 = inconnue (plus de faux « 4 relais ou plus »)")
_rz3 = " ".join(r["texte"] for r in zigbee.recommandations({"pont": {}, "resume": {"routeurs": 10, "terminaux": 5}, "broker": {}, "appareils": [
    {"nom": "Fenêtre WC", "type": "EndDevice", "alimentation": "Battery", "dispo": "offline", "interview": False, "coupures_7j": 1, "echecs_7j": 0,
     "lqi": None, "lqi_moy_24h": None, "batterie": None, "batterie_basse": None, "profondeur": None, "enfants": 0}]}))
ok("appairage n'a jamais abouti" in _rz3 and "pile vide" not in _rz3, "zigbee : appareil hors ligne à l'appairage inachevé → ré-appairer, pas « pile vide »")

# 0.11.1 : écoute MQTT PAR Home Assistant quand le Supervisor ne donne pas les identifiants du broker
class FakeHAMqtt(FakeHA):
    """Faux WebSocket HA : mqtt/subscribe (messages retenus envoyés après le résultat), ping, mqtt.publish → carte."""
    def run(self):
        c, _ = self.srv.accept()
        req = b""
        while b"\r\n\r\n" not in req:
            req += c.recv(1024)
        key = [l.split(b": ")[1] for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")][0]
        acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n")
        self.send(c, {"type": "auth_required"}); self.recv(c); self.send(c, {"type": "auth_ok"})
        self.abos, self.publies, self.pings = {}, [], 0
        retenus = {"zigbee2mqtt/bridge/state": '{"state":"online"}',
                   "zigbee2mqtt/bridge/devices": json.dumps([{"friendly_name": "Coordinator", "type": "Coordinator", "ieee_address": "0x00124b0000000000"},
                                                             {"friendly_name": "Lampe salon", "type": "Router", "ieee_address": "0x00124b0000000009",
                                                              "interview_completed": True, "definition": {"model": "X", "vendor": "Y", "exposes": ["e" * 50] * 400}}]),
                   "zigbee2mqtt/Lampe salon/availability": '{"state":"online"}'}
        try:
            while True:
                op, d = self.recv(c)
                if op == 8:
                    break
                m = json.loads(d)
                if m["type"] == "mqtt/subscribe":
                    if m["topic"] == "+/refus":
                        self.send(c, {"id": m["id"], "type": "result", "success": False, "error": {"code": "unknown_command", "message": "Unknown command."}})
                        continue
                    self.abos[m["id"]] = m["topic"]
                    self.send(c, {"id": m["id"], "type": "result", "success": True, "result": None})
                    if m["topic"] == "zigbee2mqtt/#":
                        for t, pl in retenus.items():
                            self.send(c, {"id": m["id"], "type": "event", "event": {"topic": t, "payload": pl, "qos": 0, "retain": True}})
                elif m["type"] == "ping":
                    self.pings += 1; self.send(c, {"id": m["id"], "type": "pong"})
                elif m["type"] == "call_service" and m["domain"] == "mqtt" and m["service"] == "publish":
                    self.publies.append(m["service_data"])
                    self.send(c, {"id": m["id"], "type": "result", "success": True, "result": {"context": {}}})
                    zid = [i for i, t in self.abos.items() if t == "zigbee2mqtt/#"][0]
                    self.send(c, {"id": zid, "type": "event", "event": {"topic": "zigbee2mqtt/bridge/response/networkmap", "retain": False, "qos": 0,
                                  "payload": json.dumps({"status": "ok", "data": {"type": "raw", "value": {"nodes": [
                                      {"ieeeAddr": "0x00124b0000000000", "friendlyName": "Coordinator", "type": "Coordinator"},
                                      {"ieeeAddr": "0x00124b0000000009", "friendlyName": "Lampe salon", "type": "Router"}], "links": [
                                      {"source": {"ieeeAddr": "0x00124b0000000009"}, "target": {"ieeeAddr": "0x00124b0000000000"},
                                       "linkquality": 140, "depth": 1, "relationship": 1}]}}})}})
                else:
                    self.send(c, {"id": m["id"], "type": "result", "success": False, "error": {"message": "inconnu"}})
        except (EOFError, OSError):
            pass


_ws_avant = (os.environ.get("HA_MAISON_WS_URL"), os.environ.get("HA_MAISON_WS_TOKEN"))
_fm = FakeHAMqtt(); _fm.start()
os.environ["HA_MAISON_WS_URL"] = f"ws://127.0.0.1:{_fm.port}/websocket"; os.environ["HA_MAISON_WS_TOKEN"] = "TOKEN"
os.environ.pop("SUPERVISOR_TOKEN", None)
_zb = zigbee.Zigbee(); _zb.conf = {"base_topic": "zigbee2mqtt"}
_zb.verrou = threading.Lock()
_cz, _srcz = _zb._connecter(["zigbee2mqtt/#", "$SYS/broker/#", *zigbee.STATUT_TOPICS])
_msgs = []
for _ in range(10):
    _m = _cz.recevoir(2)
    if _m is None:
        break
    _msgs.append(_m)
ok(_srcz == "ha" and _zb.service_erreur == "pas de jeton Supervisor" and len(_fm.abos) == 6
   and [m[0] for m in _msgs] == ["zigbee2mqtt/bridge/state", "zigbee2mqtt/bridge/devices", "zigbee2mqtt/Lampe salon/availability"]
   and len(json.loads(_msgs[1][1])[1]["definition"]["exposes"]) == 400,
   "zigbee : sans identifiants du Supervisor → écoute par Home Assistant (abonnements, messages retenus, message de grande taille)")
_ez2 = zigbee.etat_vide()
for _m in _msgs:
    zigbee.traiter(_ez2, "zigbee2mqtt", _m[0], _m[1], 1000.0)
_zb.etat, _zb.client, _zb.connecte, _zb.source = _ez2, _cz, True, _srcz
_rc = _zb.demander_carte()
_cz.ping()
_rep2 = None
for _ in range(10):
    _m = _cz.recevoir(2)
    if _m is None:
        break
    _r = zigbee.traiter(_ez2, "zigbee2mqtt", _m[0], _m[1], 1001.0)
    if _r is not None:
        _zb._carte_recue(_r, 1001.0)
        _rep2 = _r
_an2 = _zb.analyse()
ok("demandée" in _rc["message"] and _fm.publies and _fm.publies[0]["topic"] == "zigbee2mqtt/bridge/request/networkmap"
   and json.loads(_fm.publies[0]["payload"]) == {"type": "raw", "routes": False} and _rep2 is not None
   and _an2["source"] == "ha" and _an2["resume"]["total"] == 1 and _an2["appareils"][0]["parent"] == "Coordinator" and _fm.pings == 1,
   "zigbee : carte du réseau demandée par mqtt.publish de HA, réponse reçue, source « ha » dans l'analyse")
try:
    _cz.abonner(["+/refus"]); ok(False, "un abonnement refusé par HA aurait dû lever une erreur")
except ConnectionError as _e:
    ok("Unknown command" in str(_e) and "intégration MQTT" in str(_e), "zigbee : refus d'abonnement de HA expliqué (intégration MQTT absente)")
_cz.fermer()
_md2 = rapport.zigbee_md(zigbee.masquer(_an2))
ok(any("Connexion : écoute par Home Assistant" in l and "pas de jeton Supervisor" in l for l in _md2), "rapport : source de la connexion Zigbee et cause côté Supervisor")


class _FauxSup(threading.Thread):
    def __init__(self, code, corps):
        super().__init__(daemon=True)
        import http.server as _hs
        outer = self

        class H(_hs.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.auth = self.headers.get("Authorization")
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(json.dumps(corps).encode())

            def log_message(self, *a):
                pass
        self.h = _hs.HTTPServer(("127.0.0.1", 0), H); self.port = self.h.server_address[1]

    def run(self):
        self.h.handle_request()


os.environ["SUPERVISOR_TOKEN"] = "JETON"
_fs = _FauxSup(403, {"result": "error", "message": "No access to mqtt service!"}); _fs.start()
_j403 = zigbee._supervisor(f"http://127.0.0.1:{_fs.port}/services/mqtt")
_fs2 = _FauxSup(200, {"result": "ok", "data": {"available": False}}); _fs2.start()
_orig_sup = zigbee._supervisor
zigbee._supervisor = lambda url: _orig_sup(f"http://127.0.0.1:{_fs2.port}/services/mqtt")
_sv = zigbee.service_mqtt()
zigbee._supervisor = _orig_sup
os.environ.pop("SUPERVISOR_TOKEN", None)
ok(_j403 == (None, "HTTP 403 : No access to mqtt service!") and _fs.auth == "Bearer JETON" and _sv == (None, "aucun broker déclaré au Supervisor"),
   "zigbee : cause réelle du refus du Supervisor affichée (HTTP 403 + message, broker non déclaré)")
for _k, _v in zip(("HA_MAISON_WS_URL", "HA_MAISON_WS_TOKEN"), _ws_avant):
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v

_cfgy = yaml.safe_load((ROOT / "ha_maison_sync" / "config.yaml").read_text(encoding="utf-8"))
ok(_cfgy["schema"]["reseau_test_debit_heures"] == "int(0,168)?" and _cfgy["options"]["reseau_test_debit_heures"] == 6,
   "option du test de débit : jusqu'à une semaine (72 h = tous les 3 jours possible), 6 h par défaut")

# ───────── 0.12.3 : Chromecast / Google Home par mDNS, adaptateur eBUS reconnu ─────────
import struct as _struct  # noqa: E402


def _nomdns(n):
    return b"".join(bytes([len(x)]) + x.encode() for x in n.split(".")) + b"\x00"


def _rr(nom_octets, typ, rd):
    return nom_octets + _struct.pack(">HHIH", typ, 0x8001, 120, len(rd)) + rd


_q = reseau.requete_mdns()
ok(_q[12:] == _nomdns("_googlecast._tcp.local") + _struct.pack(">HH", 12, 0x8001) and _struct.unpack(">6H", _q[:12])[2] == 1,
   "mDNS : requête PTR _googlecast._tcp avec réponse en unicast")
_inst = "Chromecast-abc._googlecast._tcp.local"
_hdr = _struct.pack(">6H", 0, 0x8400, 0, 1, 0, 3)
_ptr_rd = _nomdns(_inst)
_corps = _rr(_nomdns("_googlecast._tcp.local"), 12, _ptr_rd)
_off_inst = 12 + len(_nomdns("_googlecast._tcp.local")) + 10           # position du nom d'instance dans le PTR (pour la compression)
_txt = b"".join(bytes([len(x)]) + x for x in (b"id=0123456789abcdef0123456789ABCDEF", b"fn=Salon", b"md=Chromecast"))
_corps += _rr(bytes([0xC0 | (_off_inst >> 8), _off_inst & 0xFF]), 16, _txt)
_corps += _rr(bytes([0xC0 | (_off_inst >> 8), _off_inst & 0xFF]), 33, _struct.pack(">HHH", 0, 0, 8009) + _nomdns("abc.local"))
_corps += _rr(_nomdns("abc.local"), 1, bytes([192, 168, 1, 77]))
_m = reseau.lire_mdns(_hdr + _corps)
ok(_m["txt"][_inst.lower()]["id"] == "0123456789abcdef0123456789ABCDEF" and _m["srv"][_inst.lower()] == "abc.local"
   and _m["a"]["abc.local"] == "192.168.1.77", "mDNS : réponse lue (noms compressés, TXT, SRV, adresse)")
try:
    reseau.lire_mdns(_hdr + b"\xc0\x0c")      # pointeur qui boucle sur lui-même : refusé, pas de récursion infinie
    ok(False, "mDNS : pointeur en boucle accepté")
except (ValueError, _struct.error, IndexError):
    ok(True, "mDNS : réponse malformée refusée proprement")
_cfgc = _pl.Path(_tf.mkdtemp()); (_cfgc / ".storage").mkdir()
(_cfgc / ".storage" / "core.device_registry").write_text(json.dumps({"data": {"devices": [
    {"id": "c1", "name": "Chromecast Salon", "manufacturer": "Google Inc.", "model": "Chromecast", "connections": [],
     "identifiers": [["cast", "01234567-89ab-cdef-0123-456789abcdef"]], "config_entry_id": "k1"},
    {"id": "c2", "name": "Salon", "name_by_user": "Google Home Mini", "connections": [], "identifiers": [["cast", "ffffffff-0000-0000-0000-000000000000"]],
     "config_entry_id": "k1"}]}}))
(_cfgc / ".storage" / "core.config_entries").write_text(json.dumps({"data": {"entries": [{"entry_id": "k1", "domain": "cast", "data": {}}]}}))
(_cfgc / ".storage" / "core.entity_registry").write_text(json.dumps({"data": {"entities": [
    {"entity_id": "media_player.chromecast_salon", "device_id": "c1", "platform": "cast"}]}}))
_hc = {d["nom"]: d for d in reseau.appareils_ha(_cfgc, [], reseau.hotes_entrees(_cfgc), {"0123456789abcdef0123456789abcdef": "192.168.1.77"})}
ok(set(_hc) == {"Chromecast Salon"} and _hc["Chromecast Salon"]["ips"] == ["192.168.1.77"] and "cast" in _hc["Chromecast Salon"]["domaines"],
   "Chromecast : adresse trouvée par mDNS et reliée à l'appareil de HA par son uuid (celui qui ne répond pas reste sans adresse)")
_dE = reseau.deduire({"192.168.1.1": "aa:bb:cc:00:00:01", "192.168.1.50": "08:3a:f2:12:34:56", "192.168.1.51": "f0:99:b6:00:00:09"},
                     "192.168.1.1", [], {}, {}, {"192.168.1.51": "iPhone.home"}, {"192.168.1.50": "esp-eBus Adapter"}, [], _fab)
_ae = {a["ip"]: a for a in _dE["appareils"]}
ok(_ae["192.168.1.50"].get("fixe") and not reseau.prive(_ae["192.168.1.50"]) and _ae["192.168.1.50"]["surveille"]
   and reseau.prive(_ae["192.168.1.51"]) and not _ae["192.168.1.51"]["surveille"],
   "adaptateur eBUS : équipement fixe (suivi, détaillé dans l'export) ; un appareil inconnu reste privé")

# ───────── 0.12 : répéteur qui change d'adresse IP (redémarrage) ≠ coupure de 54 min ─────────
_M = "c4:e9:84:00:00:01"
_av = [{"cle": "ip:192.168.128.157", "role": "repeteur", "ip": "192.168.128.157", "mac": _M, "nom": "WA850RE", "via": "box"},
       {"cle": "ip:192.168.128.142", "role": "appareil", "ip": "192.168.128.142", "mac": _M, "nom": "Détecteur", "ha": True,
        "via": "ip:192.168.128.157"}]
_ap = [{"cle": "ip:192.168.129.40", "role": "repeteur", "ip": "192.168.129.40", "mac": _M, "nom": "TL-WA850RE", "via": "box"},
       {"cle": "ip:192.168.128.142", "role": "appareil", "ip": "192.168.128.142", "mac": _M, "nom": "Détecteur", "ha": True,
        "via": "ip:192.168.129.40"}]
ok(reseau.deplacements(_av, _ap) == {"ip:192.168.128.157": "ip:192.168.129.40"}, "0.12 : répéteur retrouvé à sa nouvelle adresse IP (même MAC)")
ok(reseau.deplacements(_av, _ap + [{"cle": "ip:192.168.129.41", "role": "appareil", "ip": "192.168.129.41", "mac": _M, "nom": "?"}]) == {},
   "0.12 : deux nouvelles adresses possibles → pas de rapprochement hasardeux")
# 0.12.5 : le répéteur ALTERNE entre deux adresses déjà connues (.157 ↔ .129.40) ; l'ancienne reste listée (absente)
_ap2 = [{"cle": "ip:192.168.128.157", "role": "appareil", "ip": "192.168.128.157", "mac": _M, "nom": "?", "vu_le": 900.0},
        {"cle": "ip:192.168.129.40", "role": "repeteur", "ip": "192.168.129.40", "mac": _M, "nom": "TL-WA850RE", "via": "box"},
        {"cle": "ip:192.168.128.142", "role": "appareil", "ip": "192.168.128.142", "mac": _M, "nom": "Détecteur", "ha": True}]
ok(reseau.deplacements(_av, _ap2, ["192.168.129.40", "192.168.128.157"]) == {"ip:192.168.128.157": "ip:192.168.129.40"}
   and reseau.deplacements(_ap2[1:], [dict(_av[0], vu_le=None), dict(_ap2[1], role="appareil", vu_le=1000.0)],
                           ["192.168.129.40", "192.168.128.157"]) == {"ip:192.168.129.40": "ip:192.168.128.157"},
   "0.12.5 : répéteur qui alterne entre deux adresses connues → suivi d'une adresse à l'autre (dans les deux sens)")
ok(reseau.deplacements(_av, [dict(_av[0], vu_le=None)] + _ap2[1:], ["192.168.129.40", "192.168.128.157"]) == {},
   "0.12.5 : ancienne adresse toujours présente et toujours répéteur → pas de déplacement")
_dR = reseau.deduire({"192.168.1.1": "aa:bb:cc:00:00:01", "192.168.1.40": _M, "192.168.1.57": _M, "192.168.1.42": _M},
                     "192.168.1.1", [], {}, {"192.168.1.57": {"friendlyName": "Range Extender"}}, {"192.168.1.40": "TL-WA850RE.home"},
                     {}, [], _fab, (), {"192.168.1.57": 900.0})
ok(next(a for a in _dR["appareils"] if a["role"] == "repeteur")["ip"] == "192.168.1.40",
   "0.12.5 : l'ancienne adresse d'un répéteur (absente du balayage) ne lui est plus attribuée")
_dg = reseau.Diagnostic()
_dg.choix = {"appareils": {"ip:192.168.128.157": {"nom": "Répéteur cuisine", "role": "repeteur"}}, "bssid": {}}
_dg.etat = {"deduit": {"appareils": _av, "points_acces": []}, "arp": {"192.168.129.40": _M, "192.168.128.142": _M}, "reseau": {}}
_dg.mesures = {"ip:192.168.128.157": {"nom": "WA850RE", "type": "repeteur", "pannes": [[1000.0, None]], "echecs": 200},
               "ip:192.168.128.142": {"nom": "Détecteur", "type": "appareil", "pannes": [], "par_ap": [[0, "ip:192.168.128.157", 10, 0, 0]]}}
_orig_ded = reseau.deduire
_appels = []
reseau.deduire = lambda *a, **k: (_appels.append(dict(a[3]["appareils"])), {"appareils": _ap, "points_acces": []})[1]
_dg._deduire()
reseau.deduire = _orig_ded
_stm = _dg.mesures.get("ip:192.168.129.40") or {}
ok("ip:192.168.128.157" not in _dg.mesures and _stm.get("pannes", [[0, 0]])[-1][1] is not None and _stm["pannes"][-1][2:] == ["ip"]
   and _dg.mesures["ip:192.168.128.142"]["par_ap"][0][1] == "ip:192.168.129.40",
   "0.12 : historique du répéteur gardé, « coupure » close et marquée changement d'adresse, pertes par point d'accès suivies")
ok(_dg.choix["appareils"].get("ip:192.168.129.40", {}).get("nom") == "Répéteur cuisine" and len(_appels) == 2
   and not _dg.etat.get("changements_ap") and _dg.etat["changements_ip"][0][2:] == ["192.168.128.157", "192.168.129.40"],
   "0.12 : nom choisi déplacé, pas de faux « changement de point d'accès » du détecteur, changement d'IP noté")
_evip = reseau.evenements({"r": {"pannes": [[1000.0, 4255.0, "ip"]]}}, {"r": {"nom": "WA850RE", "type": "repeteur", "via": "box"}}, 5000)
ok(_evip and _evip[0]["changement_ip"] and "autre adresse IP" in _evip[0]["quoi"], "0.12 : événement marqué « a changé d'adresse IP »")
_rcip = reseau.recommandations({"changements_ip": [[1000.0, "WA850RE", "192.168.128.157", "192.168.129.40"]], "points_acces": [], "appareils": [],
                                 "wifi": {}, "internet": {}, "bilan_7j": {}, "evenements": []})
ok(any("changé d'adresse IP 1 fois" in r["texte"] for r in _rcip), "0.12 : conclusion « a changé d'adresse IP (redémarré ?) »")
# 0.12.9 : deux coupures commencées à la même mesure, l'une finie, l'autre en cours (caméra muette) → plus de TypeError
_ev9 = reseau.evenements({"cam": {"pannes": [[1000.0, None]]}, "hotte": {"pannes": [[1000.0, 1300.0]]}, "tele": {"pannes": [[1000.0, None]]}},
                         {"cam": {"nom": "Camera-Entree", "type": "appareil", "via": "box"},
                          "hotte": {"nom": "Hotte", "type": "appareil", "via": "rep"},
                          "tele": {"nom": "Télé", "type": "appareil", "via": "box"}}, 5000)
ok(len(_ev9) == 1 and _ev9[0]["fin"] is None and sorted(_ev9[0]["cles"]) == ["cam", "hotte", "tele"],
   "0.12.9 : coupures de même début (une finie, une en cours) regroupées sans erreur")

# ───────── 0.12 : charge du Pi, tension du secteur, saturation Wi-Fi / Zigbee, carte ─────────
import charge, carte, rapport as _rap, urllib  # noqa: E402
from types import SimpleNamespace as _ns  # noqa: E402
_c1 = charge.lire_cpu("cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 2 3")
_c2 = charge.lire_cpu("cpu  300 0 200 900 200 0 0 0 0 0")
ok(_c1 == (200, 100, 1000) and charge.pourcent_cpu(_c1, _c2) == (50.0, 16.7) and charge.pourcent_cpu(_c2, _c1) == (None, None),
   "charge : processeur depuis /proc/stat (occupé, attente disque, compteurs remis à zéro)")
_mi = charge.lire_memoire("MemTotal:  8192000 kB\nMemFree: 100 kB\nMemAvailable:  4096000 kB\nSwapTotal: 204800 kB\nSwapFree: 102400 kB\n")
ok(_mi == {"total_mo": 8000, "dispo_mo": 4000, "swap_mo": 200, "swap_utilise_mo": 100} and charge.lire_memoire("") is None, "charge : mémoire depuis /proc/meminfo")
_sy = _pl.Path(_tf.mkdtemp())
for _rel, _v in (("class/thermal/thermal_zone0/type", "gpu-thermal"), ("class/thermal/thermal_zone0/temp", "40000"),
                 ("class/thermal/thermal_zone1/type", "cpu-thermal"), ("class/thermal/thermal_zone1/temp", "61250"),
                 ("devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "1500000"), ("devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq", "2400000"),
                 ("class/hwmon/hwmon0/name", "pwmfan"), ("class/hwmon/hwmon0/fan1_input", "3100"),
                 ("class/hwmon/hwmon1/name", "rpi_volt"), ("class/hwmon/hwmon1/in0_lcrit_alarm", "1")):
    (_sy / _rel).parent.mkdir(parents=True, exist_ok=True); (_sy / _rel).write_text(_v + "\n")
ok(charge.capteurs_systeme(_sy) == {"temp": 61.2, "freq": 1500, "freq_max": 2400, "ventilateur": 3100, "sous_tension": True}
   or charge.capteurs_systeme(_sy) == {"temp": 61.3, "freq": 1500, "freq_max": 2400, "ventilateur": 3100, "sous_tension": True},
   "charge : température du processeur (zone cpu), fréquence, ventilateur, sous-tension du Pi")
_t0 = 1_900_000_000
_mins = [[_t0 + i * 60, 95.0 if 10 <= i < 15 or 30 <= i < 32 else 20.0, 1.0, 55.0, 3000, 2400] for i in range(60)]
_pk = charge.pics(_mins)
ok(len(_pk) == 1 and _pk[0]["debut"] == _t0 + 600 and _pk[0]["fin"] == _t0 + 15 * 60 and _pk[0]["cpu_max"] == 95.0,
   "charge : pic = 3 min ou plus au-dessus de 90 % (un pic de 2 min ignoré)")
_tv = [(_t0 + i * 60, str(232 + (i % 3))) for i in range(300)] + [(_t0 + 300 * 60, "205.5"), (_t0 + 301 * 60, "233"), (_t0 + 302 * 60, "unavailable")]
_an_t = charge.analyser_tension(_tv, _t0 + 303 * 60)
ok(_an_t and _an_t["mediane"] == 233.0 and _an_t["min"] == 205.5 and len(_an_t["hors_norme"]) == 1 and _an_t["hors_norme"][0][2] == 205.5
   and len(_an_t["chutes"]) == 1 and charge.analyser_tension([(_t0 + i, "3.7") for i in range(20)], _t0 + 30) is None,
   "charge : tension du secteur (médiane, sortie de la norme 207–253 V, chute brutale ; une pile n'est pas le secteur)")
ok(charge.episodes_on([(1, "off"), (2, "on"), (5, "off"), (9, "on")]) == [[2, 5], [9, None]], "charge : périodes de sous-tension du Pi")
_ct = [[_t0 + i * 300, {"ccab4aaf_frigate": [60.0 + i, 900, "Frigate"], "core": [10.0, 700, "Home Assistant"]}] for i in range(10)]
_rc = charge.resume_conteneurs(_ct, _t0 + 3000)
ok(_rc[0]["nom"] == "Frigate" and _rc[0]["cpu_max"] == 69.0 and _rc[0]["part_pct"] == 87 and _rc[1]["mem_mo"] == 700,
   "charge : part de chaque add-on dans la charge (Frigate en tête)")
_cfg12 = _pl.Path(_tf.mkdtemp()); (_cfg12 / ".storage").mkdir()
(_cfg12 / ".storage" / "core.entity_registry").write_text(json.dumps({"data": {"entities": [
    {"entity_id": "sensor.hotte_cuisine_tension", "device_id": "d1", "original_name": "Tension", "original_device_class": "voltage", "unit_of_measurement": "V"},
    {"entity_id": "sensor.pile_tension", "device_id": "d2", "device_class": "voltage", "unit_of_measurement": "mV"},
    {"entity_id": "sensor.vieux_tension", "original_device_class": "voltage", "disabled_by": "user"},
    {"entity_id": "binary_sensor.rpi_power_status", "platform": "rpi_power"}]}}))
(_cfg12 / ".storage" / "core.device_registry").write_text(json.dumps({"data": {"devices": [{"id": "d1", "name": "Hotte cuisine"}]}}))
ok(charge.entites_tension(_cfg12) == ({"sensor.hotte_cuisine_tension": "Hotte cuisine Tension"}, "binary_sensor.rpi_power_status"),
   "charge : capteurs de tension du secteur et alimentation du Pi trouvés dans le registre")
(_cfg12 / ".storage" / "core.entity_registry").write_text(json.dumps({"data": {"entities": [
    {"entity_id": "sensor.telephone_x_batterie", "platform": "mobile_app"}, {"entity_id": "sensor.hotte_cuisine_tension", "platform": "tplink"}]}}))
_pv = charge.entites_privees(_cfg12)
ok(charge.masquer("sensor.telephone_x_batterie", _pv) == "sensor.(appareil personnel)" and charge.masquer("device_tracker.tel_y", _pv) == "device_tracker.(appareil personnel)"
   and charge.masquer("sensor.hotte_cuisine_tension", _pv) == "sensor.hotte_cuisine_tension",
   "charge : entités des téléphones jamais nommées dans la liste des entités bavardes")
_et = {"coeurs": 4, "minutes": [[_t0 + i * 60, 95.0 if i < 40 else 50.0, 2.0, 81.0 if i < 40 else 60.0, 300, 1500 if i < 40 else 2400] for i in range(120)],
       "heures": [], "conteneurs": _ct, "memoire": {"total_mo": 8000, "dispo_mo": 500, "swap_mo": 0, "swap_utilise_mo": 0},
       "systeme": {"temp": 60.0, "freq": 2400, "freq_max": 2400, "sous_tension": True}, "charge": [3.9, 3.5, 3.0],
       "base": {"t": _t0, "taille_mo": 900, "total_24h": 50000, "bavardes": [{"entite": "sensor.puissance", "lignes_24h": 30000, "par_h": 1250}],
                "tension": {"Hotte cuisine Tension": _an_t}, "tension_et_coupures": [], "pi_episodes": [[_t0, _t0 + 60]]}}
_anc = charge.analyser(_et, _t0 + 120 * 60, [(_t0 + 600, "Hotte")])
_txt = " ".join(r["texte"] for r in _anc["recommandations"])
ok(_anc["pi"]["cpu"]["minutes_90"] == 40 and len(_anc["pics"]) == 1 and _anc["pics"][0]["conteneurs"][0] == "Frigate"
   and _anc["recommandations"][0]["niveau"] == "important" and "Coral" in _txt and "Frigate" in _txt,
   "charge : processeur saturé → conclusion importante avec l'add-on responsable (Frigate → Coral)")
ok("sature" in _txt and "Mémoire du Pi presque pleine" in _txt and ("alimentation" in _txt.lower()) and "sensor.puissance" in _txt
   and _anc["coupures_et_cpu"] and _anc["coupures_et_cpu"][0]["quoi"] == "Hotte",
   "charge : mémoire, alimentation, entité trop bavarde et coupure pendant un pic signalées")
_md12 = "\n".join(_rap.charge_md(_anc))
ok("# Charge du Raspberry Pi" in _md12 and "Frigate" in _md12 and "SOUS-TENSION" in _md12 and "Hotte cuisine Tension" in _md12,
   "rapport : section « Charge du Pi » (add-ons, alimentation, tension du secteur)")

# 0.12.5 : 1500 MHz à 68 °C = repos du régulateur de fréquence, pas un bridage
_et2 = dict(_et, minutes=[[_t0 + i * 60, 55.0, 0.0, 68.8, 4000, 1500] for i in range(60)], memoire={"total_mo": 8000, "dispo_mo": 5000},
            systeme={"temp": 68.8, "freq": 2300, "freq_max": 2400, "sous_tension": False}, base={})
_an2 = charge.analyser(_et2, _t0 + 60 * 60)
ok(_an2["pi"]["frequence"]["min_occupe_24h"] is None and not any("bride" in r["texte"] for r in _an2["recommandations"]),
   "0.12.5 : Pi à 68,8 °C avec un cœur à 1500 MHz → pas de faux « il se bride »")
ok(_anc["pi"]["frequence"]["min_occupe_24h"] == 1500 and any("se bride" in r["texte"] for r in _anc["recommandations"]),
   "0.12.5 : à 81 °C, fréquence descendue en plein travail → bridage toujours signalé")

# saturation du Wi-Fi
_iw = ("Survey data from wlan0\n\tfrequency:\t\t\t2412 MHz\n\tnoise:\t\t\t\t-92 dBm\n\tchannel active time:\t\t1000 ms\n\tchannel busy time:\t\t300 ms\n"
       "Survey data from wlan0\n\tfrequency:\t\t\t2452 MHz [in use]\n\tnoise:\t\t\t\t-88 dBm\n\tchannel active time:\t\t2000 ms\n\tchannel busy time:\t\t1400 ms\n"
       "Survey data from wlan0\n\tfrequency:\t\t\t2457 MHz\n")
_sv = reseau.lire_survey(_iw)
ok(_sv[2452] == {"bruit": -88, "actif_ms": 2000, "occupe_ms": 1400, "en_cours": True} and _sv[2457]["actif_ms"] is None, "Wi-Fi : relevé « iw survey dump » lu")
_sv2 = {2412: dict(_sv[2412], actif_ms=2000, occupe_ms=400), 2452: dict(_sv[2452], actif_ms=3000, occupe_ms=2300)}
_oc = reseau.occupation(_sv, _sv2)
ok(_oc["2452"]["canal"] == 9 and _oc["2452"]["occupe_pct"] == 90.0 and _oc["2412"]["occupe_pct"] == 10.0 and "2457" not in _oc,
   "Wi-Fi : occupation du canal entre deux relevés (canal 9 occupé à 90 %)")
_ro = reseau.resume_occupation([[_t0, _oc], [_t0 + 900, reseau.occupation(None, _sv)]], _t0 + 1000)
ok(next(x for x in _ro if x["canal"] == 9)["occupe_max_pct"] == 90.0 and next(x for x in _ro if x["canal"] == 9)["occupe_moy_pct"] == 80.0,
   "Wi-Fi : résumé de l'occupation par canal (moyenne, maximum)")
ok(reseau.survey(None) == (None, "pas de puce Wi-Fi") and reseau.survey("wlan0", executer=lambda *a, **k: _ns(stdout="", stderr="command failed: Operation not supported (-95)"))[1].startswith("command failed"),
   "Wi-Fi : puce qui ne donne pas l'occupation → raison affichée")
_seaux = lambda lents, base=5.0, lent=60.0: [[_t0 + i * 600, 40, 40, 40 * (lent if i in lents else base), 0] for i in range(30)]
_mes = {"rep": {"seaux": _seaux({3, 4, 5, 20})}, "a1": {"seaux": _seaux({10, 11, 12}, 30.0, 400.0)}, "a2": {"seaux": _seaux({10, 11, 12}, 8.0, 200.0)},
        "tel": {"seaux": _seaux({10, 11, 12})}}
_cib = {"rep": {"type": "repeteur", "nom": "BrosTrend"}, "a1": {"type": "appareil", "nom": "Hotte", "via": "rep"},
        "a2": {"type": "appareil", "nom": "Lampe", "via": "rep"}, "tel": {"type": "appareil", "nom": "Tel", "via": "rep", "prive": True}}
_enc = reseau.encombrement(_mes, _cib, _t0 + 30 * 600)
ok(_enc["BrosTrend"]["liaison"]["part_lente_pct"] == round(100 * 4 / 30, 1) and _enc["BrosTrend"]["appareils"]["part_chargee_pct"] == 10.0
   and _enc["BrosTrend"]["appareils"]["derniers"] == [_t0 + 6000, _t0 + 6600, _t0 + 7200],
   "Wi-Fi : encombrement (liaison lente du répéteur, appareils ralentis ensemble, téléphones ignorés)")

# trafic Zigbee
_h0 = int(_t0 // 3600)
_ezt = {"appareils": {"Prise bavarde": {"msg_h": {str(_h0 - 1): 2000, str(_h0): 1000}}, "Capteur": {"msg_h": {str(_h0): 10}},
                      "Ancien": {"msg_h": {str(_h0 - 30): 99}}},
        "msg_min": {str(_t0 // 60 - 60 + i): (1200 if i == 7 else 10) for i in range(60)}}
_tz = zigbee.trafic(_ezt, _t0)
ok(_tz["appareils"][0] == {"nom": "Prise bavarde", "messages_24h": 3000, "par_h": 1500, "pire_h": 2000} and len(_tz["appareils"]) == 2
   and _tz["pire_min"] == 1200 and _tz["mesure_h"] == 1.0 and _tz["par_h"] == 1200 + 59 * 10,
   "Zigbee : trafic par appareil et du réseau (pire minute)")
_rz = zigbee.recommandations({"connecte": True, "appareils": [], "pont": {}, "resume": {"routeurs": 0, "terminaux": 0}, "trafic": _tz})
ok(any("Prise bavarde" in r["texte"] for r in _rz) and any("minute" in r["texte"] for r in _rz),
   "Zigbee : appareil trop bavard et pointe de trafic signalés")

# carte sur le plan
_plan = {"etages": [{"cle": "rez", "nom": "Rez", "vb": [0, 0, 1000, 600], "pieces": [
            {"id": "salon", "nom": "Salon", "zone_ha": "salon", "poly": [[0, 0], [500, 0], [500, 400], [0, 400]]},
            {"id": "cuisine", "nom": "Cuisine", "zone_ha": "cuisine", "poly": [[500, 0], [1000, 0], [1000, 400], [500, 400]]}]}],
         "reperes": [{"role": "box", "piece": "salon"}, {"motif": "WA850RE", "piece": "cuisine"}, {"role": "coordinateur", "piece": "salon"}]}
_rr = {"points_acces": [{"cle": "box", "nom": "Box", "role": "box", "stat": {"mesures": 100, "pertes_pct": 0}},
                        {"cle": "ip:1", "nom": "TL-WA850RE", "role": "repeteur", "modele": "WA850RE", "stat": {"mesures": 100, "pertes_pct": 6}}],
       "appareils": [{"cle": "ip:2", "nom": "Détecteur cuisine", "role": "appareil", "ha": True, "via": "ip:1", "rssi": -59, "stat": {"mesures": 50}},
                     {"cle": "ip:3", "nom": "iPhone de X", "role": "appareil", "ha": True, "domaines": ["device_tracker"], "via": "box"},
                     {"cle": "ip:4", "nom": "Inconnu", "role": "appareil", "via": "box"},
                     {"cle": "ip:5", "nom": "Badge", "role": "appareil", "ha": True, "via": "box", "rssi": -85, "stat": {"mesures": 50}}]}
_zz = {"coordinateur": "Coordinator", "pont": {"etat": "online", "canal": 11},
       "appareils": [{"nom": "Lampe salon", "type": "Router", "parent": "Coordinator", "lqi_parent": 200, "lqi": 200},
                     {"nom": "Fenêtre", "type": "EndDevice", "parent": "Lampe salon", "lqi_parent": 50, "dispo": "offline"},
                     {"nom": "Prise cuisine", "type": "Router", "parent": "Coordinator", "lqi_parent": 90}],
       "liens": {"Lampe salon": [["Coordinator", 200, "x"], ["Prise cuisine", 150, "y"]], "Prise cuisine": [["Lampe salon", 140, "y"]]}}
_nd, _lk = carte.noeuds_et_liens(_rr, _zz, {"Détecteur cuisine": "cuisine", "Lampe salon": "salon", "Fenêtre": "zone_inconnue"})
_noms = {n["nom"] for n in _nd}
ok("iPhone de X" not in _noms and "Inconnu" not in _noms and {"Box", "TL-WA850RE", "Détecteur cuisine", "Badge", "Coordinateur Zigbee", "Fenêtre"} <= _noms,
   "carte : téléphones et appareils inconnus jamais affichés")
_lkd = {(l["de"], l["a"], l["type"]): l for l in _lk}
ok(_lkd[("w:ip:2", "w:ip:1", "wifi")]["etat"] == "ok" and _lkd[("w:ip:5", "w:box", "wifi")]["etat"] == "bad" and _lkd[("w:ip:1", "w:box", "liaison")]["etat"] == "bad"
   and _lkd[("z:Fenêtre", "z:Lampe salon", "parent")]["etat"] == "bad" and len([l for l in _lk if l["type"] == "maillage"]) == 1,
   "carte : liaisons Wi-Fi (signal, répéteur → box), Zigbee (parent, LQI) et maillage sans doublon")
carte.placer(_plan, _nd, {"w:ip:5": {"etage": "rez", "x": 900, "y": 350}, "z:Fenêtre": {"etage": "inexistant", "x": 1, "y": 1}})
_pn = {n["nom"]: n for n in _nd}
ok(_pn["Box"]["piece"] == "salon" and _pn["TL-WA850RE"]["piece"] == "cuisine" and _pn["Coordinateur Zigbee"]["piece"] == "salon"
   and _pn["Détecteur cuisine"]["piece"] == "cuisine" and 500 < _pn["Détecteur cuisine"]["x"] < 1000
   and (_pn["Badge"]["place"], _pn["Badge"]["x"], _pn["Badge"]["piece"]) == ("manuel", 900, "cuisine") and _pn["Fenêtre"]["place"] == "a_placer",
   "carte : appareil dans la pièce de sa zone, box / répéteur / coordinateur à leur repère, position glissée gardée, sinon « à placer »")
_dans = [n for n in _nd if n.get("piece") == "salon"]
ok(len({(n["x"], n["y"]) for n in _dans}) == len(_dans), "carte : appareils d'une même pièce sans superposition")
(_cfg12 / ".storage" / "core.area_registry").write_text(json.dumps({"data": {"areas": [{"id": "salon", "name": "Salon", "floor_id": "rdc"},
    {"id": "garage", "name": "Garage"}]}}))
(_cfg12 / ".storage" / "core.floor_registry").write_text(json.dumps({"data": {"floors": [{"floor_id": "rdc", "name": "Rez", "level": 0}]}}))
_ph = carte.plan_de_ha(_cfg12)
ok([e["cle"] for e in _ph["etages"]] == ["rdc", "sans"] and _ph["etages"][0]["pieces"][0]["zone_ha"] == "salon", "carte : sans plan dans le dépôt, grille des pièces de HA")
_cr = carte.Carte()
ok(_cr.enregistrer({"cle": "w:ip:5", "etage": "rez", "x": "12.4", "y": 30})["message"] == "Position enregistrée."
   and json.loads((carte.DIR / "positions.json").read_text())["w:ip:5"] == {"etage": "rez", "x": 12, "y": 30}
   and _cr.enregistrer({"cle": "w:ip:5", "x": "abc"})["message"] == "Position invalide."
   and _cr.enregistrer({"cle": "w:ip:5", "retirer": True}) and "w:ip:5" not in _cr.positions,
   "carte : positions glissées enregistrées, invalides refusées, retour à la pièce")

_vd = carte.Carte().construire({"appareils": [], "points_acces": []}, {"appareils": [], "erreur": "broker injoignable"})
ok(not _vd["noeuds"] and "balayage" in _vd["vide"] and "broker injoignable" in _vd["vide"], "carte : carte vide expliquée (balayage en cours, Zigbee non connecté)")
_exc = _pl.Path(_tf.mkdtemp()); _lgc = []
carte.Carte().exporter(_exc, _rr, _zz, _lgc.append)
_cj = (_exc / "reseau" / "carte.json").read_text()
ok("iPhone" not in _cj and "ip:" not in _cj and "Détecteur cuisine" in _cj and json.loads(_cj)["liaisons"] and "🗺️" in _lgc[0],
   "carte : export carte.json (qui passe par qui, noms seulement, sans téléphone ni adresse)")
html_c = (ROOT / "ha_maison_sync" / "app" / "index.html").read_text(encoding="utf-8")
ok("touch-action:pan-x pan-y" in html_c and "#carteWrap.dep svg{touch-action:none}" in html_c and "rotate(90)" in html_c,
   "carte : défilement au doigt (bloqué seulement en mode Déplacer), plan pivoté sur téléphone")

# API de la charge et de la carte
server.charge.CH.etat = _et
(sync.REPO / "plan").mkdir(parents=True, exist_ok=True); (sync.REPO / "plan" / "maison.json").write_text(json.dumps(_plan))
_srv4 = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=_srv4.serve_forever, daemon=True).start()
_b4 = f"http://127.0.0.1:{_srv4.server_address[1]}/"
_gc = json.loads(_op.open(_b4 + "api/charge", timeout=10).read()); _gk = json.loads(_op.open(_b4 + "api/carte", timeout=10).read())
_gp = json.loads(_op.open(urllib.request.Request(_b4 + "api/carte/positions", data=json.dumps({"cle": "z:x", "etage": "rez", "x": 1, "y": 2}).encode(),
                                                 headers={"Content-Type": "application/json"}), timeout=10).read())
_ga4 = json.loads(_op.open(_b4 + "api/apercu", timeout=10).read())
_srv4.shutdown()
ok(_gc["ok"] and _gc["pics"] and _gk["ok"] and _gk["plan"]["etages"][0]["cle"] == "rez" and "noeuds" in _gk and _gp["ok"]
   and _ga4["charge"] and any(x["domaine"] == "charge" for x in _ga4["recommandations"]),
   "interface : API de la charge du Pi, de la carte (plan du dépôt), positions et vue d'ensemble")
html_ = (ROOT / "ha_maison_sync" / "app" / "index.html").read_text(encoding="utf-8")
ok(all(t in html_ for t in ('data-tab="carte"', 'data-tab="charge"', "api/carte", "api/charge", "api/carte/positions")) and "'/api/" not in html_,
   "interface : onglets Carte et Charge du Pi (chemins relatifs)")
_y = yaml.safe_load((ROOT / "ha_maison_sync" / "config.yaml").read_text())
ok(_y["options"]["charge_diagnostic"] is True and _y["schema"]["charge_diagnostic"] == "bool?", "config : option charge_diagnostic")

# ───────── 0.12.5 : ampoule WiZ en économie d'énergie ; adresse d'un appareil de HA gardée 24 h ─────────
_sw = {}
for i in range(10):
    reseau.ajouter_mesure(_sw, 1000.0 + i * 15, None, reseau.ECO_SEUIL)
ok(not _sw["pannes"], "0.12.5 : WiZ : 10 pings perdus (2 min 30) ne font pas une coupure")
for i in range(10, 25):
    reseau.ajouter_mesure(_sw, 1000.0 + i * 15, None, reseau.ECO_SEUIL)
ok(len(_sw["pannes"]) == 1 and _sw["pannes"][0][0] == 1000.0, "0.12.5 : WiZ : 5 min sans réponse = coupure (datée du premier ping perdu)")
_so = {"pannes": [[0.0, 60.0], [100.0, 500.0], [600.0, None]]}
reseau.oublier_courtes(_so, 300)
ok(_so["pannes"] == [[100.0, 500.0], [600.0, None]], "0.12.5 : WiZ : micro-coupures mesurées avant effacées, les vraies gardées")
ok(reseau.est_eco({"domaines": ["wiz"]}) and not reseau.est_eco({"domaines": ["esphome"]}), "0.12.5 : WiZ reconnue (domaine wiz)")
_memo = {}
_h1 = reseau.garder_ips([{"nom": "Détecteur", "macs": [], "ips": ["192.168.128.142"]}], _memo, 1000.0)
_h2 = reseau.garder_ips([{"nom": "Détecteur", "macs": [], "ips": []}], _memo, 2000.0)
_h3 = reseau.garder_ips([], _memo, 3000.0)
_h4 = reseau.garder_ips([], _memo, 1000.0 + 86400)
ok(_h1[0]["ips"] == ["192.168.128.142"] and _h2[0]["ips"] == ["192.168.128.142"] and _h2[0]["ip_gardee"]
   and _h3 and _h3[0]["ips"] == ["192.168.128.142"] and _h4 == [] and not _memo,
   "0.12.5 : adresse d'un appareil de HA (capteur IP indisponible) gardée 24 h, puis oubliée")

# ───────── 0.12.6 : « opération en cours » dit laquelle, depuis quand, et quoi faire si elle est bloquée ─────────
ok(server.prendre("/api/export", journal=False) and not server.prendre("/api/apply", journal=False)
   and "l'envoi vers GitHub" in server.occupe() and "moins d'une minute" in server.occupe() and "bloquée" not in server.occupe(),
   "0.12.6 : opération en cours nommée (l'envoi), depuis moins d'une minute")
_m = server.occupe(server.EN_COURS["depuis"] + 20 * 60)
ok("20 min" in _m and "Redémarrer" in _m, "0.12.6 : opération en cours depuis 20 min → redémarrer l'application conseillé")
server.rendre()
ok(not server.LOCK.locked() and not server.EN_COURS, "0.12.6 : verrou rendu, rien ne reste « en cours »")
server.prendre("/api/status", journal=False)
threading.Timer(0.3, server.rendre).start()
_t = _time.time()
ok(server.prendre("/api/export", journal=False, attendre_s=5) and _time.time() - _t < 4 and server.EN_COURS["quoi"] == "/api/export",
   "0.12.6 : l'envoi attend la fin d'une simple lecture de l'état au lieu d'échouer")
server.rendre()
server.prendre("/api/apply", journal=False)
_t = _time.time()
ok(not server.prendre("/api/export", journal=False, attendre_s=5) and _time.time() - _t < 1,
   "0.12.6 : derrière une vraie opération (application à HA), refus immédiat")
server.rendre()


# ───────── 0.12.7 : opérations en tâche de fond suivies par l'interface, durées des étapes, diagnostics bornés ─────────
ok(yaml.safe_load((ROOT / "ha_maison_sync" / "config.yaml").read_text())["version"] == "0.12.14", "0.12.14 : version")
_vrai_export = server.ACTIONS["/api/export"]
_feu = threading.Event()
def _faux_export(body):
    lg, et = sync.Run(), sync.Etapes()
    et("dépôt GitHub (récupération)"); lg("Dépôt prêt.")
    et("diagnostic réseau"); lg("🌐 diagnostic"); _feu.wait(10)
    lg(et.resume())
    return {"log": lg.lines, "etapes": et.durees}
server.ACTIONS["/api/export"] = _faux_export
_srv5 = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=_srv5.serve_forever, daemon=True).start()
_b5 = f"http://127.0.0.1:{_srv5.server_address[1]}/"
def _post5(chemin, corps):
    try:
        return json.loads(_op.open(_ur.Request(_b5 + chemin, data=json.dumps(corps).encode(), headers={"Content-Type": "application/json"}), timeout=10).read())
    except _ur.HTTPError as e:
        return dict(json.loads(e.read()), http=e.code)
_t = _time.time()
_r1 = _post5("api/export", {"force": False, "suivi": True})
ok(_r1["ok"] and _r1["job"]["id"] and not _r1["job"]["fin"] and _time.time() - _t < 3,
   "0.12.7 : « Envoyer » répond tout de suite (l'envoi tourne en tâche de fond)")
_time.sleep(0.4)
_r2 = _post5("api/export", {"force": False, "suivi": True})
ok(_r2["ok"] and _r2.get("deja") and _r2["job"]["id"] == _r1["job"]["id"],
   "0.12.7 : recliquer sur « Envoyer » pendant l'envoi le re-suit (plus d'erreur « opération déjà en cours »)")
_r3 = _post5("api/apply", {"suivi": True})
ok(not _r3["ok"] and _r3.get("http") == 409 and _r3["job"]["quoi"] == "/api/export" and "L'envoi vers GitHub est déjà en cours" in _r3["error"],
   "0.12.7 : « Appliquer » pendant un envoi : refus qui nomme l'envoi et le fait suivre")
_j = json.loads(_op.open(_b5 + "api/job", timeout=10).read())["job"]
ok(_j["etape"] == "diagnostic réseau" and "Dépôt prêt." in _j["lignes"] and _j["nom"] == "l'envoi vers GitHub",
   "0.12.7 : progression en direct (étape en cours, lignes du journal)")
_st = json.loads(_op.open(_b5 + "api/status?refresh=1", timeout=10).read())
ok(_st["ok"] and _st["occupe"]["quoi"] == "/api/export" and _st["job"]["id"] == _r1["job"]["id"],
   "0.12.7 : l'état se lit pendant l'envoi (sans erreur, sans toucher à git) et dit ce qui tourne")
_feu.set()
for _ in range(50):
    _j = json.loads(_op.open(_b5 + "api/job", timeout=10).read())["job"]
    if _j["fin"]:
        break
    _time.sleep(0.1)
ok(_j["fin"] and _j["ok"] and _j["resultat"]["log"][-1].startswith("⏱ Durée") and not server.LOCK.locked() and not server.EN_COURS,
   "0.12.7 : fin de l'envoi : résultat rendu, verrou libéré")
_feu.clear()
server.prendre("/api/status", journal=False)            # une lecture de l'état en cours : l'envoi attend son tour
_r4 = _post5("api/export", {"suivi": True})
_time.sleep(0.3)
_j = json.loads(_op.open(_b5 + "api/job", timeout=10).read())["job"]
ok(_r4["ok"] and _j["attente"] and not _j["fin"], "0.12.7 : derrière une lecture de l'état, l'envoi attend (affiché) au lieu d'échouer")
server.rendre(); _feu.set()
for _ in range(50):
    _j = json.loads(_op.open(_b5 + "api/job", timeout=10).read())["job"]
    if _j["fin"]:
        break
    _time.sleep(0.1)
ok(_j["fin"] and _j["ok"] and not _j["attente"], "0.12.7 : … puis l'envoi passe")
def _export_panne(body):
    sync.Run()("début"); raise sync.SyncError("git push a échoué : test")
server.ACTIONS["/api/export"] = _export_panne
_r5 = _post5("api/export", {"suivi": True})
for _ in range(50):
    _j = json.loads(_op.open(_b5 + "api/job", timeout=10).read())["job"]
    if _j["fin"]:
        break
    _time.sleep(0.1)
ok(_j["id"] == _r5["job"]["id"] and _j["ok"] is False and "git push" in _j["erreur"] and _j["lignes"] == ["début"] and not server.LOCK.locked(),
   "0.12.7 : envoi en échec : erreur et journal rendus, verrou libéré")
_r6 = _post5("api/export", {})                                          # ancienne interface (sans suivi) : toujours servie
for _ in range(20):                                                     # verrou rendu juste APRÈS la réponse (course de quelques ms)
    if not server.LOCK.locked():
        break
    _time.sleep(0.1)
ok(not _r6["ok"] and "git push" in _r6["error"] and not server.LOCK.locked(), "0.12.7 : appel direct (sans suivi) toujours accepté")
server.ACTIONS["/api/export"] = _vrai_export
_srv5.shutdown()
ok("api/job" in html_ or "api/job" in (ROOT / "ha_maison_sync" / "app" / "index.html").read_text(), "0.12.7 : l'interface suit api/job")

# diagnostics bornés : un diagnostic trop long est sauté, les autres sont exportés, rien n'arrive après coup
class _Lent:
    def exporter(self, ex, log):
        _time.sleep(2.5)
        (ex / "reseau").mkdir(parents=True, exist_ok=True); (ex / "reseau" / "diagnostic.json").write_text("{}")
        return {"x": 1}
    def analyse(self):
        return {}
class _Vite:
    def __init__(self, f): self.f = f
    def exporter(self, ex, log):
        (ex / "reseau").mkdir(parents=True, exist_ok=True); (ex / "reseau" / self.f).write_text('{"ok": 1}')
        return {"echantillons_24h": 1}
_sauv = (server.reseau.DIAG, server.charge.CH)
server.reseau.DIAG, server.charge.CH = _Lent(), _Vite("charge.json")
_ex9 = _pl.Path(_tf.mkdtemp()); _lg9 = []; _et9 = sync.Etapes()
_rap = server.sync  # noqa
import rapport as _rapM
_vrai_complet = _rapM.complet
_rapM.complet = lambda *a: "# rapport\n"
_t = _time.time()
sync.export_reseau(dict(sync.options(), reseau_diagnostic=True, zigbee_diagnostic=False, fiabilite_diagnostic=False, charge_diagnostic=True),
                   _ex9, _lg9.append, _et9, delai=1)
_dt = _time.time() - _t
_time.sleep(2.5)
ok(_dt < 2.4 and any("diagnostic réseau : trop long" in x for x in _lg9) and (_ex9 / "reseau" / "charge.json").exists()
   and not (_ex9 / "reseau" / "diagnostic.json").exists(),
   "0.12.7 : diagnostic trop long sauté (l'envoi continue), les autres exportés, rien d'écrit après coup")
ok([n for n, _ in _et9.durees][:2] == ["diagnostic réseau", "diagnostic charge du Pi"], "0.12.7 : durée de chaque diagnostic notée")
_rapM.complet = _vrai_complet
server.reseau.DIAG, server.charge.CH = _sauv
_e = sync.Etapes(); _e.durees = [["a", 1.0], ["git", 42.0], ["b", 7.3]]
ok(_e.resume().startswith("⏱ Durée") and "git 42 s, b 7 s" in _e.resume(), "0.12.7 : résumé des durées (étapes les plus longues)")

# ═══ 0.12.8 : caméras de Frigate (adresse attendue, changement d'adresse, RTSP du réseau) ═══
import cameras  # noqa: E402
ok(cameras.hote_de("rtsp://admin:p/a@ss@192.168.128.50:554/stream1") == ("rtsp", "192.168.128.50")
   and cameras.hote_de("ffmpeg:rtsp://u:p@cam.local/x#video=h264") == ("rtsp", "cam.local")
   and cameras.hote_de("exec:ffmpeg -i rtsp://10.0.0.5/live -c copy") == ("rtsp", "10.0.0.5")
   and cameras.hote_de("camera_entree") is None, "0.12.8 : hôte d'un flux (identifiants et chemin jamais gardés)")
_conf = {"cameras": {"camera_entree": {"ffmpeg": {"inputs": [{"path": "rtsp://127.0.0.1:8554/camera_entree?video=copy"}]}},
                     "terrasse": {"ffmpeg": {"inputs": [{"path": "rtsp://*:*@192.168.128.60:554/h264"}]}},
                     "vieille": {"enabled": False, "ffmpeg": {"inputs": [{"path": "rtsp://192.168.128.70/x"}]}}},
         "go2rtc": {"streams": {"camera_entree": ["rtsp://admin:secretXYZ@192.168.128.50:554/stream1", "ffmpeg:camera_entree#audio=opus"]}}}
_cf = cameras.cameras_frigate(_conf)
ok(_cf["camera_entree"]["hotes"] == ["192.168.128.50"] and _cf["camera_entree"]["go2rtc"] and _cf["terrasse"]["hotes"] == ["192.168.128.60"]
   and _cf["vieille"]["active"] is False and "secretXYZ" not in json.dumps(_cf), "0.12.8 : caméras de Frigate, flux go2rtc suivis, sans mot de passe")
ok(cameras.images_par_s({"cameras": {"camera_entree": {"camera_fps": 0.0}, "terrasse": {"camera_fps": 4.96}}}) == {"camera_entree": 0.0, "terrasse": 5.0},
   "0.12.8 : images reçues par caméra (stats de Frigate)")
_fr = {"etat": "ok", "cameras": cameras.resoudre_hotes(_cf, lambda n: {}), "images": {"camera_entree": 0.0, "terrasse": 5.0}}
_vie = lambda ip: False
# 1) la caméra répondait (MAC retenue), puis même MAC à une autre adresse : certain
_r1, _m1 = cameras.analyser(_fr, {"192.168.128.50": "aa:bb:cc:00:00:01", "192.168.128.60": "aa:bb:cc:00:00:02"}, {}, 1000, moi="192.168.129.28",
                            sonde_rtsp=lambda ip: False, sonde_vie=_vie, sonde_options=lambda ip: None)
ok(_m1["camera_entree"]["mac"] == "aa:bb:cc:00:00:01" and _r1["cameras"][0]["joignable"] is True
   and "pas d'images" in _r1["cameras"][0]["etat"], "0.12.8 : caméra joignable sans images → signalée, MAC retenue")
_r2, _m2 = cameras.analyser(_fr, {"192.168.129.12": "aa:bb:cc:00:00:01", "192.168.128.60": "aa:bb:cc:00:00:02"}, _m1, 2000, moi="192.168.129.28",
                            sonde_rtsp=lambda ip: ip == "192.168.129.12", sonde_vie=_vie)
_c2 = _r2["cameras"][0]
ok(_c2["nouvelle_adresse"] == "192.168.129.12" and _c2["preuve"].startswith("même MAC") and "192.168.128.50 → 192.168.129.12" in _c2["etat"]
   and cameras.ips_par_camera(_r2)["camera_entree"] == "192.168.129.12", "0.12.8 : changement d'adresse prouvé par la MAC")
_cc = cameras.conclusions(_r2)
ok(_cc and _cc[0][0] == "important" and "FIXE" in _cc[0][1] and not any("terrasse" in t for _, t in _cc),
   "0.12.8 : conclusion « corriger Frigate + adresse fixe », rien pour la caméra qui va bien")
# 2) pas de MAC connue : une seule caméra RTSP inconnue de Frigate → probable
_r3, _ = cameras.analyser(_fr, {"192.168.129.12": "aa:bb:cc:00:00:09", "192.168.128.60": "aa:bb:cc:00:00:02", "192.168.129.28": "dd:dd:dd:00:00:00"},
                          {}, 3000, moi="192.168.129.28", sonde_rtsp=lambda ip: ip in ("192.168.129.12", "192.168.129.28"), sonde_vie=_vie,
                          fab=lambda m: "TP-Link" if m and m.startswith("aa") else None)
ok(_r3["cameras"][0].get("nouvelle_adresse") == "192.168.129.12" and "probable" in _r3["cameras"][0]["preuve"]
   and _r3["rtsp_inconnues"] == [{"ip": "192.168.129.12", "fabricant": "TP-Link"}] and "camera_entree" not in cameras.ips_par_camera(_r3) or
   cameras.ips_par_camera(_r3)["camera_entree"] == "192.168.128.50", "0.12.8 : seule caméra RTSP inconnue = sans doute elle (le Pi lui-même exclu)")
# 3) rien sur le réseau
_r4, _ = cameras.analyser(_fr, {"192.168.128.60": "aa:bb:cc:00:00:02"}, {}, 4000, sonde_rtsp=lambda ip: False, sonde_vie=_vie)
ok("aucune autre caméra" in _r4["cameras"][0]["etat"] and _r4["cameras"][1]["etat"] == "ok", "0.12.8 : caméra absente du réseau (éteinte, figée)")
ok(any("Caméras (Frigate)" in x for x in cameras.rapport(_r2)) and any("A CHANGÉ" in x for x in cameras.rapport(_r2)), "0.12.8 : section du rapport")
# 4) lecture de Frigate : nom d'hôte de l'add-on injoignable → adresse donnée par le Supervisor
_cfgf = _pl.Path(_tf.mkdtemp()); (_cfgf / ".storage").mkdir()
(_cfgf / ".storage" / "core.config_entries").write_text(json.dumps({"data": {"entries": [
    {"entry_id": "EF", "domain": "frigate", "data": {"url": "http://ccab4aaf-frigate:5000"}}]}}))
_vus_url = []
def _gj(u, timeout=8):
    _vus_url.append(u)
    if "ccab4aaf-frigate" in u:
        raise OSError("nom inconnu")
    return _conf if u.endswith("/api/config") else {"cameras": {"camera_entree": {"camera_fps": 0}}}
def _sup(u, *a, **k):
    if u.endswith("/addons"):
        return {"status": 200, "json": {"data": {"addons": [{"slug": "ccab4aaf_frigate", "state": "started"}]}}}
    return {"status": 200, "json": {"data": {"ip_address": "172.30.33.5"}}}
_lf = cameras.lire_frigate(_cfgf, supervisor=_sup, get_json=_gj)
ok(_lf["etat"] == "ok" and _lf["entree"] == "EF" and "http://172.30.33.5:5000/api/config" in _vus_url and _lf["images"]["camera_entree"] == 0.0,
   "0.12.8 : Frigate lu par son API (adresse de l'add-on si son nom ne se résout pas)")
ok(cameras.lire_frigate(None)["etat"] == "absent", "0.12.8 : pas de Frigate → rien")
# 5) appareils de HA : la caméra Frigate prend SON adresse (plus celle du serveur Frigate)
(_cfgf / ".storage" / "core.device_registry").write_text(json.dumps({"data": {"devices": [
    {"id": "dcam", "name": "Camera-Entree", "identifiers": [["frigate", "EF:camera_entree"]], "config_entries": ["EF"]},
    {"id": "dsrv", "name": "Frigate", "identifiers": [["frigate", "EF"]], "config_entries": ["EF"]}]}}))
(_cfgf / ".storage" / "core.entity_registry").write_text(json.dumps({"data": {"entities": []}}))
_haf = {d["nom"]: d for d in reseau.appareils_ha(_cfgf, [], {"EF": ("172.30.33.5", "frigate")}, cams={"camera_entree": "192.168.129.12"})}
ok(_haf["Camera-Entree"]["ips"] == ["192.168.129.12"] and "frigate" in _haf["Camera-Entree"]["domaines"] and _haf["Frigate"]["ips"] == ["172.30.33.5"],
   "0.12.8 : caméra Frigate rattachée à sa propre adresse (diagnostic, carte, fiabilité)")
_rec = reseau.recommandations({"cameras": _r2})
ok(_rec and _rec[0]["niveau"] == "important" and "camera_entree" in _rec[0]["texte"], "0.12.8 : conclusion caméra en tête du diagnostic")

# ───── 0.12.10 ─────
# test de débit : fréquence réglée dans l'onglet Wi-Fi, prochain test d'après le DERNIER test (pas 15 min après chaque redémarrage)
_dd = reseau.Diagnostic()
_dd.choix = {"appareils": {}, "bssid": {}}
_dd.etat = {"debit": [{"t": 10_000.0, "mbps": 89.0}]}
_dd.debit_option, _dd.debit_h = 6, 6
ok(_dd.prochain_debit(12_000.0) == 10_000.0 + 6 * 3600, "0.12.10 : prochain test de débit = dernier test + fréquence (redémarrage sans test)")
ok(_dd.prochain_debit(10_000.0 + 7 * 3600) == 10_000.0 + 7 * 3600 + 900, "0.12.10 : test en retard → 15 min après le démarrage")
_dd.etat = {}
ok(_dd.prochain_debit(5000.0) == 5900.0, "0.12.10 : jamais testé → premier test 15 min après le démarrage")
_dd._prochain = {"debit": 1}
_rq = _dd.regler_debit({"heures": 72})
ok(_dd.debit_h == 72 and _dd.choix["debit_h"] == 72 and "tous les 3 jours" in _rq["message"] and _dd.debit_heures() == 72,
   "0.12.10 : fréquence réglée dans l'interface (gardée, l'emporte sur l'option)")
ok("invalide" in _dd.regler_debit({"heures": 500})["message"] and "invalide" in _dd.regler_debit({"heures": "x"})["message"] and _dd.debit_h == 72,
   "0.12.10 : fréquence hors bornes refusée")
_rq0 = _dd.regler_debit({"heures": 0})
ok(_dd.debit_h == 0 and _dd._prochain["debit"] == 0 and "coupé" in _rq0["message"], "0.12.10 : test automatique coupé (0)")
ok(reseau.libelle_frequence(6) == "toutes les 6 h" and reseau.libelle_frequence(24) == "tous les jours" and reseau.libelle_frequence(168) == "tous les 7 jours",
   "0.12.10 : libellés de fréquence")
ok("/api/reseau/debit_frequence" in server.RESEAU, "0.12.10 : route de la fréquence du test de débit")
ok("netDebitFreq" in (ROOT / "ha_maison_sync" / "app" / "index.html").read_text(), "0.12.10 : liste « Test automatique » dans l'onglet Wi-Fi")
# MAC complète jamais exportée (22/12 : « c4:e9:84:…:c6 a changé d'adresse IP » en clair dans rapport.md)
_anM = {"appareils": [], "points_acces": [], "evenements": [], "changements_ip": [[1000.0, "c4:e9:84:74:1b:c6", "192.168.128.158", "192.168.129.40"]],
        "recommandations": [{"niveau": "conseil", "texte": "« C4:E9:84:74:1B:C6 » a changé d'adresse IP 1 fois"}]}
_mM = reseau.masquer(_anM, "sel")
ok("74:1b:c6" not in json.dumps(_mM).lower() and "c4:e9:84:" in json.dumps(_mM).lower() and "74:1b:c6" not in reseau.rapport_md(_mM).lower(),
   "0.12.10 : MAC complète tronquée partout dans l'export (changements d'adresse, conclusions)")
# appareil passé de la box (sa MAC = sa clé) à un répéteur qui remplace les MAC (clé ip:) → même historique
_av = [{"cle": "aa:bb:cc:00:00:77", "ip": "192.168.128.77", "role": "appareil", "ha": False, "fixe": True, "nom": "esp-ebus"},
       {"cle": "ip:192.168.128.30", "ip": "192.168.128.30", "role": "appareil", "ha": True, "nom": "Détecteur"}]
_ap = [{"cle": "ip:192.168.128.77", "ip": "192.168.128.77", "role": "appareil", "ha": False, "fixe": True, "nom": "esp-eBus Adapter"},
       {"cle": "ip:192.168.128.30", "ip": "192.168.128.30", "role": "appareil", "ha": True, "nom": "Détecteur"}]
ok(reseau.bascules_cle(_av, _ap) == {"aa:bb:cc:00:00:77": "ip:192.168.128.77"}, "0.12.10 : appareil passé box → répéteur reconnu (même adresse)")
ok(reseau.bascules_cle(_av, _av) == {} and reseau.bascules_cle(_av, [dict(_ap[0], domaines=["mobile_app"])]) == {},
   "0.12.10 : rien sans changement de clé, jamais pour un téléphone")
_fs = reseau.fusion_stats({"pannes": [[100.0, 200.0]], "seaux": [[0, 1]], "par_ap": [[0, "box", 10, 1, 1]]},
                          {"pannes": [[300.0, None]], "seaux": [[3600, 2]], "par_ap": [[0, "rep", 5, 0, 0]], "echecs": 3})
ok(_fs["pannes"] == [[100.0, 200.0], [300.0, None]] and len(_fs["par_ap"]) == 2 and _fs["echecs"] == 3, "0.12.10 : historiques fusionnés")
# conseils : « impose-lui » seulement pour un ESPHome ; pas « maillon faible » ET « répond sans faute » pour le même répéteur
_taux = {"appareils": {"Hotte": {"WA850RE": {"heures": 10, "pertes_pct": 7.0, "coupures": 5, "coupures_h": 0.5},
                                 "BrosTrend": {"heures": 10, "pertes_pct": 0.1, "coupures": 0, "coupures_h": 0}},
                       "Détecteur": {"WA850RE": {"heures": 10, "pertes_pct": 7.0, "coupures": 5, "coupures_h": 0.5},
                                     "BrosTrend": {"heures": 10, "pertes_pct": 0.1, "coupures": 0, "coupures_h": 0}}},
         "points": {"WA850RE": {"heures": 20, "pertes_pct": 7.0, "coupures": 10, "coupures_h": 0.5},
                    "BrosTrend": {"heures": 20, "pertes_pct": 0.1, "coupures": 0, "coupures_h": 0}}}
_recC = reseau.recommandations({"appareils": [{"nom": "Hotte", "domaines": ["tapo"], "role": "appareil"},
                                              {"nom": "Détecteur", "domaines": ["esphome"], "role": "appareil"}],
                                "points_acces": [{"nom": "WA850RE", "role": "repeteur", "clients": [1, 2], "stat": {"mesures": 100, "pertes_pct": 0.6, "coupures": 4}}],
                                "par_point_d_acces": _taux})
_tx = " ".join(r["texte"] for r in _recC)
ok("« Hotte »" in _tx and "choisit seul" in _tx and "impose-lui « BrosTrend » (BSSID" in _tx
   and not any("Hotte" in r["texte"] and "impose-lui" in r["texte"] for r in _recC), "0.12.10 : « impose-lui » réservé aux ESPHome")
ok("maillon faible" in _tx and "répond lui-même sans faute" not in _tx, "0.12.10 : pas deux conclusions contradictoires pour un répéteur")
ok(reseau.defaut_surveille({"role_auto": "appareil", "ha": True, "domaines": ["frigate"]}), "0.12.10 : caméras Frigate mesurées par défaut")
# caméra joignable sans images : pourquoi ? (RTSP fermé / muet / répond) + journal de Frigate masqué
_r5, _ = cameras.analyser(_fr, {"192.168.128.50": "aa:bb:cc:00:00:01", "192.168.128.60": "aa:bb:cc:00:00:02"}, {}, 5000,
                          sonde_rtsp=lambda ip: False, sonde_vie=_vie, sonde_options=lambda ip: "fermé",
                          journal=lambda nom, ips: ["frigate : camera_entree: Unable to read frames"])
ok("FERMÉ" in _r5["cameras"][0]["etat"] and _r5["cameras"][0]["rtsp"] == "fermé" and _r5["cameras"][0]["journal"]
   and any("journal" in x for x in cameras.rapport(_r5)), "0.12.10 : caméra sans images — port RTSP fermé, journal joint")
_r6, _ = cameras.analyser(_fr, {"192.168.128.50": "aa:bb:cc:00:00:01", "192.168.128.60": "aa:bb:cc:00:00:02"}, {}, 5000,
                          sonde_rtsp=lambda ip: False, sonde_vie=_vie, sonde_options=lambda ip: "répond", journal=lambda nom, ips: [])
ok("serveur vidéo (RTSP) répond" in _r6["cameras"][0]["etat"] and "rtsp" not in _r6["cameras"][1], "0.12.10 : RTSP vivant → flux qui coupe ou identifiants")
_ml = cameras.masquer_ligne("2026-12-22 go2rtc rtsp://admin:secretXYZ@192.168.129.151:554/stream1 tuya://moi%40mail.be:Pw0rd@x?password=abc moi@mail.be 00:11:22:33:44:55")
ok("secretXYZ" not in _ml and "Pw0rd" not in _ml and "abc" not in _ml and "moi@mail.be" not in _ml and "33:44:55" not in _ml and "192.168.129.151" in _ml,
   "0.12.10 : journal de Frigate masqué (identifiants, e-mail, MAC)")
_jl = cameras.journal_camera("http://f", "camera_entree", ["192.168.128.50"],
                             get_text=lambda u: {"lines": ["autre caméra ok", "[ERROR] camera_entree: rtsp://u:p@192.168.128.50/x 401 Unauthorized"]} if u.endswith("frigate") else {"lines": []})
ok(_jl == ["frigate : [ERROR] camera_entree: rtsp://<masqué>@192.168.128.50/x 401 Unauthorized"], "0.12.10 : lignes du journal qui parlent de la caméra")
import socket as _sockR  # noqa: E402
_srvR = _sockR.socket(); _srvR.bind(("127.0.0.1", 0)); _srvR.listen(1); _port = _srvR.getsockname()[1]
def _rtsp_srv():
    c, _a = _srvR.accept(); c.recv(256); c.sendall(b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\n\r\n"); c.close()
threading.Thread(target=_rtsp_srv, daemon=True).start()
ok(cameras.options_rtsp("127.0.0.1", _port) == "répond", "0.12.10 : sonde RTSP (OPTIONS sans identifiant) → serveur vivant")
_srvR.close()
_s2 = _sockR.socket(); _s2.bind(("127.0.0.1", 0)); _p2 = _s2.getsockname()[1]; _s2.close()
ok(cameras.options_rtsp("127.0.0.1", _p2) == "fermé", "0.12.10 : sonde RTSP → port fermé")
# journal d'erreurs de HA : secours par le journal système (WebSocket) + raison exportée
_sl = sync.lignes_system_log([{"name": "homeassistant.components.mqtt", "message": ["Déconnecté du broker"], "level": "WARNING",
                               "source": ["components/mqtt/client.py", 512], "timestamp": 1797940000.0, "count": 3, "first_occurred": 1797930000.0,
                               "exception": "Traceback…\nConnectionRefusedError: refusé"}])
ok(len(_sl) == 2 and " WARNING [homeassistant.components.mqtt] (components/mqtt/client.py:512) Déconnecté du broker — 3 fois" in _sl[0]
   and "ConnectionRefusedError" in _sl[1] and sync.LOG_LEVEL.match(_sl[0]), "0.12.10 : journal système de HA mis au format du journal")
ok(sync.LOG_LEVEL_JOURNAL.search("déc. 22 14:01 homeassistant[61]: 2026-12-22 14:01:02.123 ERROR (MainThread) [x] y").group(1) == "ERROR",
   "0.12.10 : lignes du journal préfixées (journald) reconnues")

# ───── 0.12.11 ─────
# fiabilité : capteur « Connecté à Home Assistant » d'un ESPHome (« off » = déconnecté, jamais « indisponible »)
ok(fiabilite.est_statut({"entity_id": "binary_sensor.badge_connecte", "platform": "esphome", "original_device_class": "connectivity"})
   and not fiabilite.est_statut({"entity_id": "binary_sensor.porte", "platform": "zha", "original_device_class": "connectivity"}),
   "0.12.11 : capteur de connexion ESPHome reconnu")
ok(fiabilite.episodes([("off", 100.0), ("on", 400.0), ("unavailable", 500.0), ("on", 600.0), ("off", 900.0)], 0, 1000, "on", bas=("unavailable", "off"))
   == [[100.0, 400.0], [500.0, 600.0], [900.0, None]] and fiabilite.episodes([("off", 100.0), ("on", 400.0)], 0, 1000, "on") == [],
   "0.12.11 : « off » compté comme coupure pour le capteur de connexion seulement")
_cfS = _pl.Path(_tf.mkdtemp()); (_cfS / ".storage").mkdir()
(_cfS / ".storage" / "core.config_entries").write_text(json.dumps({"data": {"entries": [{"entry_id": "E", "domain": "esphome"}]}}))
(_cfS / ".storage" / "core.device_registry").write_text(json.dumps({"data": {"devices": [{"id": "b", "name": "Badge entrée", "primary_config_entry": "E"}]}}))
(_cfS / ".storage" / "core.entity_registry").write_text(json.dumps({"data": {"entities": [
    {"entity_id": "sensor.badge_signal", "device_id": "b", "entity_category": "diagnostic", "platform": "esphome"},
    {"entity_id": "binary_sensor.badge_connecte", "device_id": "b", "entity_category": "diagnostic", "platform": "esphome", "original_device_class": "connectivity"},
    {"entity_id": "sensor.badge_api", "device_id": "b", "entity_category": "diagnostic", "platform": "esphome"}]}}))
_infS = fiabilite.appareils(_cfS)
ok(_infS["b"]["entites"] == ["binary_sensor.badge_connecte"] and _infS["b"]["statut"], "0.12.11 : ESPHome suivi par son seul capteur de connexion")
# rapport : série de coupures du même appareil réunie
_evS = [{"debut": 1000.0 + i * 120, "duree_s": 45, "quoi": "Appareil seul : Badge", "appareils": ["Badge"]} for i in range(30)] \
     + [{"debut": 9000.0, "duree_s": 300, "quoi": "Wi-Fi général", "appareils": ["Hotte", "Télé"]},
        {"debut": 20000.0, "duree_s": 60, "quoi": "Appareil seul : Badge", "appareils": ["Badge"]}]
_lc = reseau.lignes_coupures(_evS)
ok(len(_lc) == 3 and "30 coupures (22 min au total)" in _lc[0] and "Wi-Fi général" in _lc[1] and "1.0 min" in _lc[2],
   "0.12.11 : série de coupures du même appareil sur une seule ligne")
# changements d'adresse : un répéteur = un groupe, nommé d'après le répéteur d'aujourd'hui
_gc = reseau.groupes_changements_ip([[1.0, "TP-LINK WA850RE", "192.168.129.40", "192.168.128.157"], [2.0, "TP-LINK WA850RE", "192.168.128.157", "192.168.128.158"],
                                     [3.0, "c4:e9:84:…#f49b80", "192.168.128.158", "192.168.129.40"], [4.0, "Box", "192.168.128.1", "192.168.128.2"]],
                                    [{"ip": "192.168.129.40", "nom": "TL-WA850RE", "role": "repeteur"}])
ok(len(_gc) == 2 and _gc[0][0] == "TL-WA850RE" and len(_gc[0][1]) == 3 and _gc[1][0] == "Box", "0.12.11 : changements d'adresse d'un même répéteur réunis")
# « impose-lui » : détecteur ESPHome passé en MQTT reconnu (Espressif + BSSID) ; rien s'il est déjà sur le meilleur
_tx2 = {"appareils": {"Détecteur": {"WA850RE": {"heures": 30, "pertes_pct": 5.8, "coupures": 28, "coupures_h": 0.7},
                                    "BrosTrend": {"heures": 3, "pertes_pct": 24.4, "coupures": 27, "coupures_h": 9.9}}}, "points": {}}
_r1 = " ".join(r["texte"] for r in reseau.recommandations({"appareils": [{"nom": "Détecteur", "domaines": ["mqtt"], "fabricant": "Espressif Inc.", "bssid": "c4:e9:84:00:00:01",
                                                                           "via_nom": "WA850RE", "role": "appareil"}], "points_acces": [], "par_point_d_acces": _tx2}))
_r2 = " ".join(r["texte"] for r in reseau.recommandations({"appareils": [{"nom": "Détecteur", "domaines": ["mqtt"], "fabricant": "Espressif Inc.", "bssid": "c4:e9:84:00:00:01",
                                                                           "via_nom": "BrosTrend", "role": "appareil"}], "points_acces": [], "par_point_d_acces": _tx2}))
ok("Détecteur" not in _r1 and "impose-lui « WA850RE » (BSSID" in _r2, "0.12.11 : ESPHome en MQTT reconnu, pas de conseil s'il est déjà sur le bon point d'accès")
ok('git("add", "-f", "exports/logs/errors.log")' in (ROOT / "ha_maison_sync" / "app" / "sync.py").read_text(), "0.12.11 : journal d'erreurs envoyé malgré « *.log » du .gitignore")

ok(sync.orphan_helpers([{"entity_id": "script.aspirateur_choisir_piece"}, {"entity_id": "script.aspirateur_choisir"}, {"entity_id": "script.mon_script"}],
                       [{"entity_id": "script.aspirateur_choisir_piece", "attributes": {"restored": True}}, {"entity_id": "script.aspirateur_choisir", "attributes": {}},
                        {"entity_id": "script.mon_script", "attributes": {"restored": True}}]) == ["script.aspirateur_choisir_piece"],
   "0.12.11 : orphelins des packages renommés (aspirateur), jamais un script à toi")


# 0.12.12 : journal d'erreurs — en-tête (source, lignes lues / gardées), vieux home-assistant.log ignoré, journal système ajouté
_tmpj = pathlib.Path(tempfile.mkdtemp())
_old_call, _old_ws = sync._call, sync.HAWebSocket
class _FWS:
    def __init__(self, timeout=20): pass
    def call(self, **m): return [{"name": "x.y", "message": ["Oups 192.168.1.2"], "level": "WARNING", "timestamp": 1766750000, "count": 3, "first_occurred": 1766700000}]
    def close(self): pass
sync.HAWebSocket = _FWS
_urls = []
def _fc(url, **k):
    _urls.append(url)
    return {"status": 200, "text": "2026-12-26 14:00:00.123 INFO (MainThread) [a] b\n2026-12-26 14:00:01.123 WARNING (MainThread) [c] d\n  suite\n2026-12-26 14:00:02.000 INFO (MainThread) [e] f\n"}
sync._call = _fc
_r = sync.collect_errors(_tmpj, why=[])
ok(_r.startswith("# Source : journal du Supervisor (core/logs?lines=5000) — 4 lignes lues, 2 gardées") and "[c] d" in _r and "  suite" in _r
   and "[a] b" not in _r and "3 fois depuis" in _r and "<ip>" in _r and "192.168" not in _r and "1 entrée(s)" in _r,
   "0.12.12 : journal d'erreurs avec sa source, ses lignes lues / gardées et le journal système de HA")
_f = _tmpj / "home-assistant.log"
_f.write_text("2026-01-01 00:00:00.000 ERROR (x) [y] vieux\n")
os.utime(_f, (0, 0))
_r = sync.collect_errors(_tmpj, why=[])
ok("vieux" not in _r and "home-assistant.log ignoré" in _r and "journal du Supervisor" in _r, "0.12.12 : home-assistant.log abandonné ignoré")
os.utime(_f, None)
_r = sync.collect_errors(_tmpj, why=[])
ok("vieux" in _r and "# Source : home-assistant.log" in _r, "0.12.12 : home-assistant.log récent toujours lu en premier")
_f.unlink()
sync._call = lambda url, **k: {"status": 200, "text": "2026-12-26 14:00:00.123 INFO (MainThread) [a] b\n"}
_r = sync.collect_errors(_tmpj, why=[])
ok("1 lignes lues, 0 gardées" in _r and "Oups" in _r, "0.12.12 : journal sans avertissement : il le dit (au lieu d'un fichier vide)")
class _KO:
    def __init__(self, timeout=20): raise OSError("refus")
sync.HAWebSocket = _KO
sync._call = lambda url, **k: None
ok(sync.collect_errors(_tmpj, why=[]) is None, "0.12.12 : aucune source → None (raison écrite par l'export)")
sync._call, sync.HAWebSocket = _old_call, _old_ws


# 0.12.12 : un ESPHome qui répond rarement (badge à −90 dBm) reste mesuré au ping ; s'il avait été classé « aucune », il est remis
_dgE = reseau.Diagnostic()
_dgE.etat = {"deduit": {"appareils": [
    {"cle": "b", "ip": "192.168.1.81", "nom": "Badge", "role": "appareil", "surveille": True, "via": "box", "domaines": ["esphome"], "ha": True},
    {"cle": "d", "ip": "192.168.1.82", "nom": "Détecteur", "role": "appareil", "surveille": True, "via": "box", "domaines": ["mqtt"], "ha": True,
     "fabricant": "Espressif", "bssid": "aa:bb:cc:dd:ee:ff"}], "points_acces": [], "bssid_sans_appareil": []},
    "methodes": {"d": {"methode": "aucune", "t": _time.time()}}}
_dgE.mesures["b"] = {}
for _i in range(200):
    reseau.ajouter_mesure(_dgE.mesures["b"], _now - 3000 + _i * 15, 3.0 if _i % 50 == 0 else None)
_chgE = _dgE.regler_mesures({"192.168.1.81", "192.168.1.82"}, choisir=lambda ip: None)
ok(_chgE == {"d": None} and "b" in _dgE.cibles() and "d" in _dgE.cibles() and _dgE.cibles()["d"]["esphome"],
   "0.12.12 : un ESPHome mal connecté reste mesuré au ping (ses coupures sont vraies)")
ok(not reseau.nom_utile("34-cd-b0-12-34-56") and not reseau.nom_utile("34cdb0123456") and not reseau.nom_utile("192-168-1-2")
   and reseau.nom_utile("esp-ebus") and reseau.nom_utile("NSPanel"), "0.12.12 : un nom DNS qui n'est qu'une MAC ou une IP est ignoré")


# 0.12.13 : Wi-Fi de la box coupé, un seul point d'accès qui garde les MAC → les appareils qui gardent leur MAC passent par lui
_fab.table.update({"681579": "BrosTrend Technology LLC"})
_ARPw = {"192.168.1.1": "aa:bb:cc:00:00:01", "192.168.1.253": "68:15:79:00:00:01",
         "192.168.1.10": "50:c7:bf:11:11:11", "192.168.1.20": "50:c7:bf:11:11:11", "192.168.1.21": "50:c7:bf:11:11:11",
         "192.168.1.40": "24:0a:c4:bb:bb:bb"}
_ptsW = [{"bssid": "68:15:79:00:00:02", "ssid": "MaisonWifi", "frequence": 2462, "dbm": -40},
         {"bssid": "aa:bb:cc:00:00:07", "ssid": "Invites", "frequence": 5180, "dbm": -40}]
_HAw = [dict(_HA[2], ips=["192.168.1.40"])]
_dW = reseau.deduire(_ARPw, "192.168.1.1", _HAw, {}, {}, {}, {"192.168.1.10": "TP-Link RE450", "192.168.1.253": "BrosTrend WiFi 6 Range Extender"},
                     _ptsW, _fab, ssids_ha=["MaisonWifi"])
_bW = {a["nom"]: a for a in _dW["appareils"]}
_apW = next(a for a in _dW["appareils"] if a["ip"] == "192.168.1.253")
ok(_apW["role"] == "repeteur" and _bW["Badge"]["via"] == _apW["cle"] and _bW["Badge"]["raison_via"].startswith("Wi-Fi de la box coupé"),
   "0.12.13 : Wi-Fi de la box coupé → l'appareil qui garde sa MAC passe par le seul point d'accès qui la garde")
_dW2 = reseau.deduire(_ARPw, "192.168.1.1", _HAw, {}, {}, {}, {"192.168.1.10": "TP-Link RE450", "192.168.1.253": "BrosTrend WiFi 6 Range Extender"},
                      _ptsW + [{"bssid": "aa:bb:cc:00:00:02", "ssid": "MaisonWifi", "frequence": 2437, "dbm": -45}], _fab, ssids_ha=["MaisonWifi"])
ok({a["nom"]: a for a in _dW2["appareils"]}["Badge"]["via"] is None, "0.12.13 : box qui émet encore le réseau de la maison → toujours « box ou … »")
# 0.12.13 : journal du Supervisor sans date (« WARNING (MainThread) [x] … ») reconnu ; sinon, exemples de lignes dans l'en-tête
_old_call, _old_ws = sync._call, sync.HAWebSocket
class _KO2:
    def __init__(self, timeout=20): raise OSError("refus")
sync.HAWebSocket = _KO2
sync._call = lambda url, **k: {"status": 200, "text": "INFO (MainThread) [a] b\nWARNING (MainThread) [c] d 10.0.0.5\n  suite\nINFO (MainThread) [e] f\n"}
_r = sync.collect_errors(pathlib.Path(tempfile.mkdtemp()), why=[])
ok("4 lignes lues, 2 gardées" in _r and "[c] d <ip>" in _r and "  suite" in _r, "0.12.13 : journal de HA OS sans date reconnu")
sync._call = lambda url, **k: {"status": 200, "text": "s6-rc: info: service x successfully started\nfoo bar\n"}
_r = sync.collect_errors(pathlib.Path(tempfile.mkdtemp()), why=[])
ok("0 gardées" in _r and "# Exemple de ligne lue : foo bar" in _r, "0.12.13 : format inconnu → exemples de lignes dans l'en-tête")
sync._call, sync.HAWebSocket = _old_call, _old_ws


# 0.12.14 : point d'accès câblé (Wi-Fi de la box coupé) — il est relié à la box par câble, le répéteur qui garde les MAC le répète
_pW = {p["ip"]: p for p in _dW["points_acces"]}
ok(_pW["192.168.1.253"]["cable"] and not _pW["192.168.1.10"]["cable"] and _pW["192.168.1.10"]["via"] == _apW["cle"]
   and _pW["192.168.1.10"]["via_nom"] == _apW["nom"],
   "0.12.14 : Wi-Fi de la box coupé → point d'accès câblé, l'autre répéteur le répète")
_dWn = reseau.deduire(_ARPw, "192.168.1.1", _HAw, {}, {"192.168.1.253": {"friendlyName": "WPS Access Point", "manufacturer": "", "modelName": "Wi-Fi Protected Setup Router"}},
                      {}, {"192.168.1.10": "TP-Link RE450"}, _ptsW, _fab, ssids_ha=["MaisonWifi"])
_apn = next(a for a in _dWn["appareils"] if a["ip"] == "192.168.1.253")
ok(_apn["nom"] == "Point d'accès BrosTrend" and _apn["role"] == "repeteur", "0.12.14 : « WPS Access Point » nommé d'après son fabricant")
_paC = [{"cle": "box", "nom": "Box", "role": "box", "clients": [], "stat": {}},
        {"cle": "ap", "nom": "Point d'accès BrosTrend", "role": "repeteur", "cable": True, "via": "box", "clients": ["tv"], "stat": {"pertes_pct": 3, "coupures": 4, "mesures": 900}},
        {"cle": "rep", "nom": "WA850RE", "role": "repeteur", "via": "ap", "traduit_mac": True, "clients": [], "stat": {"pertes_pct": 4, "coupures": 1, "mesures": 900}}]
_rC = " | ".join(r["texte"] for r in reseau.recommandations({"points_acces": _paC, "decouverte": 1, "periode": "depuis la remise à zéro du 28/12 20:15",
    "appareils": [{"nom": "Télé salon", "role": "appareil", "via": "tv_ap", "domaines": ["samsungtv"], "stat": {}}, 
                  {"nom": "Télé chambre", "role": "appareil", "via": "ap", "via_nom": "Point d'accès BrosTrend", "domaines": ["samsungtv"], "stat": {}}],
    "bilan_7j": {"repeteurs": {"WA850RE": 4}, "wifi": 3}, "changements_canal": [[1, "x", 1, 11]],
    "saturation": {"latence": {"WA850RE": {"liaison": {"part_lente_pct": 20, "latence_mediane_ms": 9, "pire_heure": 16, "pire_heure_ms": 40}},
                               "Ancien répéteur": {"liaison": {"part_lente_pct": 30, "latence_mediane_ms": 9, "pire_heure": 16, "pire_heure_ms": 40}}}}}))
ok("relié à la box par câble : ce n'est pas le Wi-Fi" in _rC and "Le relier à « Point d'accès BrosTrend » par câble" in _rC
   and "Liaison « WA850RE » ↔ « Point d'accès BrosTrend » encombrée" in _rC and "Ancien répéteur" not in _rC
   and "« Télé chambre » passe par « Point d'accès BrosTrend », relié à la box par câble" in _rC
   and "déjà relié à la box par câble : vérifie qu'il garde un canal FIXE" in _rC and "depuis la remise à zéro du 28/12 20:15" in _rC
   and "couper le Wi-Fi de la box" not in _rC,
   "0.12.14 : conseils adaptés au point d'accès câblé (pas de « saut Wi-Fi », répéteur relié à lui, période de la remise)")
# 0.12.14 : remise à zéro
import remise  # noqa: E402
_t0 = _time.time()
ok(remise.date() is None and remise.periode(_t0) == "en 7 jours" and remise.debut(_t0) == _t0 - 7 * 86400, "0.12.14 : sans remise à zéro, 7 jours")
_dg = reseau.Diagnostic()
_dg.etat.update(vus={"1.2.3.4": "aa"}, changements_canal=[[1, "b", 5, 9]], changements_ip=[[1, "r", "a", "b"]], methodes={"k": {"methode": "aucune"}},
                debit=[{"t": 1, "mbps": 80}], cameras_memo={"c": 1}, arp={"192.168.1.5": "aa:bb"})
_dg.mesures = {"k": {"pannes": [[1, 2]]}}
_dg.choix = {"appareils": {"k": {"nom": "Mon répéteur"}}, "bssid": {}}
_dg.remettre_a_zero()
ok(not _dg.mesures and "vus" not in _dg.etat and "changements_canal" not in _dg.etat and "methodes" not in _dg.etat
   and _dg.etat["debit"] and _dg.etat["cameras_memo"] and _dg.choix["appareils"]["k"]["nom"] == "Mon répéteur"
   and _dg.etat["arp_avant"] == ["192.168.1.5"], "0.12.14 : remise à zéro du Wi-Fi (historique effacé, réglages et débit gardés)")
remise.noter(_t0 - 3600)
ok(remise.periode(_t0).startswith("depuis la remise à zéro du ") and remise.debut(_t0) == _t0 - 3600 and remise.titre(_t0).startswith("depuis le "),
   "0.12.14 : période « depuis la remise à zéro »")
_infR = {"a": {"nom": "Badge", "transport": "wifi", "integration": "esphome"}, "b": {"nom": "Fenêtre WC", "transport": "zigbee", "integration": "mqtt"}}
_epsR = {"a": [(_t0 - 5 * 86400 + i * 600, _t0 - 5 * 86400 + i * 600 + 60) for i in range(40)] + [(_t0 - 1800, _t0 - 1700)],
         "b": [(_t0 - 6 * 86400, None)]}
_afR = fiabilite.analyser(_infR, _epsR, _t0, [], debut=remise.active(_t0))
_faR = {a["nom"]: a for a in _afR["appareils"]}
ok(_faR["Badge"]["coupures"] == 1 and _faR["Fenêtre WC"]["en_cours_depuis"] == _t0 - 6 * 86400 and _faR["Fenêtre WC"]["duree_s"] <= 3601
   and _afR["periode"].startswith("depuis la remise") and _afR["jours"] < 1,
   "0.12.14 : fiabilité comptée depuis la remise (panne en cours : vraie date de début gardée)")
_ezR = {"appareils": {"L": {"type": "Router", "transitions": [[_t0 - 3 * 86400, "offline"], [_t0 - 3 * 86400 + 60, "online"]],
                            "echecs": [[_t0 - 2 * 86400, "x"], [_t0 - 60, "y"]], "lqi_h": {}, "dispo": "online"}},
        "statuts": {"cuisine_detecteur/status": {"etat": "online", "transitions": [[_t0 - 86400, "offline"], [_t0 - 86000, "online"], [_t0 - 600, "offline"], [_t0 - 500, "online"]]}},
        "pont_etats": [], "echecs_pont": [], "broker_redemarrages": [_t0 - 86400]}
_azR = zigbee.analyser(_ezR, _t0)
ok(_azR["appareils"][0]["coupures_7j"] == 0 and _azR["appareils"][0]["echecs_7j"] == 1 and _azR["statuts"][0]["coupures_7j"] == 1
   and _azR["broker"]["redemarrages_7j"] == 0 and _azR["periode"].startswith("depuis la remise"),
   "0.12.14 : Zigbee / MQTT comptés depuis la remise à zéro")
remise._fichier().unlink()

print("\nÉCHECS :", fails or "aucun")
sys.exit(1 if fails else 0)
