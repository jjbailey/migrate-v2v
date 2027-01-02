#!/usr/bin/env python3
# tests/test_azure_launch_public_ip.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_support import needs_ansible_playbook, task_named  # noqa: E402

LAUNCH_TASKS = yaml.safe_load(
    (ROOT / "playbooks/launch-azure-instance.yml").read_text())[0]["tasks"]
TASKS = yaml.safe_load(
    (ROOT / "playbooks/tasks/launch-azure-vm.yml").read_text())

class AzurePublicIPLaunchTests(unittest.TestCase):
    def test_existing_address_skips_creation_and_reaches_the_nic(self):
        create = task_named(TASKS, "Create the VM's public IP address")
        self.assertIn("azure_public_ip_name | length == 0", create["when"])
        nic = task_named(TASKS, "Create the VM's network interface")
        value = nic["azure.azcollection.azure_rm_networkinterface"][
            "ip_configurations"][0]["public_ip_address_name"]
        self.assertIn("azure_public_ip_name", value)

    def test_cleanup_only_removes_an_address_created_by_this_run(self):
        cleanup = task_named(TASKS, "Remove the public IP this run created")
        self.assertIn("azure_pip_created is defined", cleanup["when"])

    def test_existing_address_is_revalidated_before_launch(self):
        validate = task_named(TASKS, "Validate the selected existing Public IP resource")
        conditions = " ".join(validate["ansible.builtin.assert"]["that"])
        for expected in ("standard", "static", "ipv4", "azure_location", "zones"):
            self.assertIn(expected, conditions)

@needs_ansible_playbook()
class AzureReusedVMPublicIPTests(unittest.TestCase):
    PIP_ID = ("/subscriptions/s/resourceGroups/rg/providers/"
              "Microsoft.Network/publicIPAddresses/{}")

    def test_reused_vm_must_already_have_the_chosen_address(self):
        cases = [
            # (VM exists, requested, attached, should pass)
            (True, "operator-pip", "operator-pip", True),
            (True, "operator-pip", "Operator-PIP", True),
            (True, "operator-pip", "web-pip", False),
            (True, "operator-pip", None, False),
            (True, "", "web-pip", True),
            (False, "operator-pip", None, True),
        ]
        guard = task_named(
            LAUNCH_TASKS, "Require a reused VM to already have the chosen public IP")
        tasks = [{"ansible.builtin.set_fact": {"outcomes": []}}]
        for exists, requested, attached, _ in cases:
            nic = {"ip_configurations": [
                {"public_ip_address": self.PIP_ID.format(attached) if attached else None}]}
            tasks.extend([
                {"ansible.builtin.set_fact": {
                    "azure_vm_name": "web",
                    "azure_public_ip_name": requested,
                    "azure_vm_check": {"vms": [{"name": "web"}] if exists else []},
                    "azure_nic_info": {"networkinterfaces": [nic]},
                }},
                {**guard, "register": "guard_outcome", "ignore_errors": True},
                {"ansible.builtin.set_fact": {
                    "outcomes": "{{ outcomes + [{'failed': guard_outcome is failed, 'msg': guard_outcome.msg | default('')}] }}",
                }},
            ])
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "outcomes.json"
            tasks.append({"ansible.builtin.copy": {
                "dest": str(out), "content": "{{ outcomes | to_json }}",
            }})
            playbook = Path(directory) / "guard.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "tasks": tasks,
            }], sort_keys=False))
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(playbook)],
                text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            outcomes = json.loads(out.read_text())
        for (exists, requested, attached, passes), outcome in zip(cases, outcomes):
            with self.subTest(exists=exists, requested=requested, attached=attached):
                self.assertEqual(not outcome["failed"], passes, outcome)
                if not passes:
                    self.assertIn("keeps the address it has", outcome["msg"])

if __name__ == "__main__":
    unittest.main()
