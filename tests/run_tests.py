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
sync.export_reseau(dict(_o, reseau_diagnostic=False), _ex7, _lg6.append)
ok(not (_ex7 / "reseau").exists(), "réseau : option désactivée → ancien export retiré")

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
        "appareils": [], "wifi": {}, "bilan_7j": {}, "par_point_d_acces": dict(_tx, points=dict(_tx["points"], **{"Répéteur buanderie": dict(_tx["points"]["Répéteur buanderie"], heures=8.0)}))}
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

print("\nÉCHECS :", fails or "aucun")
sys.exit(1 if fails else 0)
