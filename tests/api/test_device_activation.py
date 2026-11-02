from __future__ import annotations

from cscom.app import _device_requires_activation


class _ApiBackend:
    status = "APPROVED"
    error: Exception | None = None

    def __init__(self, _url: str, _token: str) -> None:
        self.closed = False

    def device_status(self, _device_uuid: str) -> str:
        if self.error is not None:
            raise self.error
        return self.status

    def close(self) -> None:
        self.closed = True


def test_activation_check_only_requires_reactivation_when_server_denies(
    monkeypatch,
) -> None:
    monkeypatch.setattr("cscom.sync.api_backend.ApiBackend", _ApiBackend)

    assert not _device_requires_activation("https://api.centre.example", "token", "id")

    _ApiBackend.status = "REVOKED"
    assert _device_requires_activation("https://api.centre.example", "token", "id")


def test_activation_check_preserves_offline_operation(monkeypatch) -> None:
    class OfflineBackend(_ApiBackend):
        def device_status(self, _device_uuid: str) -> str:
            raise OSError("network unavailable")

    monkeypatch.setattr("cscom.sync.api_backend.ApiBackend", OfflineBackend)

    assert not _device_requires_activation("https://api.centre.example", "token", "id")
