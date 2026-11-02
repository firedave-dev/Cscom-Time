from __future__ import annotations

import pytest
from sqlalchemy import select

from cscom.config.secrets import get_store
from cscom.constants import APP_VERSION
from cscom.core.enums import DeviceType
from cscom.data import schema
from cscom.data.database import transaction
from cscom.services.bootstrap_service import BootstrapService


class _ApiBackend:
    def __init__(self, _url: str) -> None:
        self.token = "new-device-token"
        self.activation_request: dict | None = None

    def ping(self) -> bool:
        return True

    def claim_activation(self, _code: str, device: dict) -> dict:
        self.activation_request = device
        return {
            "_id": "central-device-id",
            "name": "Poste central",
            "deviceType": "ADMIN",
            "status": "APPROVED",
        }

    def close(self) -> None:
        pass


@pytest.mark.parametrize("legacy_mongo_uri", [True, False])
def test_initialized_installation_migrates_identity_to_central_device(
    context, monkeypatch, legacy_mongo_uri: bool
) -> None:
    backend: _ApiBackend | None = None

    def backend_factory(url: str) -> _ApiBackend:
        nonlocal backend
        backend = _ApiBackend(url)
        return backend

    monkeypatch.setattr("cscom.sync.api_backend.ApiBackend", backend_factory)
    if legacy_mongo_uri:
        get_store().set_mongo_uri("mongodb://legacy.example")

    with transaction() as conn:
        service = BootstrapService(context)
        service.initialise_locally(
            conn,
            device_name="Poste local",
            device_type=DeviceType.ADMIN,
        )

    with transaction() as conn:
        result = service.initialise_from_central(
            conn,
            api_url="https://api.centre.example",
            activation_code="ACTIVATION-CODE",
            device_name="Poste local",
            device_type=DeviceType.ADMIN,
        )

    with transaction() as conn:
        device_ids = set(conn.execute(select(schema.devices.c.uuid)).scalars())
        queued_device_ids = set(
            conn.execute(
                select(schema.sync_outbox.c.entity_uuid).where(
                    schema.sync_outbox.c.entity_table == "devices",
                    schema.sync_outbox.c.status.in_(("PENDING", "FAILED", "IN_FLIGHT")),
                )
            ).scalars()
        )

    assert result.performed
    assert context.device.uuid == "central-device-id"
    assert device_ids == {"central-device-id"}
    assert queued_device_ids == {"central-device-id"}
    assert backend is not None
    assert backend.activation_request is not None
    assert backend.activation_request["expectedDeviceId"] is None
    assert backend.activation_request["hostname"] == "TEST-PC"
    assert backend.activation_request["appVersion"] == APP_VERSION
    assert get_store().api_url() == "https://api.centre.example"
    assert get_store().device_token() == "new-device-token"
    assert get_store().mongo_uri() is None
