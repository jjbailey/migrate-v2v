#!/usr/bin/env python3
# bin/catalog_common.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Shared catalog locking, validation, and atomic read/write helpers.

Every script that touches the catalog JSON files goes through this module: the
append scripts, the reconcile scripts, and the lookups. The durability
path (take the lock, write a temporary file, fsync, rename over the
original) is subtle enough that a second copy of it would eventually
drift from this one.
"""

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

DEFAULT_ARTIFACT_ROOT = "/work/migrate-v2v"
CATALOG_FILES = {
    "migration": ("migration-catalog.json", "migrations"),
    "launch": ("deployment-catalog.json", "deployments"),
}

# Catalog fields that identify a row's cloud project/account and region,
# per target_platform. Used by list-image-catalog.py and the web UI.
PROJECT_FIELDS = {
    "aws": ("aws_project", "aws_account_id"),
    "azure": ("azure_subscription_id",),
    "gcp": ("gcp_project",),
    "openstack": ("openstack_project", "openstack_project_id"),
}
REGION_FIELD = {
    "aws": "aws_region",
    "azure": "azure_location",
    "gcp": "gcp_import_location",
    "openstack": "openstack_region",
}

def normalize_azure_location(value):
    """Azure location in its canonical form: "West US 2" and "westus2" match."""
    return "".join(str(value or "").casefold().split())

def default_catalog_path(filename):
    """Runtime catalog path: $MIGRATE_V2V_CATALOG_DIR, else $ARTIFACT_ROOT/catalogs."""
    catalog_dir = Path(
        os.environ.get("MIGRATE_V2V_CATALOG_DIR")
        or Path(os.environ.get("ARTIFACT_ROOT") or DEFAULT_ARTIFACT_ROOT) / "catalogs"
    ).expanduser()
    return catalog_dir / filename

def add_reconcile_args(parser):
    """Catalog path, --dry-run, and --force options shared by every reconcile script."""
    parser.add_argument("--migration-catalog", type=Path,
                        default=default_catalog_path("migration-catalog.json"))
    parser.add_argument("--deployment-catalog", type=Path,
                        default=default_catalog_path("deployment-catalog.json"))
    parser.add_argument("--dry-run", action="store_true",
                        help="report stale entries without writing either catalog")
    parser.add_argument("--force", action="store_true",
                        help="allow removal of more than half of the scoped entries")

def now_utc():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

def parse_timestamp(value):
    """Timezone-aware datetime for an ISO-8601 string, or None if unusable."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None

def timestamp_sort_key(value):
    """Chronological sort key for an ISO-8601 string; unparsable sorts first.

    Offsets other than Z are legal, so comparing the raw strings can put an
    older row ahead of a newer one.
    """
    return parse_timestamp(value) or dt.datetime.min.replace(tzinfo=dt.timezone.utc)

def load_catalog(path, list_key):
    if not path.exists():
        raise ValueError(f"no catalog at {path}")
    catalog = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(catalog, dict):
        raise ValueError(f"{path}: catalog top level must be a JSON object")
    if catalog.get("schema_version") != 1 or not isinstance(catalog.get(list_key), list):
        raise ValueError(
            f"{path}: expected schema_version 1 and a {list_key} list")
    return catalog

def load_or_init_catalog(path, list_key):
    """Like load_catalog, but an absent catalog starts out empty."""
    if not path.exists():
        return {"schema_version": 1, list_key: []}
    return load_catalog(path, list_key)

def atomic_write_json(path, payload):
    """Replace path with payload, keeping its mode and surviving a crash."""
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(payload, output, indent=2, sort_keys=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        try:
            original = os.stat(path)
            mode = stat.S_IMODE(original.st_mode)
        except FileNotFoundError:
            original, mode = None, 0o644
        os.chmod(temporary, mode)
        if original is not None:
            # Keep owner and group so another uid's later write still works
            # on the shared catalog directory. Only root may change owner.
            try:
                os.chown(temporary, original.st_uid, original.st_gid)
            except PermissionError:
                pass
        os.replace(temporary, path)
        # Make the rename itself durable, not just the file contents.
        # Some filesystems refuse fsync on a directory; the data is already
        # written and renamed, so that is not a failure.
        try:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            pass
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def write_catalog(path, catalog, list_key):
    timestamp = "migrated_at" if list_key == "migrations" else "launched_at"
    def sort_key(item):
        if not isinstance(item, dict):
            return ("", timestamp_sort_key(None))
        name = item.get("vm_name", "")
        return (name if isinstance(name, str) else str(name or ""),
                timestamp_sort_key(item.get(timestamp)))
    catalog[list_key].sort(key=sort_key)
    catalog["generated_at"] = now_utc()
    atomic_write_json(path, catalog)

@contextlib.contextmanager
def exclusive_lock(path):
    """Hold the catalog's sidecar lock for the duration of the block."""
    lock_path = path.with_name(path.name + ".lock")
    with open_lock_file(lock_path) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)

