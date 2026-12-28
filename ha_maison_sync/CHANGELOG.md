## 0.12.14
- **🧹 Repartir de zéro** (Vue d'ensemble et onglet Wi-Fi). Après un changement du réseau (28/12 : BrosTrend en point d'accès câblé, Wi-Fi de la box coupé, répéteur déplacé), les coupures, changements de canal et d'adresse des 7 derniers jours décrivaient l'ancien réseau, et les conclusions étaient fausses. Le bouton efface cet historique : mesures et pertes par point d'accès, appareils vus seulement dans les 24 h (le répéteur « fantôme »), appareils classés « ne se laisse pas mesurer ». Les compteurs Zigbee / MQTT et la fiabilité repartent de ce moment ; une panne en cours garde sa vraie date de début. Les compteurs de coupures de HA sont remis à zéro aussi, si le bouton `input_button.maison_alertes_remise_a_zero` existe. Gardés : noms, rôles, positions sur la carte, tests de débit. Les conclusions disent « depuis la remise à zéro du … » au lieu de « en 7 jours ».
- **Point d'accès câblé reconnu.** Quand le Wi-Fi de la box est coupé, le seul point d'accès qui garde les MAC est relié à la box par câble ; les répéteurs le répètent. Les conseils changent en conséquence : plus de « saut Wi-Fi » pour la télé derrière lui, ni de « relier un répéteur par câble » quand c'est déjà fait. Le répéteur fragile est invité à se rapprocher du point d'accès qu'il répète, plus de la box.
- **« WPS Access Point » → « Point d'accès BrosTrend »** : un nom UPnP générique est remplacé par le fabricant.
- Les liaisons des répéteurs disparus (ancienne adresse) ne donnent plus de conseil.

## 0.12.13
- **BrosTrend en point d'accès, Wi-Fi de la box coupé (28/12).** Quand la box n'émet plus le réseau de la maison et qu'un seul point d'accès garde les MAC, les appareils qui gardent leur MAC sont rattachés à ce point d'accès, au lieu de « box, ou … ».
- **Canal de la maison jugé.** Si le réseau est déjà sur l'un des meilleurs canaux (11 le 28/12), l'application le dit au lieu de conseiller un autre canal. Elle donne aussi la largeur : 20 MHz en 2,4 GHz, 80 MHz en 5 GHz.
- **« Ne se laisse pas mesurer » réessayé chaque jour** (au lieu de chaque semaine). Le 28/12, la hotte avait été classée ainsi pendant la bascule.
- **Journal de HA sous HA OS** : les lignes sans date (« WARNING (MainThread) [...] ») sont reconnues. Le 28/12, 5 000 lignes lues et 0 gardée. Si un format reste inconnu, trois lignes d'exemple (masquées) sont ajoutées dans l'en-tête.

