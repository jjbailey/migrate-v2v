#!/usr/bin/env python3
# tests/test_gcp_import_resume.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""When a resumed GCP migration reuses an image an earlier attempt left.

The real playbooks/tasks/migration/gcp/import.yml runs under ansible-playbook
with a stub gcloud first on PATH. The stub answers from a JSON state file
(the image's status and its import job's state) and logs every call, so
each case can check which steps ran without reaching GCP.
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
IMPORT_TASKS = ROOT / "playbooks/tasks/migration/gcp/import.yml"
IMAGE = "vm-migration-123-disk-1"

GCLOUD_STUB = r'''#!/usr/bin/env python3
import json, os, sys
state_path = os.environ["GCLOUD_STUB_STATE"]
disks = json.load(open(state_path))
args = sys.argv[1:]
with open(os.environ["GCLOUD_STUB_LOG"], "a") as log:
    log.write(" ".join(args) + "\n")

if args[0] == "storage":
    disk = next(arg for arg in args if arg.startswith("gs://")).rsplit("/", 1)[-1]
    index = disk.removesuffix(".vmdk").rsplit("-", 1)[-1]
else:
    index = args[4 if args[1] == "migration" else 3].rsplit("-", 1)[-1]
state = disks[index]

def absent():
    sys.stderr.write("ERROR: resource not found\n")
    sys.exit(1)

def save():
    json.dump(disks, open(state_path, "w"))

fmt = next((a for a in args if a.startswith("--format=")), "")
if args[:3] == ["compute", "images", "describe"]:
    if state.get("image") is None:
        absent()
    if "selfLink" in fmt:
        print("https://compute/projects/p/global/images/" + args[3])
    else:
        print(state["image"])
elif args[:3] == ["compute", "images", "delete"]:
    state["image"] = None
    save()
elif args[:4] == ["compute", "migration", "image-imports", "describe"]:
    if state.get("import") is None:
        absent()
    if fmt.startswith("--format=json"):
        print("{}")
    elif "state" in fmt:
        # "finish_after" polls of a RUNNING import, then it succeeds and its
        # image appears, as a real import would while a resume waits on it.
        if state.get("finish_after") is not None:
            if state["finish_after"] <= 0:
                state.update({"import": "SUCCEEDED", "image": "READY", "finish_after": None})
            else:
                state["finish_after"] -= 1
            save()
        print(state["import"])
    else:
        print("projects/p/locations/l/imageImports/" + args[4])
elif args[:4] == ["compute", "migration", "image-imports", "delete"]:
    state["import"] = None
    save()
elif args[:4] == ["compute", "migration", "image-imports", "create"]:
    # A fresh import that succeeds, unless the test makes it fail.
    failed = state.pop("fail_import", False)
    state["import"] = "FAILED" if failed else "SUCCEEDED"
    state["image"] = None if failed else "READY"
    save()
elif args[:2] == ["storage", "ls"]:
    if not state.get("staged"):
        sys.stderr.write("ERROR: One or more URLs matched no objects.\n")
        sys.exit(1)
elif args[:2] == ["storage", "cp"]:
    if state.pop("fail_upload", False):
        save()
        sys.exit("fake staging failure")
    state["staged"] = True
    save()
else:
    sys.stderr.write("unexpected gcloud call\n")
    sys.exit(3)
'''

