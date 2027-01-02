#!/usr/bin/env python3
# bin/lookup_migration_common.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Shared lookup of the newest usable migration row for one VM.

The four lookup-migration-* entry points differ only in which platform they
filter on and which fields the launch playbooks need back, so that is all each
one supplies.
"""

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from catalog_common import parse_timestamp, read_snapshot, timestamp_sort_key  # noqa: E402

def migration_rows(catalog):
    """The catalog's migration rows, refusing any that is not a JSON object."""
    rows = catalog.get("migrations", [])
    if any(not isinstance(entry, dict) for entry in rows):
        raise ValueError("every catalog migration must be a JSON object")
    return rows

def latest_from_rows(rows, vm_name, platform, status="completed",
                     entry_filter=None):
    matches = [
        entry for entry in rows
        if entry.get("vm_name") == vm_name
        and entry.get("target_platform") == platform
        and entry.get("status") == status
        # A row without a usable timestamp cannot be ordered against the
        # others, so it is not a candidate for "newest".
        and parse_timestamp(entry.get("migrated_at")) is not None
        and (entry_filter is None or entry_filter(entry))
    ]
    if not matches:
        return None
    # Compare parsed instants: migrated_at may carry any UTC offset.
    return max(matches, key=lambda entry: timestamp_sort_key(entry["migrated_at"]))

def latest_migration(catalog_path, vm_name, platform, status="completed",
                     entry_filter=None, tool="lookup-migration"):
    if not catalog_path.exists():
        raise SystemExit(f"{tool}: no catalog at {catalog_path}")
    # Same sidecar lock as append and reconcile, so a launch does not read a
    # catalog mid-replace.
    catalog = read_snapshot(catalog_path, "migrations")
    return latest_from_rows(
        migration_rows(catalog), vm_name, platform,
        status=status, entry_filter=entry_filter)

def build_parser(with_status=False, with_project=False, with_region=False):
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", required=True, type=pathlib.Path)
    parser.add_argument("--vm-name", required=True)
    parser.add_argument("--migration-id",
                        help="select this exact catalog migration instead of the newest")
    parser.add_argument("--source-vcenter-key",
                        help="restrict matches to this source vCenter vault key")
    if with_status:
        parser.add_argument("--status", default="completed")
    if with_project:
        parser.add_argument(
            "--project",
            help="only consider migrations for this platform project (name or ID)",
        )
    if with_region:
        parser.add_argument(
            "--region",
            help="only consider migrations recorded in this region (OpenStack also keeps "
                 "older rows with no recorded region)",
        )
    return parser

def selection_filter(args, entry_filter=None):
    filters = []
    if entry_filter is not None:
        provider_filter = entry_filter(args)
        if provider_filter is not None:
            filters.append(provider_filter)
    if args.migration_id:
        filters.append(lambda entry: str(entry.get("clone_name", "")) == args.migration_id)
    if args.source_vcenter_key:
        filters.append(lambda entry: str(entry.get("source_vcenter_key", ""))
                       == args.source_vcenter_key)
    if not filters:
        return None
    return lambda entry: all(check(entry) for check in filters)

def run(tool, platform, project, parser_options=None, entry_filter=None,
        fallback_filter=None):
    """Parse arguments, find the newest row, and print the projected fields.

    project is a callable turning one catalog row into the JSON object the
    caller's playbook consumes. fallback_filter, when it returns a filter, is
    tried only if entry_filter matches nothing.
    """
    args = build_parser(**(parser_options or {})).parse_args()
    if not args.catalog.exists():
        raise SystemExit(f"{tool}: no catalog at {args.catalog}")
    rows = migration_rows(read_snapshot(args.catalog, "migrations"))
    status = getattr(args, "status", "completed")
    combined_filter = selection_filter(args, entry_filter)
    filters = [combined_filter]
    if fallback_filter is not None and fallback_filter(args) is not None:
        filters.append(selection_filter(args, fallback_filter))
    latest = None
    matched_filter = combined_filter
    for filter_index, make_filter in enumerate(filters):
        latest = latest_from_rows(
            rows,
            args.vm_name,
            platform,
            status=status,
            entry_filter=make_filter,
        )
        if latest is not None:
            matched_filter = make_filter
            if filter_index:
                print(
                    f"{tool}: warning: using a legacy catalog row without "
                    "project/account metadata",
                    file=sys.stderr,
                )
            break
    if latest is None:
        raise SystemExit(
            f"{tool}: no usable {status!r} "
            f"{platform} migration found for vm_name={args.vm_name!r} "
            f"migration_id={args.migration_id!r} "
            f"in {args.catalog}"
        )
    if not args.migration_id and not args.source_vcenter_key:
        matching_sources = {str(entry.get("source_vcenter_key") or "").strip()
                            for entry in rows
                            if entry.get("vm_name") == args.vm_name
                            and entry.get("target_platform") == platform
                            and entry.get("status") == status
                            and parse_timestamp(entry.get("migrated_at")) is not None
                            and (matched_filter is None or matched_filter(entry))}
        if len(matching_sources) > 1:
            source_labels = sorted(key or "unknown" for key in matching_sources)
            raise SystemExit(
                f"{tool}: {args.vm_name!r} has completed {platform} migrations "
                f"from multiple source vCenters ({', '.join(source_labels)}); "
                "select one with --migration-id or --source-vcenter-key"
            )
    print(json.dumps(project(latest)))

def main(tool, platform, project, parser_options=None, entry_filter=None,
         fallback_filter=None):
    """Entry point wrapper turning expected failures into a clean exit."""
    try:
        run(tool, platform, project, parser_options, entry_filter,
            fallback_filter)
    except KeyError as error:
        raise SystemExit(
            f"{tool}: a matching catalog row is missing the field {error}")
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise SystemExit(f"{tool}: {error}")
