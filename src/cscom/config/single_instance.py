"""Verrou d'instance unique.

Deux instances ouvrant la même base SQLite, c'est au mieux des écritures qui
s'attendent, au pire une base verrouillée en pleine journée. Et c'est un cas
courant : quand le démarrage prend quelques secondes, on double-clique.

Le verrou sert aussi à l'installeur, qui refuse de remplacer les fichiers d'une
application en cours d'exécution — un remplacement à mi-chemin laisserait une
installation cassée.

Le nom du mutex est repris tel quel dans ``build/installer.iss`` : les deux
doivent rester identiques.
"""

from __future__ import annotations

import sys

MUTEX_NAME = "CscomSocouraRunning"

_handle = None


def acquire() -> bool:
    """Prend le verrou. ``False`` si une autre instance tourne déjà.

    Hors Windows, il n'y a pas de mutex nommé : on laisse passer plutôt que
    d'inventer un mécanisme de fichier verrou, dont les cadavres après un
    plantage bloqueraient l'application pour de bon.
    """
    global _handle

    if sys.platform != "win32":
        return True

    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:  # pragma: no cover - Windows uniquement
        return True

    ERROR_ALREADY_EXISTS = 183

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (wintypes.LPCVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE

    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        # Impossible de créer le verrou : on préfère laisser démarrer plutôt
        # que d'empêcher le centre de travailler pour une raison technique.
        return True

    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False

    _handle = handle
    return True


def release() -> None:
    """Libère le verrou. Windows le fait aussi tout seul à la fin du processus."""
    global _handle

    if _handle is None or sys.platform != "win32":
        return

    try:
        import ctypes

        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(_handle)
    except Exception:  # pragma: no cover - libération de dernier recours
        pass
    finally:
        _handle = None