@needs_ansible_playbook()
class GcpImportResumeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        stub_bin = self.tmp / "bin"
        stub_bin.mkdir()
        stub = stub_bin / "gcloud"
        stub.write_text(GCLOUD_STUB)
        stub.chmod(0o755)
        self.run_dir = self.tmp / "run"
        self.run_dir.mkdir()
        (self.run_dir / "disk-1.vmdk").write_text("")
        self.state_file = self.tmp / "state.json"
        self.log_file = self.tmp / "gcloud.log"
        home = self.tmp / "home"
        home.mkdir()
        # import.yml writes its service-account key with tempfile; cleanup.yml,
        # which these tests do not run, removes it. Keep it in self.tmp.
        scratch = self.tmp / "tmp"
        scratch.mkdir()
        # A minimal environment: the operator's HOME, ANSIBLE_* settings and
        # cloud credentials must not reach the playbook under test.
        self.env = {
            "PATH": f"{stub_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(home),
            "TMPDIR": str(scratch),
            "LANG": "C.UTF-8",
            "GCLOUD_STUB_STATE": str(self.state_file),
            "GCLOUD_STUB_LOG": str(self.log_file),
            "ANSIBLE_LOCALHOST_WARNING": "false",
        }

    def run_import(self, image, import_state, marker=False, resume=True, finish_after=None):
        self.state_file.write_text(json.dumps(
            {"1": {"image": image, "import": import_state, "finish_after": finish_after}}))
        if marker:
            (self.run_dir / f"{IMAGE}.imported").write_text("SUCCEEDED\n")
        return self.play_import(resume, indexes=(1,))

    def play_import(self, resume, indexes, **overrides):
        playbook = self.tmp / "play.yml"
        playbook.write_text(yaml.safe_dump([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars": {
                "service_account_key": "{}",
                "artifact_manifest": {"disks": [
                    {"index": index, "path": f"disk-{index}.vmdk"} for index in indexes]},
                "gcs_prefix": "migrate-v2v/123",
                "gcs_bucket": "bucket",
                "gcp_image_prefix": "vm-migration-123",
                "gcp_project": "p",
                "gcp_import_location": "l",
                "migration_run_dir": str(self.run_dir),
                "migration_resume_mode": resume,
                "gcp_replace_existing_image": False,
                "gcp_created_image_names": [],
                "gcp_gcs_object_names": [],
                "gcp_image_names": [],
                "gcp_image_selflinks": [],
                "gcp_reused_image_names": [],
                "gcp_absent_object_pattern": "not found|matched no objects",
                "gcp_absent_resource_pattern": "not found|does not exist",
                "gcp_import_poll_retries": 2,
                "gcp_import_poll_delay": 0,
                "gcp_delete_poll_retries": 2,
                "gcp_delete_poll_delay": 0,
                "gcp_image_lookup_retries": 2,
                "gcp_image_lookup_delay": 0,
                "migration_run_id": "123",
                **overrides,
            },
            "tasks": [
                {"ansible.builtin.include_tasks": str(IMPORT_TASKS)},
                {"ansible.builtin.copy": {
                    "dest": str(self.tmp / "result.json"),
                    "content": "{{ {'reused': gcp_reused_image_names,"
                               " 'images': gcp_image_names} | to_json }}",
                }},
            ],
        }], sort_keys=False))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            env=self.env, cwd=self.tmp, text=True, capture_output=True, timeout=120,
        )
        calls = self.log_file.read_text().splitlines() if self.log_file.exists() else []
        outcome = None
        if (self.tmp / "result.json").exists():
            outcome = json.loads((self.tmp / "result.json").read_text())
        return result, calls, outcome

    @staticmethod
    def called(calls, *words):
        prefix = " ".join(words)
        return any(call.startswith(prefix) for call in calls)

    def assert_reimported(self, result, calls, outcome):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outcome["reused"], [])
        self.assertTrue(self.called(calls, "compute images delete", IMAGE), calls)
        self.assertTrue(self.called(calls, "storage cp"), calls)
        self.assertTrue(self.called(calls, "compute migration image-imports create", IMAGE), calls)
        self.assertEqual(outcome["images"], [IMAGE])
        self.assertTrue((self.run_dir / f"{IMAGE}.imported").exists())

    def test_ready_image_with_succeeded_import_is_reused(self):
        result, calls, outcome = self.run_import("READY", "SUCCEEDED")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outcome["reused"], [IMAGE])
        self.assertEqual(outcome["images"], [IMAGE])
        self.assertFalse(self.called(calls, "storage cp"), calls)
        self.assertFalse(self.called(calls, "compute migration image-imports create"), calls)
        self.assertFalse(self.called(calls, "compute images delete"), calls)
        self.assertTrue(self.called(calls, "compute migration image-imports delete", IMAGE), calls)

    def test_ready_image_with_marker_and_no_import_resource_is_reused(self):
        result, calls, outcome = self.run_import("READY", None, marker=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outcome["reused"], [IMAGE])
        self.assertFalse(self.called(calls, "compute migration image-imports create"), calls)

    def test_image_from_a_failed_import_is_replaced(self):
        self.assert_reimported(*self.run_import("READY", "FAILED"))

    def test_failed_image_is_replaced(self):
        self.assert_reimported(*self.run_import("FAILED", "SUCCEEDED"))

    def test_ready_image_without_marker_or_import_resource_is_replaced(self):
        self.assert_reimported(*self.run_import("READY", None))

    def test_import_still_running_is_not_reused(self):
        # The stub never finishes the earlier import, so the resume waits
        # out its poll window and fails rather than catalog an unknown image.
        result, calls, outcome = self.run_import("PENDING", "RUNNING")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(outcome)
        self.assertIn("is still RUNNING after the poll window", result.stdout)
        self.assertFalse(self.called(calls, "compute images delete"), calls)
        self.assertFalse(self.called(calls, "compute migration image-imports delete"), calls)

    def test_import_that_finishes_during_the_wait_is_reused(self):
        # No image yet, import RUNNING: the resume waits, the import succeeds
        # and creates the image. The image must be reused, not deleted and
        # re-imported, and the succeeded import must not be thrown away
        # before the reuse decision.
        result, calls, outcome = self.run_import(None, "RUNNING", finish_after=1)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outcome["reused"], [IMAGE])
        self.assertEqual(outcome["images"], [IMAGE])
        self.assertFalse(self.called(calls, "storage cp"), calls)
        self.assertFalse(self.called(calls, "compute migration image-imports create"), calls)
        self.assertFalse(self.called(calls, "compute images delete"), calls)

    def test_import_without_image_still_running_stops_cleanly(self):
        result, calls, outcome = self.run_import(None, "RUNNING")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(outcome)
        self.assertIn("is still RUNNING after the poll window", result.stdout)
        self.assertFalse(self.called(calls, "compute migration image-imports delete"), calls)
        self.assertFalse(self.called(calls, "compute migration image-imports create"), calls)

    def test_fresh_run_refuses_to_overwrite_without_replacement(self):
        result, calls, outcome = self.run_import("READY", None, resume=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stdout)
        self.assertFalse(self.called(calls, "compute images delete"), calls)

    def test_failed_import_says_how_to_resume_this_run(self):
        self.state_file.write_text(json.dumps({"1": {"fail_import": True}}))
        failed, _, _ = self.play_import(resume=False, indexes=(1,))
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("-e resume_run_id=123", " ".join(failed.stdout.split()))

        # The advice works: the resume clears the failed import and succeeds.
        result, calls, outcome = self.play_import(resume=True, indexes=(1,))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outcome["images"], [IMAGE])
        self.assertTrue(self.called(calls, "compute migration image-imports delete", IMAGE), calls)

    def test_failed_import_of_a_discarded_run_does_not_offer_a_resume(self):
        self.state_file.write_text(json.dumps({"1": {"fail_import": True}}))
        failed, _, _ = self.play_import(resume=False, indexes=(1,),
                                        discard_failed_artifacts="true")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("This run is being discarded", " ".join(failed.stdout.split()))
        self.assertNotIn("resume_run_id", failed.stdout)

    def test_import_starts_before_next_upload_and_is_reused_if_staging_fails(self):
        self.state_file.write_text(json.dumps({"1": {}, "2": {"fail_upload": True}}))
        failed, calls, outcome = self.play_import(resume=False, indexes=(1, 2))
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("fake staging failure", failed.stdout)
        self.assertIsNone(outcome)
        first_import = next(i for i, call in enumerate(calls)
                            if call.startswith(f"compute migration image-imports create {IMAGE} "))
        second_upload = next(i for i, call in enumerate(calls)
                             if call.startswith("storage cp ") and "disk-2.vmdk" in call)
        self.assertLess(first_import, second_upload)
        self.assertFalse((self.run_dir / f"{IMAGE}.imported").exists())

        result, all_calls, outcome = self.play_import(resume=True, indexes=(1, 2))
        resume_calls = all_calls[len(calls):]
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outcome["reused"], [IMAGE])
        self.assertEqual(outcome["images"], [IMAGE, "vm-migration-123-disk-2"])
        self.assertFalse(self.called(resume_calls, "storage cp",
                                     str(self.run_dir / "disk-1.vmdk")), resume_calls)
        self.assertFalse(self.called(resume_calls,
                                     "compute migration image-imports create", IMAGE), resume_calls)

if __name__ == "__main__":
    unittest.main()