## 0.12.12
- **Journal d'erreurs : plus jamais vide sans explication.** Le 26/12, il est enfin arrivé, mais vide (0 ligne gardée, sans dire pourquoi). Maintenant :
  - une ligne d'en-tête dit d'où il vient et combien de lignes ont été lues et gardées ;
  - un vieux `home-assistant.log` abandonné est ignoré (HA OS ne l'écrit plus) ;
  - le journal du Supervisor est demandé sur 5 000 lignes (100 par défaut) ;
  - le journal système de HA (Paramètres → Système → Journaux : un avertissement ou une erreur par ligne, avec le nombre de fois) est toujours ajouté à la fin.
- **Appareils ESPHome toujours mesurés au ping.** Le badge, très mal connecté le 24/12 (signal jusqu'à −93 dBm), était classé « ne répond ni au ping ni en TCP, plus mesuré » : ses vraies coupures disparaissaient du diagnostic. Un ESPHome répond toujours au ping quand il est connecté ; ceux déjà mis de côté sont de nouveau mesurés.
- **Nom de l'adaptateur eBUS retrouvé.** La box le nommait par sa MAC : un nom DNS qui n'est qu'une MAC ou une adresse IP est ignoré, et le titre de sa page web (« esp-eBus Adapter ») est repris.
- Rapport : les changements d'adresse IP sont réunis par répéteur, sous un seul nom. Le WA850RE apparaissait sous trois noms, dont une MAC tronquée.

## 0.12.11
- **Journal d'erreurs de HA vraiment envoyé.** Le fichier `exports/logs/errors.log` était bien écrit, mais la règle « *.log » du `.gitignore` du dépôt l'excluait de chaque envoi. Il est maintenant ajouté quoi qu'il arrive.
- **Fiabilité des ESPHome (badge, NSPanel…) juste.** Leur capteur « Connecté à Home Assistant » est maintenant la mesure, et « déconnecté » compte comme une coupure. Avant, la fiabilité regardait deux capteurs de diagnostic qui ne passent presque jamais « indisponibles » ensemble : le 23/12, le badge était déconnecté des heures et n'avait que 7 coupures « d'une minute » en 7 jours.
- **Rapport lisible** : une série de coupures du même appareil tient sur une seule ligne, par exemple « 13:08 → 14:17 · 34 coupures (31 min au total) ». Le 23/12, 50 lignes du badge cachaient tout le reste de la semaine.
- Changements d'adresse d'un même répéteur réunis en une seule conclusion, sous le nom du répéteur. Avant : deux conclusions, dont une nommée par une MAC tronquée.
- « Impose-lui tel point d'accès » :
  - un ESPHome qui parle en MQTT (puce Espressif qui annonce son point d'accès) est reconnu ;
  - rien n'est conseillé quand l'appareil est déjà sur le meilleur point d'accès. Le 23/12, c'était le cas du détecteur de la cuisine, épinglé depuis le 19/12.
- « Maillon faible » : le chiffre qui le désigne (coupures avec ses appareils en 7 jours) vient en premier.
- Nettoyage : les automatisations, scripts et aides des packages **renommés** (aspirateur, `maison_`) restés « indisponibles » sont proposés à la suppression. Seulement ceux qu'aucun fichier ne fournit plus.

## 0.12.10
- **Fréquence du test de débit réglable dans l'onglet Wi-Fi** : liste « Test automatique » sur la carte « Débit » (jamais, 6 h, 12 h, 1, 2 ou 3 jours, une semaine). Elle l'emporte sur l'option `reseau_test_debit_heures` de la configuration. Le prochain test part du **dernier test fait** : redémarrer ou mettre à jour l'application n'en relance plus un 15 min après (le 22/12 : 4 tests en 7 h à cause des mises à jour).
- **Caméra joignable sans images : la cause est cherchée.** Le port vidéo (RTSP 554) est-il fermé ? Le serveur vidéo répond-il ? La question est posée sans identifiant, rien d'autre n'est envoyé. Les dernières lignes des journaux de Frigate et de go2rtc qui parlent de la caméra sont jointes, identifiants, e-mails et MAC masqués (onglet Réseau, `rapport.md`). Les caméras Frigate sont maintenant mesurées par défaut (ping toutes les 15 s).
- **Une MAC complète n'est plus jamais exportée.** Le 22/12, « … a changé d'adresse IP » donnait en clair dans `rapport.md` la MAC d'un répéteur qui n'avait pas encore de nom. Toutes les MAC restées dans un texte sont maintenant tronquées. Le répéteur garde aussi son nom (UPnP, page web) quand il change d'adresse.
- Appareil qui passe de la box à un répéteur (ou l'inverse) : **un seul historique**. Le 22/12, l'adaptateur eBUS apparaissait deux fois (« esp-ebus » et « esp-eBus Adapter »).
- Appareils d'un répéteur qui change d'adresse : plus de « appareils de ip:… ralentis ensemble ».
- Conclusions plus justes :
  - « impose-lui tel point d'accès » seulement pour un ESPHome (BSSID dans son firmware). Une prise Tapo, l'adaptateur eBUS ou une télé choisissent seuls : le conseil devient de rapprocher l'appareil ou d'éloigner le mauvais point d'accès ;
  - plus de « maillon faible » ET « répond lui-même sans faute » pour le même répéteur.
- **Journal d'erreurs de HA exporté de nouveau** (`exports/logs/errors.log`). Il n'avait jamais été exporté sous HA OS (pas de `home-assistant.log`, journaux du Supervisor refusés). Ajouts :
  - demande explicite au format texte ;
  - lignes préfixées par journald reconnues ;
  - en dernier recours, le journal système de HA (Paramètres → Système → Journaux), par le WebSocket ;
  - s'il reste introuvable, la raison est écrite dans le fichier.

## 0.12.9
- **Onglets Réseau et Carte de nouveau fonctionnels** (erreur « '<' not supported between instances of 'NoneType' and 'float' »). Quand deux appareils commençaient une coupure à la même mesure, l'un revenu et l'autre toujours absent (la caméra de l'entrée, suivie depuis la 0.12.8), le tri des coupures plantait. L'analyse du réseau échouait alors entièrement : onglets Réseau et Carte en erreur, `diagnostic.json`, `carte.json` et la section réseau de `rapport.md` plus exportés (rapport : « Pas encore d'analyse »).

## 0.12.8
- **Caméras de Frigate suivies par le diagnostic réseau.** L'application lit dans Frigate (son API interne, en lecture seule) l'adresse que Frigate attend pour chaque caméra, y compris derrière go2rtc, et le nombre d'images reçues. Elle ne garde que l'adresse IP ou le nom de l'appareil : jamais l'adresse complète du flux (qui peut contenir un identifiant ou un mot de passe).
  - Caméra qui **ne répond plus** à son adresse : l'application cherche où elle est passée. Elle la retrouve par sa MAC, retenue quand la caméra répondait (certain), sinon par les autres caméras RTSP du réseau inconnues de Frigate (probable). Exemple : « A CHANGÉ D'ADRESSE : 192.168.x.a → 192.168.x.b ».
  - Caméra **joignable mais sans images** : signalée (flux refusé ou caméra figée).
  - Nouvelle carte « Caméras (Frigate) » dans l'onglet Réseau, conclusion en tête de la vue d'ensemble, section dans `rapport.md` et `cameras` dans `diagnostic.json`.
  - Les caméras Frigate prennent **leur propre adresse** dans le diagnostic (avant, celle du serveur Frigate) : elles sont mesurées, placées sur la carte et comptées dans la fiabilité.
- Test de l'envoi en échec rendu fiable : il ne dépend plus du moment exact où le verrou est rendu.

## 0.12.7
- **Fin du blocage « une opération est déjà en cours »** à chaque « Envoyer ». L'envoi gardait la page en attente pendant toute sa durée. Si elle abandonnait (téléphone en veille, page rechargée, délai d'Ingress), l'envoi continuait en arrière-plan sans plus rien montrer, et chaque nouveau clic était refusé. Désormais :
  - l'envoi (comme l'application, le retour arrière…) tourne **en tâche de fond** et s'affiche **en direct** : étape en cours, durée, journal ;
  - un nouveau clic sur « Envoyer » pendant un envoi **le re-suit** au lieu d'échouer ;
  - recharger la page ou revenir plus tard retrouve l'opération en cours ;
  - l'état se lit même pendant une opération (plus d'erreur au rafraîchissement) ;
  - un envoi lancé pendant la relecture de l'état attend son tour (affiché) au lieu d'échouer.
- **Chaque diagnostic est borné** (2 min) : un diagnostic trop long est sauté pour cette fois (son ancien fichier reste) et l'envoi continue au lieu d'attendre indéfiniment.
- **Durée de chaque étape** de l'envoi : écrite dans le journal de l'application, résumée à la fin (« ⏱ Durée : … »), et notée dans `exports/envoi.json` (avec la version de l'application) pour repérer une étape lente.

## 0.12.6
- **« Opération en cours »** dit maintenant laquelle (envoi, application à HA, lecture de l'état…) et depuis combien de temps ; au-delà de 15 min, il conseille de redémarrer l'application. Début et fin de chaque opération (avec sa durée) sont écrits dans le journal.
- Un « Envoyer » qui tombe pendant la simple relecture de l'état (faite toutes les 2 min par l'interface) attend sa fin (au plus 90 s) au lieu d'échouer.

## 0.12.5
- **Répéteur qui alterne entre deux adresses IP** (celui de la cuisine passe de l'une à l'autre à chaque reconnexion) : suivi d'une adresse à l'autre même quand la nouvelle était déjà connue, et son ancienne adresse (absente du balayage) ne lui est plus attribuée. Ses statistiques ne sont plus coupées en deux sous deux noms.
- **Ampoules WiZ** : en économie d'énergie, elles ratent des pings sans décrocher (HA ne les voit jamais tomber) ; une coupure n'est comptée qu'après 5 min sans réponse, et leurs micro-« coupures » d'avant sont effacées.
- **Appareil de HA dont l'adresse vient d'un capteur** (détecteur de la cuisine en MQTT) : sa dernière adresse est gardée 24 h quand le capteur est indisponible, au lieu de le faire disparaître du diagnostic à chaque décrochage.
- Charge du Pi : plus de faux « il se bride » à 68 °C. Un cœur à 1500 MHz est le repos normal du Pi 5 ; le bridage n'est signalé qu'au-dessus de 75 °C.

## 0.12.4
- `reseau_test_debit_heures` accepte jusqu'à **168 h** (une semaine) au lieu de 48 : un test tous les 2 ou 3 jours suffit quand la ligne est stable (25 Mo par test).

## 0.12.3
- **Chromecast et Google Home** enfin reconnus dans le diagnostic Wi-Fi et sur la carte : HA ne garde pas leur adresse, l'application la demande au réseau (mDNS) et les relie à l'appareil de HA par leur identifiant. Ils sont mesurés (pertes, coupures) et on voit par quel point d'accès ils passent.
- **Adaptateur eBUS** reconnu à son nom : suivi et détaillé dans l'export comme un appareil de la maison (il n'est pas un appareil de HA, il était compté avec les appareils inconnus).

## 0.12.2
- **Plus de faux « à appliquer »** : l'envoi n'est plus bloqué quand GitHub a avancé seulement pour des notes, des scripts ou de la documentation (AGENTS.md, scripts/, docs/…) ; il ne l'est que si un fichier réellement appliqué à HA (thèmes, dashboards, packages, firmwares de `apply_extra.json`) a changé sur GitHub et diffère encore de HA, et le message nomme ces fichiers. Dans ce cas seulement, la tuile Synchro passe à l'orange ; « Derniers commits en attente » ne liste plus que les commits qui touchent ces fichiers. Les fichiers modifiés dans HA (à envoyer) sont affichés à part.
- Carte : un appareil glissé à la main garde sa pièce dans `exports/reseau/carte.json` (pièce où il a été posé).

## 0.12.1
- **Carte utilisable sur téléphone** : la page défile de nouveau quand le doigt est sur la carte (le défilement n'est bloqué qu'en mode « ✋ Déplacer ») ; sur un téléphone en portrait, le plan est **pivoté d'un quart de tour** (deux fois plus grand ; bouton « ↻ Tourner », choix gardé) ; appareils, noms et traits gardent une taille lisible et touchable quel que soit le zoom ; le détail d'un appareil s'affiche **en bas de l'écran** (✕ pour le fermer) ; un appui sur le fond désélectionne ; légende repliée.
- Carte vide : la raison est affichée (premier balayage en cours, Zigbee non connecté, cases Wi-Fi et Zigbee décochées) ; les cases Wi-Fi et Zigbee sont toujours cochées à l'ouverture.
- Les noms de pièces ne sont plus cachés par les appareils, à plat comme pivotés.
- Export : `exports/reseau/carte.json` — quel appareil passe par quelle box / quel répéteur / quel relais Zigbee, dans quelle pièce (noms seulement, sans adresse ni téléphone).

## 0.12.0
- **Nouveau : carte du réseau sur le plan de la maison** (onglet Carte). Le plan vient du dépôt (`plan/maison.json`, écrit par `scripts/plan_maison.py` du dépôt de config) ; sans lui, une grille des étages et pièces de HA. Chaque appareil est posé dans la pièce de sa zone de HA, relié à sa box / son répéteur (Wi-Fi, pointillés) ou à son relais Zigbee (trait plein), couleur = qualité de la liaison (signal Wi-Fi, pertes, LQI). Option « Maillage entre relais » (voisins Zigbee), noms, zoom. Un appui donne le détail (liaisons, signal, pile…). Mode « ✋ Déplacer » : glisser un appareil à sa vraie place (gardé dans l'application) ou dans le cadre « À placer » pour le remettre dans sa pièce. Téléphones jamais affichés.
- **Nouveau : charge du Raspberry Pi** (onglet Charge du Pi, option `charge_diagnostic`) : processeur, mémoire, échange, attente du disque, température, fréquence (bridage), ventilateur et **sous-tension** de l'alimentation chaque minute ; HA et chaque add-on toutes les 5 min (part de la charge, mémoire) ; **pics** de plus de 3 min au-dessus de 90 % avec les add-ons responsables, rapprochés des coupures d'appareils. Toutes les 3 h : entités qui écrivent le plus dans l'historique, taille de la base.
- **Nouveau : tension du secteur** : les capteurs de tension de HA (prises Tapo / Shelly…) sur 7 jours : médiane, minimum, maximum, sorties de la norme (207–253 V), chutes brutales, et les coupures d'appareils survenues au même moment.
- **Saturation du Wi-Fi** : occupation du canal mesurée par la puce du Pi (`iw survey`, si elle le permet) toutes les 15 min, bruit ; lenteur de la liaison de chaque répéteur ; appareils d'un même point d'accès ralentis ensemble (encombrement). Conclusions dans l'onglet Wi-Fi.
- **Trafic Zigbee** : messages par heure de chaque appareil et du réseau, pire minute ; appareils trop bavards (rapports trop fréquents) et réseau surchargé signalés.
- **Changement d'adresse IP ≠ coupure** : un répéteur qui redémarre et reprend une autre adresse n'est plus compté « coupé » jusqu'à son retour à l'ancienne ; ses mesures, son nom et son rôle le suivent, et la coupure est marquée « durée réelle inconnue ». Redécouverte anticipée quand la box ou un répéteur ne répond plus depuis 2 min. Conseil si un répéteur change souvent d'adresse.
- Export : `exports/reseau/charge.json` ; `rapport.md` gagne les sections « Saturation du Wi-Fi », « Trafic Zigbee » et « Charge du Pi ».

## 0.11.2
- **Fiabilité : plus de fausses coupures générales.** Un appareil « chronique » (indisponible plus d'un quart du temps ou plus de 30 coupures par jour, ex. un radiateur Tuya en nuage) n'est plus compté « avec » les autres : il fabriquait de fausses coupures Wi-Fi générales. Il a sa propre conclusion, avec son **cycle** s'il décroche comme une horloge.
- Coupures des **dernières 24 h et 6 h** pour chaque appareil (colonne « 24 h ») : un appareil réparé ne reste plus signalé comme instable sur ses 7 jours passés.
- Les coupures générales sont toutes exportées (plus seulement les 60 derniers regroupements, noyés par les paires d'appareils instables), avec leurs dates et les appareils le plus souvent touchés.
- Zigbee : un appareil hors ligne dont l'**appairage n'a jamais abouti** (interview inachevée) est signalé « à ré-appairer » au lieu de « pile vide » ; une profondeur 15 dans la carte (inconnue pour EmberZNet) n'est plus lue comme « 15 relais ».

## 0.11.1
- **Zigbee : connexion sans identifiants du broker.** Quand le Supervisor ne donne pas les identifiants MQTT (cas constaté : « identifiants refusés par le broker »), l'application écoute les mêmes messages **par Home Assistant** (WebSocket `mqtt/subscribe`, celui de l'intégration MQTT) ; la carte du réseau est alors demandée par le service `mqtt.publish`. Le bandeau de l'onglet Zigbee dit « Connecté via Home Assistant ».
- La **vraie cause** du refus du Supervisor est affichée (code HTTP et message, ou « aucun broker déclaré ») au lieu d'un message générique ; elle figure aussi dans `rapport.md`.

## 0.11.0
- **Nouvelle présentation** : bandeau d'état fixe (Synchro, Internet, Wi-Fi, Zigbee, Fiabilité — pastille verte / orange / rouge) et **onglets** (Vue d'ensemble, Synchro, Wi-Fi, Zigbee, Fiabilité, Outils). La **vue d'ensemble** tient sur un écran : une tuile par sujet et toutes les conclusions triées par importance ; plus besoin de faire défiler pour voir l'état.
- **Nouveau : diagnostic Zigbee / MQTT** (onglet Zigbee) — l'application écoute le broker MQTT (lecture seule, identifiants donnés par le Supervisor, option `services: mqtt`) :
  - Zigbee2MQTT : pont (arrêts, erreurs de l'adaptateur), chaque appareil (en ligne / hors ligne, déconnexions sur 7 jours, qualité de liaison LQI moyenne et minimale, pile, commandes non délivrées, départs du réseau) ;
  - **carte du réseau Zigbee** (qui relaie qui, avec quelle liaison) relue chaque nuit vers 3 h ou sur demande ;
  - broker Mosquitto (redémarrages, messages perdus) et « dernières volontés » des appareils MQTT (`…/status` d'ESPHome, `ebusd/global/signal`…) ;
  - conclusions : routeur secteur hors ligne, appareil qui décroche (ajouter un routeur), pile faible, trop peu de routeurs, routeur qui relaie trop d'appareils, disque USB 3 près de la clé Zigbee (rallonge USB 2).
- **Nouveau : fiabilité de tous les appareils** (onglet Fiabilité) — d'après l'historique de HA (base `home-assistant_v2.db` lue en lecture seule), chaque période « indisponible » de chaque appareil sur 7 jours, quelle que soit sa liaison (Wi-Fi, Zigbee, MQTT, eBUS, Bluetooth, nuage). Redémarrages de HA écartés ; appareils tombés ensemble regroupés (coupure Wi-Fi générale, Zigbee2MQTT, broker MQTT) ; conseil selon la liaison, le signal Wi-Fi, le répéteur et la LQI. Recalculé toutes les 3 h.
- Diagnostic réseau :
  - **appareils de HA de nouveau reconnus** : depuis HA 2026.12, le registre des appareils ne contient plus la liste `config_entries` ; l'adresse donnée à leur intégration n'était plus retrouvée (sonnette Tapo, prises, ampoules…) ;
  - un BSSID **identique** à la MAC d'un répéteur lui est toujours rattaché, même si un choix fait à la main disait autre chose (le répéteur de la cuisine était attribué à celui de la buanderie) ; plus de sélecteur pour ces BSSID ;
  - l'export dit combien d'appareils de HA ont été retrouvés sur le réseau et lesquels manquent.
- Export : `exports/reseau/zigbee.json` et `fiabilite.json` (noms d'appareils seulement : aucune adresse IEEE, ni PAN, ni clé) ; `rapport.md` réunit les trois diagnostics. L'export total masque aussi le PAN, le PAN étendu, l'adresse IEEE du coordinateur et l'utilisateur MQTT des fichiers de Zigbee2MQTT.
- Options `zigbee_diagnostic` et `fiabilite_diagnostic` (activées par défaut).

## 0.10.2
- Diagnostic réseau :
  - **balayage par paquets de 128 adresses** : en balayant les 510 adresses d'un coup, le noyau effaçait des entrées valides de sa table ; des appareils pourtant mesurés toutes les 15 s (répéteur de la buanderie, sonnette, détecteur de la cuisine) « disparaissaient » de la liste. Un appareil qui a répondu aux mesures dans les 2 dernières minutes reste présent ;
  - un appareil dont **HA connaît l'adresse** (sonnette sur batterie qui dort) est listé et mesuré même s'il ne répond jamais au balayage ; s'il ne répond à rien pendant 1 h, il est marqué « absent » et n'est plus mesuré ;
  - la décision « mesurer en TCP / plus mesurable » porte sur les appareils vus dans les 24 h (la sonnette dort pendant presque tous les balayages) ;
  - « Wi-Fi général » seulement à partir de 3 appareils ensemble ; 2 appareils, même sur deux points d'accès, = « peut-être un hasard » ;
  - un répéteur nommé par toi est retrouvé par sa MAC même quand son adresse manque ;
  - nouveau conseil : réseau Wi-Fi capté très fort sur le canal de la maison (imprimante en « Wi-Fi Direct »…) ;
  - le rapport indique la source du test de débit.

## 0.10.1
- Diagnostic réseau, corrections après le premier export :
  - un appareil absent d'un balayage (micro-coupure au mauvais moment) reste connu 24 h, marqué « vu à … » (le détecteur de la cuisine avait disparu de la liste) ;
  - **télé éteinte ≠ coupure** : quand HA dit la télé éteinte (« off » / « standby »), elle n'est pas mesurée ; ses anciennes « coupures » sont effacées ;
  - **appareils qui ignorent le ping** (sonnette Tapo : 98 % de pertes alors qu'elle marche) : mesurés par connexion TCP (port 80, 443, 554…), sinon plus mesurés ; leurs fausses coupures sont effacées ; ping ré-essayé chaque semaine ;
  - « Wi-Fi général » seulement si au moins 2 points d'accès ou 3 appareils décrochent ensemble ; 2 appareils = « peut-être un hasard » ;
  - télé reconnue à son intégration (samsungtv, webostv…) et non à son nom (« Lumière TV » n'est pas une télé) ;
  - test de débit : Cloudflare refusait (403) ; source suivante (OVH, puis Hetzner) en cas de refus, 25 Mo ou 15 s au plus ;
  - les autres réseaux émis par la box (invités, hotspot) lui sont rattachés et ne comptent plus comme voisins ; fabricant des réseaux voisins par canal ;
  - nom du réseau de la maison pris d'abord chez les appareils de HA (plus le réseau invité de la box) ;
  - **pertes par point d'accès** (7 jours) : où chaque appareil suivi décroche selon le répéteur qu'il utilise ; conclusions « répéteur qui répond bien mais perd ses appareils » et « imposer le bon point d'accès » ;
  - conseil de canal reformulé (le numéro de canal Zigbee n'est pas celui du Wi-Fi).

## 0.10.0
- Nouveau : carte « 🌐 Réseau », diagnostic du réseau de la maison, en continu :
  - **appareils connectés** : balayage du réseau toutes les heures (adresse IP, adresse MAC, fabricant, nom donné par la box, annonces UPnP, appareils connus de HA) ;
  - **qui passe par quel répéteur** : un répéteur Wi-Fi remplace l'adresse MAC de ses appareils par la sienne ; plusieurs appareils derrière une même MAC, ou un appareil de HA dont la vraie MAC est remplacée, passent par ce répéteur. Les appareils qui annoncent leur point d'accès (BSSID, ESPHome…) sont rattachés directement ;
  - **rôles** : tu indiques qui sont la box et les répéteurs (s'ils ne sont pas reconnus), renommes les appareils, choisis ceux qui sont suivis ;
  - **canaux Wi-Fi** : la puce Wi-Fi du Pi écoute (sans se connecter) les points d'accès de la maison et des voisins : bande, canal, signal, changements de canal, recouvrement avec le canal Zigbee, canaux conseillés ;
  - **mesure continue** (toutes les 15 s) de la box, des répéteurs, des appareils suivis et d'internet : pertes, latence, coupures. Les coupures simultanées sont regroupées et classées : box, internet (opérateur), répéteur, Wi-Fi de la box, Wi-Fi général, appareil seul ;
  - **débit internet** mesuré par câble sur le Pi (toutes les 6 h par défaut, ≈ 15 Mo par test) : s'il est bon quand la télé rame, c'est le Wi-Fi ;
  - **conclusions** en français : maillon faible, télé derrière un répéteur, signal trop faible, répéteur en mode routeur, plan « répéteur relié par câble + Wi-Fi de la box coupé » avec le canal à choisir.
- « Envoyer » ajoute `exports/reseau/diagnostic.json` et `exports/reseau/rapport.md` : adresses MAC tronquées + empreinte, aucun nom de réseau Wi-Fi, téléphones et appareils inconnus seulement comptés (leur présence n'entre pas dans l'historique Git).
- L'add-on passe en **réseau hôte** (nécessaire pour voir les adresses MAC et les annonces UPnP) ; le port de l'interface est choisi par le Supervisor. Nouvelles options `reseau_diagnostic` (activé) et `reseau_test_debit_heures` (6 ; 0 = jamais automatiquement).

## 0.9.0
- « Appliquer » applique aussi les fichiers que le dépôt liste dans `apply_extra.json` : un fichier `esphome/<nom>.yaml` précis (firmware d'un appareil ESPHome) et des fichiers sous `www/` (servis par HA à `/local/…`, ex. l'écran du NSPanel). Jamais `secrets.yaml` ni le dossier `esphome/` entier.
- Les fichiers binaires (ex. `.tft`) ne sont plus affichés ligne à ligne dans « Voir les modifications ».
- « Envoyer » ajoute les adresses IP locales de HA dans `exports/system.json`.

## 0.8.0
- « Envoyer » exporte aussi l'historique des entités listées dans `observation.json` du dépôt (par défaut 10 jours) : `exports/history/observation_5min.csv` (une ligne toutes les 5 min) et `exports/history/observation_evenements.csv` (changements de mode, marche/arrêt…). Lecture seule, uniquement les entités listées ; sert à observer la chaudière et le chauffage.

## 0.7.0
- « Appliquer » désactive aussi les entités listées dans `cleanup.json` (`disable_entities` : identifiants exacts ou `re:expression`), par exemple les réglages modifiables inutiles d'ebusd. Réversible (réactive l'entité dans HA). Garde-fou : jamais plus de 400 entités d'un coup. La carte « Nettoyage » propose la même désactivation.

## 0.6.0
- « Appliquer » supprime maintenant tout seul les anciennes automatisations de l'interface que le dépôt remplace (fichier `cleanup.json` du dépôt). Garde-fous : la remplaçante doit être chargée dans HA ; une copie de l'ancienne est gardée dans `/data/deleted_automations.json`. La carte « Nettoyage » propose aussi cette suppression.
- Export : le journal d'erreurs essaie plusieurs sources (fichier, `core/logs/latest`, `core/logs`), retire les codes couleur, et indique la raison dans le journal d'envoi s'il reste introuvable.

## 0.5.0
- Nouveau : carte « Nettoyage ». « 🔍 Chercher ce qui est inutile » liste les helpers `input_boolean.maison_*` orphelins (plus définis nulle part) et les ressources Lovelace jamais utilisées par tes tableaux de bord ; « 🧹 Nettoyer la sélection » les supprime via l'API WebSocket de HA.
- Sécurité : `card-mod` et `browser_mod` ne sont jamais proposées ; les ressources retirées sont notées dans `/data/deleted_resources.json` (URL + type) pour pouvoir les remettre.

## 0.4.2
- Masque les secrets écrits dans une adresse : `?password=…`, `&token=…`, `&email=…`, `rtsp://utilisateur:motdepasse@hôte` (flux caméra go2rtc, Frigate…).

