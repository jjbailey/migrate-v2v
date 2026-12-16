#!/usr/bin/env python3
# bin/append-migration-catalog.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Atomically record one VM migration in the migration catalog."""

import argparse
import json
import pathlib
import re
import sys
from urllib.parse import urlparse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from catalog_common import (  # noqa: E402
    exclusive_lock,
    load_or_init_catalog,
    require_missing_fields,
    require_nonempty_string,
    validate_string_list,
    validate_timestamp,
    write_catalog,
)

COMMON_REQUIRED = {
    "vm_name", "source_vcenter", "source_datacenter", "clone_name",
    "snapshot_name", "target_platform", "artifact_type", "artifact_manifest",
    "status", "migrated_at",
}

AWS_REQUIRED = {
    "s3_bucket", "s3_key", "aws_region", "ami_id", "ami_name", "import_task_id",
}

OS_REQUIRED = {
    "openstack_image_ids", "openstack_image_names", "openstack_project",
}

GCP_REQUIRED = {
    "gcp_project", "gcp_import_location", "gcs_bucket", "gcs_prefix",
    "gcp_boot_image_name", "gcp_boot_image_selflink",
}

AZURE_REQUIRED = {
    "azure_subscription_id", "azure_resource_group", "azure_location",
    "azure_storage_account", "azure_storage_container", "azure_blob_prefix",
    "azure_boot_image_name", "azure_boot_image_id",
}

# A managed image resource ID, as azure_rm_image_info reports it.
AZURE_IMAGE_ID = re.compile(
    r"^/subscriptions/[^/]+/resourceGroups/[^/]+"
    r"/providers/Microsoft[.]Compute/images/[^/]+$",
    re.IGNORECASE,
)

# A managed snapshot resource ID, as azure_rm_snapshot_info reports it.
AZURE_SNAPSHOT_ID = re.compile(
    r"^/subscriptions/[^/]+/resourceGroups/[^/]+"
    r"/providers/Microsoft[.]Compute/snapshots/[^/]+$",
    re.IGNORECASE,
)

def migration_identity(entry):
    """Identity for an idempotent retry, including target project scope."""
    target = entry.get("target_platform")
    if target == "aws":
        scope = entry.get("aws_account_id", "")
    elif target == "openstack":
        scope = entry.get("openstack_project_id", entry.get("openstack_project", ""))
    elif target == "gcp":
        scope = entry.get("gcp_project", "")
    elif target == "azure":
        scope = entry.get("azure_subscription_id", "")
    else:
        scope = ""
    resource = entry.get("import_task_id", entry.get("clone_name"))
    return target, resource, str(scope)

def same_migration_identity(left, right):
    """Compare retry identity while using AWS project keys as account fallback.

    Some AWS rows have a vault project key but no resolved account ID. The
    project key is sufficient to recognize a retry when both rows record it.
    Rows with neither field remain unscoped and are deliberately not merged
    into a scoped row.
    """
    if left.get("target_platform") != "aws" or right.get("target_platform") != "aws":
        return migration_identity(left) == migration_identity(right)

    if (left.get("import_task_id", left.get("clone_name"))
            != right.get("import_task_id", right.get("clone_name"))):
        return False
    if str(left.get("aws_region", "")) != str(right.get("aws_region", "")):
        return False

    left_account = str(left.get("aws_account_id") or "")
    right_account = str(right.get("aws_account_id") or "")
    if left_account and right_account:
        return left_account == right_account

    left_project = str(left.get("aws_project") or "")
    right_project = str(right.get("aws_project") or "")
    if left_project and right_project:
        return left_project == right_project

    # Preserve idempotency for genuinely unscoped entries, but never use one
    # unscoped row to replace a row that names an account or project.
    return not (left_account or right_account or left_project or right_project)

def validate_disk_order(disks):
    """Disk order is boot order: index i is the i-th disk, and only 0 boots."""
    for position, disk in enumerate(disks):
        if not isinstance(disk, dict) or disk.get("index") != position:
            raise ValueError(
                f"artifact_manifest.disks[{position}] must carry index {position}")
        if bool(disk.get("boot_candidate")) != (position == 0):
            raise ValueError(
                "artifact_manifest.disks: only disk index 0 may be the boot disk")

