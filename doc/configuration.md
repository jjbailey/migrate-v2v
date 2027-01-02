# Configuration

[Documentation index](README.md) · [Project overview](../README.md)

<!-- markdownlint-disable MD013 -->

Choose the artifact root before installing the controller or creating vaults.
For credential creation, password lookup, and per-provider layouts, see
[Vaults](vaults.md).

## Artifact Root

All control-host data lives under one artifact root, `/work/migrate-v2v` by
default. Choose its location, with room for the largest exported disk set,
before setup. Moving it later also means moving the vaults, catalogs,
controller state, and every run you may still need to resume.

The root is owned by the account that runs the controller. Use that same
account for wrappers, dialogs, and playbooks so each entry point can read and
resume the others' runs. `examples/controller-v2v.sh` creates the root with
mode `0750` and configures the service to use that account.

| Path under the artifact root   | Contents                                                                      | Override                                      |
| ------------------------------ | ----------------------------------------------------------------------------- | --------------------------------------------- |
| `<target>/<vm-name>/<run-id>/` | migration run directories and exported disks                                  | `-e migration_run_dir=`                       |
| `vaults/`                      | encrypted vaults                                                              | `MIGRATE_V2V_VAULT_DIR`                       |
| `catalogs/`                    | migration and deployment catalogs                                             | `MIGRATE_V2V_CATALOG_DIR`                     |
| `tools/`                       | OVF Tool, nbdkit VDDK plugin, OpenVDDK, and Google Cloud CLI                  | `OVFTOOL_INSTALL_DIR`, `OPENVDDK_INSTALL_DIR` |
| `libguestfs-appliance/`        | fixed appliance for OpenStack guest-convert and Azure/GCP Windows preparation | `LIBGUESTFS_PATH`                             |
| `web-state/`, `web-inputs/`    | web controller accounts, jobs, and inputs                                     | `WEB_STATE_DIR`, `WEB_INPUT_DIR`              |

A run directory looks like `/work/migrate-v2v/openstack/my-vm/<run-id>/`.
Override variables are only for keeping one directory outside the root;
normally you leave them unset.

Exporting `ARTIFACT_ROOT` in the shell profile of the account that owns the
directory covers every command-line entry point. The web controller instead
reads it from its systemd unit's `Environment=ARTIFACT_ROOT=` line, which
`controller-v2v.sh` writes. Per entry point:

