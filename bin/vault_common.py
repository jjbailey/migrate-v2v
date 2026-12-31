#!/usr/bin/env python3
# bin/vault_common.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Shared Ansible Vault command and decryption helpers for project tools."""

import os
import shutil
import subprocess
from pathlib import Path

import yaml

DEFAULT_ARTIFACT_ROOT = "/work/migrate-v2v"
VAULT_TIMEOUT_SECONDS = 300

def default_vault_path(filename):
    """Runtime vault path: $MIGRATE_V2V_VAULT_DIR, else $ARTIFACT_ROOT/vaults."""
    vault_dir = Path(
        os.environ.get("MIGRATE_V2V_VAULT_DIR")
        or Path(os.environ.get("ARTIFACT_ROOT") or DEFAULT_ARTIFACT_ROOT) / "vaults"
    ).expanduser()
    return vault_dir / filename

def ansible_vault_bin():
    """Find ansible-vault in the configured virtualenv or on PATH."""
    venv_bin = Path(os.environ.get("DIB7_VENV_BIN", Path.home() / ".dib7/bin"))
    candidate = venv_bin / "ansible-vault"
    if os.access(candidate, os.X_OK):
        return str(candidate)
    found = shutil.which("ansible-vault")
    if not found:
        raise SystemExit(
            "ansible-vault not found in $DIB7_VENV_BIN or on PATH")
    return found

def read_vault(vault):
    """Decrypt a vault, using the configured or default password file."""
    command = [ansible_vault_bin(), "view", str(vault)]
    explicit = os.environ.get("VAULT_PASSWORD_FILE")
    # Like the shell wrappers, a set but unusable file is an error, not a
    # fallback, so a typo cannot quietly use a different password.
    if explicit and not (Path(explicit).is_file() and os.access(explicit, os.R_OK)
                         and Path(explicit).stat().st_size):
        raise SystemExit(
            f"VAULT_PASSWORD_FILE is missing, unreadable, or empty: {explicit}")
    for passfile in (explicit, str(Path.home() / ".dib-vault-pass")):
        if passfile and Path(passfile).is_file() and Path(passfile).stat().st_size:
            command += ["--vault-password-file", passfile]
            break
    # Without a password file ansible-vault prompts on the terminal. stdin is
    # closed and the wait bounded so a non-interactive caller cannot hang.
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            text=True, check=False, timeout=VAULT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"timed out decrypting {vault}") from None
    if result.returncode != 0:
        raise SystemExit(f"could not decrypt {vault}")
    try:
        data = yaml.safe_load(result.stdout)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        location = f" at line {mark.line + 1}" if mark is not None else ""
        raise SystemExit(f"could not parse decrypted vault {vault}{location}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SystemExit(f"decrypted vault {vault} must contain a YAML mapping")
    return data

def vault_projects(vault, map_name):
    """The vault's <map_name> entries keyed by string, or None without a file.

    The bin/ tools take credentials in this order: an explicit command-line
    flag, then credential variables exported in the environment, then the
    vault, then cached logins (az login, ~/.aws, gcloud). Callers decrypt
    the vault only when no flag or variable decided, so a user working from
    exported credentials is never prompted for the vault password. A vault
    that exists but cannot be decrypted stops the run instead of falling
    through to a cached login.
    """
    path = Path(vault)
    if not path.exists():
        return None
    data = read_vault(path) or {}
    return {str(key): value or {} for key, value in (
        data.get(map_name) or {}).items()}

def match_project(projects, wanted, fields):
    """First (key, entry) whose key or one of fields equals a wanted value.

    wanted is one identity or an iterable of them; comparisons are on
    strings, case-insensitively. Returns (None, None) when nothing matches.
    """
    if isinstance(wanted, str):
        wanted = {wanted}
    wanted = {str(value).lower() for value in wanted or () if str(value)}
    for key, entry in (projects or {}).items():
        identities = {key} | {str(entry.get(field, "") or "") for field in fields}
        if {identity.lower() for identity in identities if identity} & wanted:
            return key, entry
    return None, None

def environment_source(label, vault):
    """Describe an environment credential source, noting a skipped vault."""
    if Path(vault).exists():
        return f"{label}; {Path(vault).name} not consulted"
    return label
