#!/usr/bin/env python3
# tests/test_aws_project_facts.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

import importlib.util
import unittest
from pathlib import Path

def load_facts():
    path = Path(__file__).resolve().parents[1] / "bin" / "aws-project-facts.py"
    spec = importlib.util.spec_from_file_location("aws_project_facts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

class Client:
    def describe_addresses(self):
        return {"Addresses": [
            {"AllocationId": "eipalloc-free", "PublicIp": "203.0.113.10",
             "NetworkBorderGroup": "us-west-2", "Tags": [{"Key": "Name", "Value": "mail"}]},
            {"AllocationId": "eipalloc-used", "PublicIp": "203.0.113.11",
             "AssociationId": "eipassoc-used", "InstanceId": "i-used"},
            {"PublicIp": "198.51.100.1"},
        ]}

    def describe_subnets(self, SubnetIds):
        if SubnetIds != ["subnet-local"]:
            return {"Subnets": []}
        return {"Subnets": [{"AvailabilityZone": "us-west-2-lax-1a"}]}

    def describe_availability_zones(self, ZoneNames):
        if ZoneNames != ["us-west-2-lax-1a"]:
            return {"AvailabilityZones": []}
        return {"AvailabilityZones": [{
            "ZoneName": "us-west-2-lax-1a",
            "NetworkBorderGroup": "us-west-2-lax-1",
        }]}

class ElasticIPFactsTests(unittest.TestCase):
    def test_only_unassociated_vpc_addresses_are_available(self):
        addresses = load_facts().gather_elastic_ips(Client())
        self.assertEqual(addresses, [{
            "allocation_id": "eipalloc-free",
            "public_ip": "203.0.113.10",
            "name": "mail",
            "network_border_group": "us-west-2",
            "tags": {"Name": "mail"},
        }])

    def test_addresses_are_limited_to_the_subnet_network_border_group(self):
        client = Client()
        addresses = client.describe_addresses()["Addresses"]
        addresses.append({
            "AllocationId": "eipalloc-local",
            "PublicIp": "192.0.2.10",
            "NetworkBorderGroup": "us-west-2-lax-1",
        })
        client.describe_addresses = lambda: {"Addresses": addresses}
        facts = load_facts()
        group = facts.subnet_network_border_group(client, "subnet-local")
        self.assertEqual(group, "us-west-2-lax-1")
        self.assertEqual(
            [item["allocation_id"] for item in
             facts.gather_elastic_ips(client, group)],
            ["eipalloc-local"],
        )

if __name__ == "__main__":
    unittest.main()
