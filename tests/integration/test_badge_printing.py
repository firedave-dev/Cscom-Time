"""Impression des badges : planche verticale, tout le personnel ou un service."""

from __future__ import annotations

from io import BytesIO

import cv2
import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select

from cscom.core.enums import BadgeRevokeReason, DeviceType
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import BadgeRepository, ServiceRepository
from cscom.reports.pdf.badge_sheet import qr_image_bytes
from cscom.services.auth_service import AuthService
from cscom.services.badge_print_service import BadgePrintService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeForm, EmployeeService


@pytest.fixture
def as_admin(context: AppContext) -> AppContext:
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DeviceType.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        assert AuthService(context).sign_in(conn, "administration", passwords["ADMIN"]).ok
    return context


def _services(context: AppContext) -> dict[str, str]:
    with connection() as conn:
        return {row.code: row.uuid for row in ServiceRepository(context.write).list_active(conn)}


def _hire(context: AppContext, last_name: str, service_uuid: str | None) -> str:
    form = EmployeeForm(
        last_name=last_name,
        first_name="Aminata",
        hire_date="2024-03-01",
        service_uuid=service_uuid,
    )
    with transaction() as conn:
        uuid, _ = EmployeeService(context).create(conn, form)
    return uuid


def test_everyone_or_one_service(as_admin: AppContext) -> None:
    services = _services(as_admin)
    _hire(as_admin, "Traoré", services["MAT"])
    _hire(as_admin, "Coulibaly", services["MAT"])
    _hire(as_admin, "Keita", services["LAB"])

    printer = BadgePrintService(as_admin)
    with connection() as conn:
        everyone = printer.prepare(conn)
        maternity = printer.prepare(conn, services["MAT"])

    assert len(everyone.badges) == 3
    assert everyone.label == "Tout le personnel"
    assert {badge.full_name for badge in maternity.badges} == {
        "TRAORÉ Aminata",
        "COULIBALY Aminata",
    }
    # Triés par nom au sein d'un service.
    assert [b.full_name for b in maternity.badges] == ["COULIBALY Aminata", "TRAORÉ Aminata"]


def test_staff_without_an_active_badge_is_listed_not_printed(as_admin: AppContext) -> None:
    services = _services(as_admin)
    _hire(as_admin, "Traoré", services["MAT"])
    lost = _hire(as_admin, "Sangaré", services["MAT"])
    with transaction() as conn:
        EmployeeService(as_admin).revoke_badge(
            conn, lost, reason=BadgeRevokeReason.LOST, note="Perdu au marché"
        )

    with connection() as conn:
        batch = BadgePrintService(as_admin).prepare(conn, services["MAT"])

    assert [b.full_name for b in batch.badges] == ["TRAORÉ Aminata"]
    assert len(batch.without_badge) == 1 and "SANGARÉ" in batch.without_badge[0]


def test_departed_staff_is_not_printed(as_admin: AppContext) -> None:
    services = _services(as_admin)
    gone = _hire(as_admin, "Traoré", services["MAT"])
    with transaction() as conn:
        EmployeeService(as_admin).deactivate(
            conn, gone, departure_date="2026-08-31", reason="Fin de contrat"
        )

    with connection() as conn:
        batch = BadgePrintService(as_admin).prepare(conn)
    assert batch.badges == [] and batch.without_badge == []


def test_printing_writes_a_pdf_and_counts_each_badge(as_admin: AppContext, tmp_path) -> None:
    services = _services(as_admin)
    uuids = [_hire(as_admin, f"Agent{index}", services["MAT"]) for index in range(10)]

    printer = BadgePrintService(as_admin)
    with transaction() as conn:
        batch = printer.prepare(conn)
        path = printer.print_batch(conn, batch, tmp_path / "planche.pdf")

    content = path.read_bytes()
    assert content.startswith(b"%PDF")
    assert content.count(b"/Type /Page\n") + content.count(b"/Type /Page\r") == 2  # 9 + 1
    with connection() as conn:
        for uuid in uuids:
            assert BadgeRepository(as_admin.write).active_for(conn, uuid).printed_count == 1
        logged = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.action == "badge.print_batch")
        ).one()
    assert "10 badge(s)" in logged.message


def test_printing_requires_the_permission(context: AppContext) -> None:
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DeviceType.KIOSK
        )
        passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        assert AuthService(context).sign_in(conn, "pointage", passwords["POINTAGE"]).ok

    with pytest.raises(PermissionError), connection() as conn:
        BadgePrintService(context).prepare(conn)


def test_the_qr_keeps_a_full_quiet_zone_and_reads_small() -> None:
    """Marge blanche de 4 modules, lisible à ~2,5 pixels par module."""
    code = "AFGGQXRI3QPEBC4WZVJXBBTDIC6AADH5CAAF2BV2AVX55PI"
    image = Image.open(BytesIO(qr_image_bytes(code, box_size=1))).convert("L")
    pixels = np.array(image)
    modules = pixels.shape[0]
    assert modules == 29 + 2 * 4  # version 3, mode alphanumérique
    assert (pixels[:4] == 255).all() and (pixels[:, :4] == 255).all()

    small = cv2.resize(pixels, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_AREA)
    frame = np.full((360, 640), 170, np.uint8)
    y, x = (360 - small.shape[0]) // 2, (640 - small.shape[1]) // 2
    frame[y : y + small.shape[0], x : x + small.shape[1]] = small
    text, _, _ = cv2.QRCodeDetectorAruco().detectAndDecode(frame)
    assert text == code


def test_renewing_invalidates_every_card_in_circulation(as_admin: AppContext, tmp_path) -> None:
    """Planche renouvelée : seules ses cartes sont valides, même pour qui n'en avait pas."""
    services = _services(as_admin)
    kept = _hire(as_admin, "Traoré", services["MAT"])
    lost = _hire(as_admin, "Sangaré", services["MAT"])
    with transaction() as conn:
        EmployeeService(as_admin).revoke_badge(
            conn, lost, reason=BadgeRevokeReason.LOST, note="Perdu"
        )
        old_code = BadgeRepository(as_admin.write).active_for(conn, kept).badge_code

    printer = BadgePrintService(as_admin)
    with transaction() as conn:
        batch = printer.prepare(conn, services["MAT"])
        assert len(batch.badges) == 1 and len(batch.employee_uuids) == 2
        printer.print_batch(conn, batch, tmp_path / "planche.pdf", renew=True)

    printed = printer.last_batch
    assert printed is not None and len(printed.badges) == 2
    with connection() as conn:
        badges = BadgeRepository(as_admin.write)
        old = badges.by_code(conn, old_code)
        renewed = {badges.active_for(conn, uuid).badge_code for uuid in (kept, lost)}
        logged = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.action == "badge.renew_batch")
        ).one()
    assert not old.is_active, "l'ancienne carte doit être refusée par le kiosque"
    assert old_code not in renewed
    assert renewed == {badge.badge_code for badge in printed.badges}
    assert "2 badge(s)" in logged.message
