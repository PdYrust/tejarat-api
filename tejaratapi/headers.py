"""Public and authenticated headers (spec sections 7 and 8)."""

from __future__ import annotations

import functools
import os
import platform
import subprocess
from collections.abc import Mapping

from .constants import (
    APP_SESSION_ID,
    APP_VERSION,
    AUTH_SCHEME,
    HEADER_AGENT,
    HEADER_API_VERSION,
    HEADER_COMMUNICATION_CHANNEL,
    HEADER_SIGNATURE,
)

__all__ = ["authenticated_headers", "default_device_type", "default_os_version", "public_headers"]


@functools.cache
def _android_prop(name: str) -> str | None:
    """An Android system property read with ``getprop``, or None off Android."""
    if "ANDROID_ROOT" not in os.environ:
        return None
    try:
        done = subprocess.run(["getprop", name], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    value = done.stdout.strip()
    return value if done.returncode == 0 and value else None


def default_device_type() -> str:
    """``Build.MANUFACTURER`` + space + ``Build.MODEL`` on Android, else the host platform."""
    device = " ".join(
        part
        for part in (_android_prop("ro.product.manufacturer"), _android_prop("ro.product.model"))
        if part
    )
    return device or f"{platform.system()} {platform.machine()}".strip()


def default_os_version() -> str:
    """``Build.VERSION.RELEASE`` on Android, else the kernel release."""
    return _android_prop("ro.build.version.release") or platform.release()


def public_headers(
    device_id: str,
    *,
    device_type: str | None = None,
    os_version: str | None = None,
    app_version: str = APP_VERSION,
) -> dict[str, str]:
    """Return the eight public headers sent on exchange, login and authenticated calls."""
    return {
        "X-API-VERSION": HEADER_API_VERSION,
        "Agent": HEADER_AGENT,
        "DeviceType": device_type or default_device_type(),
        "Signature": HEADER_SIGNATURE,
        "AppVer": app_version,
        "OSVer": os_version or default_os_version(),
        "CommunicationChannel": HEADER_COMMUNICATION_CHANNEL,
        "DeviceId": device_id,
    }


def authenticated_headers(public: Mapping[str, str], token: str) -> dict[str, str]:
    """Return the public headers plus ``Authorization`` and ``AppSessionId``."""
    return {
        **public,
        "Authorization": f"{AUTH_SCHEME} {token}",
        "AppSessionId": APP_SESSION_ID,
    }
