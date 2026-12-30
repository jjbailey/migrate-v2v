#!/usr/bin/env python3
# tests/test_gcp_windows_prepare.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""A GCP migration prepares a Windows boot disk before staging it.

The real playbooks/tasks/migration/gcp/prepare-disks.yml and import.yml run
under ansible-playbook on a small streamOptimized VMDK made with qemu-img,
with a fake bin/prepare-windows-guest.sh (it writes a marker into the raw
disk) and the stub gcloud from test_gcp_import_resume.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_support import needs_ansible_playbook  # noqa: E402
from test_gcp_import_resume import GCLOUD_STUB  # noqa: E402

PREPARE_TASKS = ROOT / "playbooks/tasks/migration/gcp/prepare-disks.yml"
IMPORT_TASKS = ROOT / "playbooks/tasks/migration/gcp/import.yml"
MIB = 1024 * 1024
SIZE = 8 * MIB
MARKER = b"PREPARED-BY-FAKE"
PREPARED = "gcp-windows-boot-prepared.vmdk"

FAKE_PREPARE = r'''#!/usr/bin/env python3
import os, sys
disk, fmt = sys.argv[1], sys.argv[2]
with open(os.environ["PREPARE_LOG"], "a") as log:
    log.write(f"{disk} {fmt} {os.environ.get('LIBGUESTFS_BACKEND')}\n")
with open(disk, "r+b") as handle:
    handle.seek(1024 * 1024)
    handle.write(b"PREPARED-BY-FAKE")
print("prepare-windows-guest: done")
'''

