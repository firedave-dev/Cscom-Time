"""Détection de connexion, sans jamais bloquer l'interface.

Une résolution DNS suffit et coûte quelques millisecondes ; ouvrir une vraie
connexion à Atlas prendrait plusieurs secondes sur un réseau malien lent, et
figerait l'application si on le faisait dans le fil de l'interface.
"""

from __future__ import annotations

import socket

PROBE_HOSTS = ("cloud.mongodb.com", "one.one.one.one", "dns.google")
PROBE_TIMEOUT = 2.5


def is_online(timeout: float = PROBE_TIMEOUT) -> bool:
    """Vrai si un hôte connu répond. Toujours appelé hors du fil graphique."""
    previous = socket.getdefaulttimeout()
    socket.setdefaulttimeout(timeout)
    try:
        for host in PROBE_HOSTS:
            try:
                socket.getaddrinfo(host, 443)
                return True
            except OSError:
                continue
        return False
    finally:
        socket.setdefaulttimeout(previous)
