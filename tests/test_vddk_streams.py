#!/usr/bin/env python3
# tests/test_vddk_streams.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Run the datastore-direct stream tasks against real nbdkit and qemu-img.

The tasks are shell scripts inside YAML, so these tests execute them through
ansible-playbook instead of reading their text: a converted disk, a failed
read whose nbdkit message reaches the failure, and a stop-streams pass that
stops only this run's servers.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_support import needs_ansible_playbook  # noqa: E402
MIGRATION = ROOT / "playbooks" / "tasks" / "migration"
TASKS = MIGRATION / "openstack"
PATHS = ROOT / "playbooks" / "vars" / "paths.yml"

CONVERT_PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  vars_files:
    - {paths}
  vars:
    # set_fact cannot override an extra var, so the job map starts here.
    {target}_convert_jobs: {{}}
  tasks:
    - ansible.builtin.include_tasks: {tasks}/convert-disk-vddk.yml
    - ansible.builtin.async_status:
        jid: "{{{{ {target}_convert_jobs['0'] }}}}"
      register: result
      until: result.finished | bool
      retries: 60
      delay: 1
      failed_when: false
    - ansible.builtin.copy:
        content: "{{{{ {{'rc': result.rc | default(1), 'stderr': result.stderr | default('')}} | to_json }}}}"
        dest: {out}
"""

GUEST_PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  # Every playbook loads the shared paths; the task falls back on artifact_root.
  vars_files:
    - {paths}
  vars:
    openstack_convert_jobs: {{}}
  tasks:
    - ansible.builtin.include_tasks: {tasks}/guest-convert-vddk.yml
"""