def open_lock_file(lock_path):
    """Open a shared lock file with the intended cross-uid access mode."""
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        try:
            os.fchmod(fd, 0o666)
        except PermissionError:
            pass
        return os.fdopen(fd, "a+", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise

def require_nonempty_string(entry, name):
    value = entry.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(name + " must be a non-empty string")

def validate_timestamp(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(name + " must be a non-empty ISO-8601 timestamp")
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(name + " must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        raise ValueError(name + " must include a timezone")

def validate_string_list(entry, name, allow_empty=False):
    values = entry.get(name)
    if not isinstance(values, list) or (not allow_empty and not values):
        adjective = "list" if allow_empty else "non-empty list"
        raise ValueError(name + " must be a " + adjective + " of strings")
    if not all(isinstance(value, str) and value.strip() for value in values):
        raise ValueError(name + " must contain only non-empty strings")
    return values

def require_missing_fields(entry, required, context=None):
    """Raise if any required key is absent, naming every one that is."""
    missing = sorted(required - entry.keys())
    if missing:
        where = " for " + context if context else ""
        raise ValueError(
            "catalog entry missing" + where + ": " + ", ".join(missing))

def read_snapshot(path, list_key):
    """Read a catalog under the shared lock when the lock can be taken.

    A missing catalog is reported as such rather than as a missing lock
    file. A reader that cannot create or open the lock (a read-only mount, a
    user without write access to the directory) reads without it: writers
    replace the file atomically (atomic_write_json), so an unlocked read still
    sees one complete version.
    """
    if not path.exists():
        raise ValueError(f"no catalog at {path}")
    try:
        lock = open_lock_file(path.with_name(path.name + ".lock"))
    except OSError:
        return load_catalog(path, list_key)
    with lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        try:
            return load_catalog(path, list_key)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)

def read_optional_snapshot(path, list_key):
    """Read an existing catalog, treating a never-created catalog as empty."""
    if not path.exists():
        return {"schema_version": 1, list_key: []}
    return read_snapshot(path, list_key)

def is_migration_history(entry):
    """A migration kept as history after the controller deleted its images."""
    return entry.get("status") == "retired" and bool(entry.get("image_retired_at"))

def keep_partly_missing_migration(entry, missing, recorded):
    """True, after saying why, when only some of a row's images are gone.

    Reconcile drops a migration row only when every image it recorded is gone.
    Dropping a partly missing row would leave the images that remain billed
    with nothing in the catalog that names them, so neither the image
    inventory nor a later reconcile could find them again.
    """
    if not missing or len(set(missing)) >= len(set(recorded)):
        return False
    print(f"keeping migration {entry.get('clone_name') or entry.get('vm_name') or '<unknown>'}: "
          f"{len(set(missing))} of {len(set(recorded))} images are gone ({', '.join(missing)}); "
          "delete the rest from the image inventory, or check that row by hand",
          file=sys.stderr)
    return True

def read_reconciliation_catalogs(migration_path, deployment_path, platform):
    migration = read_snapshot(migration_path, "migrations")
    deployment = read_optional_snapshot(deployment_path, "deployments")
    migration["migrations"] = [
        entry for entry in migration["migrations"]
        if entry.get("target_platform") == platform and not is_migration_history(entry)
    ]
    deployment["deployments"] = [
        entry for entry in deployment["deployments"] if entry.get("target_platform") == platform
    ]
    return migration, deployment

def row_fingerprint(entry):
    """Stable identity of one catalog row, not of its cloud resource.

    Reconcile discovers specific rows, then re-reads the catalog under the
    lock. Matching only clone_name / server ID / import task would also delete
    a different VM, region, or account that happens to reuse that ID, and a
    missing region or account field used to count as "in scope". The
    fingerprint is the whole row, so only the row that was discovered goes.
    """
    return json.dumps(entry, sort_keys=True, separators=(",", ":"))

def catalog_record_key(entry):
    """Key for the exact version of a record presented for manual removal."""
    return hashlib.sha256(row_fingerprint(entry).encode()).hexdigest()

def catalog_record_block_reason(entry, list_key):
    """Why a record may not be removed by hand, or None when it may.

    A retiring row is mid-deletion, and a retained row is the operator's
    explicit protection of its image set: removing either record would leave
    its images with nothing in the catalog that names them.
    """
    if list_key != "migrations":
        return None
    if entry.get("status") == "retiring":
        return "finish the image deletion before removing its catalog record"
    if entry.get("image_retained") is True:
        return ("the image set is marked retained; release it in the image "
                "inventory before removing its catalog record")
    return None

def catalog_record_removable(entry, list_key):
    return catalog_record_block_reason(entry, list_key) is None

def catalog_record_images_may_exist(entry, list_key):
    """A completed migration row whose images were not deleted by migrate-v2v.

    Removing it leaves any images that still exist out of the image inventory
    and every lookup, so callers ask for an explicit confirmation first.
    """
    return list_key == "migrations" and entry.get("status") == "completed"

def find_removable_catalog_record(rows, list_key, key):
    """(index, entry) of the first row whose key matches.

    The key hashes the whole row, so rows sharing it are byte-identical
    duplicates; removing one of them removes exactly one copy and leaves the
    rest, which a repeated removal can then take one at a time.
    """
    match = None
    for index, entry in enumerate(rows):
        if not isinstance(entry, dict):
            raise ValueError("catalog entries must be JSON objects")
        if match is None and catalog_record_key(entry) == key:
            match = (index, entry)
    if match is None:
        raise ValueError("no exact match for that key; preview the catalog again")
    index, entry = match
    reason = catalog_record_block_reason(entry, list_key)
    if reason:
        raise ValueError(reason)
    return index, entry

def remove_catalog_record(path, list_key, key, check=None):
    """Remove one exact record. check(entry), when given, runs under the
    catalog lock and raises ValueError to refuse the removal."""
    with exclusive_lock(path):
        catalog = load_catalog(path, list_key)
        rows = catalog[list_key]
        index, entry = find_removable_catalog_record(rows, list_key, key)
        if check is not None:
            check(entry)
        del rows[index]
        write_catalog(path, catalog, list_key)
    return entry

def _requested_fingerprints(stale, retired):
    fingerprints = {row_fingerprint(entry) for entry, *_ in stale}
    fingerprints |= {row_fingerprint(entry) for entry in retired}
    return fingerprints

def _remove(path, list_key, fingerprints):
    """Delete the exact rows reconcile discovered, and nothing else."""
    if not fingerprints:
        return 0
    changed = 0
    with exclusive_lock(path):
        catalog = load_catalog(path, list_key)
        retained = []
        for entry in catalog[list_key]:
            if row_fingerprint(entry) in fingerprints:
                changed += 1
            else:
                retained.append(entry)
        catalog[list_key] = retained
        if changed:
            write_catalog(path, catalog, list_key)
    return changed

def remove_migration_entries(path, stale, retired, target_platform, identity_field, region=None, project_id=None):
    # target_platform, identity_field, region, and project_id are retained so
    # existing reconcilers keep a stable call shape. Removal itself is by the
    # exact row objects those reconcilers already scoped.
    del target_platform, identity_field, region, project_id
    stale = [item for item in stale if not is_migration_history(item[0])]
    retired = [entry for entry in retired if not is_migration_history(entry)]
    return _remove(path, "migrations", _requested_fingerprints(stale, retired))

def remove_deployment_entries(path, stale, retired, target_platform, identity_field, region=None, project_id=None):
    del target_platform, identity_field, region, project_id
    return _remove(path, "deployments", _requested_fingerprints(stale, retired))

def finish_reconciliation(
    args, platform, platform_label, *,
    stale_migrations, stale_deployments,
    retired_migrations, retired_deployments,
    scope_total, migration_identity, deployment_identity,
    region=None, project_id=None,
):
    """Apply the dry-run / >50%-stale safety guard and remove reconciled entries."""
    stale_total = len(stale_migrations) + len(stale_deployments)
    total = stale_total + len(retired_migrations) + len(retired_deployments)
    if not total:
        print(f"no stale {platform_label} catalog entries found")
        return 0
    if args.dry_run:
        print(f"{total} entries would be removed (--dry-run, catalogs not written)")
        return 0
    # Deliberate: a lone stale row always trips this guard and needs --force.
    if stale_total and scope_total and stale_total * 2 > scope_total and not args.force:
        raise ValueError(
            f"refusing to remove {stale_total} of {scope_total} scoped entries; "
            "inspect --dry-run and rerun with --force if this is intentional"
        )
    migration_changed = remove_migration_entries(
        args.migration_catalog, stale_migrations, retired_migrations,
        platform, migration_identity, region, project_id)
    deployment_changed = remove_deployment_entries(
        args.deployment_catalog, stale_deployments, retired_deployments,
        platform, deployment_identity, region, project_id)
    print(
        f"removed {migration_changed} migration and "
        f"{deployment_changed} deployment entries"
    )
    return 0
