#!/usr/bin/env python3
# bin/lookup-migration-openstack.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Find the newest completed OpenStack migration for a VM."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from lookup_migration_common import main  # noqa: E402

def project(entry):
    return {
        "vm_name": entry["vm_name"],
        "openstack_image_ids": entry["openstack_image_ids"],
        "openstack_image_names": entry.get("openstack_image_names", []),
        "openstack_project": entry["openstack_project"],
        "openstack_project_id": entry.get("openstack_project_id", ""),
        "artifact_manifest": entry["artifact_manifest"],
        "migration_id": entry.get("clone_name", ""),
        "source_vcenter_key": entry.get("source_vcenter_key", ""),
    }

def project_filter(args):
    """Restrict to one project, and to one region when the caller has one.

    Project matches either its name or its ID. A region filter skips rows
    recorded for a different region. Rows written before openstack_region
    existed stay eligible, matching how reconcile treats those legacy rows.
    """
    # An empty --project or --region means no filter, as in every lookup.
    wanted_project = str(args.project or "").strip() or None
    wanted_region = str(getattr(args, "region", None) or "").strip() or None
    if wanted_project is None and wanted_region is None:
        return None

    def accept(entry):
        if wanted_project is not None and wanted_project not in {
            str(entry.get("openstack_project", "")),
            str(entry.get("openstack_project_id", "")),
        }:
            return False
        recorded = entry.get("openstack_region")
        if wanted_region and isinstance(recorded, str) and recorded.strip():
            return recorded == wanted_region
        return True

    return accept

if __name__ == "__main__":
    main(
        "lookup-migration-openstack",
        "openstack",
        project,
        parser_options={"with_project": True, "with_region": True},
        entry_filter=project_filter,
    )