STOP_PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.import_tasks: {tasks}/stop-streams-vddk.yml
"""

def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except FileNotFoundError:
        return False

@needs_ansible_playbook("nbdkit", "qemu-img")
class StreamTests(unittest.TestCase):

    def setUp(self):
        try:
            with tempfile.TemporaryDirectory(prefix=".vddk-probe-", dir="/tmp") as directory:
                with socket.socket(socket.AF_UNIX) as probe:
                    probe.bind(str(Path(directory) / "probe.sock"))
        except OSError as error:
            self.skipTest(f"Unix sockets unavailable: {error}")
        self.tmp = Path(tempfile.mkdtemp(prefix="vddk-test-"))
        # Unix socket paths are short, so the socket directory sits in /tmp.
        self.sockets = Path(tempfile.mkdtemp(prefix=".vddk-test-", dir="/tmp"))
        self.run_dir = self.tmp / "run"
        (self.run_dir / "disks").mkdir(parents=True)
        self.processes = []

    def tearDown(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.sockets, ignore_errors=True)

    def playbook(self, text, env=None, **extra_vars):
        play = self.tmp / "play.yml"
        play.write_text(text)
        variables = {"vddk_socket_dir": str(self.sockets), **extra_vars}
        return subprocess.run(["ansible-playbook", str(play), "-e", json.dumps(variables)],
                              capture_output=True, text=True, check=False, env=env)

    def convert(self, **overrides):
        out = self.tmp / "result.json"
        variables = {
            "migration_run_dir": str(self.run_dir),
            "openstack_staging_dir": str(self.run_dir / "disks"),
            "openstack_convert_disk": {"index": 0, "path": str(self.tmp / "disk.raw")},
            "openstack_convert_args": [],
            "openstack_convert_compress": False,
            "openstack_convert_async_timeout": 120,
            "vddk_local": True,
            "vddk_backend_effective": "curl",
            "vddk_nbdkit_bin": "nbdkit",
            "vddk_libdir": "",
            "vddk_thumbprint": "",
            "vddk_transports": "nbdssl",
            "vddk_ca_bundle": "",
            "qemu_img_bin": "qemu-img",
            "vcenter_hostname": "127.0.0.1:1",
            "vcenter_username": "test",
            "vcenter_password": "test",
            "datacenter": "DC",
            "validate_certs": False,
            **overrides,
        }
        played = self.playbook(CONVERT_PLAY.format(tasks=TASKS, target="openstack", out=out,
                                                  paths=PATHS), **variables)
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        return json.loads(out.read_text())

    def test_converts_a_disk(self):
        (self.tmp / "disk.raw").write_bytes(b"\xab" * 1024 * 1024)
        result = self.convert()
        self.assertEqual(result["rc"], 0, result["stderr"])
        qcow2 = self.run_dir / "disks" / "disk-0.qcow2"
        compared = subprocess.run(["qemu-img", "compare", "-f", "raw", "-F", "qcow2",
                                   str(self.tmp / "disk.raw"), str(qcow2)],
                                  capture_output=True, text=True, check=False)
        self.assertEqual(compared.returncode, 0, compared.stdout + compared.stderr)
        self.assertFalse((self.run_dir / "disks" / "disk-0.qcow2.tmp").exists())
        self.assertFalse((self.sockets / "config-0").exists())

    def test_vddk_passes_two_session_config_to_nbdkit(self):
        # Capture the real VDDK argv, then serve a local raw file instead:
        # exercise configuration and conversion without a vCenter or VixDiskLib.
        raw = self.tmp / "disk.raw"
        raw.write_bytes(b"\xab" * 1024 * 1024)
        captured = self.tmp / "nbdkit-args.json"
        wrapper = self.tmp / "nbdkit-wrapper"
        wrapper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "config = Path(next(arg.split('=', 1)[1] for arg in args if arg.startswith('config=')))\n"
            f"Path({str(captured)!r}).write_text(json.dumps({{'args': args, 'config': config.read_text()}}))\n"
            "plugin = next(i for i, arg in enumerate(args) if arg.endswith('/nbdkit-vddk-plugin.so'))\n"
            f"os.execv({shutil.which('nbdkit')!r}, ['nbdkit', *args[:plugin], 'file', {str(raw)!r}])\n"
        )
        wrapper.chmod(0o700)

        result = self.convert(vddk_local=False,
                              artifact_root=str(self.tmp / "custom artifacts"),
                              vddk_backend_effective="vddk",
                              vddk_nbdkit_bin=str(wrapper))
        self.assertEqual(result["rc"], 0, result["stderr"])
        invocation = json.loads(captured.read_text())
        self.assertIn(str(self.tmp / "custom artifacts/tools/nbdkit-vddk-plugin/lib/nbdkit/plugins/nbdkit-vddk-plugin.so"),
                      invocation["args"])
        self.assertIn(f"config={self.sockets}/config-0", invocation["args"])
        self.assertIn("transports=nbdssl", invocation["args"])
        self.assertEqual(invocation["config"], 'OpenVDDK.nbd.sessions = "4"\n')
        self.assertEqual((self.sockets / "config-0").stat().st_mode & 0o777, 0o600)

        override = self.convert(vddk_local=False,
                                artifact_root=str(self.tmp / "custom artifacts"),
                                vddk_backend_effective="vddk",
                                vddk_nbd_sessions=8,
                                vddk_nbdkit_bin=str(wrapper))
        self.assertEqual(override["rc"], 0, override["stderr"])
        self.assertEqual(json.loads(captured.read_text())["config"],
                         'OpenVDDK.nbd.sessions = "8"\n')

    def test_converts_a_compressed_disk(self):
        (self.tmp / "disk.raw").write_bytes(b"\xab" * 1024 * 1024 + bytes(range(256)) * 4096)
        result = self.convert(openstack_convert_compress=True)
        self.assertEqual(result["rc"], 0, result["stderr"])
        qcow2 = self.run_dir / "disks" / "disk-0.qcow2"
        compared = subprocess.run(["qemu-img", "compare", "-f", "raw", "-F", "qcow2",
                                   str(self.tmp / "disk.raw"), str(qcow2)],
                                  capture_output=True, text=True, check=False)
        self.assertEqual(compared.returncode, 0, compared.stdout + compared.stderr)
        info = json.loads(subprocess.run(["qemu-img", "info", "--output=json", str(qcow2)],
                                         capture_output=True, text=True, check=True).stdout)
        # Small clusters make each compressed read a separate slow request.
        self.assertEqual(info["cluster-size"], 2 * 1024 * 1024)

    def test_startup_failure_quotes_nbdkit(self):
        # The file plugin refuses a missing file before it serves anything.
        result = self.convert()
        self.assertNotEqual(result["rc"], 0)
        self.assertIn("nbdkit exited before serving", result["stderr"])
        self.assertIn("disk.raw", result["stderr"])

    def test_read_failure_quotes_nbdkit(self):
        # The curl plugin starts, then fails when qemu-img connects: the reason
        # is only in nbdkit's own log, which the failure must carry.
        result = self.convert(vddk_local=False)
        self.assertNotEqual(result["rc"], 0)
        # Check that nbdkit's own log is quoted, not libcurl's wording, which
        # changes between versions: the curl plugin names itself and the
        # unreachable vCenter address from the variables above.
        self.assertRegex(result["stderr"], r"nbdkit log \([^)]*\): \S")
        quoted = result["stderr"].split("nbdkit log (", 1)[1].split("): ", 1)[1]
        self.assertIn("curl", quoted.lower())
        self.assertIn("127.0.0.1", quoted)
        self.assertFalse((self.run_dir / "disks" / "disk-0.qcow2").exists())
        self.assertFalse((self.sockets / "config-0").exists())

    def test_azure_converts_a_disk_to_a_fixed_vhd(self):
        raw = self.tmp / "disk.raw"
        raw.write_bytes(b"\xab" * 1024 * 1024 + bytes(1024 * 1024))
        out = self.tmp / "result.json"
        variables = {
            "migration_run_dir": str(self.run_dir),
            "azure_staging_dir": str(self.run_dir / "disks"),
            "azure_convert_disk": {"index": 0, "path": str(raw)},
            "azure_convert_args": [],
            "azure_convert_async_timeout": 120,
            "vddk_local": True,
            "vddk_backend_effective": "curl",
            "vddk_nbdkit_bin": "nbdkit",
            "vddk_libdir": "",
            "vddk_thumbprint": "",
            "vddk_transports": "nbdssl",
            "vddk_ca_bundle": "",
            "qemu_img_bin": "qemu-img",
            "validate_certs": False,
        }
        played = self.playbook(
            CONVERT_PLAY.format(tasks=MIGRATION / "azure", target="azure", out=out,
                                paths=PATHS), **variables)
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        result = json.loads(out.read_text())
        self.assertEqual(result["rc"], 0, result["stderr"])
        vhd = self.run_dir / "disks" / "disk-0.vhd"
        compared = subprocess.run(["qemu-img", "compare", "-f", "raw", "-F", "vpc",
                                   str(raw), str(vhd)],
                                  capture_output=True, text=True, check=False)
        self.assertEqual(compared.returncode, 0, compared.stdout + compared.stderr)
        info = json.loads(subprocess.run(["qemu-img", "info", "--output=json", "-f", "vpc", str(vhd)],
                                         capture_output=True, text=True, check=True).stdout)
        # Azure images only a whole number of MiB: force_size keeps it exact.
        self.assertEqual(info["virtual-size"], 2 * 1024 * 1024)
        # A fixed VHD is the raw data plus a 512-byte footer.
        self.assertEqual(vhd.stat().st_size, 2 * 1024 * 1024 + 512)
        self.assertFalse((self.run_dir / "disks" / "disk-0.vhd.tmp").exists())

    # virt-v2v-in-place stand-in: records its argv and the environment it was
    # given, and fails when told to by a file next to it.
    FAKE_V2V = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
here = Path(__file__).resolve().parent
(here / "v2v-call.json").write_text(json.dumps({
    "argv": sys.argv[1:],
    "virtio_win": os.environ.get("VIRTIO_WIN"),
    "backend": os.environ.get("LIBGUESTFS_BACKEND")}))
if (here / "v2v-fail").exists():
    print("virt-v2v-in-place: error: no root device found", file=sys.stderr)
    sys.exit(1)
print("converted", sys.argv[1:])
"""

    def guest_convert(self, guest_id="debian12_64Guest", disks=2, virtio_win=None,
                      fail=False, **overrides):
        bin_dir = self.tmp / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        fake = bin_dir / "virt-v2v-in-place"
        fake.write_text(self.FAKE_V2V)
        fake.chmod(0o755)
        # Windows guests check for the rhsrvany package; report it installed so
        # the test never tries to apt-install anything.
        dpkg_query = bin_dir / "dpkg-query"
        dpkg_query.write_text("#!/bin/sh\nprintf 'install ok installed'\n")
        dpkg_query.chmod(0o755)
        # bin/prepare-windows-guest.sh stand-in, which a Windows conversion
        # runs afterwards on the boot disk: records its arguments.
        preparer = bin_dir / "prepare-windows-guest"
        preparer.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" > "$(dirname "$0")/prepare-call"\n')
        preparer.chmod(0o755)
        if fail:
            (bin_dir / "v2v-fail").write_text("")
        pending = []
        for index in range(disks):
            raw = self.tmp / f"disk{index}.raw"
            raw.write_bytes(bytes([index + 1]) * 1024 * 1024 + bytes(range(256)) * 4096)
            pending.append({"index": index, "path": str(raw)})
        variables = {
            "migration_run_dir": str(self.run_dir),
            "openstack_staging_dir": str(self.run_dir / "disks"),
            "openstack_pending_disks": pending,
            "artifact_manifest": {"source_guest_id": guest_id, "disks": pending},
            "openstack_guest_convert": True,
            # Registered by guest-convert-setup-vddk.yml in preflight.
            "guest_convert_uid": {"stdout": "0"},
            "openstack_guest_convert_args": ["--firstboot", "/tmp/first boot.sh"],
            "openstack_windows_prepare_script": str(preparer),
            "openstack_virtio_win_default_path": str(self.tmp / "default-virtio-win.iso"),
            "openstack_virtio_win": virtio_win or str(self.tmp / "no-virtio-win.iso"),
            "openstack_convert_args": [],
            "openstack_convert_compress": False,
            "openstack_convert_async_timeout": 120,
            "openstack_convert_poll_retries": 60,
            "openstack_convert_poll_delay": 1,
            "vddk_local": True,
            "vddk_backend_effective": "curl",
            "vddk_nbdkit_bin": "nbdkit",
            "vddk_libdir": "",
            "vddk_thumbprint": "",
            "vddk_transports": "nbdssl",
            "vddk_ca_bundle": "",
            "qemu_img_bin": "qemu-img",
            "vcenter_hostname": "127.0.0.1:1",
            "vcenter_username": "test",
            "vcenter_password": "test",
            "datacenter": "DC",
            "validate_certs": False,
            **overrides,
        }
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
        env.pop("VIRTIO_WIN", None)
        played = self.playbook(GUEST_PLAY.format(tasks=TASKS, paths=PATHS), env=env, **variables)
        call = bin_dir / "v2v-call.json"
        return played, (json.loads(call.read_text()) if call.exists() else None), pending

    def test_windows_guest_is_refused_without_guest_convert(self):
        play = ("- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n"
                f"    - ansible.builtin.include_tasks: {TASKS}/guest-convert-required-vddk.yml\n")
        for guest_id, ok in (("windows9_64Guest", False), ("windows2019srv_64Guest", False),
                             ("winNetStandardGuest", False), ("debian12_64Guest", True), ("", True)):
            with self.subTest(guest_id=guest_id):
                played = self.playbook(play, vm_name="vm", source_guest_id=guest_id)
                self.assertEqual(played.returncode == 0, ok, played.stdout + played.stderr)
                if not ok:
                    self.assertIn("GUEST_CONVERT=true", played.stdout + played.stderr)
                    self.assertIn("migrate-openstack-vm-vddk.sh", played.stdout + played.stderr)

    def test_guest_convert_runs_in_place_over_all_disks_in_order(self):
        played, call, pending = self.guest_convert()
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        disks = self.run_dir / "disks"
        self.assertEqual(call["argv"], ["-i", "disk", str(disks / "disk-0.qcow2"), str(disks / "disk-1.qcow2"),
                                        "--firstboot", "/tmp/first boot.sh"])
        self.assertEqual(call["backend"], "direct")
        # Only a Windows guest is given the driver location.
        self.assertIsNone(call["virtio_win"])
        marker = json.loads((self.run_dir / "guest-converted.json").read_text())
        self.assertEqual(marker, {"guest_converted": True, "windows": False})
        self.assertIn("converted", (self.run_dir / "virt-v2v-in-place.log").read_text())
        for index, disk in enumerate(pending):
            compared = subprocess.run(["qemu-img", "compare", "-f", "raw", "-F", "qcow2", disk["path"],
                                       str(disks / f"disk-{index}.qcow2")],
                                      capture_output=True, text=True, check=False)
            self.assertEqual(compared.returncode, 0, compared.stdout + compared.stderr)

    def test_guest_convert_never_compresses_before_the_in_place_pass(self):
        # Compression is applied afterwards: the pass rewrites clusters.
        played, call, _ = self.guest_convert(disks=1, openstack_convert_compress=True)
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        qcow2 = self.run_dir / "disks" / "disk-0.qcow2"
        info = json.loads(subprocess.run(["qemu-img", "info", "--output=json", str(qcow2)],
                                         capture_output=True, text=True, check=True).stdout)
        self.assertEqual(info["cluster-size"], 2 * 1024 * 1024)
        self.assertFalse((self.run_dir / "disks" / "disk-0.qcow2.tmp").exists())

    def test_guest_convert_windows_gets_virtio_win(self):
        iso = self.tmp / "virtio-win.iso"
        iso.write_bytes(b"iso")
        played, call, _ = self.guest_convert(guest_id="windows2019srv_64Guest", disks=1, virtio_win=str(iso))
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        self.assertEqual(call["virtio_win"], str(iso))
        marker = json.loads((self.run_dir / "guest-converted.json").read_text())
        self.assertTrue(marker["windows"])
        self.assertEqual((self.tmp / "fakebin" / "prepare-call").read_text().strip(),
                         f"{self.run_dir}/disks/disk-0.qcow2 qcow2")

    def test_guest_convert_refuses_windows_without_virtio_win(self):
        played, call, _ = self.guest_convert(guest_id="windows9_64Guest", disks=1)
        self.assertNotEqual(played.returncode, 0)
        self.assertIn("virtio-win", played.stdout + played.stderr)
        self.assertIsNone(call)
        self.assertFalse((self.run_dir / "guest-converted.json").exists())

    def test_guest_convert_failure_reports_the_log_and_leaves_no_marker(self):
        played, call, _ = self.guest_convert(disks=1, fail=True)
        self.assertNotEqual(played.returncode, 0)
        output = played.stdout + played.stderr
        self.assertIn("no root device found", output)
        self.assertIn("virt-v2v-in-place.log", output)
        self.assertFalse((self.run_dir / "guest-converted.json").exists())

    def start_nbdkit(self, socket, pidfile):
        process = subprocess.Popen(["nbdkit", "-f", "-r", "-U", str(socket), "--pidfile", str(pidfile),
                                    "memory", "1M"], stderr=subprocess.DEVNULL)
        self.processes.append(process)
        for _ in range(50):
            if pidfile.exists() and pidfile.read_text().strip():
                return process
            time.sleep(0.1)
        self.fail(f"nbdkit did not write {pidfile}")

    def test_stops_only_this_runs_streams(self):
        ours = self.start_nbdkit(self.sockets / "disk-0.sock", self.sockets / "disk-0.pid")
        # An nbdkit serving another socket, and an unrelated process, behind
        # pidfiles of this run: a stale pidfile whose pid was reused.
        other = self.start_nbdkit(self.tmp / "other.sock", self.sockets / "disk-1.pid")
        unrelated = subprocess.Popen(["sleep", "60"])
        self.processes.append(unrelated)
        (self.sockets / "disk-2.pid").write_text(f"{unrelated.pid}\n")
        (self.sockets / "disk-3.pid").write_text("garbage\n")

        played = self.playbook(STOP_PLAY.format(tasks=MIGRATION / "common"))
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        ours.wait(timeout=5)
        self.assertFalse(alive(ours.pid))
        self.assertTrue(alive(other.pid))
        self.assertTrue(alive(unrelated.pid))
        self.assertIn("changed=1", played.stdout)

    def test_stops_a_killed_earlier_attempts_streams(self):
        # Each attempt has its own random socket directory; a resume learns
        # the earlier ones from the run directory (vddk_previous_socket_dirs).
        earlier = Path(tempfile.mkdtemp(prefix=".vddk-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, earlier, True)
        stream = self.start_nbdkit(earlier / "disk-0.sock", earlier / "disk-0.pid")
        (earlier / "password-0").write_text("secret")

        played = self.playbook(STOP_PLAY.format(tasks=MIGRATION / "common"),
                               vddk_previous_socket_dirs=[str(earlier)])
        self.assertEqual(played.returncode, 0, played.stdout + played.stderr)
        stream.wait(timeout=5)
        self.assertFalse(alive(stream.pid))
        self.assertFalse((earlier / "password-0").exists())

if __name__ == "__main__":
    unittest.main()
