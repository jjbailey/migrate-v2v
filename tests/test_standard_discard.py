#!/usr/bin/env python3
# tests/test_standard_discard.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Discard a failed standard (OVF) run with -e discard_run_id, without a cloud.

The real migrate-{azure,gcp,openstack}-vm.yml run, less their preflight (which
needs a vault), against fake Azure and OpenStack collections and a stub gcloud
that keep their resources in JSON files. The run being discarded is claimed the
way a real one is, so the run ID guard is exercised as well.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_vddk_resume import FAKE_IMAGE_INFO_MODULE, ResumeTestCase  # noqa: E402
from test_vddk_resume_azure import MODULES, PRELUDE  # noqa: E402

PLAYBOOKS = ROOT / "playbooks"
RUN_ID = "123"
PREFIX = f"vm-migration-{RUN_ID}"

GCLOUD_STUB = r'''#!/usr/bin/env python3
import json, os, sys
path = os.environ["GCLOUD_STUB_STATE"]
state = json.load(open(path))
args = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
state["calls"].append(args)
json.dump(state, open(path, "w"))
def finish(code=0, message=""):
    json.dump(state, open(path, "w"))
    sys.exit(message if code else 0)
what = " ".join(args)
if state["fail"] and what.startswith(state["fail"]):
    finish(1, "ERROR: fake gcloud failure")
elif what == "compute migration image-imports list":
    print("\n".join(state["imports"]))
elif what == "compute images list":
    print("\n".join(state["images"]))
elif what.startswith("compute migration image-imports describe"):
    if args[-1] not in state["imports"]:
        finish(1, "NOT_FOUND: resource not found")
    print(json.dumps({"recentImageImportJobs": [{"state": "SUCCEEDED"}]}))
elif what.startswith("compute migration image-imports delete"):
    state["imports"].remove(args[-1])
elif what.startswith("compute images delete"):
    state["images"].remove(args[-1])
elif what.startswith("storage rm"):
    if not state["objects"]:
        finish(1, "ERROR: The following URLs matched no objects or files")
    state["objects"] = []
else:
    finish(1, "unexpected gcloud call: " + what)
finish()
'''

# Every community.vmware module the playbooks name: a discard must call none.
FAKE_VMWARE_MODULE = r'''#!/usr/bin/python
import os
from ansible.module_utils.basic import AnsibleModule
open(os.environ["VSPHERE_LOG"], "a").write("called\n")
AnsibleModule(argument_spec={}).exit_json()
'''
VMWARE_MODULES = ("vmware_guest", "vmware_guest_snapshot")

COMMON_VARS = {
    "vm_name": "vm", "vcenter_hostname": "vc", "vcenter_username": "u",
    "vcenter_password": "p", "GOVC_URL": "vc", "GOVC_USERNAME": "u",
    "GOVC_PASSWORD": "p", "GOVC_INSECURE": "1",
}
TARGET_VARS = {
    "azure": {
        "azure_module_defaults": {}, "azure_subscription_id": "sub",
        "azure_resource_group": "rg", "azure_location": "eastus",
        "azure_storage_account": "acct", "azure_storage_container": "images"},
    "gcp": {"gcp_project": "proj", "gcp_import_location": "us-central1",
            "gcs_bucket": "bucket", "service_account_key": "{}"},
    "openstack": {
        "openstack_auth": {"auth_url": "https://keystone.test/v3"},
        "openstack_auth_project_id": "p1", "openstack_region_name": "test"},
}

def absolute(tasks):
    """The playbook's tasks with file paths that work from a scratch playbook."""
    for task in tasks:
        for key in ("block", "always", "rescue"):
            absolute(task.get(key, []))
        if "ansible.builtin.import_tasks" in task:
            task["ansible.builtin.import_tasks"] = str(
                PLAYBOOKS / task["ansible.builtin.import_tasks"])
    return tasks

