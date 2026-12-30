#!/usr/bin/env python3
# tests/test_launch_dialogs.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Check launch dialog command generation without contacting cloud APIs."""

import json
import os
import pty
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
FAKE_DIALOG = r'''#!/usr/bin/env python3
import os
import sys

args = sys.argv[1:]

def next_answer(name, default):
    # TEST_<name>_SEQUENCE answers successive asks in order (state in a file).
    sequence = os.environ.get(f'TEST_{name}_SEQUENCE')
    if sequence is None:
        return default
    state = os.path.join(os.environ['TMPDIR'], f'{name}.asked')
    asked = int(open(state).read()) if os.path.exists(state) else 0
    open(state, 'w').write(str(asked + 1))
    answers = sequence.split(',')
    return answers[min(asked, len(answers) - 1)]

if '--msgbox' in args and os.environ.get('TEST_MSG_LOG'):
    with open(os.environ['TEST_MSG_LOG'], 'a') as log:
        log.write(args[args.index('--msgbox') + 1] + '\n')
if '--inputbox' in args:
    prompt = args[args.index('--inputbox') + 1]
    # TEST_ECHO_DEFAULTS lists prompts answered with the offered default.
    echo_defaults = [name for name in os.environ.get('TEST_ECHO_DEFAULTS', '').split(',') if name]
    if any(name in prompt for name in echo_defaults):
        position = args.index('--inputbox') + 4
        print(args[position] if position < len(args) else '', file=sys.stderr, end='')
        raise SystemExit(0)
    values = {
        'Allow RDP from': os.environ.get('TEST_RDP_SOURCE', ''),
        'Allow SSH from': os.environ.get('TEST_SSH_SOURCE', '203.0.113.10/32'),
        'Azure VM name': os.environ.get('TEST_INSTANCE_NAME', ''),
        'EC2 instance Name tag': os.environ.get('TEST_INSTANCE_NAME', ''),
        'GCP instance name': os.environ.get('TEST_INSTANCE_NAME', ''),
        'OpenStack server name': os.environ.get('TEST_INSTANCE_NAME', ''),
        'VM name': "Web Server's 01",
        'AWS subnet': 'subnet-123',
        'Security group names or IDs': 'default,web',
        'Security groups as a JSON array of names': '["default","web"]',
        'EC2 key pair': 'cloud',
        'VM size': os.environ.get('TEST_MANUAL_VM_SIZE', 'Standard_B2s_v2'),
        'Admin user': 'azureuser',
        'SSH public key resource': 'cloud',
        'SSH public key file': os.environ.get('TEST_KEY', ''),
        'GCP zone': 'us-central1-a',
        'Machine type': 'e2-standard-2',
        'Network:': 'default',
        'Subnetwork': '',
        'Network tags': 'web,ssh',
        'OpenStack flavor': 's1-8',
        'SSH key pair name': next_answer('KEY_NAME', 'cloud') if 'SSH key pair name' in prompt else None,
        'OpenStack network name': 'Ext-Net',
        'Network UUID': '',
        'Custom NIC definitions': next_answer('NICS', os.environ.get('TEST_NICS', '')) if 'Custom NIC definitions' in prompt else None,
    }
    value = next((value for name, value in values.items() if name in prompt), None)
    if value is None and 'Which ' in prompt:
        value = 'target one'
    if value is None:
        raise SystemExit(f'Unhandled input: {prompt}')
    print(value, file=sys.stderr, end='')
elif '--radiolist' in args:
    prompt = args[args.index('--radiolist') + 1]
    def security_group_mode():
        # TEST_SG_SEQUENCE answers successive asks in order (state in a file).
        sequence = os.environ.get('TEST_SG_SEQUENCE')
        if not sequence:
            return 'none' if os.environ.get('TEST_PLATFORM') == 'openstack' else 'names'
        state = os.environ['TEST_SG_STATE']
        asked = int(open(state).read()) if os.path.exists(state) else 0
        open(state, 'w').write(str(asked + 1))
        answers = sequence.split(',')
        return answers[min(asked, len(answers) - 1)]
    choices = {
        'Which VM size': os.environ.get('TEST_PICK_VM_SIZE', '_other'),
        'Which Public IP': os.environ.get('TEST_PICK_PUBLIC_IP', '_new'),
        'Which external IP': 'default' if 'Which external IP' in prompt else None,
        'Which VM': '_other',
        'Which completed': '_other',
        'Which public address': os.environ.get('TEST_PICK_EIP', '_none'),
        'Which Windows license': 'default' if 'Which Windows license' in prompt else None,
        'Which security groups': security_group_mode() if 'Which security groups' in prompt else None,
        'Which instance type': '_blank',
        'How should the new instance get': 'dhcp',
        'How should MAC': os.environ.get('TEST_MAC_MODE', 'auto'),
        'How should SSH access': 'key',
        'Should cloud-init': 'none',
    }
    value = next((value for name, value in choices.items() if name in prompt), None)
    if value == 'default':
        # Accept the dialog's preselected row, as pressing Enter would.
        value = next(args[i - 2] for i, arg in enumerate(args) if arg == 'ON')
    if value is None:
        raise SystemExit(f'Unhandled radio: {prompt}')
    if 'Should cloud-init' in prompt and 'dhcp' in args:
        raise SystemExit('The deprecated DHCP user-data choice was offered')
    if 'Which VM size' in prompt and value != '_other':
        if value not in args or '4 vCPU, 16 GiB' not in args:
            raise SystemExit('Azure VM size and its specifications were not offered')
    print(value, file=sys.stderr, end='')
elif '--yesno' in args:
    prompt = args[args.index('--yesno') + 1]
    if os.environ.get('TEST_CANCEL') and prompt == 'External IP?':
        sys.exit(255)
    if prompt == 'External IP?' and os.environ.get('TEST_EXTERNAL_IP') == 'yes':
        sys.exit(0)
    if prompt == 'Public IP?':
        if os.environ.get('TEST_PUBLIC_IP_LOG'):
            with open(os.environ['TEST_PUBLIC_IP_LOG'], 'w') as log:
                log.write('default-no' if '--defaultno' in args else 'default-yes')
        sys.exit(1 if os.environ.get('TEST_PUBLIC_IP') == 'no' else 0)
    if 'Windows guest options' in prompt:
        default_yes = '--defaultno' not in args
        sys.exit(0 if default_yes or os.environ.get('TEST_RDP_SOURCE') else 1)
    if 'NICs on the source' in prompt:
        sys.exit(1 if os.environ.get('TEST_NIC_CONFIRM') == 'no' else 0)
    if prompt.startswith('Run the ') and os.environ.get('TEST_RUN_NOW'):
        sys.exit(0)
    sys.exit(0 if 'Use the shared launch network' in prompt or 'Request a floating' in prompt else 1)
'''

