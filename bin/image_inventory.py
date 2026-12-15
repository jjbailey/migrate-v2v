#!/usr/bin/env python3
# bin/image_inventory.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Catalog state for managing complete migration image sets."""

import fcntl
import hashlib
import json
import re
from urllib.parse import urlsplit

from catalog_common import (exclusive_lock, load_catalog, now_utc, open_lock_file,
                            read_optional_snapshot, validate_string_list, write_catalog)
from migration_run import hold_lock_until_controller_exits

STATUSES = {"completed", "retiring", "retired"}
LIFECYCLE_FIELDS = {"status", "image_retained", "image_retired_at", "image_delete_plan"}
SCOPE_FIELDS = {
    # AMI IDs are unique within a region, including legacy rows with no account.
    "aws": ("aws_region",),
    "azure": (),
    "gcp": ("gcp_project",),
    "openstack": (),
}
RESOURCE_FIELDS = {
    "aws": ("ami_id",),
    "azure": ("azure_boot_image_id", "azure_data_snapshot_ids", "azure_data_image_ids"),
    "gcp": ("gcp_boot_image_name", "gcp_data_image_names"),
    "openstack": ("openstack_image_ids",),
}

def image_key(entry):
    identity = {name: value for name, value in entry.items() if name not in LIFECYCLE_FIELDS}
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()

def inventory(path):
    return {image_key(row): row for row in read_optional_snapshot(path, "migrations")["migrations"]
            if isinstance(row, dict) and row.get("target_platform") in SCOPE_FIELDS
            and row.get("status") in STATUSES}

def find_entry(catalog, key):
    matches = [row for row in catalog["migrations"] if isinstance(row, dict) and image_key(row) == key]
    if len(matches) != 1:
        raise ValueError("The catalog entry changed or is ambiguous. Reload the inventory.")
    return matches[0]

def required(entry, field, pattern):
    value = entry.get(field)
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"The catalog has no usable {field} for deletion.")
    return value

