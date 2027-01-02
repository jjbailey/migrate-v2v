#!/usr/bin/env python3
# bin/aws-project-facts.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""List EC2 launch resources one AWS account can use.

Credentials come from $MIGRATE_V2V_VAULT_DIR/aws.yml (aws_projects, matched by vault key,
account ID, or profile, the same way select-project.yml does), or from the
standard boto3 chain (env vars, ~/.aws, instance profile). The region comes
from the vault entry unless --region overrides it.

When --subnet is given, the subnet's VPC is looked up first and the
security-group listing is filtered to that VPC, since a launch's groups
must live in the same VPC as its subnet. When the subnet cannot be
described, the listing falls back to all VPCs rather than failing, and
vpc_id keeps rows distinguishable.

With --subnets, subnets are listed instead (id, Name tag, CIDR, AZ, VPC,
free IPs), for the dialog's subnet picker. With --keypairs, EC2 keypairs
are listed instead, for the dialog's key picker. With --elastic-ips,
unassociated VPC Elastic IP addresses are listed for launch-time association.
Combining --elastic-ips with --subnet limits the addresses to the subnet's
network border group.

Output is a table by default, or JSON with --json for scripting
(launch-aws-dialog.sh uses this for its subnet, keypair, and multi-select
security-group pickers).
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from table_common import format_table  # noqa: E402
from vault_common import default_vault_path, read_vault, select_vault_project  # noqa: E402

# Exported variables that select AWS credentials on purpose; boto3 reads them.
AWS_ENVIRONMENT = ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_WEB_IDENTITY_TOKEN_FILE")

def _aws_legacy_match(data, projects, requested):
    if not projects and data.get("aws_region"):
        account = str(data.get("aws_account_id", "") or data.get("account_id", ""))
        if requested in {account, "legacy"} or not account:
            return "legacy", data
    return None

def select_vault_entry(vault, requested):
    return select_vault_project(
        vault, requested, "aws_projects", "AWS project",
        ("aws_account_id", "account_id", "aws_profile", "profile"),
        legacy_match=_aws_legacy_match,
        legacy_default=lambda data: ("legacy", data) if data.get("aws_region") else None,
        reader=read_vault,
        exists=lambda path: Path(path).exists(),
    )

def make_session(entry, profile_override=None):
    """An explicit profile, then the entry's keys, then its profile.

    Keys before the entry's profile matches vars/aws-common.yml, which uses
    a vault profile only when the entry has no keys, so the dialog lists what
    the playbook will be able to use.
    """
    import boto3

    if profile_override:
        return boto3.Session(profile_name=profile_override)
    key_id = str(entry.get("aws_access_key_id", "") or "").strip()
    secret = str(entry.get("aws_secret_access_key", "") or "").strip()
    token = str(entry.get("aws_session_token", "") or "").strip()
    if key_id and secret:
        kwargs = {"aws_access_key_id": key_id,
                  "aws_secret_access_key": secret}
        if token:
            kwargs["aws_session_token"] = token
        return boto3.Session(**kwargs)
    profile = str(entry.get("aws_profile", "") or entry.get("profile", "") or "").strip()
    if profile:
        return boto3.Session(profile_name=profile)
    return boto3.Session()

def gather_security_groups(client, vpc_id=None):
    paginator = client.get_paginator("describe_security_groups")
    if vpc_id:
        pages = paginator.paginate(
            Filters=[{"Name": "vpc-id", "Values": [vpc_id]}])
    else:
        pages = paginator.paginate()
    groups = []
    for page in pages:
        for group in page.get("SecurityGroups", []):
            ingress = len(group.get("IpPermissions", []))
            egress = len(group.get("IpPermissionsEgress", []))
            groups.append({
                "id": group.get("GroupId", ""),
                "name": group.get("GroupName", ""),
                "description": group.get("Description", ""),
                "vpc_id": group.get("VpcId", ""),
                "rules": f"{ingress} in/{egress} out",
            })
    groups.sort(key=lambda group: (
        group["name"] != "default", group["name"], group["id"]))
    return groups

def gather_subnets(client):
    paginator = client.get_paginator("describe_subnets")
    subnets = []
    for page in paginator.paginate():
        for subnet in page.get("Subnets", []):
            name = ""
            for tag in subnet.get("Tags", []) or []:
                if tag.get("Key") == "Name":
                    name = str(tag.get("Value") or "")
                    break
            subnets.append({
                "id": subnet.get("SubnetId", ""),
                "name": name,
                "cidr": subnet.get("CidrBlock", ""),
                "az": subnet.get("AvailabilityZone", ""),
                "vpc_id": subnet.get("VpcId", ""),
                "available_ips": subnet.get("AvailableIpAddressCount", 0),
                "default": bool(subnet.get("DefaultForAz", False)),
                "state": subnet.get("State", ""),
            })
    subnets.sort(key=lambda item: (
        item["name"] or "~", item["cidr"], item["id"]))
    return subnets

