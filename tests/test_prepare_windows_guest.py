#!/usr/bin/env python3
# tests/test_prepare_windows_guest.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Run bin/prepare-windows-guest.sh against a stand-in virt-win-reg.

The stand-in answers reads with a registry export shaped like a real guest's
(megabytes of services, many sorting after VMware's) and records what the
script merges, so no libguestfs appliance is needed.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/prepare-windows-guest.sh"

FAKE_VIRT_WIN_REG = r'''#!/usr/bin/env python3
import os
import shutil
import sys

with open(os.environ["TEST_CALLS"], "a") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\n")

args = sys.argv[1:]
if args[0] == "--merge":
    shutil.copy(args[-1], os.environ["TEST_MERGED"])
    with open(os.environ["TEST_STATE"], "w") as state:
        state.write("merged")
    raise SystemExit(0)
key = args[-1]
system = "HKEY_LOCAL_MACHINE\\SYSTEM\\ControlSet001"
out = sys.stdout
if key == "HKLM\\SYSTEM":
    out.write("[HKEY_LOCAL_MACHINE\\SYSTEM\\Select]\r\n\"Current\"=dword:00000001\r\n\r\n")
    names = ["Svc%05d" % i for i in range(3000)]
    names += os.environ["TEST_SERVICES"].split(",")
    names += ["Wsvc%05d" % i for i in range(3000)]
    for name in sorted(filter(None, names), key=str.upper):
        out.write("[%s\\Services\\%s]\r\n\"Start\"=dword:00000003\r\n"
                  "\"Description\"=\"%s\"\r\n\r\n" % (system, name, "padding " * 40))
elif key.endswith("\\Terminal Server"):
    merged = os.path.exists(os.environ["TEST_STATE"])
    out.write("[%s\\Control\\Terminal Server]\r\n\"fDenyTSConnections\"=dword:%08x\r\n"
              % (system, 0 if merged else 1))
else:
    raise SystemExit("unexpected key " + key)
'''

class PrepareWindowsGuestTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "virt-win-reg"
        fake.write_text(FAKE_VIRT_WIN_REG)
        fake.chmod(0o755)
        self.disk = self.tmp / "disk.raw"
        self.disk.write_bytes(b"")
        self.merged = self.tmp / "merged.reg"
        self.calls = self.tmp / "calls.log"
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "TEST_MERGED": str(self.merged),
                    "TEST_STATE": str(self.tmp / "state"),
                    "TEST_CALLS": str(self.calls)}

    def prepare(self, services):
        self.calls.unlink(missing_ok=True)
        result = subprocess.run(
            ["bash", str(SCRIPT), str(self.disk), "raw"],
            env={**self.env, "TEST_SERVICES": ",".join(services)},
            text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.calls.read_text().splitlines()), 3)
        return result.stdout, self.merged.read_text()

    def test_vmware_services_in_a_large_export_are_disabled(self):
        # A real guest's export is megabytes, and services such as vmvss,
        # W32Time and wuauserv sort after VMTools: a lookup through a pipe
        # that grep -q leaves early failed with SIGPIPE and missed them all.
        stdout, merged = self.prepare(["VGAuthService", "VM3DService", "VMTools", "vmvss"])
        self.assertIn("disabling VMware Tools: VMTools VGAuthService vm3dservice", stdout)
        for service in ("VMTools", "VGAuthService", "vm3dservice"):
            self.assertIn(
                f"[HKEY_LOCAL_MACHINE\\SYSTEM\\ControlSet001\\Services\\{service}]\n"
                '"Start"=dword:00000004', merged)
        self.assertNotIn("VMwareCAF", merged)
        self.assertIn('"VMware User Process"=-', merged)

    def test_guest_without_vmware_services_keeps_its_service_keys(self):
        stdout, merged = self.prepare(["vmvss"])
        self.assertIn("no VMware Tools services found", stdout)
        self.assertNotIn("VMTools", merged)
        self.assertIn('"VMware User Process"=-', merged)

if __name__ == "__main__":
    unittest.main()
