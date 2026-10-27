"""Réveil immédiat de la synchronisation.

Un pointage doit partir tout de suite, pas au prochain tour d'horloge. Plutôt
que de raccourcir l'intervalle — ce qui multiplierait les requêtes inutiles
quand il ne se passe rien — l'écriture réveille elle-même le fil.

Un simple ``threading.Event`` suffit et évite de faire connaître le gestionnaire
de synchronisation aux services métier : ceux-ci disent « quelque chose a
changé », sans savoir qui écoute.
"""

from __future__ import annotations

import threading

_pulse = threading.Event()


def request_push() -> None:
    """Signale qu'il y a du nouveau à envoyer.

    Appelable depuis n'importe quel fil, y compris celui de l'interface :
    poser un drapeau ne bloque jamais.
    """
    _pulse.set()


def wait(timeout: float) -> bool:
    """Attend un signal, au plus ``timeout`` secondes.

    Renvoie ``True`` si un envoi a été demandé pendant l'attente. Le drapeau
    est consommé : un seul réveil par demande.
    """
    triggered = _pulse.wait(timeout)
    if triggered:
        _pulse.clear()
    return triggered


def clear() -> None:
    _pulse.clear()
