"""Formulaire de fiche employé.

Organisé en trois onglets pour ne jamais présenter plus d'une dizaine de champs
à la fois : l'utilisateur du centre n'est pas un opérateur de saisie, un mur de
trente champs le ferait renoncer. Seuls quatre champs sont obligatoires, tout le
reste peut être complété plus tard.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.engine import Row

from cscom.core.enums import ContractType, Gender
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import (
    EmployeeRepository,
    PositionRepository,
    ServiceRepository,
    ensure_position,
    ensure_service,
)
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeForm, EmployeeService
from cscom.ui.widgets.common import ghost_button, notify, primary_button, separator

_OTHER = "— Autre (saisir) —"
_NONE = "— Non précisé —"


class EmployeeFormDialog(QDialog):
    """Création ou modification d'une fiche."""

    def __init__(
        self,
        context: AppContext,
        *,
        employee: Row | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = EmployeeService(context)
        self.employee = employee
        self.employee_uuid: str | None = employee.uuid if employee is not None else None
        self.created_badge_code: str | None = None

        self.setWindowTitle(
            "Modifier la fiche" if employee is not None else "Nouvel employé"
        )
        self.setMinimumSize(420, 360)
        self.setObjectName("Root")
        screen = QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            self.resize(
                min(920, max(420, int(available.width() * 0.88))),
                min(780, max(360, int(available.height() * 0.90))),
            )
        else:
            self.resize(820, 680)

        self._services: list[Row] = []
        self._positions: list[Row] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(14)

        title = QLabel(
            "Modifier la fiche employé" if employee is not None else "Créer une fiche employé"
        )
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        hint = QLabel("Les champs marqués d'une étoile sont obligatoires.")
        hint.setObjectName("Muted")
        layout.addWidget(hint)

        self.tabs = QTabWidget()
        for label, page in (
            ("Identité", self._build_identity_tab()),
            ("Poste et contrat", self._build_job_tab()),
            ("Contact", self._build_contact_tab()),
        ):
            scroll = QScrollArea()
            scroll.setWidget(page)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.tabs.addTab(scroll, label)
        layout.addWidget(self.tabs, 1)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        layout.addWidget(self.error)

        layout.addWidget(separator())
        buttons = QHBoxLayout()
        if employee is None:
            self.issue_badge = QCheckBox("Émettre un badge tout de suite")
            self.issue_badge.setChecked(True)
            buttons.addWidget(self.issue_badge)
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        buttons.addWidget(primary_button("Enregistrer", self._submit))
        layout.addLayout(buttons)

        self._load_reference_data()
        if employee is not None:
            self._fill_from(employee)

    # --- Construction des onglets -------------------------------------------

    def _build_identity_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("FormPage")
        form = QFormLayout(page)
        form.setContentsMargins(18, 18, 18, 18)
        form.setSpacing(12)
        form.setHorizontalSpacing(16)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.last_name = QLineEdit()
        self.last_name.setPlaceholderText("DIARRA")
        form.addRow(self._required("Nom"), self.last_name)

        self.first_name = QLineEdit()
        self.first_name.setPlaceholderText("Aminata")
        form.addRow(self._required("Prénom"), self.first_name)

        self.gender = QComboBox()
        self.gender.addItem(_NONE, None)
        for value in Gender:
            self.gender.addItem(value.label, value.value)
        form.addRow("Sexe", self.gender)

        self.birth_date = _optional_date()
        form.addRow("Date de naissance", self.birth_date)

        self.birth_place = QLineEdit()
        self.birth_place.setPlaceholderText("Socoura")
        form.addRow("Lieu de naissance", self.birth_place)

        self.national_id = QLineEdit()
        self.national_id.setPlaceholderText("Numéro NINA")
        form.addRow("Pièce d'identité", self.national_id)

        self.marital_status = QComboBox()
        self.marital_status.addItems(
            [_NONE, "Célibataire", "Marié(e)", "Veuf(ve)", "Divorcé(e)"]
        )
        form.addRow("Situation familiale", self.marital_status)

        self.children_count = QSpinBox()
        self.children_count.setRange(0, 30)
        form.addRow("Nombre d'enfants", self.children_count)

        return page

    def _build_job_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("FormPage")
        form = QFormLayout(page)
        form.setContentsMargins(18, 18, 18, 18)
        form.setSpacing(12)
        form.setHorizontalSpacing(16)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.matricule = QLineEdit()
        self.matricule.setPlaceholderText("Attribué automatiquement")
        form.addRow("Matricule", self.matricule)

        self.service_combo = QComboBox()
        self.service_combo.currentIndexChanged.connect(self._on_service_changed)
        form.addRow("Service", self.service_combo)

        self.service_other = QLineEdit()
        self.service_other.setPlaceholderText("Nom du nouveau service")
        self.service_other.setVisible(False)
        form.addRow("", self.service_other)

        self.position_combo = QComboBox()
        self.position_combo.currentIndexChanged.connect(self._on_position_changed)
        form.addRow("Fonction", self.position_combo)

        self.position_other = QLineEdit()
        self.position_other.setPlaceholderText("Intitulé de la nouvelle fonction")
        self.position_other.setVisible(False)
        form.addRow("", self.position_other)

        self.contract_type = QComboBox()
        for value in ContractType:
            self.contract_type.addItem(value.label, value.value)
        self.contract_type.currentIndexChanged.connect(self._on_contract_changed)
        form.addRow("Type de contrat", self.contract_type)

        self.hire_date = QDateEdit(QDate.currentDate())
        self.hire_date.setCalendarPopup(True)
        self.hire_date.setDisplayFormat("dd/MM/yyyy")
        form.addRow(self._required("Date d'embauche"), self.hire_date)

        self.contract_end_date = _optional_date()
        form.addRow("Fin de contrat", self.contract_end_date)

        self.manager = QComboBox()
        form.addRow("Responsable", self.manager)

        self.is_shift_worker = QCheckBox("Soumis aux gardes et astreintes")
        form.addRow("", self.is_shift_worker)

        self.exempt_from_punch = QCheckBox("Dispensé de pointage")
        form.addRow("", self.exempt_from_punch)

        self.contract_hint = QLabel()
        self.contract_hint.setObjectName("Muted")
        self.contract_hint.setWordWrap(True)
        form.addRow("", self.contract_hint)

        return page

    def _build_contact_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("FormPage")
        form = QFormLayout(page)
        form.setContentsMargins(18, 18, 18, 18)
        form.setSpacing(12)
        form.setHorizontalSpacing(16)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.phone = QLineEdit()
        self.phone.setPlaceholderText("+223 76 00 00 00")
        form.addRow("Téléphone", self.phone)

        self.phone_alt = QLineEdit()
        form.addRow("Autre téléphone", self.phone_alt)

        self.email = QLineEdit()
        form.addRow("Adresse électronique", self.email)

        self.address = QLineEdit()
        form.addRow("Adresse", self.address)

        form.addRow(separator())

        self.emergency_name = QLineEdit()
        form.addRow("Personne à prévenir", self.emergency_name)

        self.emergency_phone = QLineEdit()
        self.emergency_phone.setPlaceholderText("+223 …")
        form.addRow("Téléphone d'urgence", self.emergency_phone)

        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Observations éventuelles")
        self.notes.setMinimumHeight(90)
        form.addRow("Notes", self.notes)

        return page

    # --- Données de référence ------------------------------------------------

    def _load_reference_data(self) -> None:
        with connection() as conn:
            self._services = ServiceRepository(self.ctx.write).list_active(conn)
            self._positions = PositionRepository(self.ctx.write).list_active(conn)
            colleagues = EmployeeRepository(self.ctx.write).search(conn)

        self.service_combo.clear()
        self.service_combo.addItem(_NONE, None)
        for row in self._services:
            self.service_combo.addItem(row.name, row.uuid)
        self.service_combo.addItem(_OTHER, _OTHER)

        self.position_combo.clear()
        self.position_combo.addItem(_NONE, None)
        for row in self._positions:
            self.position_combo.addItem(row.title, row.uuid)
        self.position_combo.addItem(_OTHER, _OTHER)

        self.manager.clear()
        self.manager.addItem(_NONE, None)
        for row in colleagues:
            if self.employee_uuid and row.uuid == self.employee_uuid:
                continue
            self.manager.addItem(f"{row.last_name.upper()} {row.first_name}", row.uuid)

    def _on_service_changed(self) -> None:
        self.service_other.setVisible(self.service_combo.currentData() == _OTHER)

    def _on_position_changed(self) -> None:
        self.position_other.setVisible(self.position_combo.currentData() == _OTHER)

    def _on_contract_changed(self) -> None:
        contract = ContractType(self.contract_type.currentData())
        if not contract.accrues_leave:
            self.contract_hint.setText(
                "Ce type de contrat n'ouvre pas de droit à congés payés : "
                "aucun solde ne sera décompté."
            )
        else:
            self.contract_hint.setText("")

    # --- Pré-remplissage -----------------------------------------------------

    def _fill_from(self, row: Row) -> None:
        self.last_name.setText(row.last_name or "")
        self.first_name.setText(row.first_name or "")
        _select_data(self.gender, row.gender)
        _set_optional_date(self.birth_date, row.birth_date)
        self.birth_place.setText(row.birth_place or "")
        self.national_id.setText(row.national_id or "")
        if row.marital_status:
            index = self.marital_status.findText(row.marital_status)
            self.marital_status.setCurrentIndex(max(0, index))
        self.children_count.setValue(int(row.children_count or 0))

        self.matricule.setText(row.matricule or "")
        _select_data(self.service_combo, row.service_uuid)
        _select_data(self.position_combo, row.position_uuid)
        _select_data(self.contract_type, row.contract_type)
        if row.hire_date:
            self.hire_date.setDate(QDate.fromString(row.hire_date, "yyyy-MM-dd"))
        _set_optional_date(self.contract_end_date, row.contract_end_date)
        _select_data(self.manager, row.manager_uuid)
        self.is_shift_worker.setChecked(bool(row.is_shift_worker))
        self.exempt_from_punch.setChecked(bool(row.exempt_from_punch))

        self.phone.setText(row.phone or "")
        self.phone_alt.setText(row.phone_alt or "")
        self.email.setText(row.email or "")
        self.address.setText(row.address or "")
        self.emergency_name.setText(row.emergency_contact_name or "")
        self.emergency_phone.setText(row.emergency_contact_phone or "")
        self.notes.setPlainText(row.notes or "")
        self._on_contract_changed()

    # --- Enregistrement ------------------------------------------------------

    def _collect(self, conn) -> EmployeeForm:
        service_uuid = self.service_combo.currentData()
        if service_uuid == _OTHER:
            name = self.service_other.text().strip()
            service_uuid = ensure_service(conn, self.ctx.write, name) if name else None

        position_uuid = self.position_combo.currentData()
        if position_uuid == _OTHER:
            title = self.position_other.text().strip()
            position_uuid = ensure_position(conn, self.ctx.write, title) if title else None

        marital = self.marital_status.currentText()
        return EmployeeForm(
            last_name=self.last_name.text().strip(),
            first_name=self.first_name.text().strip(),
            hire_date=self.hire_date.date().toString("yyyy-MM-dd"),
            service_uuid=service_uuid,
            position_uuid=position_uuid,
            contract_type=self.contract_type.currentData(),
            matricule=self.matricule.text().strip() or None,
            gender=self.gender.currentData(),
            birth_date=_read_optional_date(self.birth_date),
            birth_place=self.birth_place.text().strip() or None,
            national_id=self.national_id.text().strip() or None,
            marital_status=None if marital == _NONE else marital,
            children_count=self.children_count.value(),
            phone=self.phone.text().strip() or None,
            phone_alt=self.phone_alt.text().strip() or None,
            email=self.email.text().strip() or None,
            address=self.address.text().strip() or None,
            emergency_contact_name=self.emergency_name.text().strip() or None,
            emergency_contact_phone=self.emergency_phone.text().strip() or None,
            manager_uuid=self.manager.currentData(),
            contract_end_date=_read_optional_date(self.contract_end_date),
            is_shift_worker=self.is_shift_worker.isChecked(),
            exempt_from_punch=self.exempt_from_punch.isChecked(),
            notes=self.notes.toPlainText().strip() or None,
        )

    def _submit(self) -> None:
        self.error.setVisible(False)
        try:
            with transaction() as conn:
                form = self._collect(conn)
                validation = self.service.validate(
                    conn, form, employee_uuid=self.employee_uuid
                )
                if not validation.ok:
                    self._show_errors(validation.errors)
                    raise _Abort

                if self.employee_uuid is None:
                    uuid, badge = self.service.create(
                        conn, form, issue_badge=self.issue_badge.isChecked()
                    )
                    self.employee_uuid = uuid
                    self.created_badge_code = badge.badge_code if badge else None
                else:
                    self.service.update(conn, self.employee_uuid, form)
        except _Abort:
            return
        except PermissionError as exc:
            self.error.setText(str(exc))
            self.error.setVisible(True)
            return
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.setVisible(True)
            return

        notify(self.parent() or self, "Fiche enregistrée.", "success")
        self.accept()

    def _show_errors(self, errors: dict[str, str]) -> None:
        field_widgets: dict[str, Any] = {
            "last_name": self.last_name,
            "first_name": self.first_name,
            "hire_date": self.hire_date,
            "birth_date": self.birth_date,
            "matricule": self.matricule,
            "contract_end_date": self.contract_end_date,
            "manager_uuid": self.manager,
        }
        for widget in field_widgets.values():
            widget.setProperty("invalid", False)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

        for name in errors:
            widget = field_widgets.get(name)
            if widget is not None:
                widget.setProperty("invalid", True)
                widget.style().unpolish(widget)
                widget.style().polish(widget)

        self.error.setText(" • ".join(errors.values()))
        self.error.setVisible(True)

    @staticmethod
    def _required(text: str) -> QLabel:
        label = QLabel(f"{text} <span style='color:#DC2626'>*</span>")
        label.setTextFormat(Qt.TextFormat.RichText)
        return label


class _Abort(Exception):
    """Interrompt la transaction sans écrire, quand la validation échoue."""


# --- Aides pour les dates optionnelles ---------------------------------------
# Qt n'a pas de « date vide ». On utilise une date sentinelle affichée comme
# non renseignée, plutôt que d'imposer une date de naissance à tout le monde.

_EMPTY_DATE = QDate(1900, 1, 1)


def _optional_date() -> QDateEdit:
    widget = QDateEdit(_EMPTY_DATE)
    widget.setCalendarPopup(True)
    widget.setDisplayFormat("dd/MM/yyyy")
    widget.setSpecialValueText("Non renseignée")
    widget.setMinimumDate(_EMPTY_DATE)
    widget.setMaximumDate(QDate(2100, 12, 31))
    return widget


def _read_optional_date(widget: QDateEdit) -> str | None:
    value = widget.date()
    if value == _EMPTY_DATE:
        return None
    return value.toString("yyyy-MM-dd")


def _set_optional_date(widget: QDateEdit, value: str | None) -> None:
    if not value:
        widget.setDate(_EMPTY_DATE)
        return
    widget.setDate(QDate.fromString(value, "yyyy-MM-dd"))


def _select_data(combo: QComboBox, value: object) -> None:
    index = combo.findData(value)
    combo.setCurrentIndex(index if index >= 0 else 0)


def today_iso() -> str:
    return date.today().isoformat()
