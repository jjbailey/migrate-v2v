#!/usr/bin/env python3
# tests/test_azure_project_facts.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Tests for bin/azure-project-facts.py, using fake vault and client objects."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin" / "azure-project-facts.py"
spec = importlib.util.spec_from_file_location("azure_project_facts", SCRIPT)
facts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(facts)

# ssh-keygen -lf prints SHA256:cx83l9iEWgdSBAEFPhNn4k9xlaUhVOL1vdGJHfY5sXw
# for this key.
ED25519 = ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKHYuBi1NfnAOZ6cQtId+wRIij"
           "/lgVVG1bjkjVjWlO17 cloud")
ED25519_FP = "SHA256:cx83l9iEWgdSBAEFPhNn4k9xlaUhVOL1vdGJHfY5sXw"

ENTRY = {
    "tenant_id": "t", "subscription_id": "sub-a", "client_id": "c",
    "client_secret": "s", "resource_group": "rg-a", "location": "westus2",
    "storage_account": "acct",
}

def key(name, public_key=ED25519, location="westus2"):
    return SimpleNamespace(name=name, public_key=public_key,
                           location=location, id=f"/x/sshPublicKeys/{name}")

def public_ip(name, ip="203.0.113.10", *, location="westus2", allocation="Static",
              version="IPv4", sku="Standard", attached=False, zones=()):
    return SimpleNamespace(
        name=name, ip_address=ip, location=location,
        public_ip_allocation_method=allocation,
        public_ip_address_version=version,
        sku=SimpleNamespace(name=sku),
        zones=list(zones),
        ip_configuration=SimpleNamespace(id="/x/nics/n/ipConfigurations/one") if attached else None,
        id=f"/x/publicIPAddresses/{name}",
    )

class FakeUsage:
    """client.usage: the quota list, or an AzureError when usages is None."""
    def __init__(self, usages):
        self.usages = usages
        self.locations = []

    def list(self, location):
        self.locations.append(location)
        if self.usages is None:
            raise sys.modules["azure.core.exceptions"].AzureError("AuthorizationFailed")
        return iter(self.usages)

def usage(name, used, limit):
    return SimpleNamespace(name=SimpleNamespace(value=name), current_value=used, limit=limit)

class FakeClient:
    def __init__(self, keys=(), skus=(), usages=()):
        self.keys = keys
        self.groups = []
        self.ssh_public_keys = self
        self.skus = skus
        self.resource_skus = self
        self.filters = []
        self.usage = FakeUsage(usages)

    def list_by_resource_group(self, resource_group):
        self.groups.append(resource_group)
        return iter(self.keys)

    def list(self, *, filter):
        self.filters.append(filter)
        return iter(self.skus)

class FakeNetworkClient:
    def __init__(self, addresses=()):
        self.addresses = addresses
        self.groups = []
        self.public_ip_addresses = self

    def list(self, resource_group):
        self.groups.append(resource_group)
        return iter(self.addresses)

class FingerprintTests(unittest.TestCase):
    def test_matches_ssh_keygen(self):
        self.assertEqual(facts.key_fingerprint(ED25519),
                         ("ssh-ed25519", ED25519_FP))

    def test_unparseable_keys_give_blanks(self):
        self.assertEqual(facts.key_fingerprint(""), ("", ""))
        self.assertEqual(facts.key_fingerprint("ssh-rsa not*base64"),
                         ("ssh-rsa", ""))

