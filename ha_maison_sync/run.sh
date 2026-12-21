#!/usr/bin/with-contenv bashio
# Lance l'interface (Ingress) de l'add-on.
# Réseau « hôte » (diagnostic réseau) : le port Ingress est choisi par le Supervisor et l'interface n'écoute que sur
# l'adresse interne de l'add-on (le serveur refuse de toute façon tout ce qui ne vient pas du Supervisor).
export HA_MAISON_PORT="$(bashio::addon.ingress_port)"
export HA_MAISON_HOST="$(bashio::addon.ip_address)"
export HA_MAISON_VERSION="$(bashio::addon.version)"
bashio::log.info "HA-maison Sync démarre (interface dans la barre latérale « HA-maison »)."
exec python3 /app/server.py