def gather_keypairs(client):
    # describe_key_pairs has no paginator model in botocore, unlike
    # describe_subnets / describe_security_groups, and the result is a
    # small list, so one call is enough.
    page = client.describe_key_pairs()
    pairs = []
    for pair in page.get("KeyPairs", []):
        pairs.append({
            "name": pair.get("KeyName", ""),
            "type": pair.get("KeyType", ""),
            "fingerprint": pair.get("KeyFingerprint", ""),
        })
    pairs.sort(key=lambda pair: pair["name"])
    return pairs

def subnet_network_border_group(client, subnet_id):
    subnets = client.describe_subnets(SubnetIds=[subnet_id]).get("Subnets", [])
    if len(subnets) != 1 or not subnets[0].get("AvailabilityZone"):
        raise ValueError(f"subnet {subnet_id} did not resolve to one Availability Zone")
    zone = subnets[0]["AvailabilityZone"]
    zones = client.describe_availability_zones(
        ZoneNames=[zone]).get("AvailabilityZones", [])
    if len(zones) != 1 or not zones[0].get("NetworkBorderGroup"):
        raise ValueError(
            f"Availability Zone {zone} did not resolve to one network border group")
    return str(zones[0]["NetworkBorderGroup"])

def gather_elastic_ips(client, network_border_group=None):
    addresses = []
    for address in client.describe_addresses().get("Addresses", []):
        if not address.get("AllocationId") or any(address.get(field) for field in (
                "AssociationId", "InstanceId", "NetworkInterfaceId")):
            continue
        if (network_border_group
                and address.get("NetworkBorderGroup") != network_border_group):
            continue
        tags = {str(tag.get("Key") or ""): str(tag.get("Value") or "")
                for tag in address.get("Tags", []) if tag.get("Key")}
        addresses.append({
            "allocation_id": address.get("AllocationId", ""),
            "public_ip": address.get("PublicIp", ""),
            "name": tags.get("Name", ""),
            "network_border_group": address.get("NetworkBorderGroup", ""),
            "tags": tags,
        })
    addresses.sort(key=lambda item: (
        item["name"] or "~", item["public_ip"], item["allocation_id"]))
    return addresses

def print_table(groups, vpc_id=None):
    scope = f" (VPC {vpc_id})" if vpc_id else ""
    print(f"Security groups{scope}: {len(groups)}")
    if not groups:
        return
    widths = {"id": 2, "name": 4, "vpc": 3, "rules": 5}
    for group in groups:
        widths["id"] = max(widths["id"], len(group["id"]))
        widths["name"] = max(widths["name"], len(group["name"]))
        widths["vpc"] = max(widths["vpc"], len(group["vpc_id"]))
        widths["rules"] = max(widths["rules"], len(group["rules"]))
    print(f"  {'ID':<{widths['id']}}  {'NAME':<{widths['name']}}  "
          f"{'VPC':<{widths['vpc']}}  {'RULES':<{widths['rules']}}  "
          "DESCRIPTION")
    for group in groups:
        print(f"  {group['id']:<{widths['id']}}  "
              f"{group['name']:<{widths['name']}}  "
              f"{group['vpc_id']:<{widths['vpc']}}  "
              f"{group['rules']:<{widths['rules']}}  "
              f"{group['description']}")

def print_subnets_table(subnets):
    print(f"Subnets: {len(subnets)}")
    if not subnets:
        return
    widths = {"id": 2, "name": 4, "cidr": 4, "az": 2, "vpc": 3}
    for item in subnets:
        widths["id"] = max(widths["id"], len(item["id"]))
        widths["name"] = max(widths["name"], len(item["name"] or "-"))
        widths["cidr"] = max(widths["cidr"], len(item["cidr"]))
        widths["az"] = max(widths["az"], len(item["az"]))
        widths["vpc"] = max(widths["vpc"], len(item["vpc_id"]))
    print(f"  {'ID':<{widths['id']}}  {'NAME':<{widths['name']}}  "
          f"{'CIDR':<{widths['cidr']}}  {'AZ':<{widths['az']}}  "
          f"{'VPC':<{widths['vpc']}}  FREE  DEFAULT STATE")
    for item in subnets:
        name = item["name"] or "-"
        print(f"  {item['id']:<{widths['id']}}  "
              f"{name:<{widths['name']}}  "
              f"{item['cidr']:<{widths['cidr']}}  "
              f"{item['az']:<{widths['az']}}  "
              f"{item['vpc_id']:<{widths['vpc']}}  "
              f"{item['available_ips']:>4}  "
              f"{'yes' if item['default'] else 'no':<7} "
              f"{item['state']}")

def print_keypairs_table(pairs):
    print(f"Keypairs: {len(pairs)}")
    if pairs:
        print("\n".join(format_table(pairs, ["name", "type", "fingerprint"])))

