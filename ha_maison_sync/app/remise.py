"""Remise à zéro des diagnostics (0.12.14) : une date commune aux onglets Wi-Fi, Zigbee / MQTT et Fiabilité.

Après un changement du réseau (28/12 : point d'accès câblé à la place du Wi-Fi de la box, répéteur déplacé), les coupures,
changements de canal ou d'adresse et pertes des 7 derniers jours décrivent l'ANCIEN réseau : les conclusions qui en découlent
sont fausses. « Repartir de zéro » note la date ; chaque diagnostic ne compte plus que ce qui s'est passé depuis (au plus
7 jours). Les réglages de l'utilisateur (noms, rôles, positions sur la carte, test de débit) ne sont pas touchés.
"""
import json
import os
import pathlib
import time

DATA = pathlib.Path(os.environ.get("HA_MAISON_DATA", "/data"))
GARDE_S = 7 * 86400
ENTITE_HA = "input_button.maison_alertes_remise_a_zero"   # facultatif : compteurs d'alertes de HA remis à zéro en même temps


def _fichier():
    return DATA / "remise.json"


def date():
    """Date (epoch) de la dernière remise à zéro, ou None."""
    try:
        t = float(json.loads(_fichier().read_text(encoding="utf-8"))["t"])
        return t if t > 0 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def noter(t=None):
    t = time.time() if t is None else t
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = _fichier().with_suffix(".tmp")
    tmp.write_text(json.dumps({"t": t}), encoding="utf-8")
    tmp.replace(_fichier())
    return t


def active(t, garde=GARDE_S):
    """Date de la remise si elle tombe dans la fenêtre (sinon None : on compte sur toute la fenêtre)."""
    r = date()
    return r if r and t - garde < r <= t + 60 else None


def debut(t, garde=GARDE_S):
    """Début de la fenêtre de calcul : 7 jours, ou la remise à zéro si elle est plus récente."""
    r = active(t, garde)
    return r if r else t - garde


def heure(r):
    return time.strftime("%d/%m %H:%M", time.localtime(r))


def periode(t, garde=GARDE_S):
    """« en 7 jours » ou « depuis la remise à zéro du 28/12 20:15 » (pour les phrases des conclusions)."""
    r = active(t, garde)
    return f"depuis la remise à zéro du {heure(r)}" if r else "en 7 jours"


def titre(t, garde=GARDE_S):
    """« 7 jours » ou « depuis le 28/12 20:15 » (pour les titres de tableaux)."""
    r = active(t, garde)
    return f"depuis le {heure(r)}" if r else "7 jours"
