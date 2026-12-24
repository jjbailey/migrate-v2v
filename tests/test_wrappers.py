#!/usr/bin/env python3
# tests/test_wrappers.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""How the bin/ wrappers turn environment variables into ansible -e options.

Each wrapper runs for real, down through bin/run-playbook.sh and
bin/ansible-run.sh, but a stub ansible-playbook first on PATH records its
argv instead of running anything.
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"

STUB = """#!/bin/sh
python3 -c 'import json, sys; json.dump(sys.argv[1:], open(sys.argv[1], "w"))' \
    "$WRAPPER_TEST_ARGV" "$@"
"""

class WrapperTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        stub_bin = self.tmp / "stub-bin"
        stub_bin.mkdir()
        stub = stub_bin / "ansible-playbook"
        stub.write_text(STUB)
        stub.chmod(0o755)
        # The standard migrate wrappers need ovftool on PATH or they try to
        # download it (ansible-run.sh), which a unit test must never do.
        ovftool = stub_bin / "ovftool"
        ovftool.write_text("#!/bin/sh\nexit 0\n")
        ovftool.chmod(0o755)
        self.argv_file = self.tmp / "argv.json"
        # An empty HOME has no ~/.dib-vault-pass, so ansible-run.sh
        # appends --ask-vault-pass, which the stub ignores.
        home = self.tmp / "home"
        home.mkdir()
        self.base_env = {
            "PATH": f"{stub_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(home),
            "WRAPPER_TEST_ARGV": str(self.argv_file),
        }

    def run_wrapper(self, script, env=None, args=(), expect_success=True, cwd=None):
        result = subprocess.run(
            [str(BIN / script), *args],
            env={**self.base_env, **(env or {})},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            check=False, timeout=60, cwd=cwd,
        )
        if expect_success:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def recorded_argv(self):
        argv = json.loads(self.argv_file.read_text())
        # argv[0] is the stub's own output path.
        return argv[1:]

    def extra_vars(self):
        """Merge every -e in order, as ansible does (later ones win)."""
        argv = self.recorded_argv()
        merged = {}
        for index, arg in enumerate(argv):
            if arg != "-e":
                continue
            value = argv[index + 1]
            # Every value must be a JSON object, never key=value, which
            # ansible would split on whitespace.
            self.assertTrue(value.startswith("{"), value)
            merged.update(json.loads(value))
        return merged