class VaultSelectionTests(unittest.TestCase):
    def select(self, projects, requested):
        with mock.patch.object(facts, "read_vault",
                               return_value={"azure_projects": projects}), \
                mock.patch.object(facts.Path, "exists", return_value=True):
            return facts.select_vault_entry("vault.yml", requested)

    def test_missing_vault_is_reported_as_missing(self):
        with self.assertRaisesRegex(SystemExit, "no vault at"):
            facts.select_vault_entry("/nonexistent/azure.yml", None)

    def test_matches_key_or_subscription_id(self):
        projects = {"a": ENTRY, "b": {**ENTRY, "subscription_id": "sub-b"}}
        self.assertEqual(self.select(projects, "b")[0], "b")
        self.assertEqual(self.select(projects, "sub-b")[0], "b")

    def test_single_entry_is_auto_selected(self):
        self.assertEqual(self.select({"a": ENTRY}, None)[0], "a")

    def test_several_entries_need_a_name(self):
        with self.assertRaises(SystemExit):
            self.select({"a": ENTRY, "b": ENTRY}, None)

    def test_unknown_name_fails(self):
        with self.assertRaises(SystemExit):
            self.select({"a": ENTRY}, "nope")

    def test_missing_credentials_fail(self):
        with self.assertRaises(SystemExit):
            facts.require_entry("a", {**ENTRY, "client_secret": ""})

