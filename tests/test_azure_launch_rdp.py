#!/usr/bin/env python3
# tests/test_azure_launch_rdp.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""The Azure launch admits RDP only to Windows VMs, through their own group."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_support import needs_ansible_playbook  # noqa: E402

TASKS = yaml.safe_load((ROOT / "playbooks/tasks/launch-azure-vm.yml").read_text())
ASG = "migrate-v2v-rdp-asg"
ASG_ID = ("/subscriptions/s/resourceGroups/rg/providers/"
          f"Microsoft.Network/applicationSecurityGroups/{ASG}")

def task_named(name, tasks=TASKS):
    for task in tasks:
        if task.get("name") == name:
            return task
        for section in ("block", "rescue", "always"):
            try:
                return task_named(name, task.get(section, []))
            except LookupError:
                pass
    raise LookupError(name)

def rule(name, port="3389", **extra):
    return {"name": name, "access": "Allow", "direction": "Inbound",
            "protocol": "Tcp", "destination_port_range": port,
            "destination_port_ranges": [], **extra}

class AzureRdpRuleShapeTests(unittest.TestCase):
    def test_created_nsg_rule_targets_the_rdp_group(self):
        create = task_named("Create the launch network security group when it is missing")
        rules = create["azure.azcollection.azure_rm_securitygroup"]["rules"]
        self.assertIn("'destination_application_security_groups': [azure_rdp_asg_name]", rules)

    def test_written_rule_targets_the_rdp_group(self):
        write = task_named("Add or narrow the RDP rule on the existing NSG for a Windows guest")
        written = write["azure.azcollection.azure_rm_securitygroup"]["rules"][0]
        self.assertEqual(written["destination_application_security_groups"],
                         ["{{ azure_rdp_asg_name }}"])
        self.assertFalse(write["azure.azcollection.azure_rm_securitygroup"]["purge_rules"])

    def test_only_a_windows_nic_joins_the_group(self):
        nic = task_named("Create the VM's network interface")
        config = nic["azure.azcollection.azure_rm_networkinterface"]["ip_configurations"][0]
        self.assertIn("[azure_rdp_asg_name] if azure_os_type_effective == 'Windows' else []",
                      config["application_security_groups"])
        group = task_named("Create the application security group for RDP")
        self.assertEqual(group["when"], "azure_os_type_effective == 'Windows'")

@needs_ansible_playbook()
class AzureRdpRuleDecisionTests(unittest.TestCase):
    WRITE = "Add or narrow the RDP rule on the existing NSG for a Windows guest"
    WARN = "Warn that the existing NSG does not admit RDP"

    def decide(self, rules, source=""):
        """Which of the write and warn tasks would run, and the written source."""
        checks = {}
        for label, name in (("write", self.WRITE), ("warn", self.WARN)):
            checks[label] = "(" + ") and (".join(task_named(name)["when"]) + ")"
        written = task_named(self.WRITE)["azure.azcollection.azure_rm_securitygroup"]
        report = {
            "write": "{{ %s }}" % checks["write"],
            "warn": "{{ %s }}" % checks["warn"],
            "source": written["rules"][0]["source_address_prefix"],
        }
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "decision.json"
            playbook = Path(directory) / "decide.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {
                    "azure_rdp_source_prefix": "", "azure_ssh_source_prefix": source,
                    "azure_rdp_asg_name": ASG, "azure_os_type_effective": "Windows",
                    "azure_nsg_info": {"securitygroups": [{"rules": rules}]},
                },
                "tasks": [
                    task_named("Choose the RDP source for a Windows guest"),
                    task_named("Decide whether the play's allow-rdp rule must be written"),
                    {"ansible.builtin.copy": {"content": "{{ report | to_json }}",
                                              "dest": str(out)},
                     "vars": {"report": report}},
                ],
            }], sort_keys=False))
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(playbook)],
                                    text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            decision = json.loads(out.read_text())
        decision["source"] = decision["source"].strip()
        for key in ("write", "warn"):
            decision[key] = str(decision[key]).strip() == "True"
        return decision

    def test_missing_rule_is_written_with_the_given_source(self):
        decision = self.decide([rule("allow-ssh", port="22")], source="203.0.113.0/24")
        self.assertEqual(decision, {"write": True, "warn": False, "source": "203.0.113.0/24"})

    def test_missing_rule_without_a_source_warns(self):
        decision = self.decide([rule("allow-ssh", port="22")])
        self.assertEqual((decision["write"], decision["warn"]), (False, True))

    def test_earlier_rule_for_every_nic_is_narrowed_keeping_its_source(self):
        decision = self.decide([rule("allow-rdp", source_address_prefix="198.51.100.7")],
                               source="203.0.113.0/24")
        self.assertEqual(decision, {"write": True, "warn": False, "source": "198.51.100.7"})
        decision = self.decide([rule("allow-rdp", source_address_prefix="198.51.100.7")])
        self.assertEqual(decision, {"write": True, "warn": False, "source": "198.51.100.7"})

    def test_rule_already_on_the_group_is_left_alone(self):
        decision = self.decide([rule("allow-rdp", source_address_prefix="*",
                                     destination_application_security_groups=[ASG_ID.upper()])],
                               source="203.0.113.0/24")
        self.assertEqual((decision["write"], decision["warn"]), (False, False))

    def test_someone_elses_rdp_rule_is_left_alone(self):
        decision = self.decide([rule("corp-rdp", source_address_prefix="10.0.0.0/8")],
                               source="203.0.113.0/24")
        self.assertEqual((decision["write"], decision["warn"]), (False, False))

if __name__ == "__main__":
    unittest.main()