class MigrateWrapperTests(WrapperTestCase):
    SCRIPTS = {
        "migrate-aws-vm.sh": "playbooks/migrate-aws-vm.yml",
        "migrate-azure-vm.sh": "playbooks/migrate-azure-vm.yml",
        "migrate-azure-vm-vddk.sh": "playbooks/migrate-azure-vm-vddk.yml",
        "migrate-gcp-vm.sh": "playbooks/migrate-gcp-vm.yml",
        "migrate-openstack-vm.sh": "playbooks/migrate-openstack-vm.yml",
        "migrate-openstack-vm-vddk.sh": "playbooks/migrate-openstack-vm-vddk.yml",
    }

    def test_values_with_spaces_arrive_whole(self):
        for script, playbook in self.SCRIPTS.items():
            with self.subTest(script=script):
                self.run_wrapper(script, {
                    "VM_NAME": "Web Server 01",
                    "VCENTER_DATACENTER": "DC One",
                    "OS_PROJECT_NAME": "project a",
                    "GCP_TARGET_PROJECT": "project a",
                    "AWS_TARGET_PROJECT": "account a",
                    "AZURE_TARGET_PROJECT": "project a",
                })
                argv = self.recorded_argv()
                self.assertEqual(argv[0], playbook)
                extra = self.extra_vars()
                self.assertEqual(extra["vm_name"], "Web Server 01")
                self.assertEqual(extra["datacenter"], "DC One")
                self.assertEqual(extra["quiesce_snapshot"], "true")
                self.assertNotIn("vsphere_target_vcenter", extra)
                self.assertNotIn("validate_certs", extra)

    def test_artifact_root_defaults_to_work_migrate_v2v(self):
        for script in self.SCRIPTS:
            with self.subTest(script=script):
                self.run_wrapper(script, {"VM_NAME": "vm"})
                self.assertEqual(
                    self.extra_vars()["artifact_root"], "/work/migrate-v2v")
                self.run_wrapper(script, {
                    "VM_NAME": "vm", "ARTIFACT_ROOT": "/srv/my artifacts"})
                self.assertEqual(
                    self.extra_vars()["artifact_root"], "/srv/my artifacts")

    def test_relative_paths_resolve_from_the_callers_directory(self):
        # The wrappers cd to the repository before ansible runs.
        caller = self.tmp / "caller dir"
        caller.mkdir()
        (caller / "pw").write_text("secret\n")
        self.run_wrapper("migrate-openstack-vm.sh", {
            "VM_NAME": "vm", "ARTIFACT_ROOT": "runs",
            "VAULT_PASSWORD_FILE": "pw"}, cwd=caller)
        self.assertEqual(self.extra_vars()["artifact_root"], str(caller / "runs"))
        argv = self.recorded_argv()
        self.assertEqual(argv[argv.index("--vault-password-file") + 1], str(caller / "pw"))

    def test_vcenter_wins_over_datacenter(self):
        self.run_wrapper("migrate-aws-vm.sh", {
            "VM_NAME": "vm", "VSPHERE_TARGET_VCENTER": "vc one",
            "VCENTER_DATACENTER": "dc"})
        extra = self.extra_vars()
        self.assertEqual(extra["vsphere_target_vcenter"], "vc one")
        self.assertNotIn("datacenter", extra)

    def test_vddk_options(self):
        self.run_wrapper("migrate-openstack-vm-vddk.sh", {
            "VM_NAME": "vm", "BACKEND": "curl", "COMPRESS": "true",
            "GUEST_CONVERT": "true", "VIRTIO_WIN": "/iso/virtio win.iso",
            "VCENTER_CA_BUNDLE": "/etc/ssl/my ca.pem"})
        extra = self.extra_vars()
        self.assertEqual(extra["vddk_backend"], "curl")
        self.assertEqual(extra["openstack_convert_compress"], "true")
        self.assertEqual(extra["openstack_guest_convert"], "true")
        self.assertEqual(extra["openstack_virtio_win"], "/iso/virtio win.iso")
        self.assertEqual(extra["vddk_ca_bundle"], "/etc/ssl/my ca.pem")
        self.assertNotIn("vddk_require_cbt", extra)
        self.assertNotIn("discard_run_id", extra)

    def test_guest_convert_is_off_unless_asked_for(self):
        self.run_wrapper("migrate-openstack-vm-vddk.sh", {"VM_NAME": "vm"})
        extra = self.extra_vars()
        self.assertNotIn("openstack_guest_convert", extra)
        self.assertNotIn("openstack_virtio_win", extra)

    def test_azure_vddk_options(self):
        self.run_wrapper("migrate-azure-vm-vddk.sh", {
            "VM_NAME": "vm", "AZURE_TARGET_PROJECT": "sub a", "BACKEND": "vddk",
            "REQUIRE_CBT": "true", "DISCARD_RUN_ID": "123"})
        extra = self.extra_vars()
        self.assertEqual(extra["azure_target_project"], "sub a")
        self.assertEqual(extra["vddk_backend"], "vddk")
        self.assertEqual(extra["vddk_require_cbt"], "true")
        self.assertEqual(extra["discard_run_id"], "123")
        self.assertNotIn("vddk_ca_bundle", extra)

    def test_standard_wrappers_refuse_datastore_direct_options(self):
        for cloud in ("aws", "azure", "gcp", "openstack"):
            with self.subTest(cloud=cloud):
                result = self.run_wrapper(
                    f"migrate-{cloud}-vm.sh",
                    {"VM_NAME": "vm", "VCENTER_CA_BUNDLE": "/etc/ssl/ca.pem"},
                    expect_success=False)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("VCENTER_CA_BUNDLE applies only to datastore-direct runs",
                              result.stderr)
                self.assertFalse(self.argv_file.exists())

    def test_standard_wrappers_discard_a_failed_run(self):
        for cloud in ("azure", "gcp", "openstack"):
            with self.subTest(cloud=cloud):
                self.run_wrapper(f"migrate-{cloud}-vm.sh",
                                 {"VM_NAME": "vm", "DISCARD_RUN_ID": "123"})
                self.assertEqual(self.extra_vars()["discard_run_id"], "123")
                self.argv_file.unlink()
                result = self.run_wrapper(
                    f"migrate-{cloud}-vm.sh", {"VM_NAME": "vm", "DISCARD_RUN_ID": "true"},
                    expect_success=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.argv_file.exists())

    def test_aws_refuses_a_discard(self):
        # Ignoring DISCARD_RUN_ID would start a new migration instead.
        result = self.run_wrapper("migrate-aws-vm.sh", {"VM_NAME": "vm", "DISCARD_RUN_ID": "123"},
                                  expect_success=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("DISCARD_RUN_ID does not apply to AWS", result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_standard_wrappers_accept_empty_datastore_direct_options(self):
        for cloud in ("aws", "azure", "gcp", "openstack"):
            with self.subTest(cloud=cloud):
                self.run_wrapper(f"migrate-{cloud}-vm.sh", {
                    "VM_NAME": "vm", "DISCARD_RUN_ID": "", "VCENTER_CA_BUNDLE": ""})
                self.assertEqual(self.extra_vars()["vm_name"], "vm")

    def test_extra_args_follow_the_wrapper_vars(self):
        self.run_wrapper(
            "migrate-aws-vm.sh", {"VM_NAME": "vm"},
            args=["-e", '{"vm_name": "override"}'])
        argv = self.recorded_argv()
        self.assertEqual(self.extra_vars()["vm_name"], "override")
        self.assertIn("-v", argv)

    def test_bad_bool_is_rejected(self):
        result = self.run_wrapper(
            "migrate-aws-vm.sh", {"VALIDATE_CERTS": "yes"},
            expect_success=False)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.argv_file.exists())

class LaunchWrapperTests(WrapperTestCase):
    def test_openstack_user_data_and_spaced_json(self):
        user_data = "#cloud-config\npackages:\n  - vim\nruncmd:\n  - echo 'a b'\n"
        self.run_wrapper("launch-openstack-instance.sh", {
            "VM_NAME": "Web Server 01",
            "OS_USER_DATA": user_data,
            "OS_PRESERVE_MAC": "true",
            "OS_MAC_ADDRESSES_JSON": '[ "aa:bb:cc:11:22:33", "aa:bb:cc:11:22:34" ]',
            "OS_FIXED_IPS_JSON": '[ "10.0.0.5", "10.0.0.6" ]',
            "OS_SECURITY_GROUPS_JSON": '[ "default", "web servers" ]',
            "OS_PROJECT_NAME": "project a",
        })
        extra = self.extra_vars()
        self.assertEqual(extra["vm_name"], "Web Server 01")
        # Inline user-data travels in a private temp file, never in argv.
        self.assertNotIn("openstack_user_data", extra)
        self.assertNotIn("runcmd", self.argv_file.read_text())
        self.assertIn("openstack_user_data_file", extra)
        self.assertFalse(Path(extra["openstack_user_data_file"]).exists())
        self.assertEqual(extra["openstack_mac_addresses"],
                         ["aa:bb:cc:11:22:33", "aa:bb:cc:11:22:34"])
        self.assertEqual(extra["openstack_fixed_ips"], ["10.0.0.5", "10.0.0.6"])
        self.assertEqual(extra["openstack_security_groups"], ["default", "web servers"])
        self.assertEqual(extra["openstack_target_project"], "project a")
        self.assertEqual(extra["openstack_preserve_mac"], "true")
        self.assertEqual(extra["openstack_key_name"], "cloud")
        self.assertNotIn("openstack_security_group_ids", extra)
        self.assertNotIn("openstack_nics", extra)

    def test_openstack_user_data_exclusive(self):
        result = self.run_wrapper("launch-openstack-instance.sh", {
            "VM_NAME": "vm", "OS_USER_DATA": "#cloud-config",
            "OS_USER_DATA_FILE": "/etc/hostname"}, expect_success=False)
        self.assertEqual(result.returncode, 2)

    def test_openstack_security_group_ids_clear_names(self):
        self.run_wrapper("launch-openstack-instance.sh", {
            "VM_NAME": "vm",
            "OS_SECURITY_GROUP_IDS_JSON": '[ "1111", "2222" ]'})
        extra = self.extra_vars()
        self.assertEqual(extra["openstack_security_groups"], [])
        self.assertEqual(extra["openstack_security_group_ids"], ["1111", "2222"])

    def test_openstack_empty_security_group_ids_keep_names(self):
        # The web form posts "[]" when no UUIDs are picked.
        for empty in ("", "[]", " [ ] "):
            with self.subTest(empty=empty):
                self.run_wrapper("launch-openstack-instance.sh", {
                    "VM_NAME": "vm", "OS_SECURITY_GROUPS_JSON": '["ssh", "web"]',
                    "OS_SECURITY_GROUP_IDS_JSON": empty})
                extra = self.extra_vars()
                self.assertEqual(extra["openstack_security_groups"], ["ssh", "web"])
                self.assertNotIn("openstack_security_group_ids", extra)

    def test_openstack_nics_clear_network(self):
        nics = '[ {"net-id": "n1", "v4-fixed-ip": "10.0.0.5"} ]'
        self.run_wrapper("launch-openstack-instance.sh", {
            "VM_NAME": "vm", "OS_NETWORK": "Ext-Net", "OS_NICS_JSON": nics})
        extra = self.extra_vars()
        self.assertEqual(extra["openstack_network"], "")
        self.assertEqual(extra["openstack_nics"],
                         [{"net-id": "n1", "v4-fixed-ip": "10.0.0.5"}])

    def test_openstack_dhcp_user_data_is_deprecated_but_accepted(self):
        result = self.run_wrapper("launch-openstack-instance.sh",
                                  {"VM_NAME": "vm", "OS_DHCP_USER_DATA": "true"})
        self.assertIn("OS_DHCP_USER_DATA is deprecated", result.stderr)
        self.assertEqual(self.extra_vars()["openstack_dhcp_user_data"], "true")

    def test_openstack_rejects_non_array_json(self):
        result = self.run_wrapper(
            "launch-openstack-instance.sh",
            {"VM_NAME": "vm", "OS_FIXED_IPS_JSON": '"10.0.0.5"'},
            expect_success=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.argv_file.exists())

    def test_aws(self):
        self.run_wrapper("launch-aws-instance.sh", {
            "VM_NAME": "Web Server 01",
            "AWS_SECURITY_GROUPS_JSON": '[ "sg-1", "sg-2" ]',
            "AWS_SUBNET_ID": "subnet-1",
            "AWS_ELASTIC_IP_ALLOCATION_ID": "eipalloc-0123456789abcdef0"})
        extra = self.extra_vars()
        self.assertEqual(extra["vm_name"], "Web Server 01")
        self.assertEqual(extra["security_groups"], ["sg-1", "sg-2"])
        self.assertEqual(extra["vpc_subnet_id"], "subnet-1")
        self.assertEqual(extra["key_name"], "cloud")
        self.assertEqual(extra["elastic_ip_allocation_id"], "eipalloc-0123456789abcdef0")
        self.assertNotIn("instance_type", extra)

    def test_aws_public_ip_choice(self):
        base = {"VM_NAME": "vm", "AWS_SUBNET_ID": "subnet-1"}
        self.run_wrapper("launch-aws-instance.sh", {**base, "AWS_NO_PUBLIC_IP": "true"})
        self.assertEqual(self.extra_vars()["assign_public_ip"], "false")
        self.argv_file.unlink()
        self.run_wrapper("launch-aws-instance.sh", {**base, "AWS_NO_PUBLIC_IP": "false"})
        self.assertNotEqual(self.extra_vars().get("assign_public_ip"), "false")
        self.argv_file.unlink()
        result = self.run_wrapper(
            "launch-aws-instance.sh",
            {**base, "AWS_NO_PUBLIC_IP": "true",
             "AWS_ELASTIC_IP_ALLOCATION_ID": "eipalloc-0123456789abcdef0"},
            expect_success=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot be used", result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_aws_empty_key_name_launches_without_a_key_pair(self):
        # The launch dialog's "No key pair" choice exports AWS_KEY_NAME=''.
        self.run_wrapper("launch-aws-instance.sh", {
            "VM_NAME": "vm", "AWS_KEY_NAME": ""})
        self.assertNotIn("key_name", self.extra_vars())

    def test_gcp(self):
        key = self.tmp / "my key.pub"
        key.write_text("ssh-ed25519 AAAA test\n")
        self.run_wrapper("launch-gcp-instance.sh", {
            "VM_NAME": "Web Server 01",
            "GCP_TAGS_JSON": '[ "web", "ssh" ]',
            "GCP_NO_ADDRESS": "true",
            "GCP_SSH_KEY_FILE": str(key)})
        extra = self.extra_vars()
        self.assertEqual(extra["vm_name"], "Web Server 01")
        self.assertEqual(extra["gcp_tags"], ["web", "ssh"])
        self.assertEqual(extra["gcp_no_address"], "true")
        self.assertEqual(extra["gcp_network"], "default")
        self.assertEqual(extra["gcp_ssh_public_key_file"], str(key))
        self.assertEqual(extra["gcp_ssh_user"], "cloudinit")

    def test_gcp_static_address(self):
        self.run_wrapper("launch-gcp-instance.sh", {
            "VM_NAME": "vm", "GCP_STATIC_ADDRESS": "operator-address"})
        self.assertEqual(self.extra_vars()["gcp_static_address"], "operator-address")

    def test_gcp_static_address_conflicts_with_no_address(self):
        result = self.run_wrapper("launch-gcp-instance.sh", {
            "VM_NAME": "vm", "GCP_STATIC_ADDRESS": "operator-address",
            "GCP_NO_ADDRESS": "true"}, expect_success=False)
        self.assertIn("cannot be used", result.stderr)

    def test_azure(self):
        key = self.tmp / "my key.pub"
        key.write_text("ssh-ed25519 AAAA test\n")
        self.run_wrapper("launch-azure-instance.sh", {
            "VM_NAME": "Web Server 01",
            "AZURE_TARGET_PROJECT": "sub a",
            "AZURE_VM_SIZE": "Standard_B2s_v2",
            "AZURE_NO_PUBLIC_IP": "true",
            "AZURE_SSH_KEY_FILE": str(key)})
        argv = self.recorded_argv()
        self.assertEqual(argv[0], "playbooks/launch-azure-instance.yml")
        extra = self.extra_vars()
        self.assertEqual(extra["vm_name"], "Web Server 01")
        self.assertEqual(extra["azure_target_project"], "sub a")
        self.assertEqual(extra["azure_vm_size"], "Standard_B2s_v2")
        self.assertEqual(extra["azure_no_public_ip"], "true")
        self.assertEqual(extra["azure_ssh_public_key_file"], str(key))
        self.assertEqual(extra["azure_ssh_key_name"], "cloud")
        self.assertNotIn("azure_admin_username", extra)

    def test_azure_existing_public_ip(self):
        self.run_wrapper("launch-azure-instance.sh", {
            "VM_NAME": "vm", "AZURE_PUBLIC_IP_NAME": "operator-pip"})
        self.assertEqual(self.extra_vars()["azure_public_ip_name"], "operator-pip")

    def test_azure_existing_public_ip_conflicts_with_no_public_ip(self):
        result = self.run_wrapper("launch-azure-instance.sh", {
            "VM_NAME": "vm", "AZURE_PUBLIC_IP_NAME": "operator-pip",
            "AZURE_NO_PUBLIC_IP": "true"}, expect_success=False)
        self.assertIn("cannot be used", result.stderr)

    def test_azure_defaults_to_the_cloud_key_resource(self):
        self.run_wrapper("launch-azure-instance.sh", {"VM_NAME": "vm"})
        extra = self.extra_vars()
        self.assertEqual(extra["azure_ssh_key_name"], "cloud")
        self.assertNotIn("azure_ssh_public_key_file", extra)

    def test_azure_key_name_override(self):
        self.run_wrapper("launch-azure-instance.sh", {
            "VM_NAME": "vm", "AZURE_SSH_KEY_NAME": "other key"})
        self.assertEqual(self.extra_vars()["azure_ssh_key_name"], "other key")

    def test_azure_rejects_an_unreadable_key(self):
        self.run_wrapper("launch-azure-instance.sh", {
            "VM_NAME": "vm", "AZURE_SSH_KEY_FILE": str(self.tmp / "missing.pub")},
            expect_success=False)

    def test_gcp_defaults_leave_tags_out(self):
        self.run_wrapper("launch-gcp-instance.sh", {"VM_NAME": "vm"})
        extra = self.extra_vars()
        self.assertNotIn("gcp_tags", extra)
        self.assertNotIn("gcp_no_address", extra)
        self.assertNotIn("gcp_ssh_user", extra)

class StageV2vTests(WrapperTestCase):
    def test_values_with_spaces(self):
        self.run_wrapper("stage-v2v.sh", args=[
            "-c", "vc one", "-H", "vm1", "-u", "admin user",
            "-k", "/keys/my key"])
        argv = self.recorded_argv()
        self.assertEqual(argv[0], "playbooks/stage-v2v.yml")
        extra = self.extra_vars()
        self.assertEqual(extra, {
            "vsphere_target_vcenter": "vc one",
            "ssh_username": "admin user",
            "ssh_private_key_file": "/keys/my key",
        })

    def test_stage_usage_without_vault_dir(self):
        env = {k: v for k, v in self.base_env.items() if k != "MIGRATE_V2V_VAULT_DIR"}
        for args, code, stream in ((["-h"], 0, "stdout"), ([], 2, "stderr")):
            result = subprocess.run(
                [str(BIN / "stage-v2v.sh"), *args], env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                check=False, timeout=60)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertIn("Usage:", getattr(result, stream))

    def test_stage_rejects_inventory_metacharacters(self):
        for args in (["-H", "web[01:03]"], ["-H", "a=b"], ["-H", "a#b"],
                     ["-H", "vm", "-a", "10.0.0.1 x"], ["-H", "vm", "-a", "a=b"]):
            result = self.run_wrapper(
                "stage-v2v.sh", args=["-c", "vc", *args], expect_success=False)
            self.assertEqual(result.returncode, 2, args)

    def test_stage_anchors_relative_key_file(self):
        self.run_wrapper("stage-v2v.sh", args=["-c", "vc", "-H", "vm", "-k", "key"],
                         cwd=self.tmp)
        self.assertEqual(self.extra_vars()["ssh_private_key_file"],
                         str(self.tmp / "key"))

class ExecWithStdinEnvTests(unittest.TestCase):
    """bin/exec-with-stdin-env.sh: secrets arrive on stdin, not in argv."""

    SHOW = 'printf "%s|%s|%s" "$A" "$B" "${C-unset}"'

    def run_helper(self, stdin, *argv, inherited=None):
        env = {key: value for key, value in os.environ.items() if key not in {"A", "B", "C"}}
        env.update(inherited or {})
        return subprocess.run([str(BIN / "exec-with-stdin-env.sh"), *argv], input=stdin,
                              capture_output=True, text=True, env=env, check=False)

    def test_exports_one_line_per_name_and_skips_empty_lines(self):
        result = self.run_helper("one two\n\n", "A", "B", "C", "--", "sh", "-c", self.SHOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "one two||unset")

    def test_empty_lines_keep_inherited_values(self):
        # The AWS upload sends three empty lines when the vault has no keys;
        # the operator's exported credentials must reach the CLI unchanged.
        result = self.run_helper("\n\n\n", "A", "B", "C", "--", "sh", "-c", self.SHOW,
                                 inherited={"A": "env-a", "B": "env-b", "C": "env-c"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "env-a|env-b|env-c")
        self.assertEqual(result.stderr, "")

    def test_stdin_values_replace_inherited_values(self):
        result = self.run_helper("new-a\nnew-b\n\n", "A", "B", "C", "--", "sh", "-c", self.SHOW,
                                 inherited={"A": "env-a", "C": "env-c"})
        self.assertEqual(result.stdout, "new-a|new-b|env-c")

    def test_last_line_without_newline_is_read_without_warning(self):
        result = self.run_helper("x\ny", "A", "B", "--", "sh", "-c", self.SHOW)
        self.assertEqual(result.stdout, "x|y|unset")
        self.assertEqual(result.stderr, "")

    def test_missing_lines_warn_and_keep_inherited_values(self):
        result = self.run_helper("x\n", "A", "B", "--", "sh", "-c", self.SHOW,
                                 inherited={"B": "env-b"})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "x|env-b|unset")
        self.assertIn("stdin ended before a value for B", result.stderr)

    def test_rejects_bad_names_and_missing_command(self):
        self.assertEqual(self.run_helper("", "1BAD", "--", "true").returncode, 2)
        self.assertEqual(self.run_helper("", "A", "--").returncode, 2)
        self.assertEqual(self.run_helper("", "--", "true").returncode, 2)

class VaultPasswordFileTests(WrapperTestCase):
    """Which vault password ansible-run.sh hands to ansible-playbook."""

    def write_password(self, relative):
        path = Path(self.base_env["HOME"]) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("secret\n")
        return str(path)

    def vault_args(self, env=None):
        result = self.run_wrapper("ansible-run.sh", env, args=["playbooks/x.yml"])
        return self.recorded_argv()[1:], result.stderr

    def test_no_password_file_prompts(self):
        self.assertEqual(self.vault_args()[0], ["--ask-vault-pass"])

    def test_default_file(self):
        path = self.write_password(".dib-vault-pass")
        self.assertEqual(self.vault_args()[0], ["--vault-password-file", path])

    def test_environment_wins_over_default(self):
        self.write_password(".dib-vault-pass")
        path = self.write_password("elsewhere/pass")
        args = self.vault_args({"VAULT_PASSWORD_FILE": path})[0]
        self.assertEqual(args, ["--vault-password-file", path])

    def test_missing_environment_file_fails_instead_of_falling_back(self):
        self.write_password(".dib-vault-pass")
        result = self.run_wrapper("ansible-run.sh", {"VAULT_PASSWORD_FILE": str(self.tmp / "typo")},
                                  args=["playbooks/x.yml"], expect_success=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("VAULT_PASSWORD_FILE", result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_ansible_vault_environment_is_left_to_ansible(self):
        self.write_password(".dib-vault-pass")
        for name in ("ANSIBLE_VAULT_PASSWORD_FILE", "ANSIBLE_VAULT_IDENTITY_LIST"):
            with self.subTest(name=name):
                self.assertEqual(self.vault_args({name: "dev@/somewhere"})[0], [])

class EditVaultPasswordTests(WrapperTestCase):
    """edit-vault.sh resolves the vault password the way ansible-run.sh does."""

    def setUp(self):
        super().setUp()
        stub = self.tmp / "stub-bin" / "ansible-vault"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.base_env["DIB7_VENV_BIN"] = str(self.tmp / "no-venv")
        self.base_env["VAULT"] = str(self.tmp / "vaults" / "aws.yml")

    def test_missing_environment_file_fails_instead_of_falling_back(self):
        home = Path(self.base_env["HOME"])
        (home / ".dib-vault-pass").write_text("secret\n")
        result = self.run_wrapper("aws-vault.sh", {"VAULT_PASSWORD_FILE": str(self.tmp / "typo")},
                                  expect_success=False)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.argv_file.exists())

    def test_ansible_vault_environment_adds_no_password_option(self):
        self.run_wrapper("aws-vault.sh", {"ANSIBLE_VAULT_PASSWORD_FILE": str(self.tmp / "pass")})
        self.assertEqual(self.recorded_argv(),
                         ["create", "--encrypt-vault-id=default", self.base_env["VAULT"]])

if __name__ == "__main__":
    unittest.main()
