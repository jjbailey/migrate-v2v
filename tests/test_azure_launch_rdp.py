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

from playbook_support import needs_ansible_playbook, task_named  # noqa: E402

TASKS = yaml.safe_load((ROOT / "playbooks/tasks/launch-azure-vm.yml").read_text())
ASG = "migrate-v2v-rdp-asg"
ASG_ID = ("/subscriptions/s/resourceGroups/rg/providers/"
          f"Microsoft.Network/applicationSecurityGroups/{ASG}")

def rule(name, port="3389", **extra):
    return {"name": name, "access": "Allow", "direction": "Inbound",
            "protocol": "Tcp", "destination_port_range": port,
            "destination_port_ranges": [], **extra}

class AzureRdpRuleShapeTests(unittest.TestCase):
    def test_created_nsg_rule_targets_the_rdp_group(self):
        create = task_named(TASKS, "Create the launch network security group when it is missing")
        rules = create["azure.azcollection.azure_rm_securitygroup"]["rules"]
        self.assertIn("'destination_application_security_groups': [azure_rdp_asg_name]", rules)

    def test_written_rule_targets_the_rdp_group(self):
        write = task_named(TASKS, "Add or narrow the RDP rule on the existing NSG for a Windows guest")
        written = write["azure.azcollection.azure_rm_securitygroup"]["rules"][0]
        self.assertEqual(written["destination_application_security_groups"],
                         ["{{ azure_rdp_asg_name }}"])
        self.assertFalse(write["azure.azcollection.azure_rm_securitygroup"]["purge_rules"])

    def test_only_a_windows_nic_joins_the_group(self):
        nic = task_named(TASKS, "Create the VM's network interface")
        config = nic["azure.azcollection.azure_rm_networkinterface"]["ip_configurations"][0]
        self.assertIn("[azure_rdp_asg_name] if azure_os_type_effective == 'Windows' else []",
                      config["application_security_groups"])
        group = task_named(TASKS, "Create the application security group for RDP")
        self.assertEqual(group["when"], "azure_os_type_effective == 'Windows'")

@needs_ansible_playbook()
class AzureRdpRuleDecisionTests(unittest.TestCase):
    WRITE = "Add or narrow the RDP rule on the existing NSG for a Windows guest"
    WARN = "Warn that the existing NSG does not admit RDP"
    CASES = {
        "missing_with_source": ([rule("allow-ssh", port="22")], "203.0.113.0/24"),
        "missing_without_source": ([rule("allow-ssh", port="22")], ""),
        "narrow_with_source": ([rule("allow-rdp", source_address_prefix="198.51.100.7")], "203.0.113.0/24"),
        "narrow_without_source": ([rule("allow-rdp", source_address_prefix="198.51.100.7")], ""),
        "already_on_group": ([rule("allow-rdp", source_address_prefix="*",
                                   destination_application_security_groups=[ASG_ID.upper()])], "203.0.113.0/24"),
        "other_rdp_rule": ([rule("corp-rdp", source_address_prefix="10.0.0.8")], "203.0.113.0/24"),
    }

    @classmethod
    def setUpClass(cls):
        """Evaluate every RDP decision case in a single ansible-playbook run."""
        checks = {}
        for label, name in (("write", cls.WRITE), ("warn", cls.WARN)):
            checks[label] = "(" + ") and (".join(task_named(TASKS, name)["when"]) + ")"
        written = task_named(TASKS, cls.WRITE)["azure.azcollection.azure_rm_securitygroup"]
        report = {
            "write": "{{ %s }}" % checks["write"],
            "warn": "{{ %s }}" % checks["warn"],
            "source": written["rules"][0]["source_address_prefix"],
        }
        choose = task_named(TASKS, "Choose the RDP source for a Windows guest")
        decide = task_named(TASKS, "Decide whether the play's allow-rdp rule must be written")
        tasks = [{"ansible.builtin.set_fact": {"decisions": {}}}]
        for case_name, (rules, source) in cls.CASES.items():
            tasks.append({
                "name": case_name,
                "vars": {
                    "azure_rdp_source_prefix": "", "azure_ssh_source_prefix": source,
                    "azure_rdp_asg_name": ASG, "azure_os_type_effective": "Windows",
                    "azure_nsg_info": {"securitygroups": [{"rules": rules}]},
                },
                "block": [
                    choose,
                    decide,
                    {"ansible.builtin.set_fact": {
                        "decisions": "{{ decisions | combine({case_name: report}) }}",
                    }, "vars": {"case_name": case_name, "report": report}},
                ],
            })
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "decisions.json"
            tasks.append({"ansible.builtin.copy": {
                "content": "{{ decisions | to_json }}", "dest": str(out),
            }})
            playbook = Path(directory) / "decide.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "tasks": tasks,
            }], sort_keys=False))
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(playbook)],
                                    text=True, capture_output=True, timeout=60)
            if result.returncode != 0:
                raise AssertionError(result.stdout + result.stderr)
            raw = json.loads(out.read_text())
        cls.decisions = {
            name: {
                "write": str(entry["write"]).strip() == "True",
                "warn": str(entry["warn"]).strip() == "True",
                "source": entry["source"].strip(),
            }
            for name, entry in raw.items()
        }

    def test_missing_rule_is_written_with_the_given_source(self):
        self.assertEqual(self.decisions["missing_with_source"],
                         {"write": True, "warn": False, "source": "203.0.113.0/24"})

    def test_missing_rule_without_a_source_warns(self):
        decision = self.decisions["missing_without_source"]
        self.assertEqual((decision["write"], decision["warn"]), (False, True))

    def test_earlier_rule_for_every_nic_is_narrowed_keeping_its_source(self):
        self.assertEqual(self.decisions["narrow_with_source"],
                         {"write": True, "warn": False, "source": "198.51.100.7"})
        self.assertEqual(self.decisions["narrow_without_source"],
                         {"write": True, "warn": False, "source": "198.51.100.7"})

    def test_rule_already_on_the_group_is_left_alone(self):
        decision = self.decisions["already_on_group"]
        self.assertEqual((decision["write"], decision["warn"]), (False, False))

    def test_someone_elses_rdp_rule_is_left_alone(self):
        decision = self.decisions["other_rdp_rule"]
        self.assertEqual((decision["write"], decision["warn"]), (False, False))

if __name__ == "__main__":
    unittest.main()
