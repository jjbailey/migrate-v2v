#!/usr/bin/env python3
# tests/test_azure_launch_reuse.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""A reused Azure VM is started, and its real power state recorded.

The launch's own tasks run against a fake azure.azcollection that keeps one
VM's power state in a file.
"""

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

LAUNCH_TASKS = yaml.safe_load(
    (ROOT / "playbooks/launch-azure-instance.yml").read_text())[0]["tasks"]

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

# Only these parameters are accepted: any other could change a reused VM.
VM_MODULE = """#!/usr/bin/python
import os
from ansible.module_utils.basic import AnsibleModule

module = AnsibleModule(argument_spec=dict(
    resource_group=dict(required=True), name=dict(required=True),
    started=dict(type="bool", required=True)))
with open(os.environ["FAKE_AZURE_STARTS"], "a") as log:
    log.write(module.params["name"] + "\\n")
with open(os.environ["FAKE_AZURE_POWER"], "w") as power:
    power.write("running")
module.exit_json(changed=True)
"""

INFO_MODULE = """#!/usr/bin/python
import os
from ansible.module_utils.basic import AnsibleModule

module = AnsibleModule(argument_spec=dict(resource_group=dict(), name=dict()))
power = open(os.environ["FAKE_AZURE_POWER"]).read()
module.exit_json(changed=False, vms=[{"name": "web", "power_state": power}])
"""

@needs_ansible_playbook()
class AzureReusedVMPowerTests(unittest.TestCase):
    def launch(self, exists, power):
        entry = task_named(LAUNCH_TASKS, "Build the Azure deployment catalog entry")
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            modules = tmp / "collections/ansible_collections/azure/azcollection/plugins/modules"
            modules.mkdir(parents=True)
            (modules / "azure_rm_virtualmachine.py").write_text(VM_MODULE)
            (modules / "azure_rm_virtualmachine_info.py").write_text(INFO_MODULE)
            (tmp / "power").write_text(power)
            (tmp / "starts").write_text("")
            playbook = tmp / "reuse.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {
                    "azure_resource_group": "rg", "azure_vm_name": "web",
                    "azure_vm_check": {
                        "vms": [{"name": "web", "power_state": power}] if exists else []},
                    "recorded": entry["ansible.builtin.set_fact"][
                        "azure_deployment_entry"]["status"],
                },
                "tasks": [
                    task_named(LAUNCH_TASKS, "Start a reused Azure VM that is not running"),
                    task_named(LAUNCH_TASKS, "Read the attached data disks"),
                    {"ansible.builtin.copy": {
                        "dest": str(tmp / "recorded"), "content": "{{ recorded }}"}},
                ],
            }], sort_keys=False))
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(playbook)],
                env={**os.environ, "ANSIBLE_COLLECTIONS_PATH": str(tmp / "collections"),
                     "FAKE_AZURE_POWER": str(tmp / "power"),
                     "FAKE_AZURE_STARTS": str(tmp / "starts")},
                text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return (tmp / "starts").read_text().split(), (tmp / "recorded").read_text()

    def test_reused_vm_is_started_and_its_real_status_recorded(self):
        for exists, power, starts, recorded in (
                (True, "deallocated", ["web"], "RUNNING"),
                (True, "stopped", ["web"], "RUNNING"),
                (True, "running", [], "RUNNING"),
                (False, "running", [], "RUNNING"),
                (False, "stopped", [], "STOPPED")):
            with self.subTest(exists=exists, power=power):
                self.assertEqual(self.launch(exists, power), (starts, recorded))

if __name__ == "__main__":
    unittest.main()