class StandardDiscardCase(ResumeTestCase):
    target = None

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "artifacts"
        self.retained = self.root / self.target / "vm" / RUN_ID
        self.retained.mkdir(parents=True)
        self.state_file = self.root / ".migration-runs" / f"{self.target}-{RUN_ID}.json"
        collections = self.tmp / "collections/ansible_collections"
        azure = collections / "azure/azcollection"
        (azure / "plugins/modules").mkdir(parents=True)
        (azure / "meta").mkdir()
        (azure / "meta/runtime.yml").write_text(
            "requires_ansible: '>=2.14'\naction_groups:\n  all:\n"
            + "".join(f"    - azure.azcollection.{name}\n" for name in MODULES))
        for name, body in MODULES.items():
            (azure / "plugins/modules" / f"{name}.py").write_text(PRELUDE + body)
        vmware = collections / "community/vmware/plugins/modules"
        vmware.mkdir(parents=True)
        for name in VMWARE_MODULES:
            (vmware / f"{name}.py").write_text(FAKE_VMWARE_MODULE)
        self.azure_state = self.tmp / "azure.json"
        self.gcloud_state = self.tmp / "gcloud.json"
        self.vsphere_log = self.tmp / "vsphere.log"
        self.stub("gcloud", GCLOUD_STUB)
        self.fill_cloud()

    def environment(self, **extra):
        env = super().environment(
            FAKE_AZURE_STATE=str(self.azure_state), GCLOUD_STUB_STATE=str(self.gcloud_state),
            VSPHERE_LOG=str(self.vsphere_log), ARTIFACT_ROOT=str(self.root),
            ANSIBLE_ACTION_PLUGINS=str(PLAYBOOKS / "action_plugins"), **extra)
        env["PATH"] = f"{self.bin}:{env['PATH']}"
        for name in ("MIGRATE_V2V_VAULT_DIR", "MIGRATE_V2V_CATALOG_DIR"):
            env.pop(name, None)
        return env

    def discard(self, **variables):
        play = yaml.safe_load((PLAYBOOKS / f"migrate-{self.target}-vm.yml").read_text())[0]
        play["tasks"] = [task for task in absolute(play["tasks"])
                         if "preflight" not in task["name"]]
        play["vars_files"] = [str(PLAYBOOKS / name) for name in play["vars_files"]]
        play["vars"].update(COMMON_VARS, **TARGET_VARS[self.target])
        play["vars"].update(preflight_only=False, stdin_env_bin="/bin/false")
        playbook = self.tmp / "discard.yml"
        playbook.write_text(yaml.safe_dump([play], sort_keys=False))
        extra = {"discard_run_id": RUN_ID, "allow_legacy_run_scope": True, **variables}
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook), "-e", json.dumps(extra)],
            capture_output=True, text=True, check=False, timeout=300, env=self.environment())

    def status(self):
        return json.loads(self.state_file.read_text())["status"]

    def fill_cloud(self):
        self.set_cloud(True)

