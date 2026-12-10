#!/usr/bin/env python3
# tests/test_nbdkit_vddk_installer.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""First-time plugin builds publish a complete install and preserve operator installs."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from playbook_support import needs_ansible_playbook

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("plugin_installer", ROOT / "bin/install-nbdkit-vddk-plugin.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)

class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.target = Path(self.temporary.name) / "artifacts/tools/nbdkit-vddk-plugin"

    def test_paths_follow_artifact_root_and_explicit_argument(self):
        with mock.patch.dict(os.environ, {"ARTIFACT_ROOT": "/srv/my artifacts"}):
            self.assertEqual(installer.install_dir(), Path("/srv/my artifacts/tools/nbdkit-vddk-plugin"))
            self.assertEqual(installer.install_dir("/opt/custom"), Path("/opt/custom"))

    def test_existing_directory_is_not_updated_even_if_plugin_is_missing(self):
        self.target = Path(self.temporary.name) / "custom artifacts/tools/nbdkit-vddk-plugin"
        self.target.mkdir(parents=True)
        marker = self.target / "operator-file"
        marker.write_text("keep")
        with mock.patch.object(installer, "run") as run:
            installer.install(self.target)
        run.assert_not_called()
        self.assertEqual(marker.read_text(), "keep")

    def test_whitespace_build_prefix_is_explained_before_downloading(self):
        target = Path(self.temporary.name) / "custom artifacts/tools/nbdkit-vddk-plugin"
        with mock.patch.object(installer, "run") as run:
            with self.assertRaisesRegex(SystemExit, "without whitespace"):
                installer.install(target)
        run.assert_not_called()
        self.assertFalse(target.exists())

    def fake_build(self, argv, source):
        self.assertFalse(self.target.exists())
        if argv[:2] == ["make", "install"]:
            stage = Path(argv[2].split("=", 1)[1]) / self.target.relative_to("/")
            plugin = stage / installer.PLUGIN
            plugin.parent.mkdir(parents=True)
            plugin.write_bytes(b"plugin")

    def fake_extract(self, archive, destination):
        source = destination / f"nbdkit-vddk-plugin-{installer.VERSION}"
        source.mkdir()
        (source / "configure").touch()
        (source / "LICENSE").write_text("upstream license")
        return source

    def test_install_stages_with_final_prefix_then_publishes(self):
        with mock.patch.object(installer, "run", side_effect=self.fake_build) as run, \
                mock.patch.object(installer.shutil, "which", return_value="/usr/bin/tool"), \
                mock.patch.object(installer, "download"), \
                mock.patch.object(installer, "verify_archive"), \
                mock.patch.object(installer, "extract_source", side_effect=self.fake_extract):
            installer.install(self.target)
        self.assertEqual((self.target / installer.PLUGIN).read_bytes(), b"plugin")
        self.assertEqual((self.target / "LICENSE").read_text(), "upstream license")
        self.assertEqual(
            (self.target / "SOURCE").read_text(),
            f"{installer.DOWNLOAD_URL}\nsha256 {installer.ARCHIVE_SHA256}\n",
        )
        commands = [call.args[0] for call in run.call_args_list]
        self.assertIn(["./configure", f"--prefix={self.target}",
                       f"NBDKIT_PLUGINDIR={self.target / installer.PLUGIN.parent}"], commands)
        self.assertEqual(list(self.target.parent.glob(".nbdkit-vddk-build-*")), [])

    def test_failed_build_leaves_no_install_directory(self):
        with mock.patch.object(installer, "run", side_effect=subprocess.CalledProcessError(1, "make")), \
                mock.patch.object(installer.shutil, "which", return_value="/usr/bin/tool"), \
                mock.patch.object(installer, "download"), \
                mock.patch.object(installer, "verify_archive"), \
                mock.patch.object(installer, "extract_source", side_effect=self.fake_extract):
            with self.assertRaises(subprocess.CalledProcessError):
                installer.install(self.target)
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.glob(".nbdkit-vddk-build-*")), [])

    def test_archive_checksum_mismatch_is_rejected(self):
        archive = Path(self.temporary.name) / installer.FILENAME
        archive.write_bytes(b"unexpected archive")
        with mock.patch.object(
            installer,
            "ARCHIVE_SHA256",
            hashlib.sha256(b"reviewed archive").hexdigest(),
        ):
            with self.assertRaisesRegex(SystemExit, "checksum mismatch"):
                installer.verify_archive(archive)

    def test_missing_tools_leave_no_install_directory(self):
        with mock.patch.object(installer.shutil, "which", return_value=None):
            with self.assertRaisesRegex(SystemExit, "Missing plugin build tools"):
                installer.install(self.target)
        self.assertFalse(self.target.exists())

