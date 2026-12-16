#!/usr/bin/env python3
# bin/inspect-ova.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Inspect an OVA or standalone OVF and emit a disk manifest."""

import argparse
import json
import re
import tarfile
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

try:
    # Refuses entity-expansion tricks in an untrusted OVF when available.
    from defusedxml.ElementTree import parse as parse_xml
except ImportError:
    parse_xml = ET.parse

UNIT_FACTORS = {
    "byte": Decimal(1), "bytes": Decimal(1), "kb": Decimal(1000),
    "mb": Decimal(1000) ** 2, "gb": Decimal(1000) ** 3,
    "tb": Decimal(1000) ** 4, "kib": Decimal(1024),
    "mib": Decimal(1024) ** 2, "gib": Decimal(1024) ** 3,
    "tib": Decimal(1024) ** 4,
}

def local_name(tag):
    return tag.rsplit("}", 1)[-1]

def attr(element, name, default=None):
    for key, value in element.attrib.items():
        if local_name(key) == name:
            return value
    return default

def child_text(element, name, default=None):
    for child in element:
        if local_name(child.tag) == name:
            return (child.text or "").strip()
    return default

def capacity_bytes(value, units):
    if value is None:
        return None
    units = units or "byte"
    power_match = re.fullmatch(r"\s*byte\s*\*\s*2\s*\^\s*(\d+)\s*", units, re.IGNORECASE)
    if power_match:
        factor = Decimal(2) ** int(power_match.group(1))
    else:
        factor = UNIT_FACTORS.get(re.sub(r"[^A-Za-z]", "", units).lower())
    if factor is None:
        raise ValueError(f"unsupported OVF capacity units: {units}")
    try:
        result = Decimal(value) * factor
    except InvalidOperation as error:
        raise ValueError(f"invalid OVF capacity: {value}") from error
    if not result.is_finite():
        raise ValueError(f"invalid OVF capacity: {value}")
    if result != result.to_integral_value():
        raise ValueError(f"non-integral OVF capacity in bytes: {value} {units}")
    return int(result)

def controller_kind(resource_type, subtype):
    """Map an OVF controller Item to inspect-vm.py's controller kinds."""
    if resource_type == "5":
        return "ide"
    if resource_type == "6":
        return "scsi"
    if resource_type == "20":
        # vSphere exports SATA (vmware.sata.ahci) and NVMe
        # (vmware.nvme.controller) both as ResourceType 20.
        return "nvme" if "nvme" in (subtype or "").lower() else "sata"
    return None

def find_boot_disk(boot_disk, disks, controllers):
    """Return the disk_id attached where boot_disk (from inspect-vm.py) says.

    Fails rather than guess: the address must match exactly one attached
    disk, and its capacity must agree with the source VM's.
    """
    try:
        wanted = (str(boot_disk["controller"]), str(int(boot_disk["bus"])),
                  str(int(boot_disk["unit"])))
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"invalid --boot-disk: {boot_disk}") from error
    matches = []
    for disk in disks.values():
        attachment = disk.get("attachment")
        controller = controllers.get((attachment or {}).get("parent"))
        if not controller:
            continue
        address = (controller["kind"], controller["address"],
                   attachment.get("address_on_parent"))
        if address == wanted:
            matches.append(disk)
    where = f"{wanted[0]} bus {wanted[1]} unit {wanted[2]}"
    if len(matches) != 1:
        raise ValueError(
            f"the source VM boots from the disk on {where}, but {len(matches)} OVF disks "
            "are attached there; refusing to guess the boot disk")
    disk = matches[0]
    expected = boot_disk.get("capacity_bytes")
    if expected is not None and disk["capacity_bytes"] is not None \
            and int(expected) != disk["capacity_bytes"]:
        raise ValueError(
            f"the source VM's boot disk on {where} holds {expected} bytes, but OVF disk "
            f"{disk['disk_id']} there holds {disk['capacity_bytes']}; refusing to guess the boot disk")
    return disk["disk_id"]

