#!/usr/bin/env python3
# examples/check-vault-password.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Check a vault password before the install scripts save it.

usage: examples/check-vault-password.py VAULT_DIR   (password on stdin)

Uses only the standard library, because the install scripts ask for the
password before Ansible is installed. It checks each vault's HMAC and never
decrypts the contents. Exit status: 0 if the password fits, or if there is
nothing to check; 3 if it fits none of the encrypted vaults.
"""

import binascii
import hashlib
import hmac
import sys
from pathlib import Path

WRONG_PASSWORD = 3


def password_fits(vault, password):
    """True or False, or None if the bytes are not an AES256 Ansible vault."""
    header, _, body = vault.partition(b"\n")
    fields = header.strip().split(b";")
    if len(fields) < 3 or fields[0] != b"$ANSIBLE_VAULT" or fields[2] != b"AES256":
        return None
    try:
        salt, digest, ciphertext = (
            binascii.unhexlify(part)
            for part in binascii.unhexlify(b"".join(body.split())).split(b"\n", 2))
    except ValueError:
        return None
    # 32 bytes of cipher key, 32 of HMAC key, 16 of IV, as Ansible derives them.
    keys = hashlib.pbkdf2_hmac("sha256", password, salt, 10000, 80)
    return hmac.compare_digest(
        hmac.new(keys[32:64], ciphertext, "sha256").digest(), digest)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: check-vault-password.py VAULT_DIR")
    # Ansible strips the contents of a password file too.
    password = sys.stdin.buffer.read().strip()
    fits, wrong = [], []
    try:
        paths = sorted(path for path in Path(sys.argv[1]).glob("*.yml") if path.is_file())
        for path in paths:
            result = password_fits(path.read_bytes(), password)
            if result is not None:
                (fits if result else wrong).append(path.name)
    except OSError as error:
        print(f"WARNING: vault password not checked: {error}", file=sys.stderr)
        return 0
    if wrong and not fits:
        return WRONG_PASSWORD
    if wrong:
        print(f"WARNING: the vault password does not open {', '.join(wrong)}", file=sys.stderr)
    elif not fits:
        print("WARNING: vault password not checked: no encrypted vaults found", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
