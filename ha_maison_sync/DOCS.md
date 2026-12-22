# HA-maison Sync

**Première fois :** dans l'onglet *Configuration*, renseigne `repository` avec l'URL SSH de ton dépôt de config (`git@github.com:TON-COMPTE/TON-DEPOT.git`), puis démarre l'application.

1. Copie la **clé publique** affichée dans l'interface vers GitHub → dépôt → Settings → Deploy keys (**Allow write access**).
2. **⬆️ Envoyer ma config vers GitHub** : met à jour le dépôt avec ta config (sans secrets) pour que Claude la lise.
3. **👀 Voir les modifications** : liste des fichiers que « Appliquer » ajouterait / modifierait / supprimerait, avec les différences.
4. **✅ Appliquer à mon HA** : validation, sauvegarde, copie, contrôle de la config, rechargement. Retour arrière automatique en cas d'erreur.
5. **🔌 Brancher dans configuration.yaml** (une fois) : ajoute les lignes manquantes (packages, themes, dashboards Maison) après aperçu, sauvegarde et contrôle ; retour arrière automatique si HA refuse.
6. **↩️ Annuler la dernière application** : restaure la sauvegarde.

## Options
| Option | Rôle |
|---|---|
| `repository` | URL SSH du dépôt (`git@github.com:XeIaCraft/HA-maison.git`) |
| `branch` | Branche suivie (`main`) |
| `apply_paths` | Fichiers/dossiers applicables à HA (jamais `secrets.yaml`, `configuration.yaml`, `.storage`) |
| `export_paths` | Fichiers/dossiers envoyés vers GitHub |
| `export_full` | Envoyer aussi registres, helpers, journal d'erreurs masqué, add-ons/extensions installés, noms des secrets (jamais d'identifiants) |
| `full_access` | **Accès total** (désactivé par défaut) : envoie en lecture seule, dans `exports/total/`, tous les fichiers texte/JSON de ta config et tout `.storage`, coordonnées comprises. Les VALEURS de mots de passe / jetons sont masquées (`<masqué>`). Jamais envoyés : jetons d'authentification de HA et du cloud (`.storage/auth*`, `cloud`, `onboarding`, `mobile_app`), valeurs de `secrets.yaml`, bases de données |
| `restart_after_apply` | Redémarrer HA après chaque application |
| `reseau_diagnostic` | Diagnostic du réseau (carte « 🌐 Réseau ») : activé par défaut |
| `reseau_test_debit_heures` | Fréquence PAR DÉFAUT du test de débit internet (par câble, depuis le Pi), en heures, jusqu'à 168 ; 0 = seulement sur demande. Plus simple : la liste « Test automatique » de l'onglet Wi-Fi (carte « Débit »), qui l'emporte sur cette option. Le prochain test part du dernier test fait : redémarrer l'application n'en relance pas un. Au plus 25 Mo ou 15 s par test |
| `zigbee_diagnostic` | Diagnostic Zigbee / MQTT (onglet Zigbee) : écoute du broker MQTT en lecture ; activé par défaut |
| `fiabilite_diagnostic` | Fiabilité de tous les appareils d'après l'historique de HA (onglet Fiabilité) ; activé par défaut |
| `charge_diagnostic` | Charge du Raspberry Pi, de HA et des add-ons, tension du secteur (onglet Charge du Pi) ; activé par défaut |

## Nettoyage
Carte « Nettoyage » : détecte les helpers `input_boolean.maison_*` orphelins et les ressources Lovelace inutilisées (ex. apexcharts-card), puis les supprime après ta confirmation (cases à cocher). `card-mod` et `browser_mod` sont protégées. Les ressources retirées sont journalisées dans `/data/deleted_resources.json`. Ferme et rouvre l'application HA ensuite.

Les anciennes automatisations créées dans l'interface et remplacées par un package sont supprimées automatiquement à « Appliquer » (liste dans `cleanup.json` du dépôt ; sauvegarde dans `/data/deleted_automations.json`).

