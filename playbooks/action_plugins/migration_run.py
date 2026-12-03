#!/usr/bin/env python3
# playbooks/action_plugins/migration_run.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Perform migration run state changes on the local Ansible controller."""

import multiprocessing
import sys
from pathlib import Path

from ansible.plugins.action import ActionBase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bin"))

from migration_run import claim_run, mark_finished, prepare_conversion, run_state_path
from image_inventory import guard_launch

class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        if self._task.check_mode:
            return {**result, "skipped": True, "msg": "Migration state requires a real run"}
        args = self._task.args
        try:
            operation = args["operation"]
            if operation == "claim":
                target, run_id = args["target"], str(args["run_id"])
                root = Path(args["artifact_root"]).resolve()
                path = run_state_path(root, target, run_id)
                run_dir = Path(args["run_dir"]).resolve()
                stored_dir = run_dir.relative_to(root) if run_dir.is_relative_to(root) else run_dir
                identity = {**args["identity"], "run_dir": str(stored_dir)}
                claim_run(path, Path(args["catalog"]), target, run_id, identity,
                          args["recovering"], args["allow_legacy"], multiprocessing.parent_process().pid)
                result["state_path"] = str(path)
            elif operation == "complete":
                mark_finished(Path(args["state_path"]), "completed")
            elif operation == "discard":
                mark_finished(Path(args["state_path"]), "discarded")
            elif operation == "prepare_conversion":
                result["path"] = prepare_conversion(Path(args["run_dir"]))
            elif operation == "guard_launch":
                guard_launch(Path(args["catalog"]), multiprocessing.parent_process().pid)
                return {**result, "changed": False}
            else:
                raise ValueError(f"Unknown migration run operation {operation}")
        except (OSError, ValueError) as error:
            return {**result, "failed": True, "msg": str(error)}
        return {**result, "changed": True}
