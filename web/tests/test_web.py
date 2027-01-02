#!/usr/bin/env python3
# web/tests/test_web.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

import io
import hashlib
import json
import os
import tempfile
import time
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from web import app, facts, forms

class DialogContractTests(unittest.TestCase):
    def test_dialog_edits_require_form_review(self):
        checksums = json.loads((Path(__file__).parents[1] / "dialog-checksums.json").read_text())
        for name, expected in checksums.items():
            with self.subTest(dialog=name):
                actual = hashlib.sha256((forms.BIN / name).read_bytes()).hexdigest()
                self.assertEqual(expected, actual, f"Review web form metadata after editing {name}, then update its checksum")

    def test_every_dialog_has_web_fields_and_wrapper(self):
        for cloud in forms.CLOUDS:
            for mode in ("migrate", "launch"):
                methods = ("standard", "vddk") if mode == "migrate" and cloud in ("azure", "openstack") else ("standard",)
                for method in methods:
                    with self.subTest(mode=mode, cloud=cloud, method=method):
                        fields = forms.exported_fields(mode, cloud, method)
                        self.assertIn("VM_NAME", fields)
                        self.assertIn(app.target_key(cloud), fields)
                        self.assertTrue(forms.wrapper_path(mode, cloud, method).is_file())
                        if method == "vddk":
                            self.assertIn("BACKEND", fields)
                        if cloud == "openstack" and method == "vddk":
                            self.assertIn("COMPRESS", fields)

    @patch.object(app, "targets", return_value=["site"])
    @patch.object(app, "vault_keys", return_value=["source"])
    def test_migration_selection_uses_vault_entries(self, _keys, _targets):
        values = {name: forms.F[name].default for name in forms.exported_fields("migrate", "aws")}
        values.update(VM_NAME="vm1", AWS_TARGET_PROJECT="other", VSPHERE_TARGET_VCENTER="source")
        _, errors = app.validate("migrate", "aws", "standard", values)
        self.assertTrue(any("environment" in error for error in errors))
        values["AWS_TARGET_PROJECT"] = "site"
        _, errors = app.validate("migrate", "aws", "standard", values)
        self.assertFalse(errors)

    @patch.object(app, "targets", return_value=["site"])
    @patch.object(app, "vault_keys", return_value=["source"])
    def test_template_syntax_is_rejected_on_the_form(self, _keys, _targets):
        # The wrappers refuse these markers too, but only once the job runs.
        values = {name: forms.F[name].default for name in forms.exported_fields("migrate", "aws")}
        values.update(AWS_TARGET_PROJECT="site", VSPHERE_TARGET_VCENTER="source")
        for marker in app.TEMPLATE_MARKERS:
            with self.subTest(marker=marker):
                values["VM_NAME"] = f"vm{marker} lookup('env', 'HOME') }}}}"
                _, errors = app.validate("migrate", "aws", "standard", values)
                self.assertEqual(errors, [f"{forms.F['VM_NAME'].label} {app.TEMPLATE_ERROR}"])