## Présentation
En haut, un **bandeau d'état** toujours visible (Synchro, Internet, Wi-Fi, Zigbee, Pi, Fiabilité : pastille verte, orange ou rouge ; un appui ouvre l'onglet). La **vue d'ensemble** résume chaque sujet en une tuile et liste toutes les conclusions, les plus importantes d'abord. Les boutons « Envoyer » et « Appliquer » sont aussi sur la tuile Synchro ; le journal des actions est dans l'onglet Synchro. « Brancher », « Redémarrer » et le nettoyage sont dans l'onglet Outils.

## Réseau
Onglet « Wi-Fi » : l'application surveille la box, les répéteurs, les appareils et internet (un essai toutes les 15 s) et en tire des conclusions.

1. **Box et répéteurs** : la box est reconnue seule (passerelle). Un répéteur qui remplace les adresses MAC de ses appareils est repéré automatiquement ; sinon, dans « Appareils du réseau », choisis le rôle **répéteur** pour chacun et donne-leur un nom (ex. « Répéteur cuisine »), puis **💾 Enregistrer mes choix**.
2. **Canaux Wi-Fi** : la puce Wi-Fi du Pi doit être **activée** (Paramètres → Système → Réseau → wlan0) ; elle n'a pas besoin d'être connectée, elle écoute seulement. Sans elle, les canaux restent inconnus (le reste fonctionne).
3. **Coupures** : regroupées et classées (box, internet, répéteur, Wi-Fi de la box, Wi-Fi général, deux appareils, appareil seul). Il faut quelques jours de mesures pour des conclusions solides.
   - une **télé éteinte** d'après HA (lecteur multimédia « off » / « standby ») n'est pas mesurée : en veille, elle ne répond plus ;
   - un appareil qui **ignore le ping** (sonnette, caméra…) est mesuré par connexion TCP ; s'il ne répond pas non plus en TCP, il n'est plus mesuré (le ping est ré-essayé chaque semaine) ;
   - un appareil absent d'un balayage (micro-coupure) reste dans la liste 24 h ;
   - un appareil dont HA connaît l'adresse est listé même s'il ne répond jamais au balayage (sonnette sur batterie) ; marqué « absent » après 1 h sans aucune réponse ;
   - **pertes par point d'accès** : pour les appareils qui donnent leur point d'accès à HA (ESPHome…), où ils décrochent selon le répéteur utilisé.
4. **Débit** : mesuré par câble sur le Pi. Bon débit pendant que la télé rame = problème de Wi-Fi (ou de la télé), pas d'internet.