def _inspect_descriptor(root, artifact_type, artifact_filename, ovf_filename,
                        file_validator=None, boot_disk=None):
    # One walk of the descriptor, bucketed by element name: File entries must
    # be known before the Disks that reference them, and the Disks before the
    # Items that attach them, but the tree only has to be traversed once.
    elements = {"File": [], "Disk": [], "Item": []}
    for element in root.iter():
        bucket = elements.get(local_name(element.tag))
        if bucket is not None:
            bucket.append(element)

    files = {}
    for element in elements["File"]:
        file_id = attr(element, "id")
        href = attr(element, "href")
        if not file_id or not href:
            raise ValueError("OVF File entry lacks id or href")
        size = attr(element, "size")
        files[file_id] = {
            "path": href,
            "size_bytes": int(size) if size is not None else None,
            "compression": attr(element, "compression"),
        }

    disks = {}
    for element in elements["Disk"]:
        disk_id = attr(element, "diskId")
        file_ref = attr(element, "fileRef")
        if not disk_id or not file_ref:
            raise ValueError("OVF Disk entry lacks diskId or fileRef")
        if file_ref not in files:
            raise ValueError(f"OVF disk {disk_id} refers to unknown file {file_ref}")
        disks[disk_id] = {
            "disk_id": disk_id, "file_ref": file_ref,
            "path": files[file_ref]["path"],
            "file_size_bytes": files[file_ref]["size_bytes"],
            "capacity_bytes": capacity_bytes(attr(element, "capacity"), attr(element, "capacityAllocationUnits", "byte")),
            "populated_size_bytes": capacity_bytes(attr(element, "populatedSize"), attr(element, "populatedSizeAllocationUnits", "byte")),
            "format": attr(element, "format"),
            # Where the descriptor lists this disk. AWS VM Import chooses its
            # root volume from the package, not from our index, so the two
            # orders must be checked against each other.
            "ovf_position": len(disks),
        }

    # Disk controllers (IDE 5, SCSI 6, SATA and NVMe 20), keyed by InstanceID.
    # A disk's default boot order is its controller's bus, then its unit on
    # that controller; the disk Item's own InstanceID only reflects the order
    # vSphere listed it.
    controllers = {}
    for element in elements["Item"]:
        resource_type = child_text(element, "ResourceType")
        if resource_type in {"5", "6", "20"}:
            controllers[child_text(element, "InstanceID")] = {
                "address": child_text(element, "Address"),
                "kind": controller_kind(resource_type, child_text(element, "ResourceSubType")),
            }

    attachments = []
    for element in elements["Item"]:
        resource_type = child_text(element, "ResourceType")
        host_resource = child_text(element, "HostResource") or ""
        match = re.search(r"/disk/([^/]+)", host_resource)
        if resource_type != "17" or not match:
            continue
        disk_id = match.group(1)
        if disk_id not in disks:
            raise ValueError(f"virtual disk attachment refers to unknown disk {disk_id}")
        attachment = {
            "disk_id": disk_id, "instance_id": child_text(element, "InstanceID"),
            "element_name": child_text(element, "ElementName"),
            "address": child_text(element, "Address"),
            "address_on_parent": child_text(element, "AddressOnParent"),
            "parent": child_text(element, "Parent"), "host_resource": host_resource,
        }
        disks[disk_id]["attachment"] = attachment
        attachments.append(attachment)

    ordered_disks = list(disks.values())
    for disk in ordered_disks:
        disk.setdefault("attachment", None)
    def number(value):
        return int(value) if (value or "").isdigit() else 2**31

    def boot_order(item):
        attachment = item.get("attachment")
        if not attachment:
            return (2**31, 2**31, 2**31, item["disk_id"])
        parent = attachment.get("parent")
        return (
            number(controllers[parent]["address"]) if parent in controllers else 2**31,
            number(parent),
            number(attachment.get("address_on_parent")),
            item["disk_id"],
        )

    ordered_disks.sort(key=boot_order)
    # The OVF does not carry the VM's configured boot order, so the caller
    # passes the boot disk's address from the source VM (inspect-vm.py
    # --boot-disk); that disk goes first, the rest keep controller order.
    boot_order_source = "controller"
    if boot_disk is not None:
        boot_id = find_boot_disk(boot_disk, disks, controllers)
        ordered_disks.sort(key=lambda disk: disk["disk_id"] != boot_id)
        boot_order_source = "bootOptions"
    for index, disk in enumerate(ordered_disks):
        disk["index"] = index
        disk["boot_candidate"] = index == 0
        if file_validator is not None:
            file_validator(disk, files[disk["file_ref"]])

    result = {
        "manifest_version": 1, "artifact_type": artifact_type,
        "ovf_filename": ovf_filename, "disk_count": len(ordered_disks),
        "boot_order_source": boot_order_source, "disks": ordered_disks, "virtual_disk_attachments": attachments,
    }
    if artifact_type == "ova":
        result["ova_filename"] = Path(artifact_filename).name
    return result