class HttpTests(unittest.TestCase):
    def test_migrate_requires_destination_project_first(self):
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "vault_keys", return_value=["source"]), \
             patch.object(app, "launch_choices") as lookup:
            picker = app.form_html("migrate", "openstack", "vddk", "token", user="operator")
            self.assertIn("Choose a project", picker)
            self.assertNotIn("QUIESCE_SNAPSHOT", picker)
            form = app.form_html("migrate", "openstack", "vddk", "token",
                                 posted={"OS_PROJECT_NAME": "site"}, user="operator")
            self.assertIn('name="OS_PROJECT_NAME" value="site"', form)
            self.assertIn('name="VSPHERE_TARGET_VCENTER"', form)
            self.assertIn('name="BACKEND"', form)
            self.assertIn("Change project", form)
            lookup.assert_not_called()

    def test_launch_requires_project_before_looking_up_choices(self):
        with patch.object(app, "targets", return_value=["site"]), patch.object(app, "launch_choices") as lookup:
            picker = app.form_html("launch", "openstack", "standard", "token", user="operator")
            self.assertIn("Choose a project", picker)
            self.assertNotIn("OS_FLAVOR", picker)
            lookup.assert_not_called()
            lookup.return_value = ({"OS_FLAVOR": [("small", "small · 2 vCPU")],
                                    "OS_SECURITY_GROUPS_JSON": [("default", "default · owned")]}, {}, [])
            form = app.form_html("launch", "openstack", "standard", "token",
                                 posted={"OS_PROJECT_NAME": "site"}, user="operator")
            self.assertIn("OS_FLAVOR", form)
            self.assertIn('value="small"', form)
            self.assertIn('name="_pick_OS_SECURITY_GROUPS_JSON"', form)
            lookup.assert_called_once()

    def test_azure_public_ip_defaults_to_yes(self):
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "launch_choices", return_value=({}, {}, [])), \
             patch.object(app, "catalog_vms", return_value=[]):
            form = app.form_html("launch", "azure", "standard", "token",
                                 posted={"AZURE_TARGET_PROJECT": "site"}, user="operator")
        self.assertIn('<label for="AZURE_NO_PUBLIC_IP">Public IP</label>', form)
        self.assertIn('<option value="false" selected>Yes</option><option value="true">No</option>', form)
        self.assertIn('name="_refresh" value="1"', form)

    def test_aws_choices_follow_selected_subnet(self):
        calls = []
        def query(cloud, project, *flags):
            calls.append(flags)
            if flags == ("--subnets", "--keypairs"):
                return {
                    "subnets": [{"id": "subnet-one", "state": "available", "name": "One"}],
                    "keypairs": [{"name": "cloud"}],
                }
            if flags == ("--security-groups", "--elastic-ips", "--subnet", "subnet-one"):
                return {
                    "security_groups": [{"id": "sg-one", "name": "default"}],
                    "elastic_ips": [{
                        "allocation_id": "eipalloc-one",
                        "public_ip": "203.0.113.10",
                        "name": "mail",
                        "network_border_group": "us-west-2",
                    }],
                }
            return None
        with patch.object(facts, "query", side_effect=query):
            choices, defaults, missing = facts.choices("aws", "site", {})
        self.assertEqual(defaults["AWS_SUBNET_ID"], "subnet-one")
        self.assertEqual(choices["AWS_SECURITY_GROUPS_JSON"][0][0], "sg-one")
        self.assertEqual(choices["AWS_ELASTIC_IP_ALLOCATION_ID"][0][0], "eipalloc-one")
        self.assertEqual(
            choices["AWS_ELASTIC_IP_ALLOCATION_ID"][0][1],
            "203.0.113.10 · mail, us-west-2",
        )
        self.assertEqual(calls, [
            ("--subnets", "--keypairs"),
            ("--security-groups", "--elastic-ips", "--subnet", "subnet-one"),
        ])
        self.assertFalse(missing)

    def test_aws_elastic_ip_picker_displays_the_address(self):
        choices = {
            "AWS_ELASTIC_IP_ALLOCATION_ID": [
                ("eipalloc-one", "203.0.113.10 · mail, us-west-2"),
            ],
        }
        catalog = type("Catalog", (), {
            "vm_names": [],
            "migrations": lambda self, project: [],
        })()
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "launch_choices", return_value=(choices, {}, [])), \
             patch.object(app, "LaunchCatalog", return_value=catalog):
            form = app.form_html(
                "launch", "aws", "standard", "token",
                posted={"AWS_TARGET_PROJECT": "site"},
            )
        self.assertIn(
            '<option value="eipalloc-one">203.0.113.10 · mail, us-west-2</option>',
            form,
        )
        self.assertNotIn('list="choices_AWS_ELASTIC_IP_ALLOCATION_ID"', form)

    def test_azure_form_suggests_vm_sizes_and_allows_manual_fallback(self):
        def query(cloud, project, *flags):
            self.assertEqual((cloud, project), ("azure", "site"))
            if flags == ("--keypairs", "--vm-sizes", "--public-ips"):
                return {
                    "keypairs": [{"name": "cloud"}],
                    "vm_sizes": [{"name": "Standard_D4s_v5", "vcpus": "4", "memory_gib": "16"}],
                    "public_ips": [{
                        "name": "operator-pip", "ip_address": "203.0.113.30",
                        "sku": "Standard", "version": "IPv4",
                    }],
                }
            if flags == ("--keypairs",):
                return {"keypairs": [{"name": "cloud"}]}
            if flags == ("--public-ips",):
                return {"public_ips": []}
            if flags == ("--vm-sizes",):
                return None
            self.fail(f"Unexpected lookup {flags}")

        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "catalog_vms", return_value=[]), \
             patch.object(facts, "query", side_effect=query) as lookup:
            posted = {"AZURE_TARGET_PROJECT": "site"}
            form = app.form_html("launch", "azure", "standard", "token", posted=posted)
            self.assertIn('list="choices_AZURE_VM_SIZE"', form)
            self.assertIn('value="Standard_D4s_v5" label="Standard_D4s_v5 · 4 vCPU, 16 GiB"', form)
            self.assertIn(
                '<option value="operator-pip">203.0.113.30 · operator-pip, Standard, IPv4</option>',
                form,
            )
            form = app.form_html("launch", "azure", "standard", "token",
                                 posted={**posted, "AZURE_VM_SIZE": "Standard_D8s_v5"})
            self.assertIn('name="AZURE_VM_SIZE" type="text" value="Standard_D8s_v5"', form)

            lookup.side_effect = lambda cloud, project, *flags: (
                {"keypairs": [{"name": "cloud"}]} if flags == ("--keypairs",)
                else {"public_ips": []} if flags == ("--public-ips",) else None)
            fallback = app.form_html("launch", "azure", "standard", "token", posted=posted)
            self.assertNotIn('list="choices_AZURE_VM_SIZE"', fallback)
            self.assertIn("Could not load VM sizes. Enter known values manually.", fallback)
            self.assertIn('list="choices_AZURE_SSH_KEY_NAME"', fallback)

    def test_gcp_choices_follow_zone_and_network(self):
        calls = []
        def query(cloud, project, *flags):
            calls.append(flags)
            if flags == ("--zones", "--networks"):
                return {
                    "zones": [{"name": "zone-a"}],
                    "networks": [{"name": "private"}],
                }
            if flags == ("--machine-types", "--subnetworks", "--addresses", "--zone", "zone-a", "--network", "private"):
                return {
                    "machine_types": [{"name": "medium"}],
                    "subnetworks": [{"name": "subnet-a"}],
                    "addresses": [{
                        "name": "operator-address", "address": "203.0.113.20",
                        "network_tier": "PREMIUM",
                    }],
                }
            return None
        with patch.object(facts, "query", side_effect=query):
            found, defaults, missing = facts.choices("gcp", "site", {"GCP_ZONE": "zone-a", "GCP_NETWORK": "private"})
            _, cleared_defaults, _ = facts.choices("gcp", "site", {"GCP_ZONE": "zone-a", "GCP_NETWORK": "private", "GCP_SUBNETWORK": ""})
        self.assertEqual(found["GCP_MACHINE_TYPE"][0][0], "medium")
        self.assertEqual(found["GCP_SUBNETWORK"][0][0], "subnet-a")
        self.assertEqual(found["GCP_STATIC_ADDRESS"][0], (
            "operator-address", "203.0.113.20 · operator-address, PREMIUM"))
        self.assertEqual(defaults["GCP_SUBNETWORK"], "subnet-a")
        self.assertNotIn("GCP_SUBNETWORK", cleared_defaults)
        self.assertEqual(calls[:2], [
            ("--zones", "--networks"),
            ("--machine-types", "--subnetworks", "--addresses", "--zone", "zone-a", "--network", "private"),
        ])
        self.assertFalse(missing)

    def test_gcp_static_address_picker_displays_the_ip(self):
        choices = {"GCP_STATIC_ADDRESS": [
            ("operator-address", "203.0.113.20 · operator-address, PREMIUM"),
        ]}
        catalog = type("Catalog", (), {
            "vm_names": [],
            "migrations": lambda self, project: [],
        })()
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "launch_choices", return_value=(choices, {}, [])), \
             patch.object(app, "LaunchCatalog", return_value=catalog):
            form = app.form_html(
                "launch", "gcp", "standard", "token",
                posted={"GCP_TARGET_PROJECT": "site"},
            )
        self.assertIn(
            '<option value="operator-address">203.0.113.20 · operator-address, PREMIUM</option>',
            form,
        )
        self.assertNotIn('list="choices_GCP_STATIC_ADDRESS"', form)

    def test_unlisted_chosen_address_stays_selected(self):
        cases = {
            "aws": ("AWS_ELASTIC_IP_ALLOCATION_ID", "eipalloc-one", "eipalloc-gone"),
            "azure": ("AZURE_PUBLIC_IP_NAME", "pip-one", "pip-gone"),
            "gcp": ("GCP_STATIC_ADDRESS", "address-one", "address-gone"),
        }
        catalog = type("Catalog", (), {
            "vm_names": [],
            "migrations": lambda self, project: [],
        })()
        for cloud, (field, listed, chosen) in cases.items():
            with self.subTest(cloud=cloud), \
                 patch.object(app, "targets", return_value=["site"]), \
                 patch.object(app, "launch_choices",
                              return_value=({field: [(listed, listed + " label")]}, {}, [])), \
                 patch.object(app, "LaunchCatalog", return_value=catalog), \
                 patch.object(app, "catalog_vms", return_value=[]):
                form = app.form_html(
                    "launch", cloud, "standard", "token",
                    posted={app.target_key(cloud): "site", field: chosen},
                )
                self.assertIn(
                    f'<option value="{chosen}" selected>{chosen} (chosen earlier, no longer available)</option>',
                    form)
                self.assertIn(f'<option value="{listed}">', form)

    def test_openstack_project_choices(self):
        data = {"flavors": [{"name": "small"}], "networks": [{"name": "internal"}],
                "keypairs": [{"name": "cloud"}],
                "security_groups": [{"name": "default", "id": "group-id"}]}
        with patch.object(facts, "query", return_value=data):
            found, _, missing = facts.choices("openstack", "site", {})
        self.assertEqual(found["OS_FLAVOR"][0][0], "small")
        self.assertEqual(found["OS_SECURITY_GROUPS_JSON"][0][0], "default")
        self.assertEqual(found["OS_SECURITY_GROUP_IDS_JSON"][0][0], "group-id")
        self.assertFalse(missing)

    def test_selected_security_groups_become_wrapper_json(self):
        posted = {name: forms.F[name].default for name in forms.exported_fields("launch", "aws")}
        posted.update(AWS_TARGET_PROJECT="site", VM_NAME="vm1", AWS_SUBNET_ID="subnet-one")
        posted["_pick_AWS_SECURITY_GROUPS_JSON"] = ["sg-one", "sg-two"]
        available = {"AWS_SECURITY_GROUPS_JSON": [("sg-one", "One"), ("sg-two", "Two")]}
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "catalog_vms", return_value=["vm1"]), \
             patch.object(app, "launch_choices", return_value=(available, {}, [])):
            values, errors = app.validate("launch", "aws", "standard", posted)
        self.assertFalse(errors)
        self.assertEqual(json.loads(values["AWS_SECURITY_GROUPS_JSON"]), ["sg-one", "sg-two"])

    TWO_NIC_RUN = {"vm_name": "vm1", "clone_name": "run-1", "target_platform": "openstack",
                   "artifact_manifest": {"source_mac_addresses": ["00:50:56:aa:00:01", "00:50:56:aa:00:02"]}}

    def openstack_launch_post(self, **extra):
        posted = {name: forms.F[name].default for name in forms.exported_fields("launch", "openstack")}
        posted.update(OS_PROJECT_NAME="site", VM_NAME="vm1", MIGRATION_ID="run-1",
                      OS_SECURITY_GROUPS_JSON='["default"]', OS_AUTO_IP="false")
        posted.update(extra)
        return posted

    def validate_openstack_launch(self, posted, run=None):
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "catalog_migrations", return_value=[run or self.TWO_NIC_RUN]), \
             patch.object(app, "launch_choices", return_value=({"OS_SECURITY_GROUPS_JSON": [("default", "default")]}, {}, [])):
            return app.validate("launch", "openstack", "standard", posted)

    def test_two_nic_source_defaults_to_one_network_per_nic(self):
        values, errors = self.validate_openstack_launch(self.openstack_launch_post(
            _nic_network_1="net-a", _nic_network_2="net-b"))
        self.assertFalse(errors)
        self.assertEqual(json.loads(values["OS_NICS_JSON"]), [{"net-name": "net-a"}, {"net-name": "net-b"}])

    def test_catalog_vms_lists_completed_migrations_for_the_cloud(self):
        rows = [{"target_platform": "aws", "status": "completed", "vm_name": "web"},
                {"target_platform": "aws", "status": "completed", "vm_name": "web"},
                {"target_platform": "aws", "status": "completed", "vm_name": "db"},
                {"target_platform": "aws", "status": "retired", "vm_name": "old"},
                {"target_platform": "gcp", "status": "completed", "vm_name": "other"},
                {"target_platform": "aws", "status": "completed"},
                "not a row"]
        with tempfile.TemporaryDirectory() as temp, patch.object(app, "CATALOG_DIR", Path(temp)):
            self.assertEqual(app.catalog_vms("aws"), [])
            (Path(temp) / "migration-catalog.json").write_text(
                json.dumps({"schema_version": 1, "migrations": rows}))
            self.assertEqual(app.catalog_vms("aws"), ["db", "web"])

    def test_inline_user_data_may_use_templates(self):
        # cloud-init Jinja user data is legitimate; the wrapper writes it to a
        # file instead of passing it with -e.
        user_data = "## template: jinja\n#cloud-config\nhostname: {{ v1.local_hostname }}"
        _, errors = self.validate_openstack_launch(self.openstack_launch_post(
            OS_USER_DATA=user_data, _nic_multi="no"))
        self.assertFalse(errors)

    def test_nic_networks_reject_template_syntax(self):
        _, errors = self.validate_openstack_launch(self.openstack_launch_post(
            _nic_network_1="net-a", _nic_network_2="{{ net }}"))
        self.assertEqual(errors, [f"NIC networks {app.TEMPLATE_ERROR}"])

    def test_two_nic_source_requires_a_network_for_each_nic(self):
        _, errors = self.validate_openstack_launch(self.openstack_launch_post(_nic_network_1="net-a"))
        self.assertTrue(any("every NIC" in error for error in errors))

    def test_two_nic_source_can_choose_a_single_nic(self):
        values, errors = self.validate_openstack_launch(self.openstack_launch_post(_nic_multi="no"))
        self.assertFalse(errors)
        self.assertEqual(values["OS_NICS_JSON"], "")

    def test_two_nic_source_checks_fixed_ip_count(self):
        _, errors = self.validate_openstack_launch(self.openstack_launch_post(
            _nic_network_1="net-a", _nic_network_2="net-b", OS_FIXED_IPS_JSON='["10.0.0.5"]'))
        self.assertTrue(any("exactly 2" in error for error in errors))

    def test_source_without_mac_metadata_keeps_single_nic_form(self):
        run = {**self.TWO_NIC_RUN, "artifact_manifest": {}}
        values, errors = self.validate_openstack_launch(self.openstack_launch_post(), run)
        self.assertFalse(errors)
        self.assertEqual(values["OS_NICS_JSON"], "")
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "catalog_migrations", return_value=[run]), \
             patch.object(app, "launch_choices", return_value=({}, {}, [])):
            form = app.form_html("launch", "openstack", "standard", "token",
                                 posted={"OS_PROJECT_NAME": "site"}, user="operator")
        self.assertNotIn("_nic_multi", form)

    def test_two_nic_source_form_offers_yes_preselected(self):
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "catalog_migrations", return_value=[self.TWO_NIC_RUN]), \
             patch.object(app, "launch_choices", return_value=({"OS_NETWORK": [("net-a", "net-a")]}, {}, [])):
            form = app.form_html("launch", "openstack", "standard", "token",
                                 posted={"OS_PROJECT_NAME": "site"}, user="operator")
        self.assertIn("Source VM had 2 NICs", form)
        self.assertIn('<option value="yes" selected>Yes - create 2 NICs</option>', form)
        self.assertIn('name="_nic_network_1"', form)
        self.assertIn('name="_nic_network_2"', form)
        self.assertIn('id="_nic_network_1" name="_nic_network_1" type="text" value="Ext-Net"', form)
        self.assertIn('id="_nic_network_2" name="_nic_network_2" type="text" value=""', form)
        self.assertIn("00:50:56:aa:00:02", form)

    def test_login_and_pages(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            # init_state() creates INPUT_DIR and sets ANSIBLE_LOCAL_TEMP: keep
            # both inside the temp dir and restore the environment afterwards.
            with patch.multiple(app, STATE=state, USERS=state / "users.json", KEY=state / "session.key",
                                DB=state / "jobs.sqlite3", INPUT_DIR=state / "web-inputs",
                                VAULT_DIR=state / "vaults", CATALOG_DIR=state / "catalogs"), \
                 patch.dict(os.environ):
                app.init_state()
                stored = app.password_hash("sample-password-123")
                app.USERS.write_text(json.dumps({"operator": stored}) + "\n")
                handler = object.__new__(app.Handler)
                handler.headers = Message()
                handler.wfile = io.BytesIO()
                handler.send_response = lambda status: None
                handler.send_header = lambda key, value: None
                handler.end_headers = lambda: None
                handler.path = "/login"
                handler.do_GET()
                self.assertIn("Sign in", handler.wfile.getvalue().decode())
                csrf = "test-csrf"
                session = app.session_token("operator", stored, csrf, time.time() + 600)
                handler.headers["Cookie"] = "session=" + session
                handler.wfile = io.BytesIO()
                handler.path = "/"
                handler.do_GET()
                self.assertIn("Move with clarity", handler.wfile.getvalue().decode())
                handler.wfile = io.BytesIO()
                handler.path = "/new/migrate/aws/standard"
                handler.do_GET()
                markup = handler.wfile.getvalue().decode()
                self.assertIn("Choose a project", markup)
                with patch.object(app, "targets", return_value=["site"]), \
                     patch.object(app, "vault_keys", return_value=["source"]):
                    handler.wfile = io.BytesIO()
                    handler.path = "/new/migrate/aws/standard?project=site"
                    handler.do_GET()
                    markup = handler.wfile.getvalue().decode()
                    self.assertIn("Quiesce snapshot", markup)
                    self.assertIn("Queue migrate", markup)
                with patch.object(app, "targets", return_value=["site"]), \
                     patch.object(app, "launch_choices", return_value=({}, {}, [])), \
                     patch.object(app, "catalog_vms", return_value=["vm1"]):
                    handler.wfile = io.BytesIO()
                    handler.path = "/new/launch/aws/standard"
                    handler.do_GET()
                    self.assertIn("Choose a project", handler.wfile.getvalue().decode())
                    handler.wfile = io.BytesIO()
                    handler.path = "/new/launch/aws/standard?project=site"
                    handler.do_GET()
                    self.assertIn("Queue launch", handler.wfile.getvalue().decode())
                job_id = app.enqueue("operator", "migrate", "aws", "standard",
                                     {"VM_NAME": "vm1", "AWS_TARGET_PROJECT": "site"})
                with app.db() as conn:
                    conn.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
                (state / f"job-{job_id}.log").write_text("Migration is progressing\n")
                handler.wfile = io.BytesIO()
                handler.path = f"/jobs/{job_id}"
                handler.do_GET()
                self.assertIn("Migration is progressing", handler.wfile.getvalue().decode())

    def test_validate_skips_launch_choices_without_group_checkboxes(self):
        posted = {name: forms.F[name].default for name in forms.exported_fields("launch", "azure")}
        posted.update(AZURE_TARGET_PROJECT="site", VM_NAME="vm1",
                      AZURE_SSH_SOURCE_PREFIX="203.0.113.1/32")
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "catalog_vms", return_value=["vm1"]), \
             patch.object(app, "launch_choices") as lookup:
            _, errors = app.validate("launch", "azure", "standard", posted)
        self.assertFalse(errors)
        lookup.assert_not_called()

    def test_facts_query_forwards_artifact_root(self):
        captured = {}
        def fake_run(command, **kwargs):
            captured["env"] = kwargs["env"]
            return type("Completed", (), {"stdout": '{"subnets": []}'})()
        facts.forget("aws", "site")
        with patch.dict(os.environ, {"ARTIFACT_ROOT": "/custom/artifacts"}, clear=False), \
             patch.object(facts.subprocess, "run", side_effect=fake_run):
            data = facts.query("aws", "site", "--subnets")
        self.assertEqual(data, {"subnets": []})
        self.assertEqual(captured["env"].get("ARTIFACT_ROOT"), "/custom/artifacts")
        facts.forget("aws", "site")

if __name__ == "__main__":
    unittest.main()
