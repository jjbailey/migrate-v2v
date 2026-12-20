#!/usr/bin/env python3
# tests/test_export_boot_disk.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""An export migration must boot from the source VM's configured boot disk.

The OVF has no boot order, so export-ova.yml takes the boot disk's address
from the source VM (inspect-vm.py --boot-disk) and inspect-ova.py --boot-disk
finds that disk in the export.
"""

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from playbook_support import needs_ansible_playbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

def load_script(filename, module_name):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / "bin" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

inspect_vm = load_script("inspect-vm.py", "inspect_vm")
inspect_ova = load_script("inspect-ova.py", "inspect_ova")
append_migration = load_script("append-migration-catalog.py", "append_migration_catalog")

GIB = 1024 ** 3

def controller(key, bus, type_name="ParaVirtualSCSIController"):
    return {"_typeName": type_name, "key": key, "busNumber": bus}

def disk(key, controller_key, unit, path, size=10 * GIB):
    return {"_typeName": "VirtualDisk", "key": key, "controllerKey": controller_key,
            "unitNumber": unit, "capacityInBytes": size,
            "backing": {"_typeName": "VirtualDiskFlatVer2BackingInfo", "fileName": path}}

def vm_info(*devices, boot_order=()):
    config = {"hardware": {"device": list(devices)}}
    if boot_order:
        config["bootOptions"] = {"bootOrder": [{"deviceKey": key} for key in boot_order]}
    return {"virtualMachines": [{"name": "vm1", "config": config}]}

RASD = 'xmlns:rasd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData"'

def controller_item(instance, resource_type, address, subtype=""):
    subtype = f"<rasd:ResourceSubType>{subtype}</rasd:ResourceSubType>" if subtype else ""
    return (f"<Item {RASD}><rasd:Address>{address}</rasd:Address>"
            f"<rasd:InstanceID>{instance}</rasd:InstanceID>{subtype}"
            f"<rasd:ResourceType>{resource_type}</rasd:ResourceType></Item>")

def disk_item(instance, disk_id, parent, unit):
    return (f"<Item {RASD}><rasd:AddressOnParent>{unit}</rasd:AddressOnParent>"
            f"<rasd:HostResource>ovf:/disk/{disk_id}</rasd:HostResource>"
            f"<rasd:InstanceID>{instance}</rasd:InstanceID><rasd:Parent>{parent}</rasd:Parent>"
            f"<rasd:ResourceType>17</rasd:ResourceType></Item>")

def write_ovf(directory, disks, items):
    """disks: (disk_id, capacity_gib) in descriptor order, as ovftool lists them."""
    references = "".join(f'<File ovf:id="f-{disk_id}" ovf:href="{disk_id}.vmdk" />'
                         for disk_id, _ in disks)
    section = "".join(
        f'<Disk ovf:diskId="{disk_id}" ovf:fileRef="f-{disk_id}" ovf:capacity="{gib}" '
        'ovf:capacityAllocationUnits="byte * 2^30" />' for disk_id, gib in disks)
    for disk_id, _ in disks:
        (directory / f"{disk_id}.vmdk").write_bytes(b"x")
    descriptor = directory / "export.ovf"
    descriptor.write_text(
        '<?xml version="1.0"?><Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1" '
        'xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1">'
        f"<References>{references}</References><DiskSection>{section}</DiskSection>"
        f"<VirtualSystem><VirtualHardwareSection>{''.join(items)}"
        "</VirtualHardwareSection></VirtualSystem></Envelope>")
    return descriptor

# A VM with two SCSI disks that boots from the second (unit 1), and the OVF
# ovftool writes for it: data disk first, the boot disk second.
SOURCE = vm_info(controller(1000, 0), disk(2000, 1000, 0, "[ds] vm1/data.vmdk", 20 * GIB),
                 disk(2001, 1000, 1, "[ds] vm1/boot.vmdk", 10 * GIB), boot_order=[4000, 2001])
OVF_DISKS = [("vmdisk1", 20), ("vmdisk2", 10)]
OVF_ITEMS = [controller_item(3, 6, 0, "VirtualSCSI"),
             disk_item(10, "vmdisk1", 3, 0), disk_item(11, "vmdisk2", 3, 1)]

class ExportBootDiskTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def inspect(self, source=SOURCE, disks=OVF_DISKS, items=OVF_ITEMS):
        boot_disk = inspect_vm.boot_disk_address(source)
        return inspect_ova.inspect_ovf(write_ovf(self.directory, disks, items), boot_disk)

    def test_configured_boot_disk_on_a_later_unit_becomes_disk_0(self):
        manifest = self.inspect()
        self.assertEqual([d["disk_id"] for d in manifest["disks"]], ["vmdisk2", "vmdisk1"])
        self.assertEqual([d["boot_candidate"] for d in manifest["disks"]], [True, False])
        self.assertEqual(manifest["boot_order_source"], "bootOptions")
        append_migration.validate_disk_order(manifest["disks"])

    def test_aws_order_guard_sees_the_real_boot_disk(self):
        # import.yml requires disks[0].ovf_position == 0. Here the boot disk is
        # listed second, so AWS would import the data disk as root: refused.
        manifest = self.inspect()
        self.assertEqual(manifest["disks"][0]["ovf_position"], 1)

    def test_without_a_configured_boot_disk_controller_order_stands(self):
        source = copy.deepcopy(SOURCE)
        del source["virtualMachines"][0]["config"]["bootOptions"]
        self.assertIsNone(inspect_vm.boot_disk_address(source))
        manifest = self.inspect(source)
        self.assertEqual([d["disk_id"] for d in manifest["disks"]], ["vmdisk1", "vmdisk2"])
        self.assertEqual(manifest["boot_order_source"], "controller")

    def test_sata_and_nvme_controllers_on_the_same_bus_are_told_apart(self):
        source = vm_info(controller(15000, 0, "VirtualAHCIController"),
                         controller(31000, 0, "VirtualNVMEController"),
                         disk(16000, 15000, 0, "[ds] vm1/sata.vmdk"),
                         disk(32000, 31000, 0, "[ds] vm1/nvme.vmdk"), boot_order=[32000])
        items = [controller_item(3, 20, 0, "vmware.sata.ahci"),
                 controller_item(4, 20, 0, "vmware.nvme.controller"),
                 disk_item(10, "vmdisk1", 3, 0), disk_item(11, "vmdisk2", 4, 0)]
        manifest = self.inspect(source, [("vmdisk1", 10), ("vmdisk2", 10)], items)
        self.assertEqual(manifest["disks"][0]["disk_id"], "vmdisk2")

    def test_controller_kind_falls_back_to_vsphere_key_ranges(self):
        for key, kind in ((200, "ide"), (1001, "scsi"), (15000, "sata"), (31002, "nvme"),
                          (5000, None)):
            with self.subTest(key):
                self.assertEqual(inspect_vm.controller_kind({"key": key}), kind)

    def test_ambiguous_or_missing_match_is_refused(self):
        twice = OVF_ITEMS + [controller_item(4, 6, 0), disk_item(12, "vmdisk3", 4, 1)]
        for disks, items in ((OVF_DISKS, OVF_ITEMS[:2]),
                             (OVF_DISKS + [("vmdisk3", 10)], twice)):
            with self.subTest(len(items)), self.assertRaisesRegex(ValueError, "refusing to guess"):
                self.inspect(disks=disks, items=items)

    def test_capacity_mismatch_is_refused(self):
        with self.assertRaisesRegex(ValueError, "refusing to guess"):
            self.inspect(disks=[("vmdisk1", 20), ("vmdisk2", 11)])

    def test_unrecognized_boot_controller_is_refused(self):
        source = copy.deepcopy(SOURCE)
        source["virtualMachines"][0]["config"]["hardware"]["device"][0]["_typeName"] = "VirtualUSBController"
        with self.assertRaisesRegex(ValueError, "unrecognized controller"):
            inspect_vm.boot_disk_address(source)

    def test_command_lines_chain_as_export_ova_yml_runs_them(self):
        descriptor = write_ovf(self.directory, OVF_DISKS, OVF_ITEMS)
        boot_disk = subprocess.run(
            [sys.executable, str(ROOT / "bin/inspect-vm.py"), "--boot-disk"],
            input=json.dumps(SOURCE), text=True, capture_output=True, check=True).stdout
        manifest = json.loads(subprocess.run(
            [sys.executable, str(ROOT / "bin/inspect-ova.py"), "--ovf", str(descriptor),
             "--boot-disk", boot_disk], text=True, capture_output=True, check=True).stdout)
        self.assertEqual(manifest["disks"][0]["disk_id"], "vmdisk2")
        default = json.loads(subprocess.run(
            [sys.executable, str(ROOT / "bin/inspect-ova.py"), "--ovf", str(descriptor)],
            text=True, capture_output=True, check=True).stdout)
        self.assertEqual(default["disks"][0]["disk_id"], "vmdisk1")

    @needs_ansible_playbook()
    def test_ansible_passes_source_vm_json_to_the_boot_disk_inspector(self):
        tasks = yaml.safe_load((ROOT / "playbooks/tasks/migration/common/export-ova.yml").read_text())
        names = {"Record the source VM's configured boot disk",
                 "Fail if the source VM's boot disk could not be located",
                 "Inspect the exported artifact"}
        playbook_dir = self.directory / "playbooks"
        playbook_dir.mkdir()
        (self.directory / "bin").symlink_to(ROOT / "bin", target_is_directory=True)
        playbook = playbook_dir / "export.yml"
        playbook.write_text(yaml.safe_dump([{
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": {
                "source_vm_info": {"stdout": json.dumps(SOURCE)},
                "export_format": "ovf",
                "ovf_local_path": str(write_ovf(self.directory, OVF_DISKS, OVF_ITEMS)),
            },
            "tasks": [task for task in tasks if task["name"] in names] + [{
                "ansible.builtin.assert": {
                    "that": "(ova_manifest_result.stdout | from_json).disks[0].disk_id == 'vmdisk2'"
                }
            }],
        }]))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            cwd=self.directory, text=True, capture_output=True, timeout=90,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

if __name__ == "__main__":
    unittest.main()
