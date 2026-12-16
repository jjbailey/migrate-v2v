#!/usr/bin/env python3
# tests/test_aws_import_cleanup.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""AWS cleanup must settle an import task that outlived import.yml's polling.

The real cleanup tasks run under ansible-playbook against stub amazon.aws
modules, which keep a fake EC2 import task in a JSON file.
"""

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

CLEANUP = yaml.safe_load((ROOT / "playbooks/tasks/migration/aws/cleanup.yml").read_text())
# The import and AMI tasks; the S3 and local-file tasks after them are not
# under test.
FIRST_S3_TASK = next(index for index, task in enumerate(CLEANUP)
                     if task.get("name") == "Remove the staged OVA from S3")
TASKS = CLEANUP[:FIRST_S3_TASK]

STUB_HEADER = """\
import json, os
from pathlib import Path
from ansible.module_utils.basic import AnsibleModule
STATE = Path(os.environ["STUB_DIR"]) / "ec2.json"
def load():
    return json.loads(STATE.read_text())
def save(state):
    STATE.write_text(json.dumps(state))
"""

STUBS = {
    "ec2_import_image": STUB_HEADER + """
module = AnsibleModule(argument_spec=dict(state=dict(), task_name=dict(),
                                          cancel_reason=dict(), region=dict()))
state = load()
active = [task for task in state["tasks"]
          if task["task_name"] == module.params["task_name"] and task["status"] == "active"]
if not active:
    module.exit_json(changed=False, import_image={},
                     msg="The specified import task does not exist or it cannot be cancelled")
if state.get("cancel_fails"):
    module.fail_json(msg="UnauthorizedOperation")
active[0]["status"] = "deleting"
save(state)
module.exit_json(changed=True, import_image=active[0])
""",
    "ec2_import_image_info": STUB_HEADER + """
module = AnsibleModule(argument_spec=dict(import_task_ids=dict(type="list"),
                                          filters=dict(type="list"), region=dict()))
state = load()
if state.get("lookup_fails"):
    module.fail_json(msg="RequestLimitExceeded")
state["lookups"] = state.get("lookups", []) + [module.params]
save(state)
if module.params["import_task_ids"]:
    found = [task for task in state["tasks"]
             if task["import_task_id"] in module.params["import_task_ids"]]
else:
    name = module.params["filters"][0]["Values"][0]
    found = [task for task in state["tasks"] if task["task_name"] == name]
module.exit_json(changed=False, import_image=found)
""",
    "ec2_ami": STUB_HEADER + """
module = AnsibleModule(argument_spec=dict(image_id=dict(), state=dict(),
                                          delete_snapshot=dict(type="bool"), region=dict()))
state = load()
state["deregistered"] = state.get("deregistered", []) + [module.params["image_id"]]
save(state)
module.exit_json(changed=True)
""",
}

TASK_ID = "import-ami-0123456789abcdef0"

@needs_ansible_playbook()
class AwsImportCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        modules = self.directory / "collections/ansible_collections/amazon/aws/plugins/modules"
        modules.mkdir(parents=True)
        for name, source in STUBS.items():
            (modules / f"{name}.py").write_text(source)

    def run_cleanup(self, ec2, **facts):
        (self.directory / "ec2.json").write_text(json.dumps(ec2))
        facts = {"aws_import_cleanup_required": True, "aws_import_task_id": TASK_ID,
                 "migration_succeeded": False, **facts}
        playbook = self.directory / "cleanup.yml"
        playbook.write_text(yaml.safe_dump([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "environment": {"STUB_DIR": str(self.directory)},
            "vars": {"clone_name": "web-123", "aws_region": "us-west-2"},
            # What import.yml leaves behind.
            "tasks": [{"ansible.builtin.set_fact": facts}, *TASKS],
        }], sort_keys=False))
        environment = {**os.environ,
                       "ANSIBLE_COLLECTIONS_PATH": str(self.directory / "collections"),
                       "ANSIBLE_COLLECTIONS_SCAN_SYS_PATH": "false"}
        result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(playbook)],
                                text=True, capture_output=True, timeout=120, env=environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads((self.directory / "ec2.json").read_text()), result.stdout

    def task(self, status, image_id=None):
        task = {"import_task_id": TASK_ID, "task_name": "web-123", "status": status}
        if image_id:
            task["image_id"] = image_id
        return task

    def test_import_completed_after_polling_stopped_has_its_ami_removed(self):
        state, output = self.run_cleanup({"tasks": [self.task("completed", "ami-late")]})
        self.assertEqual(state.get("deregistered"), ["ami-late"])
        self.assertEqual(state["lookups"][0]["import_task_ids"], [TASK_ID])
        self.assertNotIn("Could not confirm", output)

    def test_import_without_a_recorded_id_is_found_by_name(self):
        state, output = self.run_cleanup({"tasks": [self.task("completed", "ami-late")]},
                                         aws_import_task_id="")
        self.assertEqual(state.get("deregistered"), ["ami-late"])
        self.assertFalse(state["lookups"][0]["import_task_ids"])
        self.assertNotIn("Could not confirm", output)

    def test_active_import_is_cancelled_quietly(self):
        state, output = self.run_cleanup({"tasks": [self.task("active")]})
        self.assertEqual(state["tasks"][0]["status"], "deleting")
        self.assertNotIn("deregistered", state)
        self.assertNotIn("Could not confirm", output)

    def test_failed_cancel_is_reported_with_the_task_id(self):
        state, output = self.run_cleanup({"tasks": [self.task("active")], "cancel_fails": True})
        self.assertNotIn("deregistered", state)
        self.assertIn("Could not confirm", output)
        self.assertIn(TASK_ID, output)
        self.assertIn("UnauthorizedOperation", output)

    def test_failed_lookup_is_reported_with_the_task_id(self):
        state, output = self.run_cleanup({"tasks": [self.task("active")], "lookup_fails": True})
        self.assertIn("Could not confirm", output)
        self.assertIn(TASK_ID, output)
        self.assertIn("RequestLimitExceeded", output)

    def test_ami_recorded_by_import_is_not_looked_up_again(self):
        state, output = self.run_cleanup({"tasks": [self.task("completed", "ami-late")]},
                                         aws_import_cleanup_required=False,
                                         aws_imported_ami_id="ami-known")
        self.assertEqual(state.get("deregistered"), ["ami-known"])
        self.assertNotIn("lookups", state)

    def test_successful_run_touches_nothing(self):
        state, output = self.run_cleanup({"tasks": [self.task("completed", "ami-good")]},
                                         aws_import_cleanup_required=False,
                                         aws_imported_ami_id="ami-good",
                                         migration_succeeded=True)
        self.assertNotIn("deregistered", state)
        self.assertNotIn("lookups", state)

if __name__ == "__main__":
    unittest.main()