@needs_ansible_playbook("qemu-img")
class GcpWindowsPrepareTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        stub_bin = self.tmp / "bin"
        stub_bin.mkdir()
        for name, text in (("gcloud", GCLOUD_STUB), ("prepare", FAKE_PREPARE)):
            (stub_bin / name).write_text(text)
            (stub_bin / name).chmod(0o755)
        self.preparer = stub_bin / "prepare"
        self.run_dir = self.tmp / "run"
        self.run_dir.mkdir()
        source = self.tmp / "source.raw"
        with open(source, "wb") as handle:
            handle.write(b"BOOT-SECTOR")
            handle.truncate(SIZE)
        subprocess.run(["qemu-img", "convert", "-f", "raw", "-O", "vmdk", "-o",
                        "subformat=streamOptimized", str(source),
                        str(self.run_dir / "disk-0.vmdk")], check=True)
        self.state_file = self.tmp / "state.json"
        self.log_file = self.tmp / "gcloud.log"
        self.prepare_log = self.tmp / "prepare.log"
        home = self.tmp / "home"
        home.mkdir()
        scratch = self.tmp / "tmp"
        scratch.mkdir()
        self.env = {
            "PATH": f"{stub_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(home),
            "TMPDIR": str(scratch),
            "LANG": "C.UTF-8",
            "GCLOUD_STUB_STATE": str(self.state_file),
            "GCLOUD_STUB_LOG": str(self.log_file),
            "PREPARE_LOG": str(self.prepare_log),
            "ANSIBLE_LOCALHOST_WARNING": "false",
        }

    def run_migration(self, guest_id, returncode=0, file_size=None, **extra):
        self.state_file.write_text(json.dumps({"0": {}}))
        if self.log_file.exists():
            self.log_file.unlink()
        playbook = self.tmp / "play.yml"
        variables = {
            "migration_target": "gcp",
            "service_account_key": "{}",
            "artifact_manifest": {
                "source_guest_id": guest_id,
                "disks": [{"index": 0, "path": "disk-0.vmdk", "capacity_bytes": SIZE,
                           "boot_candidate": True,
                           "file_size_bytes": file_size}],
            },
            "artifact_manifest_path": str(self.run_dir / "manifest.json"),
            "gcs_prefix": "migrate-v2v/123",
            "gcs_bucket": "bucket",
            "gcp_image_prefix": "vm-migration-123",
            "gcp_project": "p",
            "gcp_import_location": "l",
            "migration_run_id": "123",
            "migration_run_dir": str(self.run_dir),
            "migration_resume_mode": False,
            "gcp_windows_prepare_script": str(self.preparer),
            "gcp_libguestfs_path": str(self.tmp / "appliance"),
            "gcp_replace_existing_image": False,
            "gcp_created_image_names": [],
            "gcp_gcs_object_names": [],
            "gcp_image_names": [],
            "gcp_image_selflinks": [],
            "gcp_reused_image_names": [],
            "gcp_absent_object_pattern": "not found|matched no objects",
            "gcp_absent_resource_pattern": "not found|does not exist",
            "gcp_import_poll_retries": 2,
            "gcp_import_poll_delay": 0,
            "gcp_delete_poll_retries": 2,
            "gcp_delete_poll_delay": 0,
            "gcp_image_lookup_retries": 2,
            "gcp_image_lookup_delay": 0,
        }
        variables.update(extra)
        playbook.write_text(yaml.safe_dump([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars": variables,
            "tasks": [
                {"ansible.builtin.include_tasks": str(PREPARE_TASKS)},
                {"ansible.builtin.include_tasks": str(IMPORT_TASKS)},
            ],
        }], sort_keys=False))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            env=self.env, cwd=self.tmp, text=True, capture_output=True, timeout=180,
        )
        self.assertEqual(result.returncode, returncode, result.stdout + result.stderr)
        if returncode:
            return " ".join(result.stdout.split())
        return self.log_file.read_text().splitlines()

    def staged(self, calls):
        copies = [call.split() for call in calls if call.startswith("storage cp")]
        self.assertEqual(len(copies), 1, calls)
        self.assertEqual(copies[0][3], "gs://bucket/migrate-v2v/123/disk-0.vmdk")
        return Path(copies[0][2])

    def prepare_calls(self):
        return self.prepare_log.read_text().splitlines() if self.prepare_log.exists() else []

    def test_windows_boot_disk_is_prepared_and_staged(self):
        calls = self.run_migration("windows9_64Guest")
        staged = self.staged(calls)
        self.assertEqual(staged, self.run_dir / PREPARED)
        info = json.loads(subprocess.run(
            ["qemu-img", "info", "--output=json", str(staged)],
            check=True, capture_output=True, text=True).stdout)
        self.assertEqual(info["format"], "vmdk")
        self.assertEqual(info["format-specific"]["data"]["create-type"], "streamOptimized")
        self.assertEqual(info["virtual-size"], SIZE)
        check = self.tmp / "check.raw"
        subprocess.run(["qemu-img", "convert", "-f", "vmdk", "-O", "raw", str(staged),
                        str(check)], check=True)
        data = check.read_bytes()
        self.assertTrue(data.startswith(b"BOOT-SECTOR"))
        self.assertEqual(data[MIB:MIB + len(MARKER)], MARKER)
        self.assertEqual(self.prepare_calls(),
                         [f"{self.run_dir}/gcp-windows-boot.raw raw direct"])
        leftovers = {path.name for path in self.run_dir.iterdir()}
        self.assertNotIn("gcp-windows-boot.raw", leftovers)
        self.assertNotIn(PREPARED + ".tmp", leftovers)
        # A later attempt reuses the prepared disk without preparing it again.
        calls = self.run_migration("windows9_64Guest")
        self.assertEqual(self.staged(calls), self.run_dir / PREPARED)
        self.assertEqual(len(self.prepare_calls()), 1)

    def test_linux_and_opted_out_disks_are_staged_as_exported(self):
        for guest_id, extra in (("ubuntu64Guest", {}),
                                ("windows9_64Guest", {"gcp_windows_prepare": False})):
            with self.subTest(guest_id=guest_id, **extra):
                calls = self.run_migration(guest_id, **extra)
                self.assertEqual(self.staged(calls), self.run_dir / "disk-0.vmdk")
                self.assertEqual(self.prepare_calls(), [])
                self.assertFalse((self.run_dir / PREPARED).exists())

    def test_a_truncated_export_is_to_be_restored_not_deleted(self):
        actual = (self.run_dir / "disk-0.vmdk").stat().st_size
        output = self.run_migration("ubuntu64Guest", returncode=2, file_size=actual + 1)
        self.assertIn(f"missing or incomplete: {self.run_dir}/disk-0.vmdk.", output)
        self.assertIn("Restore the file from a valid copy", output)
        self.assertIn("-e discard_run_id=123", output)

if __name__ == "__main__":
    unittest.main()