def print_elastic_ips_table(addresses):
    print(f"Available Elastic IPs: {len(addresses)}")
    if addresses:
        print("\n".join(format_table(addresses, [
            "public_ip", "allocation_id", "name", "network_border_group"])))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?",
                        help="vault key, account ID, or profile "
                             "(omit for a single-entry vault)")
    parser.add_argument("--vault", default=str(default_vault_path("aws.yml")))
    parser.add_argument("--subnet",
                        help="filter groups to this subnet's VPC (e.g. subnet-abc)")
    parser.add_argument("--security-groups", dest="list_security_groups",
                        action="store_true",
                        help="list security groups (default when no section flag is given)")
    parser.add_argument("--subnets", dest="list_subnets", action="store_true",
                        help="list subnets (combine with other section flags for more)")
    parser.add_argument("--keypairs", dest="list_keypairs", action="store_true",
                        help="list keypairs (combine with other section flags for more)")
    parser.add_argument("--elastic-ips", dest="list_elastic_ips", action="store_true",
                        help="list unassociated VPC Elastic IPs (combine with other section flags for more)")
    parser.add_argument("--region",
                        help="override the vault entry's aws_region")
    parser.add_argument("--profile", help="boto3 profile override")
    parser.add_argument("--json", dest="as_json", action="store_true",
                        help="machine-readable output for scripting")
    args = parser.parse_args()

    # --profile or exported AWS_* credentials decide on their own unless a
    # PROJECT was named, so the vault (and its password) is not touched.
    exported = [name for name in AWS_ENVIRONMENT
                if os.environ.get(name, "").strip()]
    if not args.project and (args.profile or exported):
        key, entry = "<environment>", {}
    else:
        key, entry = select_vault_entry(args.vault, args.project)
    entry = entry or {}
    region = (args.region
              or str(entry.get("aws_region", "") or "").strip()
              or os.environ.get("AWS_REGION", "")
              or os.environ.get("AWS_DEFAULT_REGION", ""))
    if not region:
        raise SystemExit(
            f"no region: vault entry '{key}' has no aws_region and --region "
            "was not given")

    try:
        import botocore.exceptions
    except ImportError:
        raise SystemExit("boto3/botocore is required (see README)")

    session = make_session(entry, args.profile)
    client = session.client("ec2", region_name=region)

    any_section = any((args.list_subnets, args.list_keypairs,
                       args.list_elastic_ips, args.list_security_groups))
    want_security_groups = args.list_security_groups or not any_section

    payload = {"project": key, "region": region}
    subnet_info = None
    if args.subnet and (want_security_groups or args.list_elastic_ips):
        try:
            described = client.describe_subnets(
                SubnetIds=[args.subnet]).get("Subnets", [])
            if len(described) == 1:
                subnet_info = described[0]
        except botocore.exceptions.ClientError:
            subnet_info = None

    if args.list_subnets:
        try:
            payload["subnets"] = gather_subnets(client)
        except (botocore.exceptions.ClientError,
                botocore.exceptions.BotoCoreError) as error:
            raise SystemExit(f"could not list subnets: {error}")

    if args.list_keypairs:
        try:
            payload["keypairs"] = gather_keypairs(client)
        except (botocore.exceptions.ClientError,
                botocore.exceptions.BotoCoreError) as error:
            raise SystemExit(f"could not list keypairs: {error}")

    if args.list_elastic_ips:
        try:
            if args.subnet:
                if subnet_info and subnet_info.get("AvailabilityZone"):
                    zone = subnet_info["AvailabilityZone"]
                    zones = client.describe_availability_zones(
                        ZoneNames=[zone]).get("AvailabilityZones", [])
                    if len(zones) != 1 or not zones[0].get("NetworkBorderGroup"):
                        raise ValueError(
                            f"Availability Zone {zone} did not resolve to one network border group")
                    network_border_group = str(zones[0]["NetworkBorderGroup"])
                else:
                    network_border_group = subnet_network_border_group(client, args.subnet)
            else:
                network_border_group = None
            payload["network_border_group"] = network_border_group
            payload["elastic_ips"] = gather_elastic_ips(client, network_border_group)
        except (botocore.exceptions.ClientError,
                botocore.exceptions.BotoCoreError, ValueError) as error:
            raise SystemExit(f"could not list Elastic IPs: {error}")

    vpc_id = ""
    if want_security_groups:
        vpc_id = subnet_info.get("VpcId", "") if subnet_info else ""
        try:
            groups = gather_security_groups(client, vpc_id or None)
        except (botocore.exceptions.ClientError,
                botocore.exceptions.BotoCoreError) as error:
            raise SystemExit(f"could not list security groups: {error}")
        payload.update(vpc_id=vpc_id, subnet=args.subnet or "",
                       security_groups=groups)

    if args.as_json:
        json.dump(payload, sys.stdout, indent=2, default=str)
        print()
        return 0

    print(f"AWS project: {key}, region {region}")
    if "subnets" in payload:
        print_subnets_table(payload["subnets"])
    if "keypairs" in payload:
        print_keypairs_table(payload["keypairs"])
    if "elastic_ips" in payload:
        print_elastic_ips_table(payload["elastic_ips"])
    if "security_groups" in payload:
        print_table(payload["security_groups"], vpc_id)
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        raise SystemExit(f"aws-project-facts: {error}")

