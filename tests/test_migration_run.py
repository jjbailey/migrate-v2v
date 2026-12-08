#!/usr/bin/env python3
# tests/test_migration_run.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Exercise the local run guards without a vCenter or cloud credentials."""

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import migration_run
from playbook_support import needs_ansible_playbook  # noqa: E402

class MigrationRunTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = migration_run.run_state_path(self.root, "openstack", "123")
        self.catalog = self.root / "migration-catalog.json"
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.identity = {"destination": {"project": "original", "region": "one"}, "run_dir": "run"}

    def claim(self, recovering=False, allow_legacy=False, identity=None):
        with patch.object(migration_run, "hold_lock_until_controller_exits"):
            migration_run.claim_run(self.path, self.catalog, "openstack", "123",
                                    identity or self.identity, recovering, allow_legacy, os.getpid())

    def test_cataloged_legacy_run_cannot_be_discarded(self):
        self.catalog.write_text(json.dumps({"schema_version": 1, "migrations": [{
            "target_platform": "openstack", "status": "completed",
            "snapshot_name": "ansible-openstack-vddk-snap-123",
        }]}))
        with self.assertRaisesRegex(ValueError, "cataloged as completed"):
            self.claim(recovering=True, allow_legacy=True)
        self.assertFalse(self.path.exists())

    def test_non_object_catalog_row_is_a_clean_error(self):
        self.catalog.write_text(json.dumps({"schema_version": 1, "migrations": ["row"]}))
        with self.assertRaisesRegex(ValueError, "JSON object"):
            self.claim()
        self.assertFalse(self.path.exists())

    def test_scope_stays_bound_and_completion_survives_catalog_removal(self):
        self.claim()
        with self.assertRaisesRegex(ValueError, "different .*destination"):
            self.claim(recovering=True, allow_legacy=True, identity={
                **self.identity, "destination": {"project": "other", "region": "one"},
            })
        self.claim(recovering=True)
        migration_run.mark_finished(self.path, "completed")
        with self.assertRaisesRegex(ValueError, "cataloged as completed"):
            self.claim(recovering=True)

    def test_legacy_scope_requires_explicit_adoption(self):
        with self.assertRaisesRegex(ValueError, "allow_legacy_run_scope"):
            self.claim(recovering=True)
        self.assertFalse(self.path.exists())
        self.claim(recovering=True, allow_legacy=True)
        self.assertEqual(migration_run.read_run_state(self.path)["identity"], self.identity)

    def test_staging_waits_for_a_previous_attempt_and_isolates_legacy_files(self):
        first = Path(migration_run.prepare_conversion(self.run_dir))
        (first / "disk-0.qcow2.tmp").touch()
        legacy = self.run_dir / "disks"
        legacy.mkdir()
        with (self.run_dir / ".conversion.lock").open("rb") as writer:
            fcntl.flock(writer, fcntl.LOCK_SH)
            with self.assertRaisesRegex(ValueError, "previous disk conversion"):
                migration_run.prepare_conversion(self.run_dir)
            self.assertTrue(first.is_dir())
        fresh = Path(migration_run.prepare_conversion(self.run_dir))
        self.assertNotEqual(first, fresh)
        self.assertFalse(first.exists())
        self.assertTrue(legacy.is_dir())

    @needs_ansible_playbook()
    def test_ansible_controller_holds_claim_until_exit(self):
        play = self.root / "play.yml"
        started = self.root / "started"
        finish = self.root / "finish"
        claim = {"migration_run": {
            "operation": "claim", "artifact_root": str(self.root),
            "target": "openstack", "run_id": "123", "run_dir": str(self.run_dir),
            "catalog": str(self.catalog), "identity": self.identity,
            "recovering": "{{ recovering | bool }}", "allow_legacy": "{{ false | bool }}",
        }}
        play.write_text(json.dumps([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "tasks": [claim, {"ansible.builtin.shell":
                             f"touch {started}; while [ ! -e {finish} ]; do sleep 0.1; done"}],
        }]))
        env = dict(os.environ, ANSIBLE_ACTION_PLUGINS=str(ROOT / "playbooks/action_plugins"))
        command = ["ansible-playbook", "-i", "localhost,", str(play), "-e", '{"recovering": false}']
        with subprocess.Popen(command, cwd=ROOT, env=env, start_new_session=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as controller:
            try:
                deadline = time.monotonic() + 10
                while not started.exists() and controller.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not started.exists():
                    controller.terminate()
                    self.fail(controller.communicate(timeout=10)[0])
                with self.assertRaisesRegex(ValueError, "already in use"):
                    self.claim(recovering=True)
            finally:
                finish.touch()
            output, _ = controller.communicate(timeout=10)
            self.assertEqual(controller.returncode, 0, output)
        deadline = time.monotonic() + 5
        while True:
            try:
                self.claim(recovering=True)
                break
            except ValueError as error:
                if "already in use" not in str(error) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
