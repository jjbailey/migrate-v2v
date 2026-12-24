#!/usr/bin/env python3
# tests/test_gcp_launch_guards.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Exercise the GCP launch guards without calling a cloud API."""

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
DISK_TASKS = yaml.safe_load((ROOT / "playbooks/tasks/launch-gcp-data-disk-create.yml").read_text())
ATTACH_TASKS = yaml.safe_load((ROOT / "playbooks/tasks/launch-gcp-data-disk-attach.yml").read_text())
LAUNCH_TASKS = yaml.safe_load((ROOT / "playbooks/launch-gcp-instance.yml").read_text())[0]["tasks"]

def task_named(tasks, name):
    for task in tasks:
        if task.get("name") == name:
            return task
        if "block" in task:
            try:
                return task_named(task["block"], name)
            except LookupError:
                pass
    raise LookupError(name)

@needs_ansible_playbook()
class GcpLaunchGuardTests(unittest.TestCase):
    def run_tasks(self, tasks):
        with tempfile.TemporaryDirectory() as directory:
            playbook = Path(directory) / "guards.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "tasks": tasks,
            }], sort_keys=False))
            return subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(playbook)],
                text=True, capture_output=True, timeout=30,
            )

    def test_long_instance_name_keeps_distinct_disk_suffixes(self):
        result = self.run_tasks([
            {"ansible.builtin.set_fact": {
                "gcp_instance_name": "short-vm", "gcp_data_disk_index": 0,
            }},
            DISK_TASKS[0], DISK_TASKS[1],
            {"ansible.builtin.assert": {"that": [
                "gcp_data_disk_name == 'short-vm-data-1'",
            ]}},
            {"ansible.builtin.set_fact": {
                "gcp_instance_name": "a" * 63, "gcp_data_disk_index": 0,
            }},
            DISK_TASKS[0], DISK_TASKS[1],
            {"ansible.builtin.set_fact": {
                "first_disk": "{{ gcp_data_disk_name }}", "gcp_data_disk_index": 1,
            }},
            DISK_TASKS[0], DISK_TASKS[1],
            {"ansible.builtin.assert": {"that": [
                "first_disk != gcp_data_disk_name",
                "first_disk | length <= 63",
                "gcp_data_disk_name | length <= 63",
                "first_disk is match('.*-data-1$')",
                "gcp_data_disk_name is match('.*-data-2$')",
            ]}},
            {"ansible.builtin.set_fact": {
                "first_instance_disk": "{{ first_disk }}",
                "gcp_instance_name": "a" * 62 + "b",
                "gcp_data_disk_index": 0,
            }},
            DISK_TASKS[0], DISK_TASKS[1],
            {"ansible.builtin.assert": {"that": [
                "first_instance_disk != gcp_data_disk_name",
                "gcp_data_disk_name | length <= 63",
            ]}},
        ])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_existing_instance_must_match_migration(self):
        guard = task_named(LAUNCH_TASKS, "Refuse to reuse an instance from another migration")
        for recorded_migration, should_pass in (("migration-1", True), ("old-migration", False)):
            with self.subTest(recorded_migration=recorded_migration):
                result = self.run_tasks([{
                    "ansible.builtin.set_fact": {
                        "vm_name": "source-vm",
                        "gcp_instance_name": "target-vm",
                        "gcp_migration_id": "migration-1",
                        "gcp_instance_check": {
                            "rc": 0,
                            "stdout": json.dumps({"metadata": {"items": [
                                {"key": "MigratedFrom", "value": "source-vm"},
                                {"key": "SourceMigrationId", "value": recorded_migration},
                            ]}}),
                        },
                    },
                }, guard])
                self.assertEqual(result.returncode == 0, should_pass, result.stdout + result.stderr)

    def reuse(self, exists, status):
        """Run the start, describe and record steps against a stub gcloud."""
        entry = task_named(LAUNCH_TASKS, "Build the GCP deployment catalog entry")
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            state, log = tmp / "status", tmp / "gcloud.log"
            state.write_text(status)
            stub = tmp / "gcloud"
            stub.write_text(f"""#!/bin/sh
echo "$3" >> "{log}"
case "$3" in
    start | resume) echo RUNNING > "{state}" ;;
    describe) printf '{{"status": "%s"}}' "$(cat "{state}")" ;;
esac
""")
            stub.chmod(0o755)
            playbook = tmp / "reuse.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {
                    "gcp_instance_name": "web", "gcp_zone": "z", "gcp_project": "p",
                    "gcp_gcloud_env": {},
                    "gcp_instance_check": (
                        {"rc": 0, "stdout": json.dumps({"status": status})}
                        if exists else {"rc": 1, "stdout": ""}),
                    "recorded": entry["ansible.builtin.set_fact"][
                        "gcp_deployment_entry"]["status"],
                },
                "tasks": [
                    task_named(LAUNCH_TASKS, "Start a reused GCP instance that is not running"),
                    task_named(LAUNCH_TASKS, "Describe the GCP instance"),
                    {"ansible.builtin.copy": {
                        "dest": str(tmp / "recorded"), "content": "{{ recorded }}"}},
                ],
            }], sort_keys=False))
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(playbook)],
                env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"},
                text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return log.read_text().split(), (tmp / "recorded").read_text()

    def test_reused_instance_is_started_and_its_real_status_recorded(self):
        for exists, status, calls, recorded in (
                (True, "TERMINATED", ["start", "describe"], "RUNNING"),
                (True, "SUSPENDED", ["resume", "describe"], "RUNNING"),
                (True, "RUNNING", ["describe"], "RUNNING"),
                (True, "REPAIRING", ["describe"], "REPAIRING"),
                (False, "RUNNING", ["describe"], "RUNNING")):
            with self.subTest(exists=exists, status=status):
                self.assertEqual(self.reuse(exists, status), (calls, recorded))

    def test_reuse_check_reads_the_instance_status(self):
        check = task_named(LAUNCH_TASKS, "Check whether the GCP instance already exists")
        self.assertIn("--format=json(name,status,metadata.items)",
                      check["ansible.builtin.command"]["argv"])

    def test_static_address_must_already_be_on_a_reused_instance(self):
        guard = task_named(LAUNCH_TASKS, "Validate the selected static external IP address")
        mine = "https://www.googleapis.com/compute/v1/projects/p/zones/us-central1-a/instances/web"
        other = mine.replace("/web", "/db")
        cases = [
            # (instance exists, status, users, should pass)
            (False, "RESERVED", [], True),
            (False, "IN_USE", [other], False),
            (True, "IN_USE", [mine], True),
            (True, "RESERVED", [], False),
            (True, "IN_USE", [other], False),
        ]
        for exists, status, users, passes in cases:
            with self.subTest(exists=exists, status=status, users=users):
                result = self.run_tasks([
                    {"ansible.builtin.set_fact": {
                        "gcp_static_address": "operator-address",
                        "gcp_zone": "us-central1-a", "gcp_region": "us-central1",
                        "gcp_instance_name": "web",
                        "gcp_instance_check": {"rc": 0 if exists else 1},
                        "gcp_static_address_description": {"stdout": json.dumps({
                            "addressType": "EXTERNAL", "status": status, "users": users,
                        })},
                    }},
                    guard,
                ])
                self.assertEqual(result.returncode == 0, passes, result.stdout)
                if not passes and exists:
                    self.assertIn("keeps the address it has", result.stdout)

    def test_missing_project_ssh_key_is_reported(self):
        read = task_named(LAUNCH_TASKS, "Read the project's SSH keys")
        warn = task_named(LAUNCH_TASKS, "Warn when the instance would get no SSH key")
        debian, windows = "debian12_64Guest", "windows2022srvNext_64Guest"

        def keys(*lines):
            return json.dumps({"commonInstanceMetadata": {"items": [
                {"key": "other", "value": "cloudinit:decoy"},
                {"key": "ssh-keys", "value": "\n".join(lines)}]}})

        none, unreadable = "has no 'cloudinit:' entry", "could not read the SSH keys"
        # name: (gcloud output, its exit code, guest, key file, instance exists, warning)
        cases = {
            "cloudinit key": (keys("jo:ssh-rsa A", "cloudinit:ssh-ed25519 B"), 0, debian, "", False, None),
            "default user's key": (keys("debian:ssh-ed25519 B"), 0, debian, "", False, None),
            "another distribution's key": (keys("ubuntu:ssh-ed25519 B"), 0, debian, "", False, none),
            "only other users": (keys("root:ssh-ed25519 B", "jo:ssh-rsa A"), 0, debian, "", False, none),
            "unknown guest": (keys("debian:ssh-ed25519 B"), 0, "", "", False, none),
            "no metadata": ("{}", 0, debian, "", False, none),
            "null output": ("null", 0, debian, "", False, none),
            "no items": ('{"commonInstanceMetadata": {}}', 0, debian, "", False, none),
            "denied": ("", 1, debian, "", False, unreadable),
            "key file given": ("{}", 0, debian, "/k.pub", False, None),
            "windows": ("{}", 0, windows, "", False, None),
            "reused instance": ("{}", 0, debian, "", True, None),
        }
        tasks = []
        for name, (output, code, guest, key_file, exists, _) in cases.items():
            tasks.append({"name": name, "vars": {
                "gcp_project": "p", "gcp_instance_name": "web", "gcp_gcloud_env": {},
                "gcp_source_guest_id": guest, "gcp_ssh_public_key_file": key_file,
                "gcp_instance_check": {"rc": 0 if exists else 1},
            }, "block": [
                {"ansible.builtin.debug": {"msg": f"CASE {name}"}},
                {**read, "ansible.builtin.command": {"argv": [
                    "sh", "-c", 'printf %s "$1"; exit "$2"', "sh", output, str(code)]}},
                warn]})
        result = self.run_tasks(tasks)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sections = result.stdout.split('"msg": "CASE ')[1:]
        self.assertEqual(len(sections), len(cases))
        for section, (name, case) in zip(sections, cases.items()):
            with self.subTest(name=name):
                self.assertTrue(section.startswith(name))
                if case[-1]:
                    self.assertIn(case[-1], section)
                else:
                    self.assertNotIn("WARNING", section)

    def test_project_ssh_key_check_asks_gcloud_for_the_metadata(self):
        argv = task_named(LAUNCH_TASKS, "Read the project's SSH keys")["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[:4], ["gcloud", "compute", "project-info", "describe"])
        self.assertIn("--format=json(commonInstanceMetadata.items)", argv)

    def test_existing_disk_must_match_source_image(self):
        guard = task_named(DISK_TASKS, "Refuse a data disk made from another image")
        for recorded_project, recorded_image, should_pass in (
            ("p", "new-image", True),
            ("p", "old-image", False),
            ("other-project", "new-image", False),
        ):
            with self.subTest(recorded_project=recorded_project, recorded_image=recorded_image):
                result = self.run_tasks([{
                    "ansible.builtin.set_fact": {
                        "gcp_data_disk_name": "target-data-1",
                        "gcp_project": "p",
                        "gcp_data_image": "new-image",
                        "gcp_data_disk_check": {
                            "rc": 0,
                            "stdout": json.dumps({"sourceImage": f"projects/{recorded_project}/global/images/{recorded_image}"}),
                        },
                    },
                }, guard])
                self.assertEqual(result.returncode == 0, should_pass, result.stdout + result.stderr)

    def test_existing_device_must_hold_the_expected_disk(self):
        guard = task_named(ATTACH_TASKS, "Refuse a different disk at the expected device name")
        for disk_name, should_pass in (("target-data-1", True), ("other-disk", False)):
            with self.subTest(disk_name=disk_name):
                result = self.run_tasks([{
                    "ansible.builtin.set_fact": {
                        "gcp_instance_name": "target",
                        "gcp_data_disk_name": "target-data-1",
                        "gcp_data_device_name": "data-disk-1",
                        "gcp_attached_disks": {"stdout": json.dumps({"disks": [{
                            "deviceName": "data-disk-1",
                            "source": f"projects/p/zones/z/disks/{disk_name}",
                        }]})},
                    },
                }, guard])
                self.assertEqual(result.returncode == 0, should_pass, result.stdout + result.stderr)

    def test_created_disks_are_passed_to_instance_create(self):
        record = task_named(DISK_TASKS, "Record the GCP data disk to attach")
        build = task_named(LAUNCH_TASKS, "Build the GCP instance creation arguments")
        use_spec = task_named(ATTACH_TASKS, "Use the GCP data disk from the spec")
        result = self.run_tasks([
            {"ansible.builtin.set_fact": {
                "gcp_data_disk_specs": [], "gcp_data_disk_args": [],
                "gcp_data_disk_name": "vm-data-1", "gcp_data_device_name": "data-disk-1",
                "gcp_instance_name": "vm", "gcp_project": "p", "gcp_zone": "z",
                "gcp_machine_type": "m", "gcp_boot_image_name": "boot", "gcp_disk_type": "pd-ssd",
                "gcp_network": "default", "gcp_subnetwork": "", "gcp": {"tags": []},
                "gcp_no_address": False, "gcp_static_address": "operator-address",
                "gcp_static_address_description": {"stdout": json.dumps({"networkTier": "STANDARD"})},
                "gcp_ssh_public_key_file": "", "gcp_migration_id": "",
                "vm_name": "vm",
            }},
            record,
            {"ansible.builtin.set_fact": {
                "gcp_data_disk_name": "vm-data-2", "gcp_data_device_name": "data-disk-2"}},
            record,
            build,
            {"ansible.builtin.assert": {"that": [
                "'--disk=name=vm-data-1,device-name=data-disk-1,mode=rw,boot=no,auto-delete=no' in gcp_instance_create_args",
                "'--disk=name=vm-data-2,device-name=data-disk-2,mode=rw,boot=no,auto-delete=no' in gcp_instance_create_args",
                "'--address=operator-address' in gcp_instance_create_args",
                "'--network-tier=STANDARD' in gcp_instance_create_args",
                "gcp_data_disk_specs | length == 2",
            ]}},
            {"ansible.builtin.set_fact": {"gcp_data_disk_spec": {"name": "vm-data-2", "device": "data-disk-2"}}},
            use_spec,
            {"ansible.builtin.assert": {"that": [
                "gcp_data_disk_name == 'vm-data-2'", "gcp_data_device_name == 'data-disk-2'"]}},
        ])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_empty_gcp_projects_falls_back_to_the_legacy_mapping(self):
        with tempfile.TemporaryDirectory() as vault:
            (Path(vault) / "gcp.yml").write_text(yaml.safe_dump({
                "gcp_projects": {},
                "gcp_project": "legacy-project", "gcs_bucket": "bucket",
                "service_account_key": json.dumps({"client_email": "sa@example.com"}),
            }))
            result = self.run_tasks([
                {"ansible.builtin.set_fact": {"vault_dir": vault}},
                {"ansible.builtin.include_tasks":
                    str(ROOT / "playbooks/tasks/migration/gcp/select-project.yml")},
                {"ansible.builtin.assert": {"that": [
                    "gcp_target_project_name == 'legacy-project'",
                    "gcs_bucket == 'bucket'",
                ]}},
            ])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_rescue_removes_only_the_disks_this_run_created(self):
        create = task_named(DISK_TASKS, "Create the GCP data disk from its migrated image")
        record = task_named(DISK_TASKS, "Record a GCP data disk this run created")
        launch = task_named(LAUNCH_TASKS, "Create the data disks and the GCP instance")
        cleanup = dict(launch["rescue"][0])
        self.assertEqual(cleanup["name"], "Remove the GCP data disks this run created")
        # Run the rescue's delete through echo instead of gcloud.
        cleanup["ansible.builtin.command"] = {
            "argv": ["echo", "{{ item }}"]}
        cleanup.pop("environment")
        fake = {**create, "ansible.builtin.command": {"argv": ["true"]}}
        fake.pop("environment")
        result = self.run_tasks([
            {"ansible.builtin.set_fact": {"gcp_created_data_disk_names": []}},
            # An existing disk (an earlier attempt's) is reused: skipped.
            {"ansible.builtin.set_fact": {
                "gcp_data_disk_name": "vm-data-1", "gcp_data_disk_check": {"rc": 0}}},
            fake, record,
            # A missing disk is created by this run.
            {"ansible.builtin.set_fact": {
                "gcp_data_disk_name": "vm-data-2", "gcp_data_disk_check": {"rc": 1}}},
            fake, record,
            {"ansible.builtin.set_fact": {
                "gcp_instance_create": {"failed": True, "rc": 1}}},
            cleanup,
            {"ansible.builtin.assert": {"that": [
                "gcp_created_data_disk_names == ['vm-data-2']",
                "gcp_failed_launch_disk_cleanup.results | map(attribute='item') | list == ['vm-data-2']",
            ]}},
            # Once this run's instance exists the disks stay with it.
            {"ansible.builtin.set_fact": {"gcp_instance_create": {"changed": True, "rc": 0}}},
            {**cleanup, "register": "second_cleanup"},
            {"ansible.builtin.assert": {"that": ["second_cleanup is skipped"]}},
        ])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

if __name__ == "__main__":
    unittest.main()