class DiscardTests:
    """One set of cases for every target; the subclasses supply the cloud."""

    def test_discard_removes_the_whole_run_and_records_it(self):
        (self.retained / "export.ovf").write_text("x")
        played = self.discard()
        output = self.output(played)
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        self.assertIn(f"Discarded run {RUN_ID}: removed {self.retained}, and "
                      f"{len(self.removed)} target artifact(s)", output)
        for artifact in self.removed:
            self.assertIn(artifact, output)
        self.assertIn("look for them in vCenter", output)
        self.assertEqual(self.left(), self.others)
        self.assertFalse(self.retained.exists())
        self.assertEqual(self.status(), "discarded")
        self.assertFalse(self.vsphere_log.exists())

    def test_a_supplied_run_directory_is_kept_and_not_reported_removed(self):
        supplied = self.tmp / "supplied-run"
        supplied.mkdir()
        (supplied / "export.ovf").write_text("x")
        played = self.discard(migration_run_dir=str(supplied))
        output = self.output(played)
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        self.assertTrue((supplied / "export.ovf").exists())
        self.assertNotIn(f"removed {supplied}", output)
        self.assertIn(f"Discarded run {RUN_ID}: removed {len(self.removed)} "
                      "target artifact(s)", output)
        self.assertIn(f"The run directory {supplied} was set with migration_run_dir, "
                      "so it was not removed", output)
        self.assertEqual(self.status(), "discarded")

    def test_nothing_found_fails_unless_an_empty_discard_is_allowed(self):
        self.set_cloud(False)
        played = self.discard()
        self.assertNotEqual(played.returncode, 0)
        self.assertIn(f"Nothing to discard for run {RUN_ID}", self.output(played))
        self.assertEqual(self.status(), "started")
        played = self.discard(discard_allow_empty=True)
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        self.assertIn("treating it as already clean", self.output(played))
        self.assertEqual(self.status(), "discarded")

    def test_files_of_a_run_killed_during_its_export_count(self):
        self.set_cloud(False)
        (self.retained / "export-disk1.vmdk").write_text("partial")
        played = self.discard()
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        self.assertFalse(self.retained.exists())

    def test_a_failed_lookup_keeps_the_run_for_another_discard(self):
        (self.retained / "export.ovf").write_text("x")
        self.break_lookup()
        played = self.discard()
        self.assertNotEqual(played.returncode, 0)
        self.assertIn("did not complete: a lookup failed", self.output(played))
        self.assertTrue((self.retained / "export.ovf").exists())
        self.assertEqual(self.status(), "started")

    def test_an_artifact_left_behind_fails_the_discard(self):
        (self.retained / "export.ovf").write_text("x")
        self.break_removal()
        played = self.discard()
        self.assertNotEqual(played.returncode, 0)
        output = self.output(played)
        self.assertIn(f"Discard of run {RUN_ID} is incomplete. Not removed:", output)
        self.assertIn(self.stuck, output.split("Not removed:")[1].split("Removed:")[0])
        self.assertEqual(self.status(), "started")

    def test_discard_and_resume_are_refused_together(self):
        played = self.discard(resume_run_id=RUN_ID)
        self.assertNotEqual(played.returncode, 0)
        self.assertIn("not both", self.output(played))
        self.assertFalse(self.state_file.exists())

class StandardDiscardOpenStack(DiscardTests, StandardDiscardCase):
    target = "openstack"
    removed = [f"image {PREFIX}-disk-0", f"image {PREFIX}-disk-1"]
    stuck = f"image {PREFIX}-disk-0"
    others = ["other-image"]

    def set_cloud(self, filled):
        images = {name: {"id": name, "status": "active"} for name in (
            [f"{PREFIX}-disk-0", f"{PREFIX}-disk-1"] if filled else []) + ["other-image"]}
        self.set_glance(images=images)

    def left(self):
        return sorted(self.glance()["images"])

    def break_lookup(self):
        self.glance_state.write_text(json.dumps({**self.glance(), "fail_list": True}))

    def break_removal(self):
        module = (self.tmp / "collections/ansible_collections/openstack/cloud"
                  / "plugins/modules/image.py")
        module.write_text(module.read_text().replace(
            'if module.params["state"] == "absent":',
            'if module.params["state"] == "absent":\n'
            '        if name.endswith("disk-0"): module.fail_json(msg="in use")'))

class StandardDiscardAzure(DiscardTests, StandardDiscardCase):
    target = "azure"
    removed = [f"blob migrate-v2v/{RUN_ID}/disk-1.vhd", f"image {PREFIX}-disk-0",
               f"snapshot {PREFIX}-disk-1"]
    stuck = f"image {PREFIX}-disk-0"
    others = ["migrate-v2v/456/disk-0.vhd", "other-image", "other-snapshot"]

    def set_cloud(self, filled):
        self.azure_state.write_text(json.dumps({
            "account_exists": True, "location": "eastus", "calls": [],
            "fail": {"blob": [], "image": [], "snapshot": []},
            "images": {"other-image": "Succeeded",
                       **({f"{PREFIX}-disk-0": "Succeeded"} if filled else {})},
            "snapshots": {"other-snapshot": "Succeeded",
                          **({f"{PREFIX}-disk-1": "Failed"} if filled else {})},
            "blobs": {"migrate-v2v/456/disk-0.vhd": True,
                      **({f"migrate-v2v/{RUN_ID}/disk-1.vhd": True} if filled else {})}}))

    def left(self):
        state = json.loads(self.azure_state.read_text())
        return sorted([*state["images"], *state["snapshots"], *state["blobs"]])

    def module(self, name):
        return self.tmp / "collections/ansible_collections/azure/azcollection/plugins/modules" / name

    def break_lookup(self):
        self.module("azure_rm_image_info.py").write_text(
            PRELUDE + 'module("resource_group", "name").fail_json(msg="fake failure")\n')

    def break_removal(self):
        self.module("azure_rm_image.py").write_text(
            PRELUDE + 'module("resource_group", "name", "state").fail_json(msg="in use")\n')

