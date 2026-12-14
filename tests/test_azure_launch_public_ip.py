#!/usr/bin/env python3
# tests/test_azure_launch_public_ip.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
TASKS = yaml.safe_load(
    (ROOT / "playbooks/tasks/launch-azure-vm.yml").read_text())

def task_named(name):
    for task in TASKS:
        if task.get("name") == name:
            return task
        for section in ("block", "rescue", "always"):
            for nested in task.get(section, []):
                if nested.get("name") == name:
                    return nested
    raise AssertionError(f"task not found: {name}")

class AzurePublicIPLaunchTests(unittest.TestCase):
    def test_existing_address_skips_creation_and_reaches_the_nic(self):
        create = task_named("Create the VM's public IP address")
        self.assertIn("azure_public_ip_name | length == 0", create["when"])
        nic = task_named("Create the VM's network interface")
        value = nic["azure.azcollection.azure_rm_networkinterface"][
            "ip_configurations"][0]["public_ip_address_name"]
        self.assertIn("azure_public_ip_name", value)

    def test_cleanup_only_removes_an_address_created_by_this_run(self):
        cleanup = task_named("Remove the public IP this run created")
        self.assertIn("azure_pip_created is defined", cleanup["when"])

    def test_existing_address_is_revalidated_before_launch(self):
        validate = task_named("Validate the selected existing Public IP resource")
        conditions = " ".join(validate["ansible.builtin.assert"]["that"])
        for expected in ("standard", "static", "ipv4", "azure_location", "zones"):
            self.assertIn(expected, conditions)

if __name__ == "__main__":
    unittest.main()
