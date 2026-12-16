#!/usr/bin/env python3
# tests/test_image_inventory.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Exercise image deletion with local catalogs and fake cloud clients."""

import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

from catalog_common import exclusive_lock
from image_inventory import (delete_image_set, deletion_lock_path, guard_launch, image_key,
                             image_resources, inventory, set_retained)
from image_providers import AwsImages, AzureImages, GcpImages, OpenStackImages

# AzureImages imports the Azure SDK when it runs; CI installs it only in the
# container image (requirements-container-azure.txt).
try:
    importlib.import_module("azure.core")
    HAVE_AZURE_SDK = True
except ImportError:
    HAVE_AZURE_SDK = False

AWS = {"target_platform": "aws", "status": "completed", "vm_name": "web",
       "clone_name": "web-123", "ami_id": "ami-01234abc",
       "aws_account_id": "123456789012", "aws_region": "us-west-2"}

class InventoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "migration-catalog.json"
        self.key = image_key(AWS)
        self.write(AWS)
        self.provider = Mock()
        self.provider.prepare.return_value = ["snap-1234"]
        self.select_provider = Mock(return_value=self.provider)

    def write(self, *entries):
        self.path.write_text(json.dumps({"schema_version": 1, "migrations": entries}))

    def delete(self):
        delete_image_set(self.path, self.key, self.select_provider)

    def test_azure_boot_resource_kind_follows_the_os_type(self):
        scope = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/"
        entry = {"target_platform": "azure", "azure_subscription_id": "sub",
                 "azure_resource_group": "rg", "azure_location": "westus2",
                 "azure_boot_image_id": scope + "images/vm-disk-0",
                 "azure_data_snapshot_ids": [scope + "snapshots/vm-disk-1"]}
        self.assertEqual(image_resources(entry)[0], scope + "images/vm-disk-0")
        windows = {**entry, "azure_os_type": "Windows",
                   "azure_boot_image_id": scope + "snapshots/vm-disk-0"}
        self.assertEqual(image_resources(windows)[0], scope + "snapshots/vm-disk-0")
        with self.assertRaisesRegex(ValueError, "azure_boot_image_id"):
            image_resources({**entry, "azure_boot_image_id": scope + "snapshots/vm-disk-0"})

    def test_retention_blocks_deletion_before_cloud_lookup(self):
        set_retained(self.path, self.key, True)
        with self.assertRaisesRegex(ValueError, "unretained"):
            self.delete()
        self.select_provider.assert_not_called()
        set_retained(self.path, self.key, False)
        self.delete()
        self.assertEqual(inventory(self.path)[self.key]["status"], "retired")

    def test_partial_deletion_can_retry_with_the_saved_plan(self):
        self.provider.delete.side_effect = RuntimeError("provider unavailable")
        with self.assertRaisesRegex(RuntimeError, "provider unavailable"):
            self.delete()
        row = inventory(self.path)[self.key]
        self.assertEqual(row["status"], "retiring")
        self.assertEqual(row["image_delete_plan"], ["snap-1234"])
        self.provider.delete.side_effect = None
        self.delete()
        self.provider.prepare.assert_called_once()
        self.provider.delete.assert_called_with(["snap-1234"])
        retired = inventory(self.path)[self.key]
        self.assertEqual(retired["status"], "retired")
        self.assertIn("image_retired_at", retired)
        self.assertNotIn("image_delete_plan", retired)

    def test_credential_failure_before_mutation_leaves_image_available(self):
        self.provider.prepare.side_effect = ValueError("wrong account")
        with self.assertRaisesRegex(ValueError, "wrong account"):
            self.delete()
        self.assertEqual(inventory(self.path)[self.key]["status"], "completed")
        self.provider.delete.assert_not_called()

    def test_replaced_row_or_shared_image_cannot_be_deleted(self):
        self.write({**AWS, "ami_id": "ami-01234def"})
        with self.assertRaisesRegex(ValueError, "changed"):
            self.delete()
        self.write(AWS, {**AWS, "clone_name": "different", "aws_account_id": None})
        with self.assertRaisesRegex(ValueError, "Another catalog entry"):
            self.delete()
        self.select_provider.assert_not_called()

    def test_launch_guard_refuses_to_overlap_an_image_deletion(self):
        with exclusive_lock(deletion_lock_path(self.path)):
            with self.assertRaisesRegex(ValueError, "deletion is in progress"):
                guard_launch(self.path, 0)