class StandardDiscardGcp(DiscardTests, StandardDiscardCase):
    target = "gcp"
    removed = [f"staging objects gs://bucket/migrate-v2v/{RUN_ID}/",
               f"image import {PREFIX}-disk-0", f"image {PREFIX}-disk-0"]
    stuck = f"image {PREFIX}-disk-0"
    others = ["other-image", "other-import"]

    def set_cloud(self, filled):
        self.gcloud_state.write_text(json.dumps({
            "calls": [], "fail": "",
            "imports": ["other-import"] + ([f"{PREFIX}-disk-0"] if filled else []),
            "images": ["other-image"] + ([f"{PREFIX}-disk-0"] if filled else []),
            "objects": ["disk-0.vmdk"] if filled else []}))

    def gcloud(self):
        return json.loads(self.gcloud_state.read_text())

    def fail_call(self, prefix):
        self.gcloud_state.write_text(json.dumps({**self.gcloud(), "fail": prefix}))

    def left(self):
        state = self.gcloud()
        return sorted(state["imports"] + state["images"] + state["objects"])

    def break_lookup(self):
        self.fail_call("compute images list")

    def break_removal(self):
        self.fail_call("compute images delete")

    def test_staging_objects_that_cannot_be_removed_fail_the_discard(self):
        self.fail_call("storage rm")
        played = self.discard()
        self.assertNotEqual(played.returncode, 0)
        self.assertIn("staging objects gs://bucket/",
                      self.output(played).split("Not removed:")[1].split("Removed:")[0])

class OpenStackAccessCheck(ResumeTestCase):
    """The preflight must reach the cloud before anything touches vCenter."""

    def check(self):
        return self.play(
            [{"ansible.builtin.import_tasks": str(
                PLAYBOOKS / "tasks/migration/openstack/check-access.yml")}],
            {"openstack_auth": {"auth_url": "https://keystone.test/v3", "password": "hunter2"},
             "openstack_region_name": "RegionOne", "openstack_target_project_name": "site",
             "vault_dir": "/vaults"})

    def test_a_reachable_project_passes(self):
        played = self.check()
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)

    def test_an_unreachable_project_fails_with_the_reason_but_no_password(self):
        module = (self.tmp / "collections/ansible_collections/openstack/cloud"
                  / "plugins/modules/image_info.py")
        self.assertEqual(module.read_text(), FAKE_IMAGE_INFO_MODULE)
        self.glance_state.write_text(json.dumps({**self.glance(), "fail_list": True}))
        played = self.check()
        self.assertNotEqual(played.returncode, 0)
        output = self.output(played)
        self.assertIn("Could not list images in OpenStack project 'site' (region 'RegionOne') "
                      "at https://keystone.test/v3", output)
        self.assertIn("fake image list failure", output)
        self.assertNotIn("hunter2", output)

class CleanupOrderTests(unittest.TestCase):
    def test_the_clone_and_snapshot_go_before_the_target_cleanup(self):
        # The target cleanup can wait for hours; an interrupted wait must not
        # leave the clone and a growing snapshot behind.
        for target in ("azure", "gcp", "openstack"):
            with self.subTest(target=target):
                tasks = yaml.safe_load(
                    (PLAYBOOKS / f"migrate-{target}-vm.yml").read_text())[0]["tasks"]
                always = next(task["always"] for task in tasks if "always" in task)
                self.assertEqual(
                    [task["ansible.builtin.import_tasks"].split("migration/")[1] for task in always],
                    ["common/cleanup-vsphere.yml", f"{target}/cleanup.yml", "common/cleanup.yml"])

if __name__ == "__main__":
    unittest.main()
