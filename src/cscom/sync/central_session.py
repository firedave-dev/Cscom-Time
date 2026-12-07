"""Réouverture automatique de la session centrale.

Les envois vers l'API exigent une session utilisateur centrale. Elle n'était
ouverte qu'à la connexion : un agent connecté hors ligne, ou un kiosque resté
allumé toute la nuit (la session expire après 12 h d'inactivité), gardait ses
écritures en local jusqu'à la connexion suivante.

L'identifiant et le mot de passe saisis à la connexion restent donc **en
mémoire** pour la durée de la session (``AppContext.central_credentials``),
jamais sur disque. Dès que le réseau revient ou que l'API refuse une session
expirée, le fil de synchronisation rouvre la session avec eux.

Si l'API refuse le mot de passe (changé entre-temps, compte bloqué), les
identifiants sont oubliés aussitôt : réessayer en boucle verrouillerait le
compte. Il faudra alors se reconnecter.
"""

from __future__ import annotations

import requests

from cscom.config.secrets import get_store
from cscom.services.context import AppContext
from cscom.sync.api_backend import ApiBackend, ApiError


def reauthenticate(context: AppContext) -> str | None:
    """Rouvre la session centrale de l'utilisateur connecté. Renvoie le jeton."""
    credentials = context.central_credentials
    user = context.user
    if not credentials or user is None:
        return None

    store = get_store()
    api_url = store.api_url()
    device_token = store.device_token()
    if not api_url or not device_token:
        return None

    backend = ApiBackend(api_url, device_token)
    try:
        identity = backend.authenticate_user(*credentials)
        token = backend.user_token
    except ApiError as error:
        if error.status_code in (401, 403):
            context.central_credentials = None
        return None
    except (OSError, requests.RequestException, ValueError, KeyError):
        return None  # réseau indisponible : on réessaiera
    finally:
        backend.close()

    if identity.get("user_uuid") != user.uuid or not token:
        # Le compte central n'est pas celui de ce poste : inutile d'insister.
        context.central_credentials = None
        return None

    store.set_api_user_token(api_url, user.uuid, token)
    context.api_user_token = token
    return token