class ProviderTests(unittest.TestCase):
    def aws_client_with_two_snapshots(self, shared=(), in_use=()):
        """A fake EC2 client whose AMI is backed by snap-01 and snap-02."""
        client = Mock()
        client.describe_images.return_value = {"Images": [{"OwnerId": AWS["aws_account_id"],
            "BlockDeviceMappings": [{"Ebs": {"SnapshotId": "snap-01"}},
                                    {"Ebs": {"SnapshotId": "snap-02"}}]}]}
        client.deregister_image.return_value = {"Return": True}
        client.describe_snapshots.return_value = {"Snapshots": [{"OwnerId": AWS["aws_account_id"]}]}
        client.describe_snapshot_attribute.side_effect = lambda SnapshotId, Attribute: {
            "CreateVolumePermissions": [{"UserId": "210987654321"}] if SnapshotId in shared else []}
        client.get_paginator.return_value.paginate.side_effect = lambda **kwargs: [{"Images": [
            {"ImageId": "ami-02"}] if kwargs["Filters"][0]["Values"][0] in in_use else []}]
        return client

    def test_aws_deregisters_then_deletes_each_unshared_snapshot(self):
        client = self.aws_client_with_two_snapshots()
        backend = AwsImages(client, AWS["aws_account_id"], AWS["ami_id"])
        backend.delete(backend.prepare())
        client.deregister_image.assert_called_once_with(ImageId=AWS["ami_id"])
        self.assertEqual([call.kwargs for call in client.delete_snapshot.call_args_list],
                         [{"SnapshotId": "snap-01"}, {"SnapshotId": "snap-02"}])

    def test_aws_first_deletion_keeps_shared_and_in_use_snapshots(self):
        client = self.aws_client_with_two_snapshots(shared={"snap-01"}, in_use={"snap-02"})
        backend = AwsImages(client, AWS["aws_account_id"], AWS["ami_id"])
        backend.delete(backend.prepare())
        client.deregister_image.assert_called_once_with(ImageId=AWS["ami_id"])
        client.delete_snapshot.assert_not_called()

    def test_aws_snapshot_retry_keeps_snapshots_referenced_by_other_images(self):
        client = Mock()
        client.describe_images.return_value = {"Images": []}
        client.describe_snapshots.return_value = {"Snapshots": [{"OwnerId": AWS["aws_account_id"]}]}
        client.describe_snapshot_attribute.return_value = {"CreateVolumePermissions": []}
        client.get_paginator.return_value.paginate.return_value = [{"Images": [{"ImageId": "ami-02"}]}]
        backend = AwsImages(client, AWS["aws_account_id"], AWS["ami_id"], require_existing=True)
        backend.delete({"account": AWS["aws_account_id"], "snapshots": ["snap-01"]})
        client.deregister_image.assert_not_called()
        client.delete_snapshot.assert_not_called()
        with self.assertRaisesRegex(ValueError, "original account"):
            backend.prepare()

    @unittest.skipUnless(HAVE_AZURE_SDK, "needs the Azure SDK")
    def test_azure_uses_recorded_image_and_snapshot_and_validates_tags(self):
        entry = {"azure_location": "West US 2", "snapshot_name": "ansible-azure-snap-123"}
        base = "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Compute"
        resources = [f"{base}/images/boot", f"{base}/snapshots/data"]
        client = Mock()
        for operations in (client.images, client.snapshots):
            operations.get.return_value = SimpleNamespace(location="westus2", tags={"migration-run": "123"})
        backend = AzureImages(client, entry, resources)
        backend.delete(backend.prepare())
        client.images.begin_delete.assert_called_once_with("rg", "boot")
        client.snapshots.begin_delete.assert_called_once_with("rg", "data")
        client.snapshots.get.return_value.tags = {"migration-run": "456"}
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            backend.prepare()

    def test_gcp_rejects_an_image_recreated_after_the_plan(self):
        response = Mock(status_code=200)
        response.json.return_value = {"id": "2", "creationTimestamp": "2025-03-01T00:00:00Z"}
        session = Mock()
        session.get.return_value = response
        entry = {"gcp_project": "example", "migrated_at": "2025-03-01T00:00:00Z"}
        backend = GcpImages(session, "https://compute.googleapis.com/compute/v1/projects", entry, ["image"])
        with self.assertRaisesRegex(ValueError, "replaced"):
            backend.delete({"image": "1"})
        session.delete.assert_not_called()

    def test_gcp_deletes_the_recorded_project_image_and_checks_the_operation(self):
        base = "https://compute.googleapis.com/compute/v1/projects"
        entry = {"target_platform": "gcp", "gcp_project": "example",
                 "gcp_boot_image_name": "image", "gcp_data_image_names": [],
                 "gcp_boot_image_selflink": f"{base}/example/global/images/image",
                 "gcp_data_image_selflinks": [], "migrated_at": "2025-03-01T00:00:00Z"}
        session = Mock()
        session.get.return_value = Mock(status_code=200)
        session.get.return_value.json.return_value = {
            "id": "1", "creationTimestamp": "2025-02-28T00:00:00Z",
        }
        session.delete.return_value = Mock(status_code=200)
        session.delete.return_value.json.return_value = {"name": "op", "status": "DONE", "error": {"code": "Denied"}}
        backend = GcpImages(session, base, entry, image_resources(entry))
        with self.assertRaisesRegex(ValueError, "operation op failed"):
            backend.delete(backend.prepare())
        session.delete.assert_called_once_with(f"{base}/example/global/images/image", timeout=30)
        with self.assertRaisesRegex(ValueError, "outside the recorded project"):
            image_resources({**entry, "gcp_project": "another"})

    def test_openstack_checks_ownership_before_deleting(self):
        client = Mock()
        client.get_image.return_value = SimpleNamespace(owner="another-project")
        with self.assertRaisesRegex(ValueError, "owned by another project"):
            OpenStackImages(client, "mine", "https://glance.invalid", ["image"]).prepare()
        client.delete_image.assert_not_called()
        image = SimpleNamespace(owner="mine")
        client.get_image.return_value = image
        backend = OpenStackImages(client, "mine", "https://glance.invalid", ["image"])
        backend.delete(backend.prepare())
        client.delete_image.assert_called_once_with(image, ignore_missing=True)
        client.wait_for_delete.assert_called_once_with(image, wait=300)

