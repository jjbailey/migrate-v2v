#!/usr/bin/env python3
# tests/test_aws_launch_public_ip.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""When the AWS launch asks EC2 for an automatic public IP."""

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
    (ROOT / "playbooks/launch-aws-instance.yml").read_text())[0]["tasks"]
EIP = "eipalloc-0123456789abcdef0"

@needs_ansible_playbook()
class AwsAutomaticPublicIPTests(unittest.TestCase):
    def test_automatic_address_follows_the_option_and_the_elastic_ip(self):
        cases = [
            # (assign_public_ip, Elastic IP, automatic address wanted). The
            # strings are what -e assign_public_ip=... on the command line gives.
            (True, "", True), ("true", "", True),
            (False, "", False), ("false", "", False), ("no", "", False),
            (True, EIP, False), ("true", EIP, False), ("false", EIP, False),
        ]
        launch = task_named(LAUNCH_TASKS, "Launch the instance")
        expression = launch["amazon.aws.ec2_instance"][
            "network_interfaces"][0]["assign_public_ip"]
        with tempfile.TemporaryDirectory() as directory:
            result_file = Path(directory) / "results.json"
            playbook = Path(directory) / "expression.yml"
            tasks = [{"ansible.builtin.set_fact": {"results": []}}]
            for assign, allocation_id, _ in cases:
                tasks.append({
                    "vars": {
                        "assign_public_ip": assign,
                        "elastic_ip_allocation_id": allocation_id,
                        "requested": expression,
                    },
                    "ansible.builtin.set_fact": {
                        "results": "{{ results + [requested | bool] }}",
                    },
                })
            tasks.append({"ansible.builtin.copy": {
                "dest": str(result_file),
                "content": "{{ results | to_json }}",
            }})
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "tasks": tasks,
            }], sort_keys=False))
            played = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(playbook)],
                text=True, capture_output=True, timeout=30)
            self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
            actual = json.loads(result_file.read_text())
        for (assign, allocation_id, wanted), got in zip(cases, actual):
            with self.subTest(assign=assign, allocation_id=allocation_id):
                self.assertIs(got, wanted)

if __name__ == "__main__":
    unittest.main()