def inspect_ova(path, boot_disk=None):
    with tarfile.open(path, "r:*") as archive:
        ovf_members = [member for member in archive.getmembers() if member.name.lower().endswith(".ovf")]
        if len(ovf_members) != 1:
            raise ValueError(f"expected exactly one OVF descriptor, found {len(ovf_members)}")
        ovf_member = ovf_members[0]
        stream = archive.extractfile(ovf_member)
        if stream is None:
            raise ValueError(f"could not read OVF descriptor {ovf_member.name}")
        members = {}
        for member in archive.getmembers():
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or "\\" in member.name:
                raise ValueError(f"unsafe path in OVA archive: {member.name}")
            normalized = str(name)
            if normalized in members:
                raise ValueError(f"duplicate path in OVA archive: {member.name}")
            members[normalized] = member

        descriptor_parent = PurePosixPath(ovf_member.name).parent

        def validate_file(disk, file_entry):
            href = file_entry["path"]
            parsed = urlparse(href)
            relative = PurePosixPath(href)
            if (not href or parsed.scheme or parsed.netloc or parsed.query or
                    parsed.fragment or "\\" in href or relative.is_absolute() or
                    ".." in relative.parts):
                raise ValueError(f"unsafe OVF disk reference: {href}")
            compression = (file_entry.get("compression") or "").lower()
            if compression and compression != "none":
                raise ValueError(f"compressed OVF disk is unsupported ({compression}): {href}")
            if href.lower().endswith(".gz") or "gzip" in (disk.get("format") or "").lower():
                raise ValueError(f"gzip-compressed OVF disk is unsupported: {href}")
            member_path = descriptor_parent.joinpath(relative)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise ValueError(f"OVF disk escapes package directory: {href}")
            member = members.get(str(member_path))
            if member is None or not member.isfile():
                raise ValueError(f"OVA disk is missing or not a regular file: {href}")
            expected_size = file_entry["size_bytes"]
            if expected_size is not None and member.size != expected_size:
                raise ValueError(
                    f"OVF disk size mismatch for {href}: expected {expected_size}, found {member.size}")

        return _inspect_descriptor(parse_xml(stream).getroot(), "ova", path,
                                   ovf_member.name, validate_file, boot_disk)

def inspect_ovf(path, boot_disk=None):
    path = Path(path)
    base_dir = path.parent.resolve()

    def validate_file(disk, file_entry):
        href = file_entry["path"]
        relative = Path(href)
        parsed = urlparse(href)
        if (not href or parsed.scheme or parsed.netloc or parsed.query or
                parsed.fragment or "\\" in href or relative.is_absolute() or ".." in relative.parts):
            raise ValueError(f"unsafe OVF disk reference: {href}")
        compression = (file_entry.get("compression") or "").lower()
        if compression and compression != "none":
            raise ValueError(
                f"compressed OVF disk is unsupported ({compression}): {href}")
        if href.lower().endswith(".gz") or "gzip" in (disk.get("format") or "").lower():
            raise ValueError(f"gzip-compressed OVF disk is unsupported: {href}")
        disk_path = (base_dir / relative).resolve()
        try:
            disk_path.relative_to(base_dir)
        except ValueError as error:
            raise ValueError(f"OVF disk escapes package directory: {href}") from error
        if not disk_path.is_file():
            raise ValueError(f"OVF disk is missing: {href}")
        actual_size = disk_path.stat().st_size
        if (file_entry["size_bytes"] is not None and
                actual_size != file_entry["size_bytes"]):
            raise ValueError(f"OVF disk size mismatch for {href}: expected {file_entry['size_bytes']}, found {actual_size}")

    return _inspect_descriptor(parse_xml(path).getroot(), "ovf", path, path.name,
                               validate_file, boot_disk)

def main():
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ova", type=Path)
    source.add_argument("--ovf", type=Path)
    parser.add_argument("--boot-disk", default="null",
                        help="the source VM's configured boot disk, as inspect-vm.py "
                             "--boot-disk prints it (null: controller order)")
    args = parser.parse_args()
    path = args.ova or args.ovf
    if not path.is_file() or path.stat().st_size == 0:
        raise SystemExit(f"artifact is missing or empty: {path}")
    try:
        boot_disk = json.loads(args.boot_disk)
        inspector = inspect_ova if args.ova else inspect_ovf
        print(json.dumps(inspector(path, boot_disk), indent=2, sort_keys=False))
    except (OSError, tarfile.TarError, ET.ParseError, ValueError, KeyError) as error:
        raise SystemExit(f"inspect-ova: {error}")

if __name__ == "__main__":
    main()
