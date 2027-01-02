# Operate and Recover

[Documentation index](README.md) · [Project overview](../README.md)

<!-- markdownlint-disable MD013 -->

Run command examples from the repository root. For a first migration, start
with [Getting started](getting-started.md); for common failures, see
[Troubleshooting](troubleshooting.md).

- [Run wrappers and playbooks](#running-playbooks-and-wrappers) or [use interactive dialogs](#interactive-dialogs).
- [Resume or discard a failed run](#resume-and-discard).
- Inspect the [export manifest](#export-artifact-manifest), [migration catalog](#migration-catalog), or [deployment catalog](#deployment-catalog).
- [Remove a catalog record](#remove-an-individual-catalog-record) or [reconcile cloud state](#catalog-reconciliation).

## Running Playbooks and Wrappers

Credentials (vCenter host/user/password, AWS region/bucket/role and access
keys, GCP project/service-account settings, and OpenStack authentication)
come from the encrypted runtime vaults - see
[Secrets](vaults.md#secrets). Extra variables passed with `-e` override vault values;
for example, `-e aws_region=...` still works. Select a vCenter with
`-e vsphere_target_vcenter=<key-or-hostname>` so the host and its credentials
come from the same vault entry. Overriding `vcenter_hostname` by itself can
pair one host with another entry's credentials.

`bin/run-playbook.sh` runs the playbook locally and automatically supplies the
Ansible Vault password using the [documented lookup order](vaults.md#secrets):

```bash
./bin/run-playbook.sh playbooks/bootstrap-aws-import.yml
./bin/run-playbook.sh playbooks/migrate-aws-vm.yml \
  -e vm_name=my-vm -e datacenter=Datacenter
```

The `bin/` platform wrappers combine their environment-variable
settings with any Ansible arguments supplied on the command line;
for example, `./bin/migrate-openstack-vm.sh -e vm_name=my-vm -e
openstack_target_project=my-project`. Migration wrappers default their
artifact root to `/work/migrate-v2v`, the same as the playbooks, and accept
`ARTIFACT_ROOT` to override it (see [Artifact Root](configuration.md#artifact-root)). The
wrappers are useful when you want the playbook runner, vault handling,
and verbosity applied consistently.

Every migrate and launch wrapper needs `VM_NAME` (playbooks: `vm_name`);
there is no default VM name, and a launch without one stops before it reads
the catalog. The interactive `bin/*-dialog.sh` front ends build these wrapper
commands for you; see [Interactive Dialogs](#interactive-dialogs). Ready-to-run
command examples (Docker Compose and host controller installs, OpenStack
networking matrix, OpenStack standard and datastore-direct migrate, OpenStack
reconcile, AWS, Azure, GCP, and Caddy) are collected in
[examples/README.md](../examples/README.md).

## Interactive Dialogs

Ten `bin/` scripts are guided front ends for the platform wrappers. They ask
for the settings the wrappers otherwise read from environment variables,
generate the equivalent wrapper command, and let you review, save, or run it.
Nothing runs until you confirm at the end.

| Dialog                                 | Generates a call to                |
| -------------------------------------- | ---------------------------------- |
| `bin/migrate-aws-dialog.sh`            | `bin/migrate-aws-vm.sh`            |
| `bin/migrate-azure-dialog.sh`          | `bin/migrate-azure-vm.sh`          |
| `bin/migrate-azure-vddk-dialog.sh`     | `bin/migrate-azure-vm-vddk.sh`     |
| `bin/migrate-gcp-dialog.sh`            | `bin/migrate-gcp-vm.sh`            |
| `bin/migrate-openstack-dialog.sh`      | `bin/migrate-openstack-vm.sh`      |
| `bin/migrate-openstack-vddk-dialog.sh` | `bin/migrate-openstack-vm-vddk.sh` |
| `bin/launch-aws-dialog.sh`             | `bin/launch-aws-instance.sh`       |
| `bin/launch-azure-dialog.sh`           | `bin/launch-azure-instance.sh`     |
| `bin/launch-gcp-dialog.sh`             | `bin/launch-gcp-instance.sh`       |
| `bin/launch-openstack-dialog.sh`       | `bin/launch-openstack-instance.sh` |

Requirements: `dialog` (preferred) or `whiptail`, and an interactive terminal
of at least 20x10 (run the script directly, not through a pipe or redirect).

What each kind asks:

- **Migrate dialogs** pick the source vCenter and the target AWS account,
  Azure subscription, GCP project, or OpenStack project from the keys in the
  matching vault, then ask
  for the source VM name, an optional certificate-validation override
  (`VALIDATE_CERTS`), whether to run preflight checks only (`PREFLIGHT_ONLY`),
  and whether to quiesce the snapshot
  (`QUIESCE_SNAPSHOT`). Without a selected vCenter they also ask for the legacy
  `VCENTER_DATACENTER` override. All but the AWS dialog ask whether to discard a
  failed run instead of migrating (`DISCARD_RUN_ID`). The datastore-direct dialogs
  (`migrate-openstack-vddk-dialog.sh`, `migrate-azure-vddk-dialog.sh`) also ask
  for the transfer backend (`BACKEND`, default auto), whether to require
  Changed Block Tracking on the source VM (`REQUIRE_CBT`), and an optional vCenter CA bundle
  (`VCENTER_CA_BUNDLE`). The OpenStack one also asks whether to compress the
  QCOW2 images (`COMPRESS`, default no; yes if `COMPRESS=true` is already set)
  and whether to run `virt-v2v-in-place` on the guest (`GUEST_CONVERT`, default
  no; with an optional `VIRTIO_WIN` path for Windows).

- **Launch dialogs** pick the target project the same way and offer the
  migrated VM from the runtime migration catalog (newest completed
  migration for that platform first; a name can also be typed). They then ask
  for the platform's launch settings: subnet, public IP, security groups,
  instance type and key pair for AWS; VM size, network names, public IP, Windows
  guest options (RDP source and license type), admin user, and SSH key resource
  for Azure; zone, machine type, network, tags, external IP and
  optional SSH key for GCP; and IP, MAC, floating IP, security group,
  config-drive, user-data, flavor, optional key pair, and network choices for OpenStack
  (see [OpenStack Launch Networking](providers/openstack.md#openstack-launch-networking)).
  Wherever the cloud API can list valid values, the dialog offers a live
  picker (backed by `bin/openstack-project-facts.py`,
  `bin/aws-project-facts.py`, `bin/gcp-project-facts.py`, or
  `bin/azure-project-facts.py`) with the
  current value pre-selected. Long single-select lists lead with a
  `Type manually (skip the list)` row so a known value can be typed without
  scrolling, and a failed lookup falls back to manual entry instead of
  aborting. The generated command records blank optional choices explicitly,
  so values left in the environment cannot override them when it is run later.
  Choosing **None** for OpenStack security groups passes an empty list.

Target choices are read from the vault with `ansible-vault view`, using
`VAULT_PASSWORD_FILE`, `ANSIBLE_VAULT_PASSWORD_FILE` /
`ANSIBLE_VAULT_IDENTITY_LIST`, or `~/.dib-vault-pass`. If the password file or
`ansible-vault` is unavailable, the dialog falls back to typing the name;
leave it blank to let the playbook auto-select a single-entry vault.

At the end the dialog offers three steps: review the generated command, save
it (default `./migrate-<vm>.sh` or `./launch-<vm>.sh`), and run it now. The
generated script is a short shell file of `export` lines followed by the
wrapper's absolute path, so a saved copy can be run from any directory. An
unsaved command is kept in `${TMPDIR:-/tmp}` if you decline to run it or if
the run exits non-zero, and removed after a successful run. Saving asks for another path
if the file already exists. Cancelling at any prompt, or pressing Esc,
exits with "Nothing was run."

The dialogs write `ARTIFACT_ROOT` and the effective vault and catalog paths
into the generated script. By default, all three paths follow `ARTIFACT_ROOT`
(which defaults to `/work/migrate-v2v`); set either `MIGRATE_V2V_VAULT_DIR` or
`MIGRATE_V2V_CATALOG_DIR` to keep that directory elsewhere. See
[Artifact Root](configuration.md#artifact-root). The shared widgets and the
terminal handling live in `bin/launch-dialog-common.sh`; the migration prompts
and command generation live in `bin/migrate-dialog-common.sh`. Ready-to-run
examples are collected in
[examples/README.md](../examples/README.md).

## Resume and Discard

Failure handling has been tested against a real vCenter and the real clouds
for every target, and resume for every target that has it (Azure, Google
Cloud and OpenStack; AWS does not resume, see below).

An Azure, GCP, or OpenStack OVF run can be resumed once it has produced both the
OVF package and its manifest. If it fails after that, the package, manifest, and
referenced VMDKs are retained for resume. If it fails earlier, the default run
directory is removed and the playbook reports that the run cannot be resumed:
fix the cause and start a new migration. With `discard_failed_artifacts=true`, a
failed run is cleaned up instead of retained. GCP also retains its GCS staging
objects. Azure removes its staged VHD blobs, because a resume uploads every
disk it still needs again.

The OVF descriptor, checksum file, and large VMDKs stay in the
run-directory root; standard OVF runs stage transient conversion files (VHDs
for Azure, QCOW2s for OpenStack) under `.conversion-attempt-*` (datastore-direct
runs still use `disks/`). Resume and cleanup use the complete run directory. A run directory
you supply with `migration_run_dir` is never deleted by the playbook,
even after success or `discard_failed_artifacts=true`; only the default
`<root>/<target>/<vm>/<run-id>` directory is removed, so delete an override
directory yourself when finished. Per-disk QCOW2 files are removed after
each upload or failed per-disk attempt; the OVF package and manifest remain
available for resume unless `discard_failed_artifacts=true` is set. The
playbook prints the run ID; resume it later with:

```bash
./bin/run-playbook.sh playbooks/migrate-azure-vm.yml \
  -e vm_name=my-vm -e datacenter=Datacenter \
  -e azure_target_project=my-sub -e 'resume_run_id=<run-id>'

./bin/run-playbook.sh playbooks/migrate-gcp-vm.yml \
  -e vm_name=my-vm -e datacenter=Datacenter \
  -e gcp_target_project=my-project -e 'resume_run_id=<run-id>'

./bin/run-playbook.sh playbooks/migrate-openstack-vm.yml \
  -e vm_name=my-vm -e datacenter=Datacenter \
  -e openstack_target_project=my-project-a -e 'resume_run_id=<run-id>'
```

Resume uses the original source, migration method, artifact path, and resolved
cloud destination. Azure, GCP, and OpenStack store that scope and the run's
completion status under `ARTIFACT_ROOT/.migration-runs`. Keep that directory
with the artifact tree. For a retained run created before this state was
recorded, verify the original settings and add `-e allow_legacy_run_scope=true`
to the CLI recovery command. This records the verified settings for subsequent
attempts.

If an Azure or OpenStack standard migration was interrupted during a disk
conversion, wait for the previous conversion to exit before resuming. Each
attempt uses its own conversion staging directory.

AWS does not resume with `resume_run_id`; a failed import is canceled and
its staged OVA is deleted from S3. Set `aws_keep_failed_ova=true` to keep the
S3 object for a follow-up import. To retry a kept OVA manually, use the bucket, key, and region printed in
the failed run's output. The AWS account needs the configured `vmimport` role
and access to that object:

```bash
aws ec2 import-image --region <region> --role-name <vmimport-role> \
  --description "Retry <vm-name>" \
  --disk-containers '[{"Format":"OVA","UserBucket":{"S3Bucket":"<bucket>","S3Key":"<key>"}}]'

aws ec2 describe-import-image-tasks --region <region> \
  --import-task-ids <import-task-id>
```

Use the licensing option appropriate for the guest OS when starting the import;
AWS recommends specifying `--license-type` or `--usage-operation`. The
returned AMI is not added to this project's migration catalog, and tagging it
does not add it, so the web form and the launch dialog cannot offer it. Record
the AMI ID and launch it from the command line in the region that holds it:

```bash
./bin/run-playbook.sh playbooks/launch-aws-instance.yml \
  -e vm_name=my-vm -e ami_id=<ami-id> \
  -e aws_target_project=<project> -e aws_region=<region> \
  -e vpc_subnet_id=<subnet-id> -e '{"security_groups": ["<sg-id>"]}' \
  -e key_name=<key-pair>
```

An explicit AMI has no recorded guest type, so the playbook cannot leave out the
key pair for a Windows guest as it normally does: omit `key_name` for a Windows
AMI. See the
[AWS VM Import image guide](https://docs.aws.amazon.com/vm-import/latest/userguide/import-vm-image.html)
for supported import options.

If the import finished but a later step failed (the snapshot check, tagging,
or the catalog append), the run deregisters the imported AMI and deletes its
snapshots, since no catalog row will ever point at them.
To give up on a failed Azure, GCP, or OpenStack run, discard it with the same
VM, source, and destination settings:

```bash
DISCARD_RUN_ID=<migration-run-id> VM_NAME=my-vm \
  OS_PROJECT_NAME=my-project-a ./bin/migrate-openstack-vm.sh
```

The playbook option is `-e discard_run_id=<id>`. A discard migrates nothing. It
removes the default run directory and the images, snapshots, imports, and staged
objects whose names carry the run ID, including those earlier attempts created.
A directory you supplied with `migration_run_dir` is kept; pass the same setting
to the discard, then delete the directory yourself, since it can hold full guest
disks. A discard fails if it could not look everything up, could not remove
something, or found nothing for that run, and it can be run again. A standard run removes its vSphere clone
and snapshot whenever it ends, so a standard discard does not look for them; if
the run was killed, check vCenter for the names the discard prints. A
datastore-direct discard removes the retained snapshot
([doc/datastore-direct.md](datastore-direct.md)). AWS runs do not resume and
clean up after themselves, so the AWS wrapper refuses `DISCARD_RUN_ID`.

`-e discard_failed_artifacts=true` instead applies to the run or resume being started: if
it fails, its artifacts are deleted rather than kept for a resume. Import polling defaults to
four hours for AWS (`import_poll_retries` 480 x `import_poll_delay` 30s) and
GCP (`gcp_import_poll_retries` 960 x `gcp_import_poll_delay` 15s) and one hour
for OpenStack (`openstack_import_poll_retries` 240 x
`openstack_import_poll_delay` 15s); raise them for very large images.

GCP imports run concurrently, so when one disk fails the others may still be
importing. Without a discard they are left to finish, and a resume reuses
their images without re-uploading those disks to GCS. A discard (either
option) cancels them (a
best-effort call to the Migrate to Virtual Machines API), waits up to
`gcp_cancel_poll_retries` (default 120) x `gcp_import_poll_delay` for them to
stop, removes the import resources, and then deletes the images this attempt
created along with any it reused from an earlier attempt. An import that
never stops is reported so its image can be removed by hand.

The datastore-direct method retains its source snapshot after a failed run.
Its resume path has been verified against a real vCenter for OpenStack and
Azure (see the tested section of
[doc/datastore-direct.md](datastore-direct.md)); use `discard_run_id` or
start a fresh run when appropriate.

## Export Artifact Manifest

Each migration records a manifest of the disks it uploads. Both source methods
produce the same overall shape — `manifest_version`, `artifact_type`, `disks`
numbered `0..n-1` in boot order with only disk 0 a boot candidate, and a
`virtual_disk_attachments` list — so the validation, import, catalog, and launch
stages run unchanged on either. The `artifact_type` and the per-disk fields
differ by method:

- **OVF export** (`bin/inspect-ova.py`, used by AWS, Azure, GCP, and the OVF
  OpenStack method): `artifact_type` `ovf` or `ova`, and per disk the source
  VMDK `path`,
  `capacity_bytes`, `populated_size_bytes` when provided, `format`,
  `ovf_position` (where the descriptor lists the disk), and the OVF attachment
  metadata (`disk_id`, `instance_id`, `address_on_parent`, `parent`).

- **Datastore-direct** (`bin/inspect-vm.py`): `artifact_type` `datastore`, and
  per disk the datastore `path`, `capacity_bytes`, `thin_provisioned`,
  `snapshot_chain_depth` (how many parent files the disk has; the `curl` backend
  refuses a non-zero depth, because it reads each disk as one flat file),
  `file_size_bytes` (null: the flat file is not measured, the conversion reads
  the backing), and an attachment keyed by the vSphere `device_key`.

Both record the ordered `source_mac_addresses` captured from vSphere, when
available, for OpenStack launches that preserve network identity;
`source_firmware` (`efi` or `bios`, which sets Azure's Hyper-V generation);
and `source_guest_id`, vSphere's guest OS ID (what VMware Tools reports, else
the configured one, such as `debian12_64Guest`). Windows guest IDs print RDP
commands (`mstsc /v:<address>` on Windows and `xfreerdp /v:<address>` on
Linux). The AWS, GCP, and OpenStack launches also use this ID to print the SSH
command for the distribution's cloud-init default user (`debian`, `ubuntu`,
`fedora`, `rocky`, `almalinux`, `centos` for CentOS 7, `cloud-user` for RHEL,
`ec2-user` for Amazon Linux). An unknown guest, or a migration recorded before
this field existed, gets `root@`, which migrated images also give the key to;
`-e launch_ssh_user=<user>` picks the SSH user outright, and
`-e launch_ssh_private_key=<path>` sets the key in the printed SSH command
(empty omits `-i`). Unset, it is the launch's public key file without `.pub`
(or that name in `~/.ssh` when no private key is next to the public one), else `~/.ssh/<key pair>` or `~/.ssh/id_<key pair>` for the key pair the
instance was launched with (whichever exists on the control host), else
`~/.ssh/cloud`. Both also record `boot_order_source` (`bootOptions` when the
VM's configured boot order named a disk, otherwise `controller`). The
datastore manifest adds `source_vm_name` and `transfer_backend` (which backend
read the disks, so a resume reuses it).

Disks are ordered by boot order: the VM's configured
`config.bootOptions.bootOrder` first, then the disk controller's bus number
(IDE, SCSI, SATA, NVMe), then the controller, then the unit on it. An OVF does
not carry the configured boot order, so an export migration reads it from the
source VM and finds that disk in the export by its controller type, bus, and
unit, refusing to go on if no disk or more than one sits there or its
capacity differs. Disk `index` follows that order, the first disk is marked
as the only boot candidate, and each OVF-manifest disk also records
`ovf_position`. The playbooks and
`bin/append-migration-catalog.py` refuse a manifest whose indexes are not
0..n-1 or whose boot candidate is not disk 0, and AWS additionally requires the
boot disk's `ovf_position` to be 0 (see [AWS migration](providers/aws.md#aws-migration)).

The manifest is target-neutral. AWS continues to import the original OVA,
OpenStack converts individual OVF VMDKs or streams disks straight from the
datastore, and the GCP workflow
uploads the referenced VMDKs to Cloud Storage and imports them through M2VM;
each workflow then creates the boot image and additional attached disks
appropriate to its platform. AWS imported AMIs receive a `Name` tag matching
the source VM name; EC2 ImportImage does not expose a separate native AMI-name
parameter.

## Migration Catalog

Every successful AWS, Azure, GCP, or OpenStack migration run appends one record to
`/work/migrate-v2v/catalogs/migration-catalog.json` via
`bin/append-migration-catalog.py`:
`vm_name`, source vCenter/datacenter, `clone_name`, `snapshot_name`, the
source `artifact_type`, target-neutral `artifact_manifest`, target platform,
`status`, and `migrated_at`. AWS records additionally contain the S3 location,
`ami_id`, `import_task_id`, and the selected vault project key; they also record
`aws_account_id` when it is known. Retries use the account ID when both rows
have one, otherwise the project key when both rows have one. Older rows
with neither field are not attributed to an account or project-scoped row.
OpenStack records contain ordered Glance image IDs and names plus the OpenStack
project (key, always recorded) and optional project ID and region; GCP records
contain the project, import location, GCS staging bucket and prefix, the boot
image name and selfLink, and ordered data-disk image names and selfLinks;
Azure records contain the subscription ID, resource group, location, storage
account, container and blob prefix, the Hyper-V generation, the boot managed
image's name and resource ID, and the ordered data-disk snapshot names and
resource IDs (older rows recorded data disks as managed images; they validate,
but only their boot disk can be launched). GCP launches from its images;
Azure launches from the boot image and data snapshots. Unlike a catalog
that tracks only current state, this one accumulates - AWS never retires
an AMI behind your back the way, say, an in-place vSphere template gets
overwritten, so an older record for the same `vm_name` is still a valid,
independently deployable AMI and stays in the file. Only an exact rerun of
the same `import_task_id` replaces its own prior entry. Such a rerun keeps
the prior entry's retention flag, and it is refused when the controller is
deleting or has deleted that entry's images. Look here rather than scrolling
back through playbook output to find an AMI ID.

The web controller's image inventory
([web/README.md](../web/README.md#manage-migration-images)) adds lifecycle fields
to these rows: `image_retained` protects a set from deletion, `status:
retiring` marks a deletion that has started but not finished, and `status:
retired` with `image_retired_at` keeps a deleted set as migration history.
Lookups and launches use only `completed` rows.

Browse the migrated images with `bin/list-image-catalog.py` (no cloud credentials
or API calls needed). It reads the runtime migration catalog by default and
shows all completed migrations, not only the latest for each VM. Set
`MIGRATE_V2V_CATALOG_DIR` to use another catalog directory. If upgrading from a
checkout that still stores catalogs in the repository, copy them once before
removing those files:

```bash
mkdir -p /work/migrate-v2v/catalogs
cp catalogs/migration-catalog.json catalogs/deployment-catalog.json /work/migrate-v2v/catalogs/
```

```bash
./bin/list-image-catalog.py
./bin/list-image-catalog.py --provider openstack --project my-project --region RegionOne
./bin/list-image-catalog.py --provider azure --project my-subscription-id --region westus2
./bin/list-image-catalog.py --vm-name my-vm --status all
./bin/list-image-catalog.py --provider aws --project 123456789012 --region eu-west-1
./bin/list-image-catalog.py --catalog /path/to/migration-catalog.json --json
```

The report includes migration time and ID, source vCenter/datacenter,
project/account and region, and the AMI or ordered per-disk images. `--platform`
is an alias for `--provider`; `--project` matches recorded project names/keys or
IDs (AWS: account ID or project key). `--region` requires an exact recorded
region, except that Azure locations ignore case and spaces (`West US 2`
matches `westus2`); for GCP it matches the import location, not an instance's zone. Rows
without that scope do not match a scope filter. `--status` defaults to
`completed`; use `all` to include every status. Rows are grouped by VM and
platform with newest migrations first, and `--json` returns the matching full
rows as a JSON list. This reports catalog contents without modifying them or
checking whether the images still exist in the cloud; use reconciliation for
that check.

`playbooks/launch-aws-instance.yml` reads AWS entries in this catalog through
`bin/lookup-migration-ami.py`, which picks the most recent `status: completed`
entry for the given `vm_name`; pass `--migration-id <clone-name>` to select a
specific catalog run, or `--source-vcenter-key <vault-key>` to restrict the
source. The launch dialogs and web picker expose each run with its vCenter,
project, region, date, and migration ID, so older completed runs can be chosen.
Without an explicit run or vCenter, lookup fails when matching entries come
from multiple source vCenters. Pass `--project <account-id-or-key>` when
selecting among multiple AWS accounts and `--region <region>` to restrict
the match to one region (the launch playbook passes its `aws_region`,
since an AMI cannot be launched in another region). With `--project`,
rows recorded for that account or vault project key win; the newest legacy
rows without either `aws_account_id` or `aws_project` are used as a fallback,
since they could come from any account. OpenStack entries contain an ordered
list of Glance image IDs, one per source disk, for use by the OpenStack launch workflow;
`bin/lookup-migration-openstack.py --project <name-or-id> --region <region>`
picks the newest `completed` migration for one `vm_name` in one project and
region, and the launch playbook refuses a migration from another project
because Glance images and Cinder volumes cannot move across projects. GCP
entries are resolved the same way: `bin/lookup-migration-gcp.py --project
<project-id>` selects the newest `completed` migration for one
`vm_name` in one project, and the launch playbook uses it to derive the
project, boot image, and data-disk image names unless explicit image names
are supplied. Azure entries contain the boot image, data-snapshot IDs, and the
subscription/resource group for one `vm_name`; `bin/lookup-migration-azure.py
--project <subscription-id>` picks the newest `completed` migration
for one VM in one subscription, and the launch playbook uses it to derive the
image and snapshot names unless explicit names are supplied. If no migration
ID is supplied, the newest migration wins within the selected project and
region. The Azure and GCP lookups match the subscription or project ID, not a
vault key; the launch playbooks resolve the key first. A lookup stops if the
VM's matching migrations come from more than one source vCenter: supply the
migration ID, or `--source-vcenter-key` when running the tool. "Newest" compares `migrated_at` as a parsed instant,
so timestamps with a non-`Z` UTC offset sort correctly, and the catalog files
and launch dialogs order rows the same way. New writes are fully validated;
the readers still tolerate rows written before the current schema.

Set `MIGRATION_ID=<clone-name>` in a launch wrapper to launch a specific
catalog run outside the dialog or web form. On the playbook directly, use
`-e migration_id=<clone-name>`.

The dialogs and web forms offer an optional SSH TCP probe after launch. It is
off by default because the controller may not be able to reach a guest's
network. Set `GUEST_PROBE=true` with a wrapper or
`-e guest_probe_enabled=true` with a playbook to wait up to five minutes for
port 22. The result is saved in the deployment catalog as
`guest_probe_status` (`passed`, `timed_out`, `no_address`, `skipped_windows`,
`skipped_unknown_guest_os`, or `not_requested`). Windows guests and guests
with an unknown OS are skipped. The probe checks TCP reachability and does not
authenticate to the guest.

## Deployment Catalog

Each OpenStack launch uses a unique launch token in additional Cinder volume
names and pre-created network-identity port names. Set `launch_run_id`
explicitly when retrying the same launch operation only after confirming that
the prior server and its ports were removed; ports already attached to a
server cannot be reused, and their MACs remain reserved until the ports are
deleted.

Every successful AWS, Azure, GCP, or OpenStack launch appends one
record to `/work/migrate-v2v/catalogs/deployment-catalog.json` via
`bin/append-deployment-catalog.py`. AWS records contain `vm_name`,
`target_platform`, `ami_id`, the `import_task_id` it came from, `instance_id`,
`instance_type`, the selected vault project key, `aws_region`, `vpc_subnet_id`,
`status`, and `launched_at`; they also record `aws_account_id` when
known. Azure records contain the VM name, subscription, resource group,
location, size, boot image ID, attached data-disk names, private and public
IPs, `source_migration_id`, `status`, and `launched_at`. OpenStack records
contain `vm_name`, `target_platform`, `openstack_server_id`, the ordered image
IDs, project (key), optional project ID and region, flavor, network and per-NIC
`openstack_network_ids`, the port-backed `openstack_nics` entries, explicit
`openstack_port_ids` when ports were pre-created, attached data-volume IDs,
`source_migration_id`, `status`, and `launched_at`. Pre-created ports are not deleted automatically
when a server is later deleted; remove them explicitly when their MACs or
fixed IPs must be reused. `bin/reconcile-catalog-openstack.py` reports
remaining port IDs as orphans when it removes a deployment whose server is
already gone. GCP records contain the instance name, project, zone, machine
type, boot image, attached data-disk names, `source_migration_id`, status, and
`launched_at`. `source_migration_id` is empty when the image was given by hand;
OpenStack and GCP records written before it was added do not have it.
Deployment `status` is recorded as each cloud reports it, so its casing is
per platform: AWS `running`, Azure and GCP `RUNNING`, OpenStack `ACTIVE`.
Only the lowercase `retired` left by older reconciliation runs is shared.
Compare `status` case-insensitively when filtering across platforms.
A launch that reuses an earlier AWS, Azure, or GCP instance starts it first if
it was stopped.
Same accumulate-not-supersede reasoning as the migration catalog - the same
AMI or image can legitimately be launched more than once, so history is
kept rather than overwritten; only an exact rerun against the same target
resource identity replaces its own prior entry.

## Remove an individual catalog record

Use `bin/remove-catalog-entry.py` to remove the record for a migration or
launch you have already retired. The command reads the runtime catalogs and
previews matching records by default. It edits the chosen catalog only when
you pass a record key with `--remove`. It makes no cloud calls.

```bash
./bin/remove-catalog-entry.py --name windows10-base
./bin/remove-catalog-entry.py migration --status retired
./bin/remove-catalog-entry.py launch --name windows10-test
./bin/remove-catalog-entry.py launch --remove "$RECORD_KEY"
```

Omit the catalog type to preview both catalogs. Set `RECORD_KEY` to the key
printed above the intended record and specify its catalog type when removing
it. Launch records can still show the status from the original launch, so
search by name or instance ID. If the record changed
since the preview, run the preview again. When identical duplicate records
share a key, each removal takes one copy. A migration record is refused
while its image deletion is unfinished or its image set is marked retained
(release it in the image inventory first). A **completed** migration's images
may still exist, and removing its record drops them from the image inventory
and every lookup, so the command refuses it unless you add `--force`: delete
the images from the image inventory first if they should go too, and use
`--force` only for a record whose images are already gone.

Removal is also available from the controller: in **Maintenance**, open
**Catalog**, choose **Remove record** on a migration or launch panel, review
the record, and confirm ([web/README.md](../web/README.md#accounts-jobs-and-security)).
The same rules apply: the record must still match what the page showed, a
retained migration or one whose image deletion is queued or in progress cannot
be removed, and the confirmation page for a completed migration warns that its
images may still exist (confirming there takes the place of `--force`).

## Catalog Reconciliation

Reconciliation removes stale catalog entries when images or deployments were
deleted outside this repository. Run the appropriate script with `--dry-run`
first. The scripts do not delete cloud resources. They preserve migration
history recorded when the web controller deletes an image set.

| Destination | Script                               | Scope              |
| ----------- | ------------------------------------ | ------------------ |
| AWS         | `bin/reconcile-catalog-aws.py`       | Account and region |
| Azure       | `bin/reconcile-catalog-azure.py`     | Subscription       |
| GCP         | `bin/reconcile-catalog-gcp.py`       | Project            |
| OpenStack   | `bin/reconcile-catalog-openstack.py` | Project and region |

### AWS Catalog Reconciliation

AWS reconciliation removes completed rows whose AMIs are gone and active
deployment rows whose instances are gone or terminated. It supports region,
profile, `--project-id`/`--account-id`, and `--force` selection. Exported AWS
credentials take precedence over the [AWS vault](vaults.md#credentials-for-the-bin-tools).

### Azure Catalog Reconciliation

Reconcile the catalogs against Azure with `bin/reconcile-catalog-azure.py`
when migrated images, snapshots, or launched VMs may have been removed outside
this repository. It removes completed migration rows whose managed images or
snapshots are gone, active deployment rows whose Azure VMs are gone, and
legacy rows already marked `retired` from either catalog. It never deletes cloud resources.
It scopes one subscription per run (inferred when the catalogs hold one, else
`--subscription`, aliases `--project` and `--project-id`), verifies each migration image or snapshot
ID belongs to that subscription, and refuses unusually large removals unless
`--force` is supplied. Use `--dry-run` first. Exported `AZURE_TENANT` (or
`AZURE_TENANT_ID`), `AZURE_CLIENT_ID`, and `AZURE_SECRET` (or
`AZURE_CLIENT_SECRET`) are used when set. Otherwise it uses the service
principal from the Azure vault, matched by subscription ID (`--project` also
accepts a vault key; `--vault` names another file), and only then
`DefaultAzureCredential` (`az login`, managed identity), so a personal login
blocked by Entra ID security defaults does not matter:

```bash
./bin/reconcile-catalog-azure.py --dry-run
./bin/reconcile-catalog-azure.py
```

### GCP Project Reconciliation

GCP migration and deployment catalog entries are scoped by `gcp_project`.
If the catalogs contain one project, reconciliation selects it automatically.
For catalogs spanning projects, it selects a unique matching project from the
GCP vault (the same single-entry default used by the playbooks), or the active
Google default project when that identifies a catalog project. Otherwise,
pass `--project-id`. Credentials come from `--credentials-file`, else an
exported `GOOGLE_APPLICATION_CREDENTIALS`, else the GCP vault entry whose key,
`gcp_project`, or `project_id` matches, else the gcloud application-default
login:

```bash
./bin/reconcile-catalog-gcp.py --project-id my-project-a --dry-run
```

Entries for other projects are left untouched. Set `GOOGLE_CLOUD_PROJECT`
when you want the ambient Google default to select a project from a
multi-project catalog. If the default does not identify any catalog project,
the run asks for `--project-id` rather than guessing.

### OpenStack Catalog Reconciliation

Reconcile OpenStack migration images and deployments against the live cloud
when resources may have been removed outside this repository. The script uses
resource UUIDs from both catalogs and removes the exact entries whose resources
are missing. A shared clone name or server ID does not remove any other row.
It never deletes cloud resources, but removed rows are not kept anywhere, so
copy the catalog files under `$ARTIFACT_ROOT/catalogs` first if you may want
the previous state back. It also removes OpenStack entries
already marked `retired` by an older reconciliation run. Use `--dry-run` first:

```bash
./bin/reconcile-catalog-openstack.py \
  --region-name US-WEST-OR-1 \
  --project-id 9876543210123456 \
  --dry-run

./bin/reconcile-catalog-openstack.py \
  --region-name US-WEST-OR-1 \
  --project-id 9876543210123456
```

Only entries for the selected region are checked, because Glance, Nova, and
Cinder IDs are per region. Older rows with no recorded `openstack_region`
could belong to any region, where their resources would look missing from
here, so they are skipped: each is reported on a "skipping ... no
openstack_region recorded" line and is neither checked nor removed. Such a
legacy row already marked `retired` is still removed by status. The
`--force` threshold counts only the
rows that are checked.

When none of the project's rows records a region (a single-region cloud whose
vault leaves `region_name` empty), omit `--region-name`: the run connects to
the credentials' default region and checks every row. Passing a region the
catalogs do not record stops the run instead.

One run reconciles one project: `--project-id` accepts a project name or ID
and is required whenever the
catalogs hold more than one OpenStack project, and entries for other projects
are left alone rather than treated as an error. Repeat per project.

OpenStack authentication comes from `--cloud <name>` (a `clouds.yaml`
entry), else an exported `OS_CLOUD` or `OS_*` RC environment, else the
OpenStack vault entry whose key, `project_name`, or `project_id`
matches the project in scope (used alone, with nothing filled in from
`clouds.yaml`). With none of those the run stops and says so:

```bash
# Nothing exported: the vault entry for the catalog's project
./bin/reconcile-catalog-openstack.py --dry-run

# A clouds.yaml entry (~/.config/openstack/clouds.yaml)
./bin/reconcile-catalog-openstack.py --cloud my-cloud \
  --project-id my-project-a --region-name US-WEST-OR-1 --dry-run

# An RC file overrides the vault for this shell
source ~/my-project-a-openrc.sh
./bin/reconcile-catalog-openstack.py \
  --project-id my-project-a --region-name US-WEST-OR-1 --dry-run
```

`--region-name` defaults to the catalog's region for that project, and
`--project-id` (name or ID) selects the project.
The authenticated project ID must match `--project-id` (string-compared, so
either form works), and it must have entries
in the requested region; other projects' entries are out of scope and kept.
API errors abort reconciliation; they are
not treated as missing resources. A migration entry is removed only when all
of its recorded Glance images are missing (if only some are missing, the row
is kept and a warning is printed). A deployment entry is removed when its
server or any recorded data volume is missing. When the server is gone but
pre-created network-identity ports from `openstack_port_ids` (or port-id
entries in `openstack_nics`) still exist, the dry-run output lists those
orphan ports so operators can delete them before reusing the MAC or fixed IP;
the reconciler never deletes cloud resources itself. If more than half of the
scoped entries are stale, the write is refused; inspect the dry run and add
`--force` only when that removal is intentional.
