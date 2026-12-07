"""Démarrage de l'application.

Enchaînement : préparation des dossiers, migration de la base, identification du
poste, installation si nécessaire, connexion, fenêtre principale.

Toute erreur survenant avant l'ouverture de la fenêtre est présentée dans une
boîte de dialogue en français. Une application qui se ferme sans un mot au
démarrage est le pire des comportements pour l'utilisateur d'un centre de santé,
qui n'a personne à qui demander.
"""

from __future__ import annotations

import sys
import traceback
from types import TracebackType

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMessageBox

from cscom.config import paths, single_instance
from cscom.config.secrets import get_store
from cscom.constants import APP_NAME, APP_PUBLISHER, APP_VERSION
from cscom.data.database import check_integrity, daily_backup, get_engine, prune_backups
from cscom.data.migrator import upgrade_to_head
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext, load_or_create_device
from cscom.ui.main_window import MainWindow
from cscom.ui.splash import SplashScreen, splash_stylesheet
from cscom.ui.theme import apply_theme, configure_display_locale
from cscom.ui.views.bootstrap_view import BootstrapDialog
from cscom.ui.views.login_view import LoginDialog
from cscom.ui.widgets.common import emblem_icon


def _fatal(title: str, message: str, detail: str | None = None) -> None:
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle(title)
    box.setText(message)
    if detail:
        box.setDetailedText(detail)
    box.exec()


def _install_exception_hook() -> None:
    """Affiche les erreurs imprévues au lieu de laisser l'application disparaître."""

    def hook(
        kind: type[BaseException], value: BaseException, tb: TracebackType | None
    ) -> None:
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, value, tb)
            return
        detail = "".join(traceback.format_exception(kind, value, tb))
        _fatal(
            "Erreur inattendue",
            "Une erreur imprévue s'est produite.\n\n"
            "Vos données sont intactes. Notez ce qui était en cours et signalez-le "
            "au développeur.",
            detail,
        )

    sys.excepthook = hook


def run() -> int:
    QApplication.setApplicationName(APP_NAME)
    QApplication.setApplicationVersion(APP_VERSION)
    QApplication.setOrganizationName(APP_PUBLISHER)
    configure_display_locale()
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setWindowIcon(emblem_icon(128))
    apply_theme(app, "light")
    _install_exception_hook()

    # Une seconde instance ouvrirait la même base : on refuse poliment plutôt
    # que de risquer un verrouillage en pleine journée.
    if not single_instance.acquire():
        QMessageBox.information(
            None,
            APP_NAME,
            "L'application est déjà ouverte.\n\n"
            "Cherchez sa fenêtre dans la barre des tâches.",
        )
        return 0

    splash = SplashScreen(total_steps=4)
    splash.setStyleSheet(splash_stylesheet())
    splash.show()
    app.processEvents()

    # --- Préparation de la base ---------------------------------------------
    try:
        splash.step("Préparation des dossiers…")
        paths.ensure_directories()
        get_engine()
        splash.step("Mise à jour de la base de données…")
        upgrade_to_head()
    except Exception as exc:
        splash.fail("La base de données n'a pas pu être ouverte.")
        _fatal(
            "Base de données inaccessible",
            "L'application n'a pas pu ouvrir sa base de données.\n\n"
            "Vérifiez que l'application n'est pas déjà ouverte, puis réessayez.",
            f"{exc}\n\n{traceback.format_exc()}",
        )
        return 1

    splash.step("Vérification de l'intégrité des données…")
    healthy, integrity_message = check_integrity()
    if not healthy:
        splash.fail("La base de données présente une anomalie.")
        _fatal(
            "Base de données endommagée",
            "La base de données du centre présente une anomalie.\n\n"
            "Une sauvegarde récente est disponible dans le dossier des sauvegardes. "
            "Contactez le développeur avant toute nouvelle saisie.",
            integrity_message,
        )
        return 1

    prune_backups()
    daily_backup()

    # --- Identité du poste ---------------------------------------------------
    splash.step("Identification du poste…")
    device = load_or_create_device(paths.config_path())
    context = AppContext(device)

    # --- Installation au premier lancement -----------------------------------
    with get_engine().connect() as conn:
        initialised = BootstrapService(context).is_initialised(conn)

    splash.finish()

    secrets = get_store()
    migration_to_api = (
        not secrets.device_token()
        and (paths.is_frozen() or secrets.api_url() or secrets.mongo_uri())
    )
    reactivate_device = _device_requires_activation(
        secrets.api_url(), secrets.device_token(), context.device.uuid
    )
    if not initialised or migration_to_api or reactivate_device:
        setup = BootstrapDialog(context)
        if not setup.exec():
            return 0

    # --- Connexion puis fenêtre principale -----------------------------------
    # Boucle : « Se déconnecter » referme la fenêtre et ramène à l'écran de
    # connexion sans quitter l'application — utile sur un poste partagé entre
    # plusieurs agents dans la journée.
    try:
        while True:
            login = LoginDialog(context)
            if not login.exec():
                return 0

            window = _window_for(context)
            window.show()
            exit_code = app.exec()

            if not getattr(window, "signed_out", False):
                return exit_code
    finally:
        single_instance.release()


def _window_for(context: AppContext):
    """Choisit l'écran d'accueil selon le poste et le compte connecté.

    Un chargé de pointage n'a rien à faire dans l'application d'administration,
    et un poste installé en kiosque doit s'ouvrir directement sur le pointage,
    plein écran — c'est ce qui en fait une borne et non un ordinateur.
    """
    from cscom.core.enums import DeviceType, Role
    from cscom.ui.kiosk_window import KioskWindow

    user = context.user
    is_kiosk_device = context.device.device_type is DeviceType.KIOSK
    is_punch_account = user is not None and user.role is Role.POINTAGE

    if is_kiosk_device or is_punch_account:
        return KioskWindow(context)
    return MainWindow(context)


def _device_requires_activation(
    api_url: str | None,
    token: str | None,
    device_uuid: str,
) -> bool:
    """Affiche le bootstrap si l'API confirme que le poste n'est plus approuvé.

    Une indisponibilité réseau n'empêche pas le fonctionnement hors ligne :
    seule une réponse centrale explicite déclenche la réactivation.
    """
    if not api_url or not token:
        return False

    from requests import RequestException

    from cscom.sync.api_backend import ApiBackend

    backend = ApiBackend(api_url, token)
    try:
        return backend.device_status(device_uuid) != "APPROVED"
    except (OSError, RequestException):
        return False
    finally:
        backend.close()
