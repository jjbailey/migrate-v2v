#!/usr/bin/env python3
# bin/remove-catalog-entry.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Preview and remove individual migration or launch records from the local catalog."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from catalog_common import (CATALOG_FILES, PROJECT_FIELDS, REGION_FIELD, catalog_record_key,
                            catalog_record_images_may_exist, default_catalog_path,
                            read_optional_snapshot, read_snapshot, remove_catalog_record)
MIGRATION_FIELDS = {
    "aws": ("ami_id", "import_task_id"),
    "azure": ("azure_boot_image_id",),
    "gcp": ("gcp_boot_image_name",),
    "openstack": ("openstack_image_ids",),
}
LAUNCH_FIELDS = {
    "aws": ("instance_id",),
    "azure": ("azure_vm_name", "azure_resource_group"),
    "gcp": ("gcp_instance_name",),
    "openstack": ("openstack_server_id",),
}

def matching_rows(rows, args, kind):
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("catalog entries must be JSON objects")
        if args.name is not None:
            names = [row.get("vm_name")]
            if kind == "launch":
                fields = LAUNCH_FIELDS.get(row.get("target_platform"), ())
                if fields:
                    names.append(row.get(fields[0]))
            if args.name not in names:
                continue
        if args.status is not None and str(row.get("status", "")).casefold() != args.status.casefold():
            continue
        key = catalog_record_key(row)
        if args.remove is None or args.remove == key:
            yield row, key

def print_record(row, key, kind):
    provider = row.get("target_platform")
    timestamp = "migrated_at" if kind == "migration" else "launched_at"
    fields = ("vm_name", "target_platform", "status", timestamp)
    fields += PROJECT_FIELDS.get(provider, ())
    if kind == "migration":
        fields += ("clone_name", "source_vcenter", *MIGRATION_FIELDS.get(provider, ()))
    else:
        fields += LAUNCH_FIELDS.get(provider, ())
    region = "gcp_zone" if kind == "launch" and provider == "gcp" else REGION_FIELD.get(provider)
    if region:
        fields += (region,)
    print(key)
    print("  " + "  ".join(f"{field}={row[field]!r}" for field in fields if row.get(field)))

def preview(args):
    kinds = (args.kind,) if args.kind is not None else CATALOG_FILES
    read = read_snapshot if args.kind is not None else read_optional_snapshot
    for kind in kinds:
        filename, list_key = CATALOG_FILES[kind]
        path = args.catalog or default_catalog_path(filename)
        catalog = read(path, list_key)
        matches = list(matching_rows(catalog[list_key], args, kind))
        print(f"{kind.capitalize()} catalog: {path}")
        for row, key in matches:
            print_record(row, key, kind)
        if not matches:
            print("No matching catalog entries.")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", nargs="?", choices=CATALOG_FILES,
                        help="catalog type; omit to preview both")
    parser.add_argument("--catalog", type=Path,
                        help="override the selected runtime catalog file")
    parser.add_argument("--name", help="match the source VM name or the recorded launch name or ID")
    parser.add_argument("--status", help="match the recorded status, ignoring case")
    parser.add_argument("--remove", metavar="KEY",
                        help="remove the exact record identified by a key from the preview")
    parser.add_argument("--force", action="store_true",
                        help="remove a completed migration record whose cloud images may still exist")
    args = parser.parse_args()

    if args.kind is None:
        if args.remove is not None:
            parser.error("--remove requires a catalog type (migration or launch)")
        if args.catalog is not None:
            parser.error("--catalog requires a catalog type (migration or launch)")
    if args.force and args.remove is None:
        parser.error("--force applies only with --remove")
    if args.remove is None:
        preview(args)
        return

    filename, list_key = CATALOG_FILES[args.kind]
    path = args.catalog or default_catalog_path(filename)
    if args.name is not None or args.status is not None:
        catalog = read_snapshot(path, list_key)
        # matching_rows already keeps only rows whose key is args.remove.
        if not any(True for _ in matching_rows(catalog[list_key], args, args.kind)):
            raise ValueError("--name/--status exclude that key, or it matches no record; "
                             "preview the catalog again")

    def check(entry):
        if catalog_record_images_may_exist(entry, list_key) and not args.force:
            raise ValueError(
                "this migration is completed, so its cloud images may still exist and would "
                "drop out of the image inventory; delete them there first, or pass --force "
                "if they are already gone")

    row = remove_catalog_record(path, list_key, args.remove, check)

    print(f"Removed one {args.kind} record from {path}")
    print_record(row, args.remove, args.kind)

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f"remove-catalog-entry: {error}")