def image_resources(entry):
    """Validate the entire set and return its identifiers in disk order."""
    cloud = entry["target_platform"]
    if cloud == "aws":
        if entry.get("aws_account_id"):
            required(entry, "aws_account_id", r"\d{12}")
        else:
            required(entry, "aws_project", r"\S(?:.*\S)?")
        required(entry, "aws_region", r"[a-z0-9-]+")
        return [required(entry, "ami_id", r"ami-[0-9a-f]+")]
    if cloud == "azure":
        subscription = required(entry, "azure_subscription_id", r"[A-Za-z0-9-]+")
        group = required(entry, "azure_resource_group", r"[\w.()-]+")
        required(entry, "azure_location", r"[A-Za-z0-9 ]+")
        # A Windows row's boot resource is a snapshot (see append-migration-catalog.py).
        boot_kind = "snapshots" if entry.get("azure_os_type") == "Windows" else "images"
        boot = required(entry, "azure_boot_image_id", rf"(?i:.+/{boot_kind}/[^/]+)")
        ids = [boot]
        for field in ("azure_data_snapshot_ids", "azure_data_image_ids"):
            if field in entry:
                ids.extend(validate_string_list(entry, field, allow_empty=True))
        scope = re.escape(f"/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.Compute/")
        if any(not re.fullmatch(scope + r"(images|snapshots)/[\w.-]+", ident, re.I) for ident in ids):
            raise ValueError("An Azure resource ID is outside the recorded subscription or resource group.")
        return ids
    if cloud == "gcp":
        project = required(entry, "gcp_project", r"[a-z0-9-]+")
        names = [required(entry, "gcp_boot_image_name", r"[a-z][a-z0-9-]{0,62}")]
        names.extend(validate_string_list(entry, "gcp_data_image_names", allow_empty=True))
        links = [required(entry, "gcp_boot_image_selflink", r".+")]
        links.extend(validate_string_list(entry, "gcp_data_image_selflinks", allow_empty=True))
        if len(links) != len(names) or len(set(names)) != len(names):
            raise ValueError("The GCP image names and self-links do not identify a unique disk set.")
        for name, link in zip(names, links):
            parsed = urlsplit(link)
            if (not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", name)
                    or parsed.scheme != "https" or parsed.netloc not in {"www.googleapis.com", "compute.googleapis.com"}
                    or parsed.path != f"/compute/v1/projects/{project}/global/images/{name}"
                    or parsed.query or parsed.fragment):
                raise ValueError("A GCP image self-link is outside the recorded project or does not match its name.")
        return names
    if cloud == "openstack":
        ids = validate_string_list(entry, "openstack_image_ids")
        if any(not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", ident, re.I) for ident in ids):
            raise ValueError("An OpenStack image ID is invalid.")
        if not entry.get("openstack_project_id") and not entry.get("openstack_project"):
            raise ValueError("The catalog has no OpenStack project for deletion.")
        return ids
    raise ValueError("This provider cannot be managed.")

def set_retained(path, key, retain):
    with exclusive_lock(path):
        catalog = load_catalog(path, "migrations")
        entry = find_entry(catalog, key)
        if entry["status"] != "completed":
            raise ValueError("Retention can only be changed while the image set is available.")
        entry["image_retained"] = retain
        write_catalog(path, catalog, "migrations")

def check_deletable(entry):
    if entry.get("status") not in ("completed", "retiring") or entry.get("image_retained"):
        raise ValueError("Only available, unretained image sets can be deleted or retried.")
    resources = image_resources(entry)
    manifest = entry.get("artifact_manifest")
    if isinstance(manifest, dict) and entry["target_platform"] != "aws":
        count = manifest.get("disk_count")
        if isinstance(count, int) and count != len(resources):
            raise ValueError("The catalog does not identify every disk in the image set.")
    if len({item.casefold() for item in resources}) != len(resources):
        raise ValueError("The catalog contains duplicate resource identifiers in this image set.")
    return resources

def check_other_references(catalog, entry, resources):
    cloud = entry["target_platform"]
    fields = SCOPE_FIELDS[cloud]
    scope = tuple(str(entry.get(f) or "").casefold() for f in fields)
    selected = {item.casefold() for item in resources}
    for other in catalog["migrations"]:
        if (other is entry or not isinstance(other, dict) or other.get("target_platform") != cloud
                or other.get("status") not in ("completed", "retiring")):
            continue
        if tuple(str(other.get(f) or "").casefold() for f in fields) != scope:
            continue
        for field in RESOURCE_FIELDS[cloud]:
            value = other.get(field)
            references = value if isinstance(value, list) else [value]
            if selected.intersection(item.casefold() for item in references if isinstance(item, str)):
                raise ValueError("Another catalog entry references one of these images.")

def deletion_lock_path(path):
    return path.with_name(path.name + ".image-deletions")

def guard_launch(path, controller_pid):
    target = deletion_lock_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open_lock_file(target.with_name(target.name + ".lock")) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("An image deletion is in progress. Retry the launch once it finishes.") from error
        hold_lock_until_controller_exits(lock.fileno(), controller_pid)

def delete_image_set(path, key, provider_for):
    # Serialize deletion jobs across controller processes, without holding the
    # catalog lock while calling cloud APIs.
    with exclusive_lock(deletion_lock_path(path)):
        with exclusive_lock(path):
            catalog = load_catalog(path, "migrations")
            entry = find_entry(catalog, key)
            resources = check_deletable(entry)
            check_other_references(catalog, entry, resources)
        provider = provider_for(entry, resources)
        plan = entry.get("image_delete_plan")
        if plan is None:
            plan = provider.prepare()
        with exclusive_lock(path):
            catalog = load_catalog(path, "migrations")
            entry = find_entry(catalog, key)
            check_deletable(entry)
            check_other_references(catalog, entry, resources)
            entry.update(status="retiring", image_delete_plan=plan)
            write_catalog(path, catalog, "migrations")

        provider.delete(plan)

        with exclusive_lock(path):
            catalog = load_catalog(path, "migrations")
            entry = find_entry(catalog, key)
            entry.update(status="retired", image_retired_at=now_utc())
            entry.pop("image_delete_plan", None)
            write_catalog(path, catalog, "migrations")
