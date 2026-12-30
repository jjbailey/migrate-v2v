#!/usr/bin/env python3
# tests/test_access_command.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""The SSH command a launch prints names a private key that can exist."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from playbook_support import needs_ansible_playbook

ROOT = Path(__file__).resolve().parents[1]

@needs_ansible_playbook()
class AccessCommandTests(unittest.TestCase):

    def test_key_file_falls_back_to_the_ssh_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            (tmp / "paired").write_text("private\n")
            cases = {"paired.pub": f"ssh -i {tmp}/paired ",
                     "alone.pub": "ssh -i ~/.ssh/alone ",
                     "alone.txt": "ssh -i ~/.ssh/alone.txt "}
            tasks = "".join(
                f"    - ansible.builtin.include_tasks: {ROOT}/playbooks/tasks/show-access-command.yml\n"
                f"      vars: {{ssh_host: 192.0.2.1, ssh_user: me, ssh_public_key_file: '{tmp}/{name}'}}\n"
                for name in cases)
            play = tmp / "play.yml"
            play.write_text("- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n" + tasks)
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)],
                                    cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for name, command in cases.items():
                with self.subTest(name=name):
                    self.assertIn(command + "me@192.0.2.1", result.stdout)

if __name__ == "__main__":
    unittest.main()
