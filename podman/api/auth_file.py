"""Look up registry credentials in containers/docker style auth files."""

import base64
import binascii
import json
import logging
import os
from pathlib import Path
from typing import Any

from podman.api.http_utils import normalize_registry

logger = logging.getLogger("podman.auth_file")


def _candidate_files() -> list[Path]:
    """Auth files to consult, highest priority first.

    REGISTRY_AUTH_FILE, when set, is the only candidate, as in the podman CLI. The
    environment is read on every call, not at import time.
    """
    env_file = os.environ.get("REGISTRY_AUTH_FILE")
    if env_file:
        return [Path(env_file)]

    files = []
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        files.append(Path(runtime_dir) / "containers" / "auth.json")
    files.append(Path.home() / ".config" / "containers" / "auth.json")
    return files


def _entry_to_auth(entry: Any) -> dict[str, str] | None:
    """Convert one ``auths`` entry into an auth config, or None if unusable."""
    if not isinstance(entry, dict):
        return None

    if isinstance(entry.get("identitytoken"), str) and entry["identitytoken"]:
        return {"identitytoken": entry["identitytoken"]}

    username, password = entry.get("username"), entry.get("password")
    if isinstance(username, str) and isinstance(password, str) and username:
        return {"username": username, "password": password}

    token = entry.get("auth")
    if isinstance(token, str) and token:
        try:
            decoded = base64.b64decode(token, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
        username, sep, password = decoded.partition(":")
        if sep and username:
            return {"username": username, "password": password}
    return None


def find_registry_auth(registry: str) -> dict[str, str] | None:
    """Find credentials for a registry in the user's containers auth files.

    Files are consulted in the same order as the podman CLI (``REGISTRY_AUTH_FILE``, then
    ``$XDG_RUNTIME_DIR/containers/auth.json``, then ``~/.config/containers/auth.json``).
    Missing, unreadable or malformed files are ignored.

    Args:
        registry: Registry identifier, e.g. ``quay.io``.

    Returns:
        A dict with ``username``/``password`` or ``identitytoken``, or None if not found.
    """
    if not registry:
        return None
    wanted = normalize_registry(registry)

    for path in _candidate_files():
        try:
            with path.open(encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as e:
            logger.debug("Ignoring unreadable auth file %s: %s", path, e)
            continue

        auths = data.get("auths") if isinstance(data, dict) else None
        if not isinstance(auths, dict):
            continue

        for key, entry in auths.items():
            try:
                if normalize_registry(key) != wanted:
                    continue
            except ValueError:
                continue
            auth = _entry_to_auth(entry)
            if auth:
                return auth
    return None
