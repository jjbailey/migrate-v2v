#!/usr/bin/env python3
# tests/playbook_support.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""The skip shared by the tests that run the real ansible-playbook.

Those tests take most of the time of tests/validate.sh. VALIDATE_FAST=1 skips
them, so a quick run covers only the in-process unit tests. Every test that
starts ansible-playbook for real (not a stub on PATH) must use this decorator,
or a fast run would not be fast.
"""

import copy
import os
import shutil
import unittest

def task_named(tasks, name):
    """Return a deep copy of the first task named name in tasks (searching blocks)."""
    for task in tasks:
        if task.get("name") == name:
            return copy.deepcopy(task)
        for section in ("block", "rescue", "always"):
            nested = task.get(section)
            if isinstance(nested, list):
                try:
                    return task_named(nested, name)
                except LookupError:
                    pass
    raise LookupError(name)

def needs_ansible_playbook(*tools):
    """Skip unless ansible-playbook and the other named tools are on PATH.

    Also skips when VALIDATE_FAST=1.
    """
    if os.environ.get("VALIDATE_FAST") == "1":
        return unittest.skip("VALIDATE_FAST=1 skips the ansible-playbook tests")
    required = ("ansible-playbook", *tools)
    missing = [tool for tool in required if not shutil.which(tool)]
    return unittest.skipIf(missing, "needs " + ", ".join(required))
