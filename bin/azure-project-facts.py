#!/usr/bin/env python3
# bin/azure-project-facts.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""List launch resources for an Azure subscription.

Credentials come from $MIGRATE_V2V_VAULT_DIR/azure.yml (azure_projects, matched by vault key
or subscription ID, the same way select-project.yml does). The service
principal in the vault entry is always used, never a logged-in az CLI
session, so the listing sees what the launch playbook will see.

With --keypairs (the default), the SSH public
key resources in the vault entry's resource group are listed: name, key
type, SHA256 fingerprint (as ssh-keygen -l prints it), and location. These
are what launch-azure-instance.yml resolves AZURE_SSH_KEY_NAME against, the
way the AWS and OpenStack launches use a registered key pair.
--resource-group lists another group instead.
--vm-sizes lists VM sizes offered to the subscription in the vault entry's
location, excluding region-wide restrictions reported by Azure, Arm64 sizes
(migrated guests are x64), and sizes whose vCPUs do not fit in the cores
left in their family's quota or the region's total. When the quota cannot
be read, no size is left out for quota.
--public-ips lists unattached static Standard IPv4 Public IP resources in the
vault entry's resource group and location.

Output is a table by default, or JSON with --json for the launch pickers
and scripts.
"""

import argparse
import base64
import binascii
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from table_common import format_table  # noqa: E402
from vault_common import default_vault_path, read_vault  # noqa: E402

REQUIRED_KEYS = ("tenant_id", "subscription_id", "client_id",
                 "client_secret", "resource_group")

def select_vault_entry(vault, requested):
    if not Path(vault).exists():
        raise SystemExit(f"no vault at {vault}; use --vault or export credentials")
    data = read_vault(vault)
    projects = {str(key): value or {} for key, value in (
        data.get("azure_projects") or {}).items()}
    if requested:
        for key, entry in projects.items():
            if requested in {key, str(entry.get("subscription_id", ""))}:
                return key, entry
        raise SystemExit(
            f"Azure project '{requested}' matches no vault key or "
            f"subscription ID in {vault}. "
            f"Available: {', '.join(projects) or '<none>'}"
        )
    if len(projects) == 1:
        return next(iter(projects.items()))
    raise SystemExit(
        f"{vault} holds {'no' if not projects else 'several'} projects; "
        f"name one as the PROJECT argument ({', '.join(projects) or '<none>'})"
    )

def require_entry(key, entry):
    missing = [name for name in REQUIRED_KEYS
               if not str(entry.get(name, "") or "").strip()]
    if missing:
        raise SystemExit(
            f"vault entry '{key}' is missing {', '.join(missing)}")

def key_fingerprint(public_key):
    """Return (type, SHA256:...) for an OpenSSH public key line.

    The fingerprint matches `ssh-keygen -lf`, so a listed key can be compared
    with a local .pub file. A key that does not parse gives empty strings.
    """
    parts = str(public_key or "").split()
    if len(parts) < 2:
        return "", ""
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except (binascii.Error, ValueError):
        return parts[0], ""
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode()
    return parts[0], "SHA256:" + digest.rstrip("=")

def gather_keypairs(client, resource_group):
    pairs = []
    for key in client.ssh_public_keys.list_by_resource_group(resource_group):
        key_type, fingerprint = key_fingerprint(key.public_key)
        pairs.append({
            "name": key.name or "",
            "type": key_type,
            "fingerprint": fingerprint,
            "location": key.location or "",
            "id": key.id or "",
        })
    pairs.sort(key=lambda pair: pair["name"])
    return pairs

def print_keypairs_table(pairs, resource_group):
    print(f"SSH public keys (resource group {resource_group}): {len(pairs)}")
    if pairs:
        print("\n".join(format_table(
            pairs, ["name", "type", "fingerprint", "location"])))

def free_cores(client, location):
    """Return ({family: free cores}, regional free cores) for the location.

    Keys are casefolded quota names such as "standardbsv2family". Azure
    counts a VM's cores against its family and against the region total
    ("cores") until the VM is deallocated or deleted.
    Returns (None, None) when the usage cannot be read, for example when
    the service principal lacks Microsoft.Compute/locations/usages/read.
    """
    from azure.core.exceptions import AzureError
    families, regional = {}, None
    try:
        for usage in client.usage.list(location):
            name = str(getattr(usage.name, "value", "") or "").casefold()
            if not name or usage.limit is None:
                continue
            left = int(usage.limit) - int(usage.current_value or 0)
            if name == "cores":
                regional = left
            elif name.endswith("family"):
                families[name] = left
    except AzureError as error:
        print(f"azure-project-facts: VM sizes are not checked against quota: {error}",
              file=sys.stderr)
        return None, None
    return families, regional

def size_vcpus(capabilities):
    try:
        return int(capabilities.get("vCPUs") or 0)
    except ValueError:
        return 0

def gather_vm_sizes(client, location):
    families, regional = free_cores(client, location)
    sizes = {}
    for sku in client.resource_skus.list(filter=f"location eq '{location}'"):
        if (sku.resource_type != "virtualMachines" or not sku.name
                or location not in {region.casefold() for region in sku.locations or []}):
            continue
        restricted = False
        for restriction in sku.restrictions or []:
            # The launch playbook does not request an availability zone.
            if (restriction.type or "").casefold() != "location":
                continue
            info = restriction.restriction_info
            regions = (info.locations if info else None) or restriction.values or []
            if not regions or location in {region.casefold() for region in regions}:
                restricted = True
                break
        if restricted:
            continue
        capabilities = {cap.name: cap.value for cap in sku.capabilities or []}
        # Migrated VMware guests are x64; an Arm64 size cannot boot their disks.
        if (capabilities.get("CpuArchitectureType") or "x64").casefold() != "x64":
            continue
        # Leave out a size Azure would refuse for quota right now. A family
        # missing from the usage list is not judged.
        vcpus = size_vcpus(capabilities)
        family = str(getattr(sku, "family", "") or "").casefold()
        if families is not None and vcpus and (
                (family in families and families[family] < vcpus)
                or (regional is not None and regional < vcpus)):
            continue
        sizes[sku.name] = {
            "name": sku.name,
            "vcpus": capabilities.get("vCPUsAvailable") or capabilities.get("vCPUs", ""),
            "memory_gib": capabilities.get("MemoryGB", ""),
        }
    return sorted(sizes.values(), key=lambda size: size["name"].casefold())

def enum_value(value):
    return str(value or "").split(".")[-1]

def gather_public_ips(client, resource_group, location):
    addresses = []
    for address in client.public_ip_addresses.list(resource_group):
        if "".join(str(address.location or "").casefold().split()) != location:
            continue
        if enum_value(address.public_ip_allocation_method).casefold() != "static":
            continue
        if enum_value(address.public_ip_address_version).casefold() != "ipv4":
            continue
        if enum_value(getattr(address.sku, "name", "")).casefold() != "standard":
            continue
        zones = list(address.zones or [])
        if len(zones) == 1:
            continue
        if address.ip_configuration:
            continue
        name = str(address.name or "").strip()
        ip = str(address.ip_address or "").strip()
        if not name or not ip:
            continue
        addresses.append({
            "name": name,
            "ip_address": ip,
            "location": address.location or "",
            "sku": enum_value(address.sku.name),
            "version": enum_value(address.public_ip_address_version),
            "allocation_method": enum_value(address.public_ip_allocation_method),
            "zones": zones,
            "id": address.id or "",
        })
    addresses.sort(key=lambda item: item["name"].casefold())
    return addresses

def make_client(entry):
    try:
        from azure.identity import ClientSecretCredential
        from azure.mgmt.compute import ComputeManagementClient
    except ImportError:
        raise SystemExit(
            "azure-identity and azure-mgmt-compute are required (see README)")
    credential = ClientSecretCredential(
        str(entry["tenant_id"]), str(entry["client_id"]),
        str(entry["client_secret"]))
    return ComputeManagementClient(credential, str(entry["subscription_id"]))

def make_network_client(entry):
    try:
        from azure.identity import ClientSecretCredential
        from azure.mgmt.network import NetworkManagementClient
    except ImportError:
        raise SystemExit(
            "azure-identity and azure-mgmt-network are required (see README)")
    credential = ClientSecretCredential(
        str(entry["tenant_id"]), str(entry["client_id"]),
        str(entry["client_secret"]))
    return NetworkManagementClient(credential, str(entry["subscription_id"]))

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?",
                        help="vault key or subscription ID "
                             "(omit for a single-entry vault)")
    parser.add_argument("--vault", default=str(default_vault_path("azure.yml")))
    parser.add_argument("--keypairs", action="store_true",
                        help="list SSH public key resources (the default)")
    parser.add_argument("--vm-sizes", action="store_true",
                        help="list VM sizes in the vault entry's location")
    parser.add_argument("--public-ips", action="store_true",
                        help="list unused static Standard IPv4 Public IP resources")
    parser.add_argument("--resource-group",
                        help="override the vault entry's resource_group")
    parser.add_argument("--json", dest="as_json", action="store_true",
                        help="machine-readable output for scripting")
    args = parser.parse_args(argv)

    key, entry = select_vault_entry(args.vault, args.project)
    require_entry(key, entry)
    resource_group = (args.resource_group
                      or str(entry["resource_group"]).strip())
    location = "".join(str(entry.get("location") or "").casefold().split())
    if sum(bool(value) for value in (
            args.keypairs, args.vm_sizes, args.public_ips)) > 1:
        raise SystemExit("pick one of --keypairs/--vm-sizes/--public-ips")
    if (args.vm_sizes or args.public_ips) and not re.fullmatch(r"[a-z0-9]+", location):
        raise SystemExit(f"vault entry '{key}' needs a valid Azure location")

    from azure.core.exceptions import AzureError
    data = {"project": key, "subscription_id": str(entry["subscription_id"]),
            "resource_group": resource_group}
    if args.public_ips:
        try:
            data.update(location=location, public_ips=gather_public_ips(
                make_network_client(entry), resource_group, location))
        except AzureError as error:
            raise SystemExit(f"could not list Public IP resources: {error}")
    elif args.keypairs or not args.vm_sizes:
        try:
            data["keypairs"] = gather_keypairs(make_client(entry), resource_group)
        except AzureError as error:
            raise SystemExit(f"could not list SSH public keys: {error}")
    if args.vm_sizes:
        try:
            data.update(location=location, vm_sizes=gather_vm_sizes(make_client(entry), location))
        except AzureError as error:
            raise SystemExit(f"could not list VM sizes for {location}: {error}")

    if args.as_json:
        json.dump(data, sys.stdout, indent=2, default=str)
        print()
        return 0
    print(f"Azure project: {key}, subscription {entry['subscription_id']}")
    if "keypairs" in data:
        print_keypairs_table(data["keypairs"], resource_group)
    if args.vm_sizes:
        sizes = data["vm_sizes"]
        print(f"VM sizes ({location}): {len(sizes)}")
        if sizes:
            print("\n".join(format_table(sizes, ["name", "vcpus", "memory_gib"])))
    if args.public_ips:
        addresses = data["public_ips"]
        print(f"Available Public IPs ({location}): {len(addresses)}")
        if addresses:
            print("\n".join(format_table(
                addresses, ["ip_address", "name", "sku", "version"])))
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        raise SystemExit(f"azure-project-facts: {error}")
