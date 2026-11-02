from __future__ import annotations

from typing import Any

from cscom.core.security.activation import secret_digest
from cscom.sync.backend import MongoBackend


class _Devices:
    def __init__(self) -> None:
        self.query: dict[str, Any] | None = None
        self.update: dict[str, Any] | None = None
        self.return_document = None
        self.document = {
            "_id": "device-1",
            "status": "PENDING",
            "activationCodeHash": secret_digest("ONE-TIME-SECRET"),
            "adminHistory": [],
        }

    def find_one_and_update(
        self, query: dict, update: dict, *, return_document
    ) -> dict:
        self.query = query
        self.update = update
        self.return_document = return_document
        self.document.update(update["$set"])
        self.document["adminHistory"].append(update["$push"]["adminHistory"])
        return self.document


def test_activation_records_a_secret_free_history_event() -> None:
    backend = MongoBackend.__new__(MongoBackend)
    devices = _Devices()
    backend._db = {"devices": devices}

    claimed = backend.claim_activation(
        " one-time-secret ",
        {
            "expectedDeviceId": "device-1",
            "tokenHash": secret_digest("device-token"),
            "hostname": "KIOSK-01",
            "appVersion": "1.0.0",
        },
    )

    assert claimed is devices.document
    assert devices.query is not None
    assert devices.query["_id"] == "device-1"
    assert devices.query["status"] == "PENDING"
    assert devices.query["$or"][0]["activationCodeHash"] == secret_digest(
        "ONE-TIME-SECRET"
    )
    assert devices.update is not None
    event = devices.update["$push"]["adminHistory"]
    assert event["action"] == "ACTIVATED"
    assert "ONE-TIME-SECRET" not in str(event)
    assert "device-token" not in str(event)
    assert devices.document["status"] == "APPROVED"
    assert devices.document["tokenHash"] == secret_digest("device-token")
