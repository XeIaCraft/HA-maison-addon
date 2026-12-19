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
| `reseau_test_debit_heures` | Test du débit internet toutes les N heures (au plus 25 Mo ou 15 s par test ; 0 = seulement sur demande) |

## Nettoyage
Carte « Nettoyage » : détecte les helpers `input_boolean.maison_*` orphelins et les ressources Lovelace inutilisées (ex. apexcharts-card), puis les supprime après ta confirmation (cases à cocher). `card-mod` et `browser_mod` sont protégées. Les ressources retirées sont journalisées dans `/data/deleted_resources.json`. Ferme et rouvre l'application HA ensuite.

Les anciennes automatisations créées dans l'interface et remplacées par un package sont supprimées automatiquement à « Appliquer » (liste dans `cleanup.json` du dépôt ; sauvegarde dans `/data/deleted_automations.json`).

## Réseau
Carte « 🌐 Réseau » : l'application surveille la box, les répéteurs, les appareils et internet (un essai toutes les 15 s) et en tire des conclusions.

1. **Box et répéteurs** : la box est reconnue seule (passerelle). Un répéteur qui remplace les adresses MAC de ses appareils est repéré automatiquement ; sinon, dans « Appareils du réseau », choisis le rôle **répéteur** pour chacun et donne-leur un nom (ex. « Répéteur cuisine »), puis **💾 Enregistrer mes choix**.
2. **Canaux Wi-Fi** : la puce Wi-Fi du Pi doit être **activée** (Paramètres → Système → Réseau → wlan0) ; elle n'a pas besoin d'être connectée, elle écoute seulement. Sans elle, les canaux restent inconnus (le reste fonctionne).
3. **Coupures** : regroupées et classées (box, internet, répéteur, Wi-Fi de la box, Wi-Fi général, deux appareils, appareil seul). Il faut quelques jours de mesures pour des conclusions solides.
   - une **télé éteinte** d'après HA (lecteur multimédia « off » / « standby ») n'est pas mesurée : en veille, elle ne répond plus ;
   - un appareil qui **ignore le ping** (sonnette, caméra…) est mesuré par connexion TCP ; s'il ne répond pas non plus en TCP, il n'est plus mesuré (le ping est ré-essayé chaque semaine) ;
   - un appareil absent d'un balayage (micro-coupure) reste dans la liste 24 h ;
   - un appareil dont HA connaît l'adresse est listé même s'il ne répond jamais au balayage (sonnette sur batterie) ; marqué « absent » après 1 h sans aucune réponse ;
   - **pertes par point d'accès** : pour les appareils qui donnent leur point d'accès à HA (ESPHome…), où ils décrochent selon le répéteur utilisé.
4. **Débit** : mesuré par câble sur le Pi. Bon débit pendant que la télé rame = problème de Wi-Fi (ou de la télé), pas d'internet.

Rien ne sort de la maison sauf : la liste des fabricants (IEEE, une fois par mois), le fichier de test de débit (Cloudflare, sinon OVH ou Hetzner) et, à « Envoyer », `exports/reseau/` (MAC tronquées + empreinte, aucun nom de réseau, téléphones et appareils inconnus seulement comptés).

L'application tourne en **réseau hôte** depuis la 0.10.0 (nécessaire pour voir les adresses MAC des appareils) ; son interface n'accepte toujours que le Supervisor (Ingress).