**Caméras de Frigate** (0.12.8) : l'adresse attendue de chaque caméra est lue dans Frigate (API interne, lecture seule ; seule l'adresse de l'appareil est gardée, jamais celle du flux). Une caméra qui ne répond plus est cherchée sur le réseau : par sa MAC, retenue quand elle répondait, ou parmi les caméras RTSP inconnues de Frigate. Si elle a changé d'adresse, corrige-la dans la config de Frigate et rends-la **fixe** (réservation DHCP dans la box ou IP fixe dans l'appli de la caméra).

Chromecast et Google Home : HA ne garde pas leur adresse ; l'application la demande au réseau (mDNS `_googlecast._tcp`, toutes les 15 min) et les relie à l'appareil de HA par leur identifiant. Un équipement fixe que HA ne connaît pas comme appareil (adaptateur eBUS, reconnu à son nom) est suivi et détaillé comme un appareil de HA.

Rien ne sort de la maison sauf : la liste des fabricants (IEEE, une fois par mois), le fichier de test de débit (Cloudflare, sinon OVH ou Hetzner) et, à « Envoyer », `exports/reseau/` (MAC tronquées + empreinte, aucun nom de réseau, téléphones et appareils inconnus seulement comptés).

L'application tourne en **réseau hôte** depuis la 0.10.0 (nécessaire pour voir les adresses MAC des appareils) ; son interface n'accepte toujours que le Supervisor (Ingress).

## Zigbee
Onglet « Zigbee » : l'application se connecte au broker MQTT (Mosquitto) avec les identifiants que le Supervisor lui donne, et **écoute** Zigbee2MQTT. Si le Supervisor ne les donne pas, elle écoute les mêmes messages **par Home Assistant** (son intégration MQTT, sans aucun identifiant) : le bandeau dit alors « Connecté via Home Assistant » (survoler pour voir la cause côté Supervisor). Elle n'envoie rien, sauf la demande de **carte du réseau** (chaque nuit vers 3 h, ou bouton « 🗺️ Lire la carte » ; Zigbee2MQTT interroge alors chaque routeur pendant 1 à 3 minutes).

- **LQI** : qualité de la liaison radio (0 à 255) ; en dessous de 60 (80 pour un routeur), la liaison est faible.
- **Coupures** : passages « hors ligne » de la disponibilité de Zigbee2MQTT (un appareil sur pile n'est déclaré hors ligne qu'après 25 h de silence).
- **Échecs d'envoi** : commandes que Zigbee2MQTT n'a pas pu délivrer (son journal) ; **départs** : appareil qui quitte et rejoint le réseau.
- **Autres appareils MQTT** : sujets `…/status` (dernière volonté d'ESPHome en MQTT…) et `ebusd/global/signal`.

Il faut quelques heures d'écoute (et une carte) pour des conclusions solides ; l'historique est gardé 7 jours dans l'application.

## Fiabilité
Onglet « Fiabilité » : l'application lit la base de l'historique de HA (`home-assistant_v2.db`, **lecture seule**) et compte, pour chaque appareil, les périodes « indisponible » des 7 derniers jours. Les redémarrages de HA sont écartés ; les appareils tombés en même temps (à moins d'une minute) sont regroupés : 3 appareils Wi-Fi ou plus ensemble = coupure du réseau, pas des appareils. Un appareil **chronique** (indisponible plus d'un quart du temps, ou plus de 30 coupures par jour) est tenu hors de ces regroupements : il tomberait « avec » n'importe qui et fabriquerait de fausses coupures générales ; l'onglet dit s'il décroche comme une horloge (cycle régulier). Chaque appareil indique aussi ses coupures des dernières 24 h et 6 h : un appareil réparé ne reste pas signalé sur ses 7 jours passés. Les téléphones ne sont pas analysés. Sans base SQLite (historique sur MariaDB), l'onglet l'indique.

## Charge du Pi
Onglet « Charge du Pi » : processeur, mémoire, température, fréquence et alimentation du Raspberry Pi chaque minute (24 h gardées, 7 jours par heure) ; HA et chaque add-on toutes les 5 min (Supervisor). Un **pic** = plus de 3 min au-dessus de 90 % : l'onglet dit quels add-ons travaillaient. Une alimentation trop faible (sous-tension, capteur `rpi_power` de HA ou du noyau) est signalée : elle provoque des plantages et des déconnexions USB (clé Zigbee). Toutes les 3 h : entités qui écrivent le plus dans l'historique et **tension du secteur** (capteurs de tension de HA, ex. une prise Tapo) : sorties de la norme 207–253 V et chutes brutales, rapprochées des coupures d'appareils.

## Carte
Onglet « Carte » : le plan de la maison (fichier `plan/maison.json` du dépôt, appliqué par « Envoyer » / « Appliquer » ; sinon une grille des pièces de HA) avec chaque appareil dans la pièce de sa zone de HA. Wi-Fi : appareil → box / répéteur (pointillés, couleur = signal et pertes). Zigbee : appareil → son relais (trait plein, couleur = LQI) ; « Maillage entre relais » montre les voisins de chaque routeur. Un appareil sans zone (ou une zone hors du plan) va dans « À placer ». **✋ Déplacer** : glisse un appareil où il est vraiment (position gardée dans `/data/carte/positions.json`) ; glissé dans « À placer », il retourne dans sa pièce. Les téléphones ne sont jamais affichés. Sur un téléphone en portrait, le plan est pivoté d'un quart de tour (« ↻ Tourner » pour changer) ; en mode « Déplacer », la carte ne défile plus au doigt.

À « Envoyer », `exports/reseau/zigbee.json`, `fiabilite.json`, `charge.json`, `carte.json` et `rapport.md` sont joints (noms d'appareils seulement).
