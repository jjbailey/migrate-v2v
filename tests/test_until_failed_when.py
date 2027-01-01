#!/usr/bin/env python3
# tests/test_until_failed_when.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Polling loops must fail when their retries run out.

ansible-core 2.18 marked any task failed once its until retries ran out. 2.21
does not when the task has a failed_when, so a loop that gives up would look
like a success. Such a task must fail on "not (<its until>)", or be listed
below because the task after it detects the unfinished state.
"""

import unittest
from pathlib import Path

import yaml

PLAYBOOKS = Path(__file__).resolve().parents[1] / "playbooks"

# failed_when: false is safe here: a following task checks the outcome.
CHECKED_BY_A_LATER_TASK = {
    "import_lookup", "azure_convert_result", "openstack_convert_result",
}

class Loader(yaml.SafeLoader):
    """Accept Ansible's custom tags (!vault, !unsafe) without resolving them."""

Loader.add_multi_constructor("!", lambda loader, suffix, node: None)

def polling_tasks(node):
    if isinstance(node, list):
        for item in node:
            yield from polling_tasks(item)
    elif isinstance(node, dict):
        if "until" in node:
            yield node
        for value in node.values():
            yield from polling_tasks(value)

def squash(expression):
    return "".join(str(expression).split())

class UntilFailedWhenTests(unittest.TestCase):
    def test_exhausted_polling_loops_fail(self):
        checked = 0
        for path in sorted(PLAYBOOKS.rglob("*.yml")):
            for task in polling_tasks(yaml.load(path.read_text(encoding="utf-8"), Loader)):
                if "failed_when" not in task:
                    continue
                checked += 1
                with self.subTest(file=str(path.relative_to(PLAYBOOKS)), task=task.get("name")):
                    if task["failed_when"] is False:
                        self.assertIn(task.get("register"), CHECKED_BY_A_LATER_TASK)
                    else:
                        self.assertEqual(squash(task["failed_when"]),
                                         f"not({squash(task['until'])})")
        self.assertGreater(checked, 0)

if __name__ == "__main__":
    unittest.main()