class KeypairTests(unittest.TestCase):
    def test_lists_sorted_keys_with_fingerprints(self):
        client = FakeClient([key("zeta"), key("cloud")])
        pairs = facts.gather_keypairs(client, "rg-a")
        self.assertEqual(client.groups, ["rg-a"])
        self.assertEqual([pair["name"] for pair in pairs], ["cloud", "zeta"])
        self.assertEqual(pairs[0]["fingerprint"], ED25519_FP)
        self.assertEqual(pairs[0]["type"], "ssh-ed25519")

    def run_main(self, argv, client):
        out = io.StringIO()
        azure_exceptions = ModuleType("azure.core.exceptions")
        azure_exceptions.AzureError = type("AzureError", (Exception,), {})
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory) / "azure.yml"
            vault.touch()
            with mock.patch.dict("sys.modules", {
                    "azure.core.exceptions": azure_exceptions}), \
                    mock.patch.object(facts, "read_vault",
                                   return_value={"azure_projects": {"a": ENTRY}}), \
                    mock.patch.object(facts, "make_client", return_value=client), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(facts.main([*argv, "--vault", str(vault)]), 0)
        return out.getvalue()

    def test_json_output(self):
        client = FakeClient([key("cloud")])
        data = json.loads(self.run_main(["--keypairs", "--json"], client))
        self.assertEqual(data["resource_group"], "rg-a")
        self.assertEqual(data["subscription_id"], "sub-a")
        self.assertEqual(data["keypairs"][0]["name"], "cloud")

    def test_resource_group_override(self):
        client = FakeClient([])
        text = self.run_main(["a", "--resource-group", "rg-other"], client)
        self.assertEqual(client.groups, ["rg-other"])
        self.assertIn("resource group rg-other): 0", text)

    def test_vm_sizes_exclude_other_regions_and_region_wide_restrictions(self):
        def sku(name, *, resource_type="virtualMachines", locations=("westus2",), restrictions=(),
                arch=None):
            capabilities = [
                SimpleNamespace(name="vCPUs", value="4"),
                SimpleNamespace(name="MemoryGB", value="16"),
            ]
            if arch:
                capabilities.append(SimpleNamespace(name="CpuArchitectureType", value=arch))
            return SimpleNamespace(
                name=name, resource_type=resource_type, locations=locations,
                restrictions=restrictions, capabilities=capabilities)

        client = FakeClient(skus=[
            sku("Standard_Z", restrictions=[
                SimpleNamespace(type="Zone", restriction_info=None, values=["1"])]),
            sku("Standard_B"),
            sku("Standard_B"),
            sku("Standard_B2s_v2", arch="x64"),
            sku("Standard_B2ps_v2", arch="Arm64"),
            sku("Standard_Disk", resource_type="disks"),
            sku("Standard_Other", locations=("eastus",)),
            sku("Standard_Restricted", restrictions=[
                SimpleNamespace(type="Location", restriction_info=SimpleNamespace(locations=["westus2"]),
                                values=[])]),
        ])
        data = json.loads(self.run_main(["--vm-sizes", "--json"], client))
        self.assertEqual(client.filters, ["location eq 'westus2'"])
        self.assertEqual(client.groups, [])
        self.assertEqual(data["location"], "westus2")
        self.assertEqual(data["vm_sizes"], [
            {"name": name, "vcpus": "4", "memory_gib": "16"} for name in ("Standard_B", "Standard_B2s_v2", "Standard_Z")
        ])

    @staticmethod
    def sized_sku(name, vcpus, family):
        return SimpleNamespace(
            name=name, resource_type="virtualMachines", locations=("westus2",),
            restrictions=(), family=family, capabilities=[
                SimpleNamespace(name="vCPUs", value=str(vcpus)),
                SimpleNamespace(name="MemoryGB", value="8"),
                SimpleNamespace(name="CpuArchitectureType", value="x64"),
            ])

    def quota_skus(self):
        return [
            self.sized_sku("Standard_B2s_v2", 2, "standardBsv2Family"),
            self.sized_sku("Standard_D2s_v5", 2, "standardDSv5Family"),
            self.sized_sku("Standard_D2s_v6", 2, "StandardDsv6Family"),
            self.sized_sku("Standard_D4s_v6", 4, "StandardDsv6Family"),
            self.sized_sku("Standard_X2", 2, "standardXFamily"),
        ]

    def test_vm_sizes_leave_out_sizes_their_quota_cannot_fit(self):
        client = FakeClient(skus=self.quota_skus(), usages=[
            usage("cores", 4, 7),                 # 3 cores left in the region
            usage("standardBsv2Family", 4, 4),    # full: a stopped VM holds it
            usage("standardDSv5Family", 0, 0),    # never granted
            usage("StandardDsv6Family", 0, 10),
            usage("availabilitySets", 0, 2500),   # not a core quota
        ])
        data = json.loads(self.run_main(["--vm-sizes", "--json"], client))
        self.assertEqual(client.usage.locations, ["westus2"])
        # D4s_v6 fits its family but not the 3 regional cores left; a family
        # missing from the usage list (X) is not judged.
        self.assertEqual([size["name"] for size in data["vm_sizes"]],
                         ["Standard_D2s_v6", "Standard_X2"])

    def test_vm_sizes_are_all_listed_when_quota_cannot_be_read(self):
        client = FakeClient(skus=self.quota_skus(), usages=None)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            data = json.loads(self.run_main(["--vm-sizes", "--json"], client))
        self.assertEqual(len(data["vm_sizes"]), 5)
        self.assertIn("not checked against quota", err.getvalue())

    def test_public_ips_are_unused_static_standard_ipv4_in_the_location(self):
        client = FakeNetworkClient([
            public_ip("available"),
            public_ip("attached", attached=True),
            public_ip("dynamic", allocation="Dynamic"),
            public_ip("v6", version="IPv6"),
            public_ip("basic", sku="Basic"),
            public_ip("zonal", zones=("1",)),
            public_ip("elsewhere", location="eastus"),
        ])
        with mock.patch.object(facts, "make_network_client", return_value=client):
            data = json.loads(self.run_main(["--public-ips", "--json"], FakeClient()))
        self.assertEqual(client.groups, ["rg-a"])
        self.assertEqual(data["public_ips"], [{
            "name": "available", "ip_address": "203.0.113.10",
            "location": "westus2", "sku": "Standard", "version": "IPv4",
            "allocation_method": "Static",
            "zones": [],
            "id": "/x/publicIPAddresses/available",
        }])

    def test_combined_flags_emit_all_requested_sections_in_one_call(self):
        compute = FakeClient(keys=[key("cloud")], skus=[self.sized_sku("Standard_B2s_v2", 2, "standardBsv2Family")])
        network = FakeNetworkClient([public_ip("available")])
        with mock.patch.object(facts, "make_network_client", return_value=network):
            data = json.loads(self.run_main(
                ["--keypairs", "--vm-sizes", "--public-ips", "--json"], compute))
        self.assertEqual([item["name"] for item in data["keypairs"]], ["cloud"])
        self.assertEqual([item["name"] for item in data["vm_sizes"]], ["Standard_B2s_v2"])
        self.assertEqual([item["name"] for item in data["public_ips"]], ["available"])

if __name__ == "__main__":
    unittest.main()