def validate_image_order(names, disks, label):
    """Image names are <prefix>-disk-<index>; they must follow the manifest."""
    for name, disk in zip(names, disks):
        if not name.endswith(f"-disk-{disk['index']}"):
            raise ValueError(
                f"{label} {name!r} is out of manifest disk order "
                f"(expected a name ending -disk-{disk['index']})")

def validate(entry):
    require_missing_fields(entry, COMMON_REQUIRED)
    target = entry["target_platform"]
    if target == "aws":
        target_required = AWS_REQUIRED
    elif target == "openstack":
        target_required = OS_REQUIRED
    elif target == "gcp":
        target_required = GCP_REQUIRED
    elif target == "azure":
        target_required = AZURE_REQUIRED
    else:
        raise ValueError("unsupported target_platform: " + str(target))
    require_missing_fields(entry, target_required, target)

    for name in COMMON_REQUIRED - {"artifact_manifest"}:
        require_nonempty_string(entry, name)
    validate_timestamp(entry["migrated_at"], "migrated_at")

    manifest = entry["artifact_manifest"]
    if not isinstance(manifest, dict) or manifest.get("manifest_version") != 1:
        raise ValueError("artifact_manifest must be a version 1 object")
    disks = manifest.get("disks")
    if not isinstance(disks, list) or not disks:
        raise ValueError("artifact_manifest.disks must be a non-empty list")
    if manifest.get("disk_count") != len(disks):
        raise ValueError("artifact_manifest.disk_count does not match disks")

    validate_disk_order(disks)

    # Every target's required fields are strings, except the OpenStack image
    # lists checked below.
    for name in target_required:
        if name in {"openstack_image_ids", "openstack_image_names"}:
            continue
        require_nonempty_string(entry, name)

    if target == "aws":
        if entry.get("aws_account_id") is not None:
            require_nonempty_string(entry, "aws_account_id")
        if entry.get("aws_project") is not None:
            require_nonempty_string(entry, "aws_project")

    if target == "openstack":
        ids = validate_string_list(entry, "openstack_image_ids")
        names = validate_string_list(entry, "openstack_image_names")
        require_nonempty_string(entry, "openstack_project")
        project_id = entry.get("openstack_project_id")
        if project_id is not None:
            require_nonempty_string(entry, "openstack_project_id")
        region = entry.get("openstack_region")
        if region is not None and (not isinstance(region, str) or not region.strip()):
            raise ValueError(
                "openstack_region must be a non-empty string when present")
        if len(ids) != len(disks):
            raise ValueError(
                "openstack_image_ids count must match artifact disk count"
            )
        if len(names) != len(ids):
            raise ValueError(
                "openstack_image_names must match openstack_image_ids"
            )
        validate_image_order(names, disks, "openstack_image_names entry")

    if target == "gcp":
        data_names = validate_string_list(
            entry, "gcp_data_image_names", allow_empty=True
        )
        data_links = validate_string_list(
            entry, "gcp_data_image_selflinks", allow_empty=True
        )
        if len(data_links) != len(data_names):
            raise ValueError(
                "gcp_data_image_selflinks must match gcp_data_image_names"
            )
        if len(data_names) != len(disks) - 1:
            raise ValueError(
                "GCP data image count must equal artifact disk count minus one"
            )
        validate_image_order(
            [entry["gcp_boot_image_name"], *data_names], disks,
            "GCP image name")
        if not all(
            urlparse(value).scheme in {"http", "https"}
            for value in [entry["gcp_boot_image_selflink"], *data_links]
        ):
            raise ValueError(
                "GCP image selflinks must be absolute HTTP(S) URLs")

    if target == "azure":
        # Data disks are managed snapshots, which a launch can turn into
        # disks. Rows written before that recorded them as managed images
        # (azure_data_image_*); they still validate, but cannot be launched
        # with data disks.
        if "azure_data_snapshot_names" in entry or "azure_data_image_names" not in entry:
            kind, data_pattern, resource = "snapshot", AZURE_SNAPSHOT_ID, "snapshots"
        else:
            kind, data_pattern, resource = "image", AZURE_IMAGE_ID, "images"
        data_names = validate_string_list(
            entry, f"azure_data_{kind}_names", allow_empty=True
        )
        data_ids = validate_string_list(
            entry, f"azure_data_{kind}_ids", allow_empty=True
        )
        if len(data_ids) != len(data_names):
            raise ValueError(
                f"azure_data_{kind}_ids must match azure_data_{kind}_names"
            )
        if len(data_names) != len(disks) - 1:
            raise ValueError(
                f"Azure data {kind} count must equal artifact disk count minus one"
            )
        names = [entry["azure_boot_image_name"], *data_names]
        validate_image_order(names, disks, "Azure resource name")
        # A Linux boot disk is a managed image Azure provisions; a Windows one
        # is a snapshot of the specialized OS disk, which a launch attaches.
        # Rows from before azure_os_type are Linux.
        os_type = entry.get("azure_os_type", "Linux")
        if os_type not in ("Linux", "Windows"):
            raise ValueError("azure_os_type must be Linux or Windows when present")
        boot_check = ((AZURE_SNAPSHOT_ID, "snapshots") if os_type == "Windows"
                      else (AZURE_IMAGE_ID, "images"))
        checks = [(entry["azure_boot_image_id"], entry["azure_boot_image_name"],
                   *boot_check)]
        checks += [(value, name, data_pattern, resource)
                   for value, name in zip(data_ids, data_names)]
        for resource_id, name, pattern, collection in checks:
            if not pattern.match(resource_id):
                raise ValueError(
                    f"Azure ID {resource_id} must be a managed {collection[:-1]} "
                    "resource ID (/subscriptions/<id>/resourceGroups/<rg>/"
                    f"providers/Microsoft.Compute/{collection}/<name>)")
            if resource_id.rsplit("/", 1)[-1] != name:
                raise ValueError(
                    f"Azure ID {resource_id} does not name {name!r}")
        generation = entry.get("azure_hyper_v_generation")
        if generation is not None and str(generation) not in ("V1", "V2"):
            raise ValueError(
                "azure_hyper_v_generation must be V1 or V2 when present")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--entry", required=True, type=pathlib.Path)
    args = parser.parse_args()

    entry = json.loads(args.entry.read_text(encoding="utf-8"))
    if not isinstance(entry, dict):
        raise ValueError("--entry must contain a JSON object")
    validate(entry)
    path = pathlib.Path(args.catalog)
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(path):
        catalog = load_or_init_catalog(path, "migrations")
        previous = [old for old in catalog["migrations"]
                    if isinstance(old, dict) and same_migration_identity(old, entry)]
        if any(old.get("status") in ("retiring", "retired") for old in previous):
            raise ValueError("Cannot replace a migration whose image set is being deleted or retired")
        if any(old.get("image_retained") for old in previous):
            entry["image_retained"] = True

        # Unlike the DIB7 image catalog, this one accumulates rather than
        # supersedes: an import_task_id always mints a genuinely new,
        # independently usable AMI (AWS never deregisters an old one behind
        # our back), so an older record for the same vm_name is still valid
        # and worth keeping. The only thing keyed for replacement is an exact
        # rerun against the same import_task_id, which happens if this script
        # is invoked twice for one migration (e.g. a retried playbook step).
        # AWS reruns are identified by their import task. OpenStack and GCP
        # imports have no EC2 task ID, so their unique snapshot-backed clone
        # name is the run identity instead.
        catalog["migrations"] = [
            old for old in catalog["migrations"]
            if not (isinstance(old, dict) and same_migration_identity(old, entry))
        ]
        catalog["migrations"].append(entry)
        write_catalog(path, catalog, "migrations")

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise SystemExit(f"append-migration-catalog: {error}")