@needs_ansible_playbook()
class PreflightInstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.artifacts = self.root / "custom artifacts"
        self.target = self.artifacts / "tools/nbdkit-vddk-plugin"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.record = self.root / "build-called"
        (self.bin / "install-nbdkit-vddk-plugin.py").write_text(
            "import os, sys\nfrom pathlib import Path\n"
            f"Path({str(self.record)!r}).touch()\n"
            "if os.environ.get('PLUGIN_BUILD_FAIL'): sys.exit('test plugin build failed')\n"
            f"plugin = Path(sys.argv[2]) / {str(installer.PLUGIN)!r}\n"
            "plugin.parent.mkdir(parents=True)\nplugin.touch()\n"
            "print('Installed nbdkit VDDK plugin at ' + sys.argv[2])\n"
        )
        self.nbdkit = self.bin / "nbdkit"
        self.nbdkit.write_text(
            "#!/usr/bin/env python3\nimport sys\nfrom pathlib import Path\n"
            "if '--dump-plugin' in sys.argv:\n"
            "    if not Path(sys.argv[1]).is_file():\n"
            "        sys.exit('nbdkit: error: cannot open plugin')\n"
            "    print('vddk_library_version=8')\n"
            "else: print('nbdkit test')\n"
        )
        self.nbdkit.chmod(0o755)

    def select(self, backend="vddk", fail=False, plugin=None):
        directory = self.root / "playbooks"
        directory.mkdir()
        playbook = directory / "test.yml"
        playbook.write_text(json.dumps([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars": {
                "artifact_root": str(self.artifacts), "vddk_nbdkit_bin": str(self.nbdkit),
                "vddk_backend": backend, "vddk_plugin_path": str(plugin or self.target / installer.PLUGIN),
                "vddk_libdir": "/unused", "resume_run_id": "",
                "migration_discard_only": False, "vddk_ca_bundle": "",
                "vddk_thumbprint": ":".join(["AB"] * 20), "vcenter_hostname": "unused.invalid",
            },
            "tasks": [{"ansible.builtin.import_tasks": str(
                ROOT / "playbooks/tasks/migration/common/select-backend-vddk.yml")}],
        }]))
        return subprocess.run(["ansible-playbook", "-i", "localhost,", str(playbook)],
                              capture_output=True, text=True, timeout=120,
                              env={**os.environ, "PLUGIN_BUILD_FAIL": "1" if fail else ""})

    def test_missing_directory_is_installed_before_the_probe(self):
        result = self.select()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.record.exists())
        self.assertTrue((self.target / installer.PLUGIN).is_file())
        self.assertIn("Reading disks with the vddk backend", result.stdout)

    def test_existing_incomplete_install_is_not_rebuilt(self):
        self.target.mkdir(parents=True)
        result = self.select()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.record.exists())
        self.assertIn("nbdkit's vddk plugin is not installed at", result.stdout)

    def test_curl_skips_plugin_installation(self):
        result = self.select(backend="curl")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.record.exists())
        self.assertFalse(self.target.exists())

    def test_build_failure_is_reported(self):
        result = self.select(fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("test plugin build failed", result.stdout)
        self.assertFalse(self.target.exists())

    def test_custom_plugin_path_does_not_build_an_unused_default(self):
        result = self.select(plugin=self.root / "operator-plugin.so")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.record.exists())
        self.assertFalse(self.target.exists())

if __name__ == "__main__":
    unittest.main()
