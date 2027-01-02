#!/usr/bin/env python3
# web/facts.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Project-scoped launch choices from the same facts tools used by dialogs."""

import json
import os
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
_CACHE = OrderedDict()
_LOCK = threading.Lock()
_TTL = 60
# A failed lookup is remembered only briefly: long enough that one page's
# parallel lookups don't all retry a dead endpoint, short enough that
# "Update choices" works again soon after a transient cloud or credential
# error.
_NEGATIVE_TTL = 5
_CACHE_LIMIT = 256

def _cache_store(key, value, now):
    _CACHE[key] = (now, value)
    _CACHE.move_to_end(key)
    while len(_CACHE) > _CACHE_LIMIT:
        _CACHE.popitem(last=False)

def forget(cloud, project):
    """Drop every cached lookup for one project, so the next ones ask the cloud.

    "Update choices" calls this: an operator who has just reserved or released
    an address expects to see it, not the list from up to _TTL ago.
    """
    with _LOCK:
        for key in [key for key in _CACHE if key[:2] == (cloud, project)]:
            del _CACHE[key]

def query(cloud, project, *flags):
    """Run one fixed facts command. Return None on failure, never credential data."""
    key = (cloud, project, flags)
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] < (_TTL if cached[1] is not None else _NEGATIVE_TTL):
            _CACHE.move_to_end(key)
            return cached[1]
        if cached:
            del _CACHE[key]
    if not project or str(project).startswith("-"):
        return None
    protected_options = {"--subnet", "--zone", "--network", "--region"}
    if any(str(flags[index + 1]).startswith("-")
           for index, flag in enumerate(flags[:-1])
           if flag in protected_options):
        return None
    environment = {name: os.environ[name] for name in (
        "PATH", "HOME", "LANG", "LC_ALL", "DIB7_VENV_BIN", "ARTIFACT_ROOT",
        "MIGRATE_V2V_VAULT_DIR", "VAULT_PASSWORD_FILE", "ANSIBLE_LOCAL_TEMP",
        "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
        "https_proxy", "http_proxy", "no_proxy") if name in os.environ}
    command = [sys.executable, str(
        BIN / f"{cloud}-project-facts.py"), project, *flags, "--json"]
    try:
        result = subprocess.run(command, cwd=BIN.parent, env=environment, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=60, check=True)
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            with _LOCK:
                _cache_store(key, None, time.monotonic())
            return None
    except (OSError, subprocess.SubprocessError, ValueError):
        with _LOCK:
            _cache_store(key, None, time.monotonic())
        return None
    with _LOCK:
        _cache_store(key, data, time.monotonic())
    return data

def _rows(data, section, value="name", detail=(), units=None):
    units = units or {}
    rows = []
    for item in (data or {}).get(section) or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get(value) or "").strip()
        if not name:
            continue
        extra = ", ".join(
            f"{item[field]}{units.get(field, '')}" for field in detail if item.get(field))
        rows.append((name, f"{name} · {extra}" if extra else name))
    return rows

def _address_rows(data, section, value_key, ip_key, detail_keys):
    rows = []
    for item in (data or {}).get(section) or []:
        if not isinstance(item, dict):
            continue
        value = str(item.get(value_key) or "").strip()
        address = str(item.get(ip_key) or "").strip()
        if not value or not address:
            continue
        detail = ", ".join(str(item[field]) for field in detail_keys if item.get(field))
        rows.append((value, f"{address} · {detail}" if detail else address))
    return rows