class LaunchDialogTests(unittest.TestCase):
    SCRIPTS = {
        "aws": "launch-aws-instance.sh",
        "azure": "launch-azure-instance.sh",
        "gcp": "launch-gcp-instance.sh",
        "openstack": "launch-openstack-instance.sh",
    }

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        stub_bin = self.tmp / "bin"
        stub_bin.mkdir()
        fake = stub_bin / "dialog"
        fake.write_text(FAKE_DIALOG)
        fake.chmod(0o755)
        timeout = stub_bin / "timeout"
        timeout.write_text('''#!/bin/sh
case "$*" in
    *azure-project-facts.py*--public-ips*)
        if [ -n "${TEST_PUBLIC_IPS:-}" ]; then
            printf '%s\\n' "$TEST_PUBLIC_IPS"
            exit 0
        fi
        ;;
    *gcp-project-facts.py*--addresses*)
        if [ -n "${TEST_GCP_ADDRESSES:-}" ]; then
            printf '%s\\n' "$TEST_GCP_ADDRESSES"
            exit 0
        fi
        ;;
    *azure-project-facts.py*--vm-sizes*)
        if [ -n "${TEST_VM_SIZES:-}" ]; then
            printf '%s\\n' "$TEST_VM_SIZES"
            exit 0
        fi
        ;;
esac
exit 1
''')
        timeout.chmod(0o755)
        ansible = stub_bin / "ansible-playbook"
        ansible.write_text("#!/bin/sh\npython3 -c 'import json,os,sys; json.dump(sys.argv[1:], open(os.environ[\"TEST_ARGV\"], \"w\"))' \"$@\"\nexit \"${TEST_ANSIBLE_STATUS:-0}\"\n")
        ansible.chmod(0o755)
        home = self.tmp / "home"
        home.mkdir()
        vault_dir = self.tmp / "vaults"
        vault_dir.mkdir()
        catalog_dir = self.tmp / "catalogs"
        catalog_dir.mkdir()
        key = self.tmp / "key.pub"
        key.write_text("ssh-ed25519 AAAA test\n")
        vault_password = self.tmp / "vault-password"
        vault_password.write_text("test-password\n")
        inherited = {name: os.environ[name] for name in
                     ("PATH", "LANG", "LC_ALL", "TERM") if name in os.environ}
        self.env = {
            **inherited,
            "PATH": f"{stub_bin}:{os.environ['PATH']}",
            "HOME": str(home),
            "TMPDIR": str(self.tmp),
            "ARTIFACT_ROOT": str(self.tmp / "artifacts"),
            "MIGRATE_V2V_VAULT_DIR": str(vault_dir),
            "MIGRATE_V2V_CATALOG_DIR": str(catalog_dir),
            "VAULT_PASSWORD_FILE": str(vault_password),
            "TEST_KEY": str(key),
            "TEST_ARGV": str(self.tmp / "argv.json"),
        }

    def run_dialog(self, platform, expect_status=0, **overrides):
        env = {**self.env, "TEST_PLATFORM": platform, **overrides}
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(BIN / f"launch-{platform}-dialog.sh",
                      [str(BIN / f"launch-{platform}-dialog.sh")], env)
        output = bytearray()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
        os.close(fd)
        _, status = os.waitpid(pid, 0)
        self.output = output.decode(errors="replace")
        self.assertEqual(os.waitstatus_to_exitcode(status), expect_status, self.output)
        return sorted(self.tmp.glob(f"launch-{platform}.*"))

    def test_each_dialog_generates_a_wrapper_command(self):
        for platform, wrapper in self.SCRIPTS.items():
            with self.subTest(platform=platform):
                files = self.run_dialog(platform)
                self.assertEqual(len(files), 1)
                command = files[0].read_text()
                self.assertIn("export VM_NAME='Web Server'\\''s 01'", command)
                self.assertIn(f"'{BIN / wrapper}'", command)
                self.assertIn("export INSTANCE_NAME=''", command)
                if platform == "aws":
                    self.assertIn("export AWS_INSTANCE_TYPE=''", command)
                elif platform == "azure":
                    self.assertIn("export AZURE_SSH_KEY_NAME='cloud'", command)
                    self.assertIn("export AZURE_SSH_KEY_FILE=''", command)
                    self.assertIn("export AZURE_SSH_SOURCE_PREFIX='203.0.113.10/32'", command)
                elif platform == "gcp":
                    self.assertIn("export GCP_SSH_KEY_FILE=''", command)
                subprocess.run(["bash", "-n", files[0]], check=True)
                files[0].unlink()

    def test_openstack_none_clears_ambient_groups_and_nics(self):
        files = self.run_dialog("openstack")
        command = files[0].read_text()
        self.assertIn("export OS_SECURITY_GROUPS_JSON='[]'", command)
        self.assertIn("export OS_NICS_JSON=''", command)
        self.assertIn("export OS_USER_DATA=''", command)
        env = {**self.env, "OS_SECURITY_GROUPS_JSON": '["ambient"]',
               "OS_NICS_JSON": '[{"net-id":"ambient"}]'}
        subprocess.run(["bash", files[0]], env=env, check=True,
                       capture_output=True, text=True, timeout=30)
        argv = json.loads((self.tmp / "argv.json").read_text())
        extra = {}
        for position, arg in enumerate(argv):
            if arg == "-e":
                extra.update(json.loads(argv[position + 1]))
        self.assertEqual(extra["openstack_security_groups"], [])
        self.assertEqual(extra["openstack_network"], "Ext-Net")
        self.assertNotIn("openstack_nics", extra)

    def test_openstack_blank_key_name_is_asked_again(self):
        # "Use an OpenStack key pair" with a blank name must not silently
        # launch without a key; "Do not attach a key pair" is the way to do that.
        messages = self.tmp / "messages.log"
        files = self.run_dialog("openstack", TEST_KEY_NAME_SEQUENCE=",cloud",
                                TEST_MSG_LOG=str(messages))
        self.assertIn("export OS_KEY_NAME='cloud'", files[0].read_text())
        self.assertIn("Enter a key pair name", messages.read_text())

    def test_openstack_custom_nics_reach_the_command(self):
        nics = '[{"net-id":"abc"}]'
        files = self.run_dialog("openstack", TEST_NICS=nics)
        self.assertIn(f"export OS_NICS_JSON='{nics}'", files[0].read_text())

    def test_openstack_custom_nics_must_be_objects(self):
        # The wrapper rejects ["net"] after confirmation; the dialog asks again.
        messages = self.tmp / "messages.log"
        nics = '[{"net-id":"abc"}]'
        files = self.run_dialog("openstack", TEST_NICS_SEQUENCE=f'["net"],{nics}',
                                TEST_MSG_LOG=str(messages))
        self.assertIn(f"export OS_NICS_JSON='{nics}'", files[0].read_text())
        self.assertIn("NIC objects", messages.read_text())

    def test_openstack_drops_the_dhcp_user_data_choice(self):
        files = self.run_dialog("openstack")
        self.assertNotIn("OS_DHCP_USER_DATA", files[0].read_text())

    def test_existing_values_are_offered_as_defaults(self):
        files = self.run_dialog("openstack", TEST_ECHO_DEFAULTS="Network UUID",
                                OS_NETWORK_ID="1234-uuid")
        self.assertIn("export OS_NETWORK_ID='1234-uuid'", files[0].read_text())
        files[0].unlink()
        files = self.run_dialog("gcp", TEST_ECHO_DEFAULTS="Network tags",
                                GCP_TAGS_JSON='["web","ssh-in"]')
        self.assertIn("""export GCP_TAGS_JSON='["web","ssh-in"]'""", files[0].read_text())

    def test_failed_run_keeps_the_generated_command(self):
        files = self.run_dialog("gcp", expect_status=1, TEST_RUN_NOW="1",
                                TEST_ANSIBLE_STATUS="1")
        self.assertEqual(len(files), 1)
        self.assertIn(f"kept in {files[0]}", self.output.replace("\r\n", "\n"))

    def test_successful_run_removes_the_unsaved_command(self):
        files = self.run_dialog("gcp", TEST_RUN_NOW="1")
        self.assertEqual(files, [])

    def write_two_nic_catalog(self, macs=("00:50:56:aa:00:01", "00:50:56:aa:00:02")):
        row = {
            "vm_name": "Web Server's 01", "target_platform": "openstack",
            "status": "completed", "migrated_at": "2026-01-01T00:00:00Z",
            "clone_name": "run-1", "openstack_project": "target one",
            "openstack_image_ids": ["img"],
            "artifact_manifest": {"source_mac_addresses": list(macs)},
        }
        (self.tmp / "catalogs" / "migration-catalog.json").write_text(
            json.dumps({"schema_version": 1, "migrations": [row]}))

    def test_openstack_source_with_two_nics_asks_a_network_per_nic(self):
        self.write_two_nic_catalog()
        files = self.run_dialog("openstack")
        command = files[0].read_text()
        self.assertIn(
            """export OS_NICS_JSON='[{"net-name":"Ext-Net"},{"net-name":"Ext-Net"}]'""",
            command)
        self.assertIn("export OS_NETWORK_ID=''", command)

    def test_openstack_two_nic_source_can_still_launch_one_nic(self):
        self.write_two_nic_catalog()
        files = self.run_dialog("openstack", TEST_NIC_CONFIRM="no")
        command = files[0].read_text()
        self.assertIn("export OS_NICS_JSON=''", command)
        self.assertIn("export OS_NETWORK='Ext-Net'", command)

    def test_openstack_source_without_mac_metadata_keeps_single_nic_flow(self):
        self.write_two_nic_catalog(macs=())
        files = self.run_dialog("openstack")
        self.assertIn("export OS_NICS_JSON=''", files[0].read_text())

    def test_openstack_preserved_macs_require_a_security_group(self):
        # Preserved MACs use pre-created ports, which the playbook builds only
        # with explicit security groups, so "None" is asked again.
        state = self.tmp / "sg-asked"
        files = self.run_dialog("openstack", TEST_MAC_MODE="preserve",
                                TEST_SG_SEQUENCE="none,names", TEST_SG_STATE=str(state))
        self.assertEqual(state.read_text(), "2")
        command = files[0].read_text()
        self.assertIn("export OS_SECURITY_GROUPS_JSON='[\"default\",\"web\"]'", command)
        self.assertIn("export OS_PRESERVE_MAC='true'", command)

    def test_custom_instance_name_reaches_every_playbook(self):
        # The destination name can differ from the source VM's name.
        for platform in self.SCRIPTS:
            with self.subTest(platform=platform):
                files = self.run_dialog(platform, TEST_INSTANCE_NAME="new-name")
                self.assertIn("export INSTANCE_NAME='new-name'", files[0].read_text())
                subprocess.run(["bash", files[0]], env=self.env, check=True,
                               capture_output=True, text=True, timeout=30)
                argv = json.loads((self.tmp / "argv.json").read_text())
                extra = {}
                for position, arg in enumerate(argv):
                    if arg == "-e":
                        extra.update(json.loads(argv[position + 1]))
                self.assertEqual(extra["instance_name"], "new-name")
                self.assertEqual(extra["vm_name"], "Web Server's 01")
                files[0].unlink()

    def test_azure_ssh_source_prefix_reaches_the_playbook(self):
        files = self.run_dialog("azure", TEST_SSH_SOURCE="203.0.113.0/24")
        self.assertIn("export AZURE_SSH_SOURCE_PREFIX='203.0.113.0/24'", files[0].read_text())
        subprocess.run(["bash", files[0]], env=self.env, check=True,
                       capture_output=True, text=True, timeout=30)
        argv = json.loads((self.tmp / "argv.json").read_text())
        extra = {}
        for position, arg in enumerate(argv):
            if arg == "-e":
                extra.update(json.loads(argv[position + 1]))
        self.assertEqual(extra["azure_ssh_source_prefix"], "203.0.113.0/24")

    def test_azure_vm_size_picker_preserves_manual_entry(self):
        sizes = json.dumps({"vm_sizes": [{"name": "Standard_D4s_v5", "vcpus": "4", "memory_gib": "16"}]})
        files = self.run_dialog("azure", TEST_VM_SIZES=sizes, TEST_PICK_VM_SIZE="Standard_D4s_v5")
        self.assertIn("export AZURE_VM_SIZE='Standard_D4s_v5'", files[0].read_text())
        files[0].unlink()

        for facts in (sizes, ""):
            with self.subTest(lookup_succeeded=bool(facts)):
                files = self.run_dialog("azure", TEST_VM_SIZES=facts,
                                        TEST_MANUAL_VM_SIZE="Standard_D8s_v5")
                self.assertIn("export AZURE_VM_SIZE='Standard_D8s_v5'", files[0].read_text())
                files[0].unlink()

    def test_azure_public_ip_prompt_defaults_to_yes_and_can_select_no(self):
        prompt_log = self.tmp / "public-ip-default"
        files = self.run_dialog("azure", TEST_PUBLIC_IP_LOG=str(prompt_log))
        self.assertEqual(prompt_log.read_text(), "default-yes")
        self.assertIn("export AZURE_NO_PUBLIC_IP='false'", files[0].read_text())
        files[0].unlink()

        files = self.run_dialog("azure", TEST_PUBLIC_IP="no",
                                TEST_PUBLIC_IP_LOG=str(prompt_log))
        command = files[0].read_text()
        self.assertIn("export AZURE_NO_PUBLIC_IP='true'", command)
        self.assertIn("export AZURE_SSH_SOURCE_PREFIX=''", command)

    def test_azure_public_ip_picker_passes_the_resource_name(self):
        addresses = json.dumps({"public_ips": [{
            "name": "operator-pip", "ip_address": "203.0.113.30",
            "sku": "Standard", "version": "IPv4",
        }]})
        files = self.run_dialog(
            "azure", TEST_PUBLIC_IPS=addresses,
            TEST_PICK_PUBLIC_IP="operator-pip")
        command = files[0].read_text()
        self.assertIn("export AZURE_PUBLIC_IP_NAME='operator-pip'", command)
        files[0].unlink()

    def test_azure_windows_options_are_blank_unless_asked_for(self):
        command = self.run_dialog("azure")[0].read_text()
        self.assertIn("export AZURE_RDP_SOURCE_PREFIX=''", command)
        self.assertIn("export AZURE_LICENSE_TYPE=''", command)

    def test_azure_windows_options_reach_the_command(self):
        files = self.run_dialog("azure", TEST_RDP_SOURCE="198.51.100.0/24",
                                AZURE_LICENSE_TYPE="Windows_Server")
        command = files[0].read_text()
        self.assertIn("export AZURE_RDP_SOURCE_PREFIX='198.51.100.0/24'", command)
        self.assertIn("export AZURE_LICENSE_TYPE='Windows_Server'", command)
        files[0].unlink()
        # The first row, "none", means no license.
        command = self.run_dialog("azure", TEST_RDP_SOURCE="198.51.100.0/24")[0].read_text()
        self.assertIn("export AZURE_LICENSE_TYPE=''", command)

    def test_aws_public_ip_choice(self):
        prompt_log = self.tmp / "public-ip-default"
        files = self.run_dialog("aws", TEST_PUBLIC_IP_LOG=str(prompt_log))
        self.assertEqual(prompt_log.read_text(), "default-yes")
        self.assertIn("export AWS_NO_PUBLIC_IP='false'", files[0].read_text())
        files[0].unlink()
        # Without a public IP an Elastic IP from the environment is dropped.
        files = self.run_dialog("aws", TEST_PUBLIC_IP="no", AWS_NO_PUBLIC_IP="true",
                                TEST_PUBLIC_IP_LOG=str(prompt_log),
                                AWS_ELASTIC_IP_ALLOCATION_ID="eipalloc-0123456789abcdef0")
        self.assertEqual(prompt_log.read_text(), "default-no")
        command = files[0].read_text()
        self.assertIn("export AWS_NO_PUBLIC_IP='true'", command)
        self.assertIn("export AWS_ELASTIC_IP_ALLOCATION_ID=''", command)

    def test_gcp_external_ip_defaults_to_automatic_with_static_addresses(self):
        addresses = json.dumps({"addresses": [{
            "name": "reserved-for-dns", "address": "203.0.113.40",
            "network_tier": "PREMIUM",
        }]})
        files = self.run_dialog("gcp", TEST_EXTERNAL_IP="yes",
                                TEST_GCP_ADDRESSES=addresses)
        command = files[0].read_text()
        self.assertIn("export GCP_NO_ADDRESS='false'", command)
        self.assertIn("export GCP_STATIC_ADDRESS=''", command)
        files[0].unlink()

        files = self.run_dialog("gcp", TEST_EXTERNAL_IP="yes",
                                TEST_GCP_ADDRESSES=addresses,
                                GCP_STATIC_ADDRESS="reserved-for-dns")
        self.assertIn("export GCP_STATIC_ADDRESS='reserved-for-dns'",
                      files[0].read_text())

    def test_cancel_stops_before_command_generation(self):
        self.assertEqual(self.run_dialog("gcp", TEST_CANCEL="1"), [])

