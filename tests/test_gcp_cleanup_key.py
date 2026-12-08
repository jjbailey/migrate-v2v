#!/usr/bin/env python3
# tests/test_gcp_cleanup_key.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""The GCP cleanup must remove the service-account key import.yml wrote."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_support import needs_ansible_playbook  # noqa: E402

CLEANUP = yaml.safe_load(
    (ROOT / "playbooks/tasks/migration/gcp/cleanup.yml").read_text())[0]
PREPARE = next(task for task in CLEANUP["block"]
               if task.get("name") == "Prepare service-account credentials for the discard")
REMOVE = next(task for task in CLEANUP["always"]
              if task.get("name") == "Remove the temporary service account key file")

@needs_ansible_playbook()
class GcpCleanupKeyTests(unittest.TestCase):
    def run_cleanup(self, directory, key, succeeded):
        playbook = Path(directory) / "cleanup.yml"
        playbook.write_text(yaml.safe_dump([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars": {"service_account_key": "{}", "discard_failed_artifacts": True},
            "tasks": [
                # What import.yml leaves behind.
                {"ansible.builtin.set_fact": {
                    "gcp_sa_key_file": {"path": str(key)},
                    "migration_succeeded": succeeded}},
                PREPARE,
                REMOVE,
            ],
        }], sort_keys=False))
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            text=True, capture_output=True, timeout=60,
        )

    def test_successful_run_removes_the_import_key(self):
        # On success the discard set-up is skipped; its skipped tempfile task
        # must not overwrite gcp_sa_key_file and hide the key from removal.
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "import-key.json"
            key.write_text("{}")
            result = self.run_cleanup(directory, key, True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(key.exists(), "the import's key file was left behind")

    def test_failed_run_keeps_using_the_import_key(self):
        # A failed run that already has a key reuses it and removes it.
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "import-key.json"
            key.write_text("{}")
            result = self.run_cleanup(directory, key, False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(key.exists(), "the import's key file was left behind")

if __name__ == "__main__":
    unittest.main()