def choices(cloud, project, current):
    """Return (field options, field defaults, sections that could not load)."""
    options, defaults, unavailable = {}, {}, []
    if cloud == "aws":
        combined = query(cloud, project, "--subnets", "--keypairs")
        if combined is not None:
            subnets = combined
            keys = combined
        else:
            with ThreadPoolExecutor(max_workers=2) as pool:
                subnets_future = pool.submit(query, cloud, project, "--subnets")
                keys_future = pool.submit(query, cloud, project, "--keypairs")
                subnets = subnets_future.result()
                keys = keys_future.result()
        available = {str(row.get("id")) for row in (subnets or {}).get("subnets") or []
                     if row.get("state", "available") in ("", "available")}
        options["AWS_SUBNET_ID"] = [(sid, label) for sid, label in
                                    _rows(subnets, "subnets", "id",
                                          ("name", "cidr", "az", "vpc_id"))
                                    if sid in available]
        options["AWS_KEY_NAME"] = _rows(
            keys, "keypairs", detail=("type", "fingerprint"))
        options["AWS_INSTANCE_TYPE"] = [(name, name) for name in (
            "t3.micro", "t3.small", "t3.medium", "t3.large", "t3.xlarge", "t3a.medium",
            "t3a.large", "m5.large", "m5.xlarge", "m5.2xlarge", "m6i.large", "m6i.xlarge",
            "c5.large", "c5.xlarge", "c6i.large", "r5.large", "r5.xlarge")]
        subnet = current.get("AWS_SUBNET_ID") or (
            options["AWS_SUBNET_ID"][0][0] if options["AWS_SUBNET_ID"] else "")
        if subnet:
            defaults["AWS_SUBNET_ID"] = subnet
            subnet_facts = query(
                cloud, project, "--security-groups", "--elastic-ips", "--subnet", subnet)
            if subnet_facts is not None:
                groups = subnet_facts
                eips = subnet_facts
            else:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    groups_future = pool.submit(
                        query, cloud, project, "--subnet", subnet)
                    eips_future = pool.submit(
                        query, cloud, project, "--elastic-ips", "--subnet", subnet)
                    groups = groups_future.result()
                    eips = eips_future.result()
            options["AWS_SECURITY_GROUPS_JSON"] = _rows(
                groups, "security_groups", "id", ("name", "rules", "vpc_id"))
            if groups is None:
                unavailable.append("security groups")
        else:
            eips = None
        options["AWS_ELASTIC_IP_ALLOCATION_ID"] = _address_rows(
            eips, "elastic_ips", "allocation_id", "public_ip",
            ("name", "network_border_group"))
        if subnets is None:
            unavailable.append("subnets")
        if keys is None:
            unavailable.append("key pairs")
        if eips is None:
            unavailable.append("Elastic IPs")
    elif cloud == "azure":
        combined = query(cloud, project, "--keypairs", "--vm-sizes", "--public-ips")
        if combined is not None:
            keys = combined
            sizes = combined
            public_ips = combined
        else:
            with ThreadPoolExecutor(max_workers=3) as pool:
                keys_future = pool.submit(query, cloud, project, "--keypairs")
                sizes_future = pool.submit(query, cloud, project, "--vm-sizes")
                public_ips_future = pool.submit(query, cloud, project, "--public-ips")
                keys = keys_future.result()
                sizes = sizes_future.result()
                public_ips = public_ips_future.result()
        options["AZURE_SSH_KEY_NAME"] = _rows(
            keys, "keypairs", detail=("type", "fingerprint"))
        options["AZURE_VM_SIZE"] = _rows(sizes, "vm_sizes", detail=("vcpus", "memory_gib"),
                                         units={"vcpus": " vCPU", "memory_gib": " GiB"})
        options["AZURE_PUBLIC_IP_NAME"] = _address_rows(
            public_ips, "public_ips", "name", "ip_address",
            ("name", "sku", "version"))
        if options["AZURE_VM_SIZE"]:
            defaults["AZURE_VM_SIZE"] = ""
        else:
            unavailable.append("VM sizes")
        if keys is None:
            unavailable.append("SSH keys")
        if public_ips is None:
            unavailable.append("static Public IPs")
    elif cloud == "gcp":
        global_facts = query(cloud, project, "--zones", "--networks")
        if global_facts is not None:
            zones = global_facts
            networks = global_facts
        else:
            with ThreadPoolExecutor(max_workers=2) as pool:
                zones_future = pool.submit(query, cloud, project, "--zones")
                networks_future = pool.submit(query, cloud, project, "--networks")
                zones = zones_future.result()
                networks = networks_future.result()
        options["GCP_ZONE"] = _rows(zones, "zones", detail=("region",))
        options["GCP_NETWORK"] = _rows(
            networks, "networks", detail=("mode", "routing"))
        known_zones = {name for name, _ in options["GCP_ZONE"]}
        known_networks = {name for name, _ in options["GCP_NETWORK"]}
        zone = current.get("GCP_ZONE") or ("us-central1-a" if "us-central1-a" in known_zones
                                           else options["GCP_ZONE"][0][0] if known_zones else "us-central1-a")
        network = current.get("GCP_NETWORK") or ("default" if "default" in known_networks
                                                 else options["GCP_NETWORK"][0][0] if known_networks else "default")
        defaults.update(GCP_ZONE=zone, GCP_NETWORK=network)
        scoped_facts = query(
            cloud, project, "--machine-types", "--subnetworks", "--addresses",
            "--zone", zone, "--network", network)
        if scoped_facts is not None:
            types = scoped_facts
            subnets = scoped_facts
            addresses = scoped_facts
        else:
            with ThreadPoolExecutor(max_workers=3) as pool:
                types_future = pool.submit(
                    query, cloud, project, "--machine-types", "--zone", zone)
                subnets_future = pool.submit(
                    query, cloud, project, "--subnetworks", "--zone", zone, "--network", network)
                addresses_future = pool.submit(
                    query, cloud, project, "--addresses", "--zone", zone)
                types = types_future.result()
                subnets = subnets_future.result()
                addresses = addresses_future.result()
        options["GCP_MACHINE_TYPE"] = _rows(
            types, "machine_types", detail=("vcpus", "memory_mb"))
        options["GCP_SUBNETWORK"] = _rows(
            subnets, "subnetworks", detail=("cidr", "network"))
        options["GCP_STATIC_ADDRESS"] = _address_rows(
            addresses, "addresses", "name", "address",
            ("name", "network_tier", "description"))
        if options["GCP_SUBNETWORK"] and "GCP_SUBNETWORK" not in current:
            defaults["GCP_SUBNETWORK"] = options["GCP_SUBNETWORK"][0][0]
        for title, data in (("zones", zones), ("networks", networks), ("machine types", types),
                            ("subnetworks", subnets), ("static external IPs", addresses)):
            if data is None:
                unavailable.append(title)
    else:
        data = query(cloud, project, "--flavors",
                     "--security-groups", "--networks", "--keypairs")
        options["OS_FLAVOR"] = _rows(data, "flavors", detail=(
            "vcpus", "ram_mb", "disk_gb", "fits"))
        options["OS_NETWORK"] = _rows(
            data, "networks", detail=("access", "status", "subnets"))
        options["OS_KEY_NAME"] = _rows(
            data, "keypairs", detail=("type", "fingerprint"))
        options["OS_SECURITY_GROUPS_JSON"] = _rows(
            data, "security_groups", detail=("access", "rules"))
        options["OS_SECURITY_GROUP_IDS_JSON"] = _rows(
            data, "security_groups", "id", ("name", "access"))
        if data is None:
            unavailable.append(
                "flavors, networks, key pairs and security groups")
    return options, defaults, unavailable
