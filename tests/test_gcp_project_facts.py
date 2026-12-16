#!/usr/bin/env python3
# tests/test_gcp_project_facts.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

def load_facts():
    path = Path(__file__).resolve().parents[1] / "bin" / "gcp-project-facts.py"
    spec = importlib.util.spec_from_file_location("gcp_project_facts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

class AddressFactsTests(unittest.TestCase):
    def test_only_unused_regional_external_ipv4_addresses_are_listed(self):
        facts = load_facts()
        rows = [
            {"name": "web", "address": "203.0.113.10", "addressType": "EXTERNAL",
             "ipVersion": "IPV4", "networkTier": "PREMIUM", "status": "RESERVED"},
            {"name": "used", "address": "203.0.113.11", "addressType": "EXTERNAL",
             "ipVersion": "IPV4", "status": "IN_USE", "users": ["instances/vm"]},
            {"name": "private", "address": "10.0.0.10", "addressType": "INTERNAL",
             "ipVersion": "IPV4", "status": "RESERVED"},
            {"name": "v6", "address": "2001:db8::", "addressType": "EXTERNAL",
             "ipVersion": "IPV6", "status": "RESERVED"},
        ]
        with patch.object(facts, "api_list", return_value=rows) as api:
            self.assertEqual(facts.gather_addresses(object(), "project", "us-west1"), [{
                "name": "web",
                "address": "203.0.113.10",
                "network_tier": "PREMIUM",
                "description": "",
                "status": "RESERVED",
            }])
        self.assertIn("/projects/project/regions/us-west1/addresses", api.call_args.args[1])

class MachineTypeFactsTests(unittest.TestCase):
    def test_arm_and_deprecated_machine_types_are_not_listed(self):
        facts = load_facts()
        rows = [
            {"name": "e2-medium", "guestCpus": 2, "memoryMb": 4096},
            {"name": "c4a-standard-1", "guestCpus": 1, "memoryMb": 4096,
             "architecture": "ARM64"},
            {"name": "n2-standard-2", "guestCpus": 2, "memoryMb": 8192,
             "architecture": "X86_64"},
            {"name": "n1-old", "guestCpus": 1, "memoryMb": 3840,
             "deprecated": {"state": "DEPRECATED"}},
        ]
        with patch.object(facts, "api_list", return_value=rows):
            self.assertEqual(facts.gather_machine_types(object(), "project", "us-central1-a"), [
                {"name": "e2-medium", "vcpus": 2, "memory_mb": 4096},
                {"name": "n2-standard-2", "vcpus": 2, "memory_mb": 8192},
            ])

if __name__ == "__main__":
    unittest.main()
