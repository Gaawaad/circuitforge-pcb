"""API keys, kept in the credential storage of the operating system and nowhere else."""

from __future__ import annotations

import logging

log = logging.getLogger("circuitforge")
SERVICE = "CircuitForge AI"


class KeyStore:
    """Where there is no credential storage, keys are only remembered until the application closes."""

    def __init__(self) -> None:
        self._session: dict[str, str] = {}
        self._ring = _system_ring()

    @property
    def lasting(self) -> bool:
        return self._ring is not None

    def get(self, provider: str) -> str:
        if provider in self._session:
            return self._session[provider]
        if self._ring is None:
            return ""
        try:
            return self._ring.get_password(SERVICE, provider) or ""
        except Exception as exc:  # each platform raises its own kinds
            log.warning("The credential storage could not be read: %s", type(exc).__name__)
            return ""

    def set(self, provider: str, key: str) -> bool:
        """Returns False when the key is only kept until the application closes."""
        key = key.strip()
        self._session.pop(provider, None)
        if self._ring is not None:
            try:
                if key:
                    self._ring.set_password(SERVICE, provider, key)
                elif self._ring.get_password(SERVICE, provider):
                    self._ring.delete_password(SERVICE, provider)
                return True
            except Exception as exc:
                log.warning("The credential storage could not be written: %s", type(exc).__name__)
        self._session[provider] = key
        return not key


def _system_ring():
    try:
        import keyring
        from keyring.backends import fail

        ring = keyring.get_keyring()
        # Only the storage of the operating system counts, not a plug-in that writes plain files.
        good = not isinstance(ring, fail.Keyring) and type(ring).__module__.startswith("keyring.backends.")
        return ring if good else None
    except Exception as exc:
        log.warning("There is no credential storage: %s", type(exc).__name__)
        return None