class DeleteCommandTests(unittest.TestCase):
    SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "delete-migration-images.py"

    def test_isolated_run_uses_the_catalog_option(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "elsewhere.json"
            catalog.write_text(json.dumps({"schema_version": 1, "migrations": [AWS]}))
            result = subprocess.run(
                [sys.executable, "-I", str(self.SCRIPT), "--catalog", str(catalog), "0" * 64],
                capture_output=True, text=True,
                env={"MIGRATE_V2V_CATALOG_DIR": str(Path(directory) / "missing")})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Image deletion failed:", result.stderr)
        self.assertNotIn("no catalog", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_azure_vault_entry_missing_tenant_is_named(self):
        import image_providers
        entry = {"target_platform": "azure", "azure_subscription_id": "sub",
                 "azure_resource_group": "rg"}
        facts = SimpleNamespace(require_entry=Mock(side_effect=SystemExit("missing tenant_id")),
                                make_client=Mock())
        vault = {"site": {"subscription_id": "sub", "resource_group": "rg"}}
        with patch.object(image_providers, "facts_module", return_value=facts), \
                patch.object(image_providers, "vault_projects", return_value=vault):
            with self.assertRaisesRegex(SystemExit, "tenant_id"):
                image_providers.provider_for(entry, [])
        facts.require_entry.assert_called_once_with("site", vault["site"])
        facts.make_client.assert_not_called()
