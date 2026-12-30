#!/usr/bin/env python3
# tests/test_check_vault_password.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""The vault password check that the examples/ install scripts run."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "check-vault-password.py"

# Written by ansible-vault; it holds "user: demo".
PASSWORD = "test vault password"
VAULT = """\
$ANSIBLE_VAULT;1.1;AES256
61323237663738343962613462636332393130366461376437626338353661626563316666663166
3937386633313264333763613562313063316637616134310a636135643234323539663331636364
32363537666364663337626337393566643265383733373536323736653933316630376234396637
3236613032666333360a353063663430313433353465633239303666343462316534653861383963
3763
"""


class CheckVaultPasswordTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.vaults = Path(directory.name)

    def check(self, password, vaults=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(vaults or self.vaults)],
            input=password + "\n", capture_output=True, text=True, check=False)

    def test_right_password(self):
        (self.vaults / "aws.yml").write_text(VAULT)
        result = self.check(PASSWORD)
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_wrong_password(self):
        (self.vaults / "aws.yml").write_text(VAULT)
        self.assertEqual(self.check(PASSWORD + "x").returncode, 3)
        self.assertEqual(self.check("").returncode, 3)

    def test_vault_id_header(self):
        labelled = VAULT.replace("$ANSIBLE_VAULT;1.1;AES256", "$ANSIBLE_VAULT;1.2;AES256;lab")
        self.assertNotEqual(labelled, VAULT)
        (self.vaults / "aws.yml").write_text(labelled)
        self.assertEqual(self.check(PASSWORD).returncode, 0)
        self.assertEqual(self.check("wrong").returncode, 3)

    def test_nothing_to_check_only_warns(self):
        (self.vaults / "plain.yml").write_text("user: demo\n")
        for vaults in (self.vaults, self.vaults / "missing"):
            result = self.check("anything", vaults)
            self.assertEqual(result.returncode, 0)
            self.assertIn("not checked", result.stderr)

    def test_names_a_vault_with_another_password(self):
        (self.vaults / "aws.yml").write_text(VAULT)
        # A changed ciphertext digit makes this one fail for every password.
        lines = VAULT.splitlines()
        lines[-1] = lines[-1][:-1] + ("1" if lines[-1][-1] != "1" else "2")
        (self.vaults / "gcp.yml").write_text("\n".join(lines) + "\n")
        result = self.check(PASSWORD)
        self.assertEqual(result.returncode, 0)
        self.assertIn("gcp.yml", result.stderr)
        self.assertNotIn("aws.yml", result.stderr)


if __name__ == "__main__":
    unittest.main()
