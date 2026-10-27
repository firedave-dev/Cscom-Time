"""Matrice de permissions des trois niveaux de compte.

Cette matrice est la référence : elle est écrite en base au premier démarrage
(table ``role_permissions``), ce qui permet de l'ajuster sans recompiler, mais
c'est bien ce fichier qui fait foi lors d'un déploiement neuf.

Règle de conception : l'ADMIN gère le quotidien du personnel, le DEV gère la
machine. Un ADMIN ne peut jamais supprimer définitivement une donnée ni toucher
aux comptes — c'est ce qui rend la traçabilité crédible : personne au centre ne
peut effacer ses propres traces.
"""

from __future__ import annotations

from dataclasses import dataclass

from cscom.core.enums import Role


@dataclass(frozen=True, slots=True)
class Permission:
    code: str
    module: str
    label: str
    is_critical: bool = False


P = Permission

ALL_PERMISSIONS: tuple[Permission, ...] = (
    # Pointage
    P("punch.execute", "Pointage", "Effectuer un pointage"),
    P("punch.kiosk", "Pointage", "Ouvrir l'écran de pointage"),
    P("incident.report", "Pointage", "Signaler un incident"),
    # Tableau de bord
    P("dashboard.view", "Tableau de bord", "Consulter le tableau de bord"),
    # Employés
    P("employee.view", "Employés", "Consulter les fiches employés"),
    P("employee.create", "Employés", "Créer une fiche employé"),
    P("employee.update", "Employés", "Modifier une fiche employé"),
    P("employee.deactivate", "Employés", "Désactiver un employé"),
    P("employee.delete", "Employés", "Supprimer définitivement un employé", True),
    # Badges et biométrie
    P("badge.issue", "Badges", "Émettre un badge"),
    P("badge.revoke", "Badges", "Révoquer un badge"),
    P("badge.print", "Badges", "Imprimer les badges"),
    P("face.enroll", "Badges", "Enregistrer le visage de référence"),
    P("face.delete", "Badges", "Supprimer un encodage facial", True),
    # Pointages
    P("attendance.view", "Pointages", "Consulter les pointages"),
    P("attendance.correct", "Pointages", "Corriger un pointage (justification obligatoire)"),
    P("attendance.delete", "Pointages", "Supprimer un pointage", True),
    # Congés
    P("leave.view", "Congés", "Consulter les congés"),
    P("leave.request", "Congés", "Saisir une demande de congé"),
    P("leave.approve", "Congés", "Valider une demande de congé"),
    P("leave.reject", "Congés", "Refuser une demande de congé"),
    P("leave.cancel", "Congés", "Annuler un congé validé"),
    P("leave.adjust_balance", "Congés", "Ajuster un solde de congés"),
    P("absence.justify", "Congés", "Justifier une absence"),
    # Gardes
    P("shift.view", "Gardes", "Consulter les plannings de garde"),
    P("shift.plan", "Gardes", "Établir un planning de garde"),
    P("shift.publish", "Gardes", "Publier un planning de garde"),
    P("shift.swap_approve", "Gardes", "Valider un échange de garde"),
    # Rapports
    P("report.view", "Rapports", "Consulter les statistiques"),
    P("report.export_pdf", "Rapports", "Générer les documents PDF"),
    P("report.export_data", "Rapports", "Exporter en Excel / CSV"),
    # Alertes et incidents
    P("alert.view", "Alertes", "Consulter les alertes"),
    P("alert.acknowledge", "Alertes", "Traiter une alerte"),
    P("incident.resolve", "Alertes", "Clôturer un incident"),
    # Synchronisation
    P("sync.view_status", "Synchronisation", "Voir l'état de synchronisation"),
    P("sync.force", "Synchronisation", "Lancer une synchronisation manuelle"),
    P("sync.resolve_conflict", "Synchronisation", "Arbitrer un conflit"),
    P("sync.configure", "Synchronisation", "Configurer la synchronisation", True),
    # Comptes et système
    P("user.view", "Comptes", "Consulter les comptes"),
    P("user.create", "Comptes", "Créer un compte", True),
    P("user.update", "Comptes", "Modifier un compte", True),
    P("user.delete", "Comptes", "Supprimer un compte", True),
    P("user.reset_password", "Comptes", "Réinitialiser un mot de passe", True),
    P("settings.view", "Système", "Consulter les paramètres"),
    P("settings.edit", "Système", "Modifier les paramètres courants"),
    P("settings.critical", "Système", "Modifier les paramètres critiques", True),
    P("audit.view", "Système", "Consulter le journal des actions"),
    P("audit.view_technical", "Système", "Consulter les journaux techniques", True),
    P("data.purge", "Système", "Purger des données", True),
    P("data.backup", "Système", "Sauvegarder / restaurer la base"),
)

PERMISSIONS_BY_CODE: dict[str, Permission] = {p.code: p for p in ALL_PERMISSIONS}


# --- Attribution par rôle ----------------------------------------------------

_POINTAGE: frozenset[str] = frozenset(
    {
        "punch.execute",
        "punch.kiosk",
        "incident.report",
        "sync.view_status",
    }
)

_ADMIN: frozenset[str] = _POINTAGE | frozenset(
    {
        "dashboard.view",
        "employee.view", "employee.create", "employee.update", "employee.deactivate",
        "badge.issue", "badge.revoke", "badge.print", "face.enroll",
        "attendance.view", "attendance.correct",
        "leave.view", "leave.request", "leave.approve", "leave.reject",
        "leave.cancel", "leave.adjust_balance", "absence.justify",
        "shift.view", "shift.plan", "shift.publish", "shift.swap_approve",
        "report.view", "report.export_pdf", "report.export_data",
        "alert.view", "alert.acknowledge", "incident.resolve",
        "sync.force", "sync.resolve_conflict",
        "user.view",
        "settings.view", "settings.edit",
        "audit.view",
        "data.backup",
    }
)

# Le développeur a tout, sans exception : c'est le seul rôle qui peut détruire.
_DEV: frozenset[str] = frozenset(PERMISSIONS_BY_CODE)

ROLE_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.POINTAGE: _POINTAGE,
    Role.ADMIN: _ADMIN,
    Role.DEV: _DEV,
}


def has_permission(role: Role, code: str) -> bool:
    if code not in PERMISSIONS_BY_CODE:
        # Un code inconnu est refusé : une faute de frappe ne doit jamais
        # ouvrir un accès par accident.
        return False
    return code in ROLE_PERMISSIONS[role]


def permissions_for(role: Role) -> frozenset[str]:
    return ROLE_PERMISSIONS[role]


def denial_message(code: str) -> str:
    """Message affiché lorsqu'une action est refusée. Jamais technique."""
    permission = PERMISSIONS_BY_CODE.get(code)
    if permission is None:
        return "Cette action ne vous est pas autorisée."
    return (
        f"Vous n'avez pas l'autorisation nécessaire pour : {permission.label.lower()}.\n"
        "Adressez-vous à l'administration du centre."
    )
