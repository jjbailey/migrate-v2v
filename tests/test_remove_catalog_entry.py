#!/usr/bin/env python3
# tests/test_remove_catalog_entry.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Exercise catalog-only removal through the CLI."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "remove-catalog-entry.py"

class RemoveCatalogEntryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.env = dict(os.environ, MIGRATE_V2V_CATALOG_DIR=directory.name)
        self.migrations = Path(directory.name) / "migration-catalog.json"
        self.deployments = Path(directory.name) / "deployment-catalog.json"

    def write(self, path, key, rows):
        path.write_text(json.dumps({"schema_version": 1, key: rows, "custom": "preserved"}))

    def run_cli(self, *args):
        return subprocess.run([str(SCRIPT), *args], env=self.env, text=True, capture_output=True)

    def preview_key(self, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        key = result.stdout.splitlines()[1]
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        return key

    def test_name_only_previews_both_catalogs(self):
        self.write(self.migrations, "migrations", [
            {"vm_name": "windows10-base", "target_platform": "aws", "ami_id": "ami-match"},
            {"vm_name": "different", "target_platform": "aws", "ami_id": "ami-unrelated"},
        ])
        self.write(self.deployments, "deployments", [
            {"vm_name": "windows10-base", "target_platform": "gcp", "gcp_instance_name": "windows10-test"},
            {"vm_name": "different", "target_platform": "gcp", "gcp_instance_name": "unrelated"},
        ])
        before = (self.migrations.read_bytes(), self.deployments.read_bytes())

        result = self.run_cli("--name", "windows10-base")
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("Migration catalog:", "ami-match", "Launch catalog:", "windows10-test"):
            self.assertIn(text, result.stdout)
        self.assertNotIn("unrelated", result.stdout)
        self.assertEqual((self.migrations.read_bytes(), self.deployments.read_bytes()), before)

    def test_combined_preview_handles_a_missing_catalog_but_removal_requires_kind(self):
        self.write(self.deployments, "deployments", [
            {"vm_name": "source", "target_platform": "gcp", "gcp_instance_name": "windows10-test"},
        ])
        before = self.deployments.read_bytes()
        result = self.run_cli("--name", "windows10-test")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("gcp_instance_name='windows10-test'", result.stdout)
        self.assertFalse(self.migrations.exists())

        key = self.preview_key("launch")
        result = self.run_cli("--remove", key)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--remove requires a catalog type", result.stderr)
        self.assertEqual(self.deployments.read_bytes(), before)

    def test_remove_retired_migration_history_and_keep_other_records(self):
        retired = {"vm_name": "guest", "target_platform": "aws", "ami_id": "ami-old",
                   "status": "retired", "image_retired_at": "2026-11-28T00:00:00Z"}
        current = {**retired, "ami_id": "ami-current", "status": "completed"}
        self.write(self.migrations, "migrations", [retired, current])
        self.write(self.deployments, "deployments", [{"vm_name": "guest"}])
        before = self.migrations.read_bytes()
        deployment_bytes = self.deployments.read_bytes()
        key = self.preview_key("migration", "--status", "retired")
        self.assertEqual(self.migrations.read_bytes(), before)

        result = self.run_cli("migration", "--remove", key)
        self.assertEqual(result.returncode, 0, result.stderr)
        catalog = json.loads(self.migrations.read_text())
        self.assertEqual(catalog["migrations"], [current])
        self.assertEqual(catalog["custom"], "preserved")
        self.assertEqual(self.deployments.read_bytes(), deployment_bytes)

    def test_remove_launch_with_reused_name_in_another_project(self):
        launch = {"vm_name": "windows10-base", "target_platform": "gcp",
                  "status": "RUNNING", "gcp_instance_name": "windows10-test",
                  "gcp_zone": "us-central1-a", "gcp_project": "first"}
        other_project = {**launch, "gcp_project": "second"}
        self.write(self.deployments, "deployments", [launch, other_project])
        result = self.run_cli("launch", "--name", "windows10-test")
        self.assertEqual(result.returncode, 0, result.stderr)
        _, first_key, first_summary, second_key, second_summary = result.stdout.splitlines()
        self.assertNotEqual(first_key, second_key)
        self.assertIn("gcp_project='first'", first_summary)
        self.assertIn("gcp_project='second'", second_summary)

        result = self.run_cli("launch", "--name", "other-name", "--remove", first_key)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--name/--status exclude that key", result.stderr)

        result = self.run_cli("launch", "--name", "windows10-test", "--remove", first_key)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.deployments.read_text())["deployments"], [other_project])

    def test_reject_stale_keys_and_remove_one_duplicate_record(self):
        row = {"vm_name": "guest", "target_platform": "azure", "azure_vm_name": "guest-test"}
        self.write(self.deployments, "deployments", [row])
        key = self.preview_key("launch")

        self.write(self.deployments, "deployments", [{**row, "status": "STOPPED"}])
        before = self.deployments.read_bytes()
        result = self.run_cli("launch", "--remove", key)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no exact match", result.stderr)
        self.assertEqual(self.deployments.read_bytes(), before)

        # The key hashes the whole row, so duplicates are identical; one
        # removal takes exactly one copy.
        other = {**row, "azure_vm_name": "other"}
        self.write(self.deployments, "deployments", [row, other, row])
        result = self.run_cli("launch", "--remove", key)
        self.assertEqual(result.returncode, 0, result.stderr)
        remaining = json.loads(self.deployments.read_text())["deployments"]
        self.assertEqual(sorted(remaining, key=json.dumps), sorted([row, other], key=json.dumps))

    def test_reject_migration_with_unfinished_image_deletion(self):
        row = {"vm_name": "guest", "target_platform": "openstack", "status": "retiring"}
        self.write(self.migrations, "migrations", [row])
        before = self.migrations.read_bytes()
        key = self.preview_key("migration")
        result = self.run_cli("migration", "--remove", key)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("finish the image deletion", result.stderr)
        self.assertEqual(self.migrations.read_bytes(), before)

    def test_completed_migration_needs_force(self):
        row = {"vm_name": "guest", "target_platform": "aws", "status": "completed", "ami_id": "ami-1"}
        self.write(self.migrations, "migrations", [row])
        before = self.migrations.read_bytes()
        key = self.preview_key("migration")
        result = self.run_cli("migration", "--remove", key)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cloud images may still exist", result.stderr)
        self.assertEqual(self.migrations.read_bytes(), before)

        result = self.run_cli("migration", "--remove", key, "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.migrations.read_text())["migrations"], [])

    def test_retained_migration_is_refused_even_with_force(self):
        row = {"vm_name": "guest", "target_platform": "gcp", "status": "completed",
               "gcp_boot_image_name": "img", "image_retained": True}
        self.write(self.migrations, "migrations", [row])
        before = self.migrations.read_bytes()
        key = self.preview_key("migration")
        result = self.run_cli("migration", "--remove", key, "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("marked retained", result.stderr)
        self.assertEqual(self.migrations.read_bytes(), before)

    def test_filters_that_exclude_the_key_are_named(self):
        rows = [{"vm_name": "one", "target_platform": "aws", "instance_id": "i-1"},
                {"vm_name": "two", "target_platform": "aws", "instance_id": "i-2"}]
        self.write(self.deployments, "deployments", rows)
        key = self.preview_key("launch", "--name", "one")
        before = self.deployments.read_bytes()
        result = self.run_cli("launch", "--name", "two", "--remove", key)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--name/--status exclude that key", result.stderr)
        self.assertEqual(self.deployments.read_bytes(), before)

    def test_force_requires_remove(self):
        result = self.run_cli("migration", "--force")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--force applies only with --remove", result.stderr)

if __name__ == "__main__":
    unittest.main()