class VaultKeysTests(unittest.TestCase):
    """vault_keys() lists a vault's map keys, resolving the vault password in
    the same order as edit-vault.sh and ansible-run.sh."""

    def run_vault_keys(self, **env):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            stub_bin = tmp / "bin"
            stub_bin.mkdir()
            vault = stub_bin / "ansible-vault"
            vault.write_text("#!/bin/sh\nprintf 'aws_projects:\\n  one: {}\\n'\n")
            vault.chmod(0o755)
            home = tmp / "home"
            home.mkdir()
            (home / ".dib-vault-pass").write_text("secret\n")
            script = ('source <(sed -n "/^vault_keys()/,/^}/p" "$1") ; '
                      'vault_keys vault.yml aws_projects')
            result = subprocess.run(
                ["bash", "-c", script, "bash", str(BIN / "launch-dialog-common.sh")],
                env={"PATH": f"{stub_bin}:{os.environ['PATH']}", "HOME": str(home),
                     "DIB7_VENV_BIN": str(tmp / "no-venv"),
                     **{key: value.replace("@TMP@", str(tmp)) for key, value in env.items()}},
                capture_output=True, text=True, timeout=30, check=False)
            return result.returncode, result.stdout

    def test_default_password_file(self):
        self.assertEqual(self.run_vault_keys(), (0, "one\n"))

    def test_missing_vault_password_file_does_not_fall_back(self):
        status, output = self.run_vault_keys(VAULT_PASSWORD_FILE="@TMP@/typo")
        self.assertNotEqual(status, 0)
        self.assertEqual(output, "")

if __name__ == "__main__":
    unittest.main()
