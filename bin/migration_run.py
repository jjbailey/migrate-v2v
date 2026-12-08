#!/usr/bin/env python3
# bin/migration_run.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Local ownership and recovery state for resumable migrations."""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from catalog_common import atomic_write_json, load_or_init_catalog

RESUMABLE_TARGETS = {"azure", "gcp", "openstack"}

def run_state_path(root, target, run_id):
    if target not in RESUMABLE_TARGETS or not re.fullmatch(r"[0-9]{1,20}", run_id):
        raise ValueError("Invalid migration target or run ID")
    return Path(root) / ".migration-runs" / f"{target}-{run_id}.json"

def read_run_state(path):
    try:
        state = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if (not isinstance(state, dict) or not isinstance(state.get("identity"), dict)
            or not isinstance(state["identity"].get("run_dir"), str)
            or state.get("status") not in ("started", "completed", "discarded")):
        raise ValueError(f"Invalid migration run state in {path}")
    return state

@contextmanager
def exclusive_lock(path, busy_message):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(busy_message) from error
        # The controller's lock keeper may inherit the open description.
        yield fd
    finally:
        os.close(fd)

def catalog_has_completed_run(path, target, run_id):
    catalog = load_or_init_catalog(path, "migrations")
    if any(not isinstance(entry, dict) for entry in catalog["migrations"]):
        raise ValueError(f"{path}: every catalog migration must be a JSON object")
    return any(
        entry.get("target_platform") == target
        and entry.get("status") in ("completed", "retiring", "retired")
        and any(str(entry.get(key, "")).endswith(f"-{run_id}")
                for key in ("snapshot_name", "clone_name"))
        for entry in catalog["migrations"]
    )

def hold_lock_until_controller_exits(lock_fd, controller_pid):
    # Ansible action workers exit after each task. A helper holds their lock
    # until the playbook controller dies, even after SIGKILL or PID reuse.
    controller_fd = os.pidfd_open(controller_pid)
    try:
        subprocess.Popen(
            [sys.executable, "-c",
             "import select, sys; watcher = select.poll(); "
             "watcher.register(int(sys.argv[1]), select.POLLIN); watcher.poll()",
             str(controller_fd)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            pass_fds=(lock_fd, controller_fd), start_new_session=True,
        )
    finally:
        os.close(controller_fd)

def claim_run(path, catalog, target, run_id, identity, recovering, allow_legacy, controller_pid):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with exclusive_lock(path.with_suffix(".lock"), f"Migration run {run_id} is already in use") as lock_fd:
        state = read_run_state(path)
        # Catalog protection also covers older runs and a crash immediately
        # after the catalog append but before the durable completion marker.
        if ((state and state["status"] == "completed")
                or catalog_has_completed_run(catalog, target, run_id)):
            raise ValueError(f"Migration run {run_id} is already cataloged as completed")
        if state is not None:
            if state["status"] == "discarded":
                raise ValueError(f"Migration run {run_id} was already discarded")
            if not recovering:
                raise ValueError(f"Migration run ID {run_id} is already assigned")
            if state["identity"] != identity:
                raise ValueError(f"Migration run {run_id} was recorded with a different "
                                 "source, method, artifact path, or destination")
        elif recovering and not allow_legacy:
            raise ValueError(f"Migration run {run_id} has no recorded scope. Verify the original "
                             "source, method, and destination, then retry with "
                             "-e allow_legacy_run_scope=true to adopt the legacy run.")
        if state is None:
            atomic_write_json(path, {"identity": identity, "status": "started"})
        hold_lock_until_controller_exits(lock_fd, controller_pid)

def mark_finished(path, status):
    state = read_run_state(path)
    if state is None:
        raise ValueError(f"Missing migration run state in {path}")
    atomic_write_json(path, {**state, "status": status})

def prepare_conversion(run_dir):
    # Detached jobs hold a shared lock while writing. A new attempt can retire
    # stale workspaces once there are no writers. A job from an older release
    # may still write its old disks/ path, which this attempt never uses.
    with exclusive_lock(run_dir / ".conversion.lock",
                        "A previous disk conversion is still running. Wait for it to stop, then resume."):
        for path in run_dir.glob(".conversion-attempt-*"):
            shutil.rmtree(path)
        return tempfile.mkdtemp(prefix=".conversion-attempt-", dir=run_dir)
