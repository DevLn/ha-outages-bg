"""Shared fixtures."""

import sys

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load the integration from custom_components/."""
    return


if sys.platform == "win32":
    # Dev machines only (CI is Linux). The asyncio loop on Windows needs a local socket
    # pair, which the harness blocks; connections to other hosts stay blocked.
    # HA is POSIX-only, so a Windows venv also needs stub fcntl and resource modules.
    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None
