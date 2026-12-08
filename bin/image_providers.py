#!/usr/bin/env python3
# bin/image_providers.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Delete cataloged image sets through their original destination accounts."""

import importlib.util
import re
from pathlib import Path
from time import monotonic, sleep

from catalog_common import parse_timestamp
from vault_common import default_vault_path, vault_projects

def facts_module(cloud):
    path = Path(__file__).with_name(f"{cloud}-project-facts.py")
    spec = importlib.util.spec_from_file_location(f"{cloud}_project_facts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def provider_for(entry, resources):
    cloud = entry["target_platform"]
    facts = facts_module(cloud)
    vault = default_vault_path(f"{cloud}.yml")
    if cloud == "aws":
        account = entry.get("aws_account_id")
        key, config = facts.select_vault_entry(vault, entry.get("aws_project") or account)
        session = facts.make_session(config)
        region = entry["aws_region"]
        authenticated = session.client("sts", region_name=region).get_caller_identity()["Account"]
        if account and authenticated != account:
            raise ValueError(f"AWS vault entry {key!r} authenticated to a different account.")
        return AwsImages(session.client("ec2", region_name=region), authenticated, resources[0],
                         require_existing=not account)
    if cloud == "azure":
        subscription = entry["azure_subscription_id"].casefold()
        group = entry["azure_resource_group"].casefold()
        projects = vault_projects(vault, "azure_projects") or {}
        matches = [(key, value) for key, value in projects.items()
                   if str(value.get("subscription_id", "")).casefold() == subscription
                   and str(value.get("resource_group", "")).casefold() == group]
        if len(matches) != 1:
            raise ValueError("The Azure vault must have one matching subscription and resource group.")
        key, config = matches[0]
        # Name a missing credential field instead of failing on a bare KeyError.
        facts.require_entry(key, config)
        return AzureImages(facts.make_client(config), entry, resources)
    if cloud == "gcp":
        project = entry["gcp_project"]
        _, config = facts.select_vault_entry(vault, project)
        if str(config.get("gcp_project") or config.get("project_id")) != project:
            raise ValueError("The GCP vault entry points to a different project.")
        return GcpImages(facts.make_session(config), facts.COMPUTE_API, entry, resources)

    import openstack

    recorded_project = entry.get("openstack_project_id") or entry["openstack_project"]
    _, auth = facts.select_vault_auth(vault, recorded_project)
    options = {name: value for name, value in auth.items() if value not in (None, "")}
    region = entry.get("openstack_region")
    if region:
        if options.get("region_name") and options["region_name"] != region:
            raise ValueError("The OpenStack vault entry points to a different region.")
        options["region_name"] = region
    conn = openstack.connect(load_envvars=False, load_yaml_config=False, **options)
    project = conn.current_project_id
    if not project or (recorded_project != project and recorded_project != conn.current_project.get("name")):
        raise ValueError("The OpenStack vault entry authenticated to a different project.")
    endpoint = conn.image.get_endpoint()
    if not endpoint:
        raise ValueError("The OpenStack vault has no image endpoint for this destination.")
    return OpenStackImages(conn.image, project, endpoint, resources,
                           require_existing=recorded_project != project)

def aws_call(operation, absent, **params):
    from botocore.exceptions import ClientError

    try:
        return operation(**params)
    except ClientError as error:
        if error.response["Error"]["Code"] not in absent:
            raise
        return None

def azure_resource_missing(error):
    return getattr(getattr(error, "error", None), "code", None) in {
        "ResourceNotFound", "ResourceGroupNotFound",
    }

def gcp_resource_missing(response):
    if response.status_code != 404:
        return False
    try:
        errors = response.json().get("error", {}).get("errors", [])
        return any(item.get("reason") == "notFound" for item in errors)
    except (AttributeError, TypeError, ValueError):
        return False

class AwsImages:
    def __init__(self, client, account, image, require_existing=False):
        self.client = client
        self.account = account
        self.image = image
        self.require_existing = require_existing

    def get_image(self):
        result = aws_call(self.client.describe_images, {"InvalidAMIID.NotFound"},
                          ImageIds=[self.image], IncludeDisabled=True, IncludeDeprecated=True)
        for image in (result or {}).get("Images", []):
            if image.get("OwnerId") != self.account:
                raise ValueError(f"AMI {self.image} is owned by another account.")
            if image.get("State") != "deregistered":
                return image
        return None

    def prepare(self):
        image = self.get_image()
        if image is None and self.require_existing:
            raise ValueError("The AWS catalog does not record the original account and its AMI could not be verified.")
        mappings = (image or {}).get("BlockDeviceMappings", [])
        snapshots = sorted({mapping.get("Ebs", {}).get("SnapshotId") for mapping in mappings} - {None})
        return {"account": self.account, "snapshots": snapshots}

    def delete(self, plan):
        if not isinstance(plan, dict) or plan.get("account") != self.account:
            raise ValueError("The AWS credentials changed since deletion was planned.")
        snapshots = plan.get("snapshots")
        if not isinstance(snapshots, list) or any(not isinstance(item, str)
                or not re.fullmatch(r"snap-[0-9a-f]+", item) for item in snapshots):
            raise ValueError("The recorded AWS snapshot list is invalid.")
        snapshot_ids = set(snapshots)
        if self.get_image():
            print(f"Deregistering AMI {self.image}")
            result = aws_call(self.client.deregister_image, {"InvalidAMIID.NotFound"},
                              ImageId=self.image, DeleteAssociatedSnapshots=True)
            if result is not None and not result.get("Return"):
                raise ValueError(f"AWS did not deregister {self.image}.")
            for item in (result or {}).get("DeleteSnapshotResults", []):
                snapshot, outcome = item["SnapshotId"], item["ReturnCode"]
                if outcome in {"success", "skipped"}:
                    snapshot_ids.discard(snapshot)
                    print(f"{snapshot}: {'deleted' if outcome == 'success' else 'kept because another AMI uses it'}")

        for snapshot in sorted(snapshot_ids):
            self.delete_remaining_snapshot(snapshot)

    def delete_remaining_snapshot(self, snapshot):
        result = aws_call(self.client.describe_snapshots, {"InvalidSnapshot.NotFound"},
                          SnapshotIds=[snapshot])
        if not result or not result.get("Snapshots"):
            return
        if result["Snapshots"][0].get("OwnerId") != self.account:
            print(f"{snapshot}: kept because it is owned by another account")
            return
        permission = self.client.describe_snapshot_attribute(
            SnapshotId=snapshot, Attribute="createVolumePermission")
        pages = self.client.get_paginator("describe_images").paginate(
            Owners=["self"], IncludeDisabled=True, IncludeDeprecated=True,
            Filters=[{"Name": "block-device-mapping.snapshot-id", "Values": [snapshot]}])
        attached = any(image.get("ImageId") != self.image
                       for page in pages for image in page.get("Images", []))
        if permission.get("CreateVolumePermissions") or attached:
            print(f"{snapshot}: kept because it is shared or another AMI uses it")
            return
        print(f"Deleting snapshot {snapshot}")
        aws_call(self.client.delete_snapshot, {"InvalidSnapshot.NotFound"}, SnapshotId=snapshot)

class AzureImages:
    def __init__(self, client, entry, resources):
        self.client = client
        self.location = "".join(entry["azure_location"].casefold().split())
        self.run_id = str(entry.get("snapshot_name", "")).rsplit("-", 1)[-1]
        self.resources = resources

    def verified(self, resource_id):
        from azure.core.exceptions import ResourceNotFoundError

        _, _, _, _, group, _, _, kind, name = resource_id.split("/")
        operations = self.client.images if kind.casefold() == "images" else self.client.snapshots
        try:
            resource = operations.get(group, name)
        except ResourceNotFoundError as error:
            if not azure_resource_missing(error):
                raise
            return None
        if ("".join(resource.location.casefold().split()) != self.location
                or str((resource.tags or {}).get("migration-run", "")) != self.run_id
                or not self.run_id):
            raise ValueError(f"Azure resource {name} no longer matches the cataloged migration.")
        return operations, group, name

    def prepare(self):
        for resource_id in self.resources:
            self.verified(resource_id)
        return {}

    def delete(self, plan):
        from azure.core.exceptions import ResourceNotFoundError

        for resource_id in self.resources:
            resource = self.verified(resource_id)
            if resource:
                operations, group, name = resource
                print(f"Deleting Azure resource {name}")
                try:
                    operations.begin_delete(group, name).result(timeout=300)
                except ResourceNotFoundError as error:
                    if not azure_resource_missing(error):
                        raise

class GcpImages:
    def __init__(self, session, api, entry, resources):
        self.session = session
        self.project_url = f"{api}/{entry['gcp_project']}"
        self.migrated_at = parse_timestamp(entry.get("migrated_at"))
        self.resources = resources

    def get_image(self, name):
        response = self.session.get(f"{self.project_url}/global/images/{name}", timeout=30)
        if gcp_resource_missing(response):
            return None
        response.raise_for_status()
        image = response.json()
        created = parse_timestamp(image.get("creationTimestamp"))
        if (not created or not self.migrated_at or created.replace(microsecond=0) > self.migrated_at
                or not image.get("id")):
            raise ValueError(f"GCP image {name} no longer matches the cataloged migration.")
        return str(image["id"])

    def prepare(self):
        # Verify project access before interpreting a missing image as absent.
        self.session.get(self.project_url, timeout=30).raise_for_status()
        return {name: self.get_image(name) for name in self.resources}

    def delete(self, plan):
        for name in self.resources:
            identifier = self.get_image(name)
            if identifier is None:
                continue
            if identifier != plan.get(name):
                raise ValueError(f"GCP image {name} was replaced after deletion started.")
            print(f"Deleting GCP image {name}")
            response = self.session.delete(f"{self.project_url}/global/images/{name}", timeout=30)
            if gcp_resource_missing(response):
                continue
            response.raise_for_status()
            self.wait(response.json())

    def wait(self, operation):
        name = operation["name"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError("GCP returned an invalid operation name.")
        deadline = monotonic() + 300
        while operation.get("status") != "DONE":
            if monotonic() >= deadline:
                raise ValueError(f"Timed out waiting for GCP operation {name}.")
            sleep(2)
            response = self.session.get(f"{self.project_url}/global/operations/{name}", timeout=30)
            response.raise_for_status()
            operation = response.json()
        error = operation.get("error") or operation.get("httpErrorMessage") or operation.get("httpErrorStatusCode")
        if error:
            raise ValueError(f"GCP deletion operation {name} failed: {error}")

class OpenStackImages:
    def __init__(self, client, project, endpoint, resources, require_existing=False):
        self.client = client
        self.project = project
        self.destination = {"project": project, "endpoint": endpoint}
        self.resources = resources
        self.require_existing = require_existing

    def get_image(self, identifier):
        from openstack.exceptions import ResourceNotFound

        try:
            image = self.client.get_image(identifier)
        except ResourceNotFound:
            return None
        if image.owner != self.project:
            raise ValueError(f"OpenStack image {identifier} is owned by another project.")
        return image

    def prepare(self):
        images = [self.get_image(identifier) for identifier in self.resources]
        if self.require_existing and not any(images):
            raise ValueError("The OpenStack catalog has no project ID and its images could not be verified.")
        return self.destination

    def delete(self, plan):
        if plan != self.destination:
            raise ValueError("The OpenStack destination changed since deletion was planned.")
        for identifier in self.resources:
            image = self.get_image(identifier)
            if image:
                print(f"Deleting OpenStack image {identifier}")
                self.client.delete_image(image, ignore_missing=True)
                self.client.wait_for_delete(image, wait=300)
