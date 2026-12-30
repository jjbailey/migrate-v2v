#!/usr/bin/env python3
# tests/test_launch_exposure.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""The AWS and OpenStack launches warn when SSH or RDP is open to the internet,
and every launch playbook records which migration it launched."""

import copy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_support import needs_ansible_playbook  # noqa: E402

def launch_tasks(cloud):
    return yaml.safe_load((ROOT / f"playbooks/launch-{cloud}-instance.yml").read_text())[0]["tasks"]

def task_named(tasks, name):
    for task in tasks:
        if task.get("name") == name:
            return copy.deepcopy(task)
        for key in ("block", "rescue", "always"):
            try:
                return task_named(task.get(key, []), name)
            except LookupError:
                pass
    raise LookupError(name)

WARN = "Warn when remote access to the public address is open to the internet"

@needs_ansible_playbook()
class ExposureWarningTests(unittest.TestCase):
    def warnings(self, cloud, cases):
        """Run the warning once per case; return the cases that warned."""
        tasks = []
        for name, facts in cases.items():
            warn = task_named(launch_tasks(cloud), WARN)
            warn["name"] = name
            tasks += [{"ansible.builtin.set_fact": {**facts, "instance_name": f"<{name}>"}}, warn]
        return self.play(tasks, cases)

    def play(self, tasks, cases):
        with tempfile.TemporaryDirectory() as directory:
            playbook = Path(directory) / "warn.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "tasks": tasks}], sort_keys=False))
            played = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(playbook)],
                text=True, capture_output=True, timeout=120)
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        self.output = played.stdout
        return [name for name in cases if f"WARNING: <{name}> has public address" in played.stdout]

    @staticmethod
    def aws(protocol="tcp", low=22, high=22, source="0.0.0.0/0", guest="ubuntu64Guest"):
        rule = {"ip_protocol": protocol, "ip_ranges": [{"cidr_ip": source}]}
        if low is not None:
            rule.update(from_port=low, to_port=high)
        return {"launch_public_ip": "203.0.113.5", "source_guest_id": guest,
                "aws_launch_security_groups": {"security_groups": [
                    {"group_name": "web", "group_id": "sg-1", "ip_permissions": [rule]}]}}

    def test_aws(self):
        cases = {
            "ssh open": self.aws(),
            "range open": self.aws(low=0, high=65535),
            "all traffic open": self.aws("-1", None, None),
            "rdp open to windows": self.aws(low=3389, high=3389, guest="windows2019srv_64Guest"),
            "narrow": self.aws(source="198.51.100.0/24"),
            "other port": self.aws(low=443, high=443),
            "udp": self.aws("udp"),
            "ssh open to windows": self.aws(guest="windows2019srv_64Guest"),
            # The lookup failed or was skipped (no public address).
            "no groups": {**self.aws(), "aws_launch_security_groups": {"skipped": True}},
        }
        self.assertEqual(self.warnings("aws", cases), list(cases)[:4])
        self.assertIn("web (sg-1)", self.output)

    @staticmethod
    def openstack(low=22, high=22, source="0.0.0.0/0", protocol="tcp", guest="ubuntu64Guest",
                  group_id="g1", ids=("g1",), names=(), remote_group=None, direction="ingress"):
        return {
            "openstack_ssh_host": "203.0.113.5",
            "source_artifact_manifest": {"source_guest_id": guest},
            "os": {"security_group_ids": list(ids)},
            "launch_result": {"server": {
                "project_id": "p1", "security_groups": [{"name": name} for name in names]}},
            "openstack_launch_security_groups": {"security_groups": [{
                "id": group_id, "name": "web", "project_id": "p1",
                "security_group_rules": [{
                    "direction": direction, "ethertype": "IPv4", "protocol": protocol,
                    "port_range_min": low, "port_range_max": high,
                    "remote_ip_prefix": source, "remote_group_id": remote_group}]}]}}

    def test_openstack(self):
        cases = {
            "ssh open": self.openstack(),
            # Neutron leaves unset what a rule does not restrict.
            "everything open": self.openstack(None, None, None, None),
            "group by name": self.openstack(ids=(), names=("web",)),
            "rdp open to windows": self.openstack(3389, 3389, guest="windows2019srv_64Guest"),
            "narrow": self.openstack(source="198.51.100.0/24"),
            "other port": self.openstack(443, 443),
            "egress": self.openstack(direction="egress"),
            "from a group": self.openstack(source=None, remote_group="g2"),
            "another server's group": self.openstack(group_id="g9"),
        }
        self.assertEqual(self.warnings("openstack", cases), list(cases)[:4])

    def test_openstack_reads_groups_only_for_a_public_address(self):
        read = task_named(
            launch_tasks("openstack"),
            "Read the project's security groups for a server with a public address")
        tasks, addresses = [], {
            "203.0.113.5": True, "54.36.1.2": True, "172.32.0.1": True,
            "10.0.0.4": False, "172.16.5.5": False, "192.168.1.9": False,
            "100.64.0.1": False, "169.254.1.1": False, "": False, "fd00::1": False}
        for address in addresses:
            tasks.append({"name": "check", "vars": {"openstack_ssh_host": address},
                          "when": read["when"],
                          "ansible.builtin.debug": {
                              "msg": f"WARNING: <{address}> has public address"}})
        self.assertEqual(self.play(tasks, addresses),
                         [address for address, public in addresses.items() if public])

def mappings(value):
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from mappings(item)

class CatalogMigrationTests(unittest.TestCase):
    def test_every_deployment_entry_names_its_migration(self):
        for cloud in ("aws", "azure", "gcp", "openstack"):
            with self.subTest(cloud=cloud):
                entry, = [item for item in mappings(launch_tasks(cloud)) if "launched_at" in item]
                self.assertIn("import_task_id" if cloud == "aws" else "source_migration_id", entry)

if __name__ == "__main__":
    unittest.main()