| Started with                                         | How to change the artifact root                                                                                                                   |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bin/migrate-*-vm*.sh` wrappers                      | `ARTIFACT_ROOT=/mnt/migration-storage ./bin/migrate-openstack-vm.sh ...`                                                                          |
| `bin/*-dialog.sh` front ends                         | export `ARTIFACT_ROOT` before starting the dialog; the generated script records it as an `export ARTIFACT_ROOT=...` line, which you can also edit |
| `bin/run-playbook.sh` or `ansible-playbook` directly | export `ARTIFACT_ROOT`, or pass `-e artifact_root=/mnt/migration-storage`, which applies to that playbook run only                                |
| One run only, at an exact path                       | `-e migration_run_dir=/mnt/migration-storage/my-vm-run` (replaces the whole `<root>/<target>/<vm>/<run-id>` path)                                 |

The examples below run a migration, which also needs the vCenter and target
credentials from the vaults. Those are set up under
[Configure Access](#configure-access), which follows this section; the
examples are shown here only for where the data goes.

```bash
# Every run of this wrapper goes under /mnt/migration-storage/openstack/...
export ARTIFACT_ROOT=/mnt/migration-storage
./bin/migrate-openstack-vm.sh -e vm_name=my-vm -e openstack_target_project=my-project

# The same, calling the playbook directly
./bin/run-playbook.sh playbooks/migrate-openstack-vm.yml \
  -e vm_name=my-vm -e openstack_target_project=my-project \
  -e artifact_root=/mnt/migration-storage
```

Notes:

- The directory is owned by the account that runs the web controller (the
  `User=` in `migrate-v2v-web.service`). Run wrappers, dialogs, and playbooks
  as that same account so command-line runs and web jobs can read and resume
  each other's runs. Running them as root or another user leaves files the web
  controller cannot use. It needs room for the largest exported disk set (see
  [OpenStack Migration](providers/openstack.md#openstack-migration)). The playbooks create it on
  first use, owned by whoever runs them; to set the owner explicitly, create it
  yourself:

  ```bash
  sudo install -d -o "$(id -un)" -g "$(id -g)" -m 0750 "$ARTIFACT_ROOT"
  ```

- A relative `ARTIFACT_ROOT` given to a wrapper is resolved against the
  directory you ran the wrapper from, not the repository.

- `-e artifact_root=` moves everything that playbook run reads and writes,
  including its vaults, catalogs, and tools. The `bin/` Python tools, such as
  the catalog reconcilers, cannot see it, so export `ARTIFACT_ROOT` instead
  when they must find the same data.

- If an older checkout used a non-default `ARTIFACT_ROOT` only for run
  directories and kept vaults and catalogs in `/work/migrate-v2v`, those now
  resolve under the new root. Move them there, or set `MIGRATE_V2V_VAULT_DIR`
  and `MIGRATE_V2V_CATALOG_DIR` to their current locations.

- Resume (`resume_run_id`) and discard (`discard_run_id`,
  `DISCARD_RUN_ID`) look for the run under the current artifact root, so use
  the same `ARTIFACT_ROOT` / `artifact_root` (or the same `migration_run_dir`)
  as the original run. If you change the root between attempts, move the
  existing `<target>/<vm-name>/<run-id>` tree to the new root first.

- The supplied [Compose file](../web/compose.yaml) mounts the host directory
  `ARTIFACT_ROOT_HOST` at `/work/migrate-v2v` inside the container, whatever
  its host path. Use the host path (for example
  `ARTIFACT_ROOT=/mnt/migrations`) for commands run on the host, and
  `/work/migrate-v2v` for commands run in the container and paths entered in the
  web forms. Default run directories are recorded relative to the root, so
  either side can resume them. A `migration_run_dir` outside the root is
  recorded as an absolute path: to resume or discard such a run from the other
  side, that directory must be mounted at the same path in both.

- To back up the control host, or to move it to another host, keep these
  together:
  - `vaults/` and the vault password file (`~/.dib-vault-pass` or
    `VAULT_PASSWORD_FILE`), which is not under the artifact root;
  - `catalogs/`, the record of migrated images and launched instances that
    launches, reconciles and image deletion work from;
  - `.migration-runs/`, which records each run's ownership and state;
  - `web-state/` (`users.json`, `session.key`, `session-generations.json`
    and `jobs.sqlite3`): web accounts, sessions, and job history with logs;
  - the files you put in `web-inputs/`, such as CA bundles, cloud-init
    user-data, and driver files. The virtio-win ISO there can be downloaded
    again;
  - Caddy's data, which is not under the artifact root and holds the private key
    of its local CA: the `caddy-data` volume with Compose, or the Caddy
    account's home on a host (see [caddy.md](../web/caddy.md)). Without it Caddy
    creates a new CA, and every client must trust the new root certificate.
    Protect the backup like any other private key.

  If you set `MIGRATE_V2V_VAULT_DIR`, `MIGRATE_V2V_CATALOG_DIR`,
  `WEB_STATE_DIR`, or `WEB_INPUT_DIR`, back up those directories instead of the
  defaults under the artifact root.

  A `<target>/<vm-name>/<run-id>/` run directory matters only while you may
  still resume or discard that run, and it can be large. `tools/` and
  `libguestfs-appliance/` are reinstalled or rebuilt when a run needs them.
  Restore everything at the same path under the same owning account (see the
  first note).

## Configure Access

Set up the vCenter and destination cloud accounts before running a migration.
The encrypted vaults hold credentials; the privilege lists describe what
those accounts must be allowed to do.

## Required Privileges

These playbooks do not create accounts or grant access. Credentials in the
vaults under `/work/migrate-v2v/vaults/` by default must already be allowed to
do what that stage needs. The lists below describe the operations the playbooks
perform, as a starting point for your administrator; they are not a tested
minimal policy, so tighten or adjust them for your environment. Migration
and launch can use different credentials, and the AWS bootstrap is a one-time
administrative step.

- **vCenter** (`vcenter_username`): read access to the inventory and the
  source VM's datastore; permission to create and remove a snapshot on the VM
  (`VirtualMachine.State.CreateSnapshot` and `RemoveSnapshot`). The standard
  export workflow also needs permission to clone the VM into its source folder
  and datastore, allocate space for the full clone, export the clone
  (`vApp.Export`), and delete it. Cleanup attempts to remove the temporary clone
  and source snapshot; review cleanup warnings for anything left behind.
  Datastore-direct migration does not create a clone and retains its snapshot
  after a failed run until the run is successfully resumed or explicitly discarded.

- **AWS**:
  - _Bootstrap_ (`bootstrap-aws-import.yml`, once): create the S3 staging
    bucket and the `vmimport` IAM role and its inline policy
    (`s3:CreateBucket`, `iam:CreateRole`, `iam:PutRolePolicy`, plus the
    matching `Get`/`List` calls to check for existing resources), and set the
    bucket's lifecycle rule (`s3:GetLifecycleConfiguration` and
    `s3:PutLifecycleConfiguration`; without them the bootstrap reports the rule
    it could not set and continues).
  - _Migration_: write, read, and delete objects in the staging bucket;
    read the bucket and the import role (`iam:GetRole`) for preflight;
    `ec2:ImportImage`, `ec2:DescribeImportImageTasks`, and tagging the
    resulting image and snapshot (`ec2:CreateTags`). Cleaning up a failed run
    needs `ec2:CancelImportTask`, `ec2:DescribeImages`, `ec2:DeregisterImage`,
    and `ec2:DeleteSnapshot`; deleting images from the web controller needs the
    last three too.
  - _Launch_: `ec2:RunInstances` and tagging, `ec2:StartInstances` to reuse a
    stopped instance, and read access to instances and to the images,
    subnets, security groups, Availability Zones, and Elastic IPs you name.
    Selecting an existing Elastic IP also requires `ec2:AssociateAddress`;
    the picker uses `ec2:DescribeAddresses` and
    `ec2:DescribeAvailabilityZones`.

- **Azure** (the `azure_projects` entry): in the subscription selected by
  `azure_target_project`, create the staging storage account when it is
  missing, create blob containers, write and delete page blobs in them, and
  create, read, and delete managed images and snapshots in the resource
  group; for launches, also create virtual networks, subnets, network
  security groups, application security groups (Windows), public IPs, NICs,
  managed disks, and VMs. Contributor
  on the resource group covers all of it. The resource group must already
  exist, and an existing storage account is used exactly as it is configured.
  The Public IP picker reads Public IP resources in the resource group.
  Listing VM sizes in the launch forms also uses subscription-level
  `Microsoft.Compute/skus/read`. Without it, the forms accept a size manually.
  Leaving out sizes the core quota cannot fit uses
  `Microsoft.Compute/locations/usages/read`. Without it, every size is listed.
  [Azure Compute permissions](https://learn.microsoft.com/en-us/azure/role-based-access-control/permissions/compute#microsoftcompute)

- **GCP** (`service_account_key`): in the project selected by `gcp_project`,
  list, upload, and delete objects in `gcs_bucket`; create, read, and delete
  Compute images; create, read, and delete VM Migration image imports (the
  Cloud Build service account used by the import needs its usual access to
  the bucket and Compute); and, for launches, create instances and disks,
  attach disks, list and read regional static addresses, list firewall rules
  (only for the open-access warning), and act as the
  instance's service account. Predefined roles
  that cover this include Storage Object Admin, Compute Image User/Admin,
  Compute Instance Admin (v1), VM Migration Admin, and Service Account User.

- **OpenStack** (the `openstack_projects` entry): within the target project,
  create, upload, and delete Glance images; create and delete Cinder volumes;
  read flavors, keypairs, networks, and security groups; and create and delete
  Neutron ports and Nova servers. A floating IP (`openstack_auto_ip=true`, the
  wrapper's default) also needs permission and quota to allocate one and attach
  it to the server.
  Creating ports with explicit MAC addresses (`openstack_preserve_mac=true`)
  is restricted to administrators by default Neutron policy, so that option
  needs either an admin-capable account or a relaxed policy.

- **Control host**: write access to `artifact_root` with enough free space for
  the exported OVA and converted disks, and network reach to vCenter and the
  cloud APIs.

## Migration and Launch Options

Shared migration options include `validate_certs`, `quiesce_snapshot`, and
`govc_bin`. Import polling uses target-specific retry and delay variables.
Every launch names the instance after the source VM by default; set
`INSTANCE_NAME` in a wrapper or `-e instance_name=...` in a playbook to change
it. Catalog lookup still uses the source `VM_NAME`. Successful migrations
delete their staging object.

OpenStack supports `openstack_boot_mode` (`uefi` or `bios`; defaults to the
source VM's firmware), `openstack_nics`,
`openstack_preserve_mac`, `openstack_mac_addresses`, `openstack_fixed_ips`,
and `openstack_auto_ip`; pass `openstack_volume_type` and
`openstack_availability_zone` with `-e`. When supplying multiple image IDs
manually, also supply `source_artifact_manifest` with `capacity_bytes` for
every disk. AWS launch accepts `assign_public_ip` (wrapper: `AWS_NO_PUBLIC_IP=true`
turns it off) and `extra_tags`.

### Wrapper variables

Each wrapper reads environment variables and passes them to its playbook as the
setting on the right; use the playbook name with `-e`. An unset variable keeps
the playbook's default unless a default is listed. Arguments after the wrapper
name go to `ansible-playbook`, so a playbook-only setting can be added there.

Migration (`bin/migrate-*-vm.sh` and `bin/migrate-*-vm-vddk.sh`):

| Wrapper                                                                               | Playbook                                                                                       | Notes                                                               |
| ------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- | ------------------------------------------------------------------- |
| `VM_NAME`                                                                             | `vm_name`                                                                                      | Required                                                            |
| `AWS_TARGET_PROJECT`, `AZURE_TARGET_PROJECT`, `GCP_TARGET_PROJECT`, `OS_PROJECT_NAME` | `aws_target_project`, `azure_target_project`, `gcp_target_project`, `openstack_target_project` | Also read by the launch wrappers                                    |
| `VSPHERE_TARGET_VCENTER`                                                              | `vsphere_target_vcenter`                                                                       | vSphere vault key or host                                           |
| `VCENTER_DATACENTER`                                                                  | `datacenter`                                                                                   | Ignored when a vCenter is selected                                  |
| `VALIDATE_CERTS`                                                                      | `validate_certs`                                                                               |                                                                     |
| `QUIESCE_SNAPSHOT`                                                                    | `quiesce_snapshot`                                                                             | Default `true`                                                      |
| `PREFLIGHT_ONLY`                                                                      | `preflight_only`                                                                               | Default `false`                                                     |
| `ARTIFACT_ROOT`                                                                       | `artifact_root`                                                                                | Default `/work/migrate-v2v`                                         |
| `DISCARD_RUN_ID`                                                                      | `discard_run_id`                                                                               | Not AWS; see [Resume and Discard](operations.md#resume-and-discard) |
| `BACKEND`, `REQUIRE_CBT`, `VCENTER_CA_BUNDLE`                                         | `vddk_backend`, `vddk_require_cbt`, `vddk_ca_bundle`                                           | Datastore-direct; see [datastore-direct.md](datastore-direct.md)    |
| `COMPRESS`, `GUEST_CONVERT`, `VIRTIO_WIN`                                             | `openstack_convert_compress`, `openstack_guest_convert`, `openstack_virtio_win`                | Datastore-direct OpenStack                                          |

Every launch (`bin/launch-*-instance.sh`):

| Wrapper         | Playbook              | Notes                                                     |
| --------------- | --------------------- | --------------------------------------------------------- |
| `VM_NAME`       | `vm_name`             | Required                                                  |
| `MIGRATION_ID`  | `migration_id`        | Default: the VM's newest completed migration              |
| `INSTANCE_NAME` | `instance_name`       | Default: the VM name                                      |
| `GUEST_PROBE`   | `guest_probe_enabled` | Default `false`; checks that SSH answers after the launch |

AWS launch:

| Wrapper                        | Playbook                   | Notes                                  |
| ------------------------------ | -------------------------- | -------------------------------------- |
| `AWS_SUBNET_ID`                | `vpc_subnet_id`            | Required                               |
| `AWS_SECURITY_GROUPS_JSON`     | `security_groups`          | JSON array; default `["default"]`      |
| `AWS_KEY_NAME`                 | `key_name`                 | Default `cloud`; set it empty for none |
| `AWS_INSTANCE_TYPE`            | `instance_type`            | Playbook default `t3.medium`           |
| `AWS_NO_PUBLIC_IP=true`        | `assign_public_ip=false`   | Not with an Elastic IP                 |
| `AWS_ELASTIC_IP_ALLOCATION_ID` | `elastic_ip_allocation_id` | An unassociated Elastic IP             |

Azure launch:

| Wrapper                   | Playbook                    | Notes                                                      |
| ------------------------- | --------------------------- | ---------------------------------------------------------- |
| `AZURE_VM_SIZE`           | `azure_vm_size`             | Playbook default `Standard_B2s_v2`                         |
| `AZURE_VNET_NAME`         | `azure_vnet_name`           | Playbook default `migrate-v2v-vnet`                        |
| `AZURE_SUBNET_NAME`       | `azure_subnet_name`         | Playbook default `migrate-v2v-subnet`                      |
| `AZURE_NSG_NAME`          | `azure_nsg_name`            | Playbook default `migrate-v2v-nsg`                         |
| `AZURE_NO_PUBLIC_IP`      | `azure_no_public_ip`        | Default `false`                                            |
| `AZURE_PUBLIC_IP_NAME`    | `azure_public_ip_name`      | An existing static Public IP                               |
| `AZURE_SSH_SOURCE_PREFIX` | `azure_ssh_source_prefix`   | Required when a public-IP launch creates the NSG           |
| `AZURE_RDP_SOURCE_PREFIX` | `azure_rdp_source_prefix`   | Windows; empty uses the SSH source                         |
| `AZURE_LICENSE_TYPE`      | `azure_license_type`        | Windows; `Windows_Server` or `Windows_Client`              |
| `AZURE_ADMIN_USERNAME`    | `azure_admin_username`      | Linux; playbook default `azureuser`                        |
| `AZURE_SSH_KEY_NAME`      | `azure_ssh_key_name`        | Linux; default `cloud`                                     |
| `AZURE_SSH_KEY_FILE`      | `azure_ssh_public_key_file` | Linux; a local public key file instead of the key resource |

GCP launch:

| Wrapper              | Playbook                  | Notes                                          |
| -------------------- | ------------------------- | ---------------------------------------------- |
| `GCP_ZONE`           | `gcp_zone`                | Playbook default `us-central1-a`               |
| `GCP_MACHINE_TYPE`   | `gcp_machine_type`        | Playbook default `e2-standard-2`               |
| `GCP_NETWORK`        | `gcp_network`             | Default `default`                              |
| `GCP_SUBNETWORK`     | `gcp_subnetwork`          |                                                |
| `GCP_TAGS_JSON`      | `gcp_tags`                | JSON array of network tags                     |
| `GCP_NO_ADDRESS`     | `gcp_no_address`          | Default `false`                                |
| `GCP_STATIC_ADDRESS` | `gcp_static_address`      | Name of an unused regional static address      |
| `GCP_SSH_KEY_FILE`   | `gcp_ssh_public_key_file` | An extra key for this launch                   |
| `GCP_SSH_USER`       | `gcp_ssh_user`            | Default `cloudinit`; used only with a key file |

The OpenStack launch variables are listed in the
[OpenStack Launch Matrix](../examples/README.md#openstack-launch-matrix).

### Playbook-only settings

These have no wrapper variable. Pass them with `-e`, to a playbook or after a
wrapper's name.

| Setting                                                          | Applies to          | Default                        | Meaning                                                                           |
| ---------------------------------------------------------------- | ------------------- | ------------------------------ | --------------------------------------------------------------------------------- |
| `guest_probe_timeout`                                            | Every launch        | `300`                          | Seconds the SSH probe waits for port 22                                           |
| `launch_ssh_user`                                                | AWS, GCP, OpenStack | From the source guest          | Login user in the printed SSH command                                             |
| `ami_id`                                                         | AWS launch          | From the catalog               | Launch this AMI instead                                                           |
| `extra_tags`                                                     | AWS launch          | `{}`                           | Extra instance tags                                                               |
| `azure_os_disk_type`, `azure_data_disk_type`                     | Azure launch        | `StandardSSD_LRS`              | Managed disk types                                                                |
| `azure_vnet_cidr`, `azure_subnet_cidr`                           | Azure launch        | `10.80.0.0/16`, `10.80.0.0/24` | Ranges used only when the launch creates the network                              |
| `azure_rdp_asg_name`                                             | Azure launch        | `migrate-v2v-rdp-asg`          | Application security group that Windows VMs join                                  |
| `azure_replace_stale_disks`                                      | Azure launch        | `false`                        | Delete unattached disks a deleted VM of the same name left                        |
| `azure_boot_image_id`, `azure_data_snapshot_ids`                 | Azure launch        | From the catalog               | Launch these resources instead: a managed image for Linux, a snapshot for Windows |
| `azure_os_type`, `azure_hyper_v_generation`                      | Azure launch        | OS type inferred from the ID   | Only with `azure_boot_image_id`; Windows needs the generation, `V1` or `V2`       |
| `gcp_disk_type`                                                  | GCP launch          | `pd-balanced`                  | Type of the boot and data disks                                                   |
| `gcp_boot_image_name`, `gcp_data_image_names`                    | GCP launch          | From the catalog               | Launch these images instead                                                       |
| `openstack_image_ids`                                            | OpenStack launch    | From the catalog               | Launch these images instead, boot disk first                                      |
| `openstack_volume_type`, `openstack_availability_zone`           | OpenStack launch    | Chosen by the cloud            | Cinder volume type and Nova availability zone                                     |
| `extra_metadata`                                                 | OpenStack launch    | `{}`                           | Extra server metadata                                                             |
| `azure_convert_args`, `openstack_convert_args`                   | Migration           | `['-m', '16', '-W']`           | Extra `qemu-img convert` arguments                                                |
| `azure_convert_async_timeout`, `openstack_convert_async_timeout` | Migration           | `86400`                        | Longest one disk conversion may run, in seconds                                   |
| `qemu_img_bin`                                                   | Azure, OpenStack    | `qemu-img`                     | `qemu-img` to run                                                                 |

Pass lists and maps as JSON, for example
`-e '{"extra_metadata": {"owner": "ops"}}'`.
