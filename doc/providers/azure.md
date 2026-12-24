# Azure

[Documentation index](../README.md) · [Project overview](../../README.md)

<!-- markdownlint-disable MD013 -->

Complete [installation](../installation.md) and [access configuration](../configuration.md)
first. [Getting started](../getting-started.md) explains preflight and the shared
migration-to-launch sequence. Run command examples from the repository root.
After cloud resources are removed, see [catalog reconciliation](../operations.md#azure-catalog-reconciliation).

## Azure Migration

`playbooks/migrate-azure-vm.yml` (through `bin/migrate-azure-vm.sh` or
`bin/migrate-azure-dialog.sh`) migrates one vSphere VM into Azure managed
images and snapshots:

1. The shared VMware pipeline snapshots the source VM, clones it, and exports
   a validated OVF package; the source VM's firmware (`efi` or `bios`) is
   recorded in the artifact manifest.
2. Each VMDK is converted with `qemu-img` to the **fixed VHD** Azure requires
   (`subformat=fixed,force_size=on`), through a temporary file that is only
   promoted on success. The VHD is written sparse, so it costs only the used
   blocks on disk. A virtual size that is not a whole number of MiB is
   rejected before anything is uploaded, because Azure only rejects it at
   image-creation time, after the whole disk has been sent. Conversions run
   one disk ahead of the upload that needs them.
3. The staging storage account named in the vault is created when missing
   (Standard_LRS, StorageV2, HTTPS-only, TLS 1.2, no public blob access,
   tagged `managed_by: migrate-v2v`); an existing account is used exactly as
   it is, after a region check, because Azure only creates an image from a
   VHD in the same region. The blob container (`azure_storage_container`,
   default `migrate-v2v-images`, overridable per vault entry) is ensured once
   before uploading any pending disks. The VHD uploads as a page blob through
   `bin/upload-page-blob.py`, which skips all-zero pages, so only the used
   blocks travel. It sends 8 page writes at a time (`-e
azure_upload_workers=N`) and retries each one on its own; the
   collection's upload chained every write on the last one's ETag, so a single
   retried write on a long upload failed the disk with `ConditionNotMet`.
4. Each disk is registered as `<vm>-migration-<run id>-disk-<n>`: the first
   as a managed image (the boot image), the rest as managed snapshots,
   imported from the staged blob. Azure cannot create a managed disk from a
   managed image, but it can from a snapshot, which is how a launch attaches
   data disks; both are billed by used size. The image's Hyper-V generation follows the source VM's firmware - `V2`
   (Gen2/UEFI) for an `efi` guest, `V1` (Gen1/BIOS) otherwise - unless
   `-e azure_hyper_v_generation=V1|V2` overrides it. Image and snapshot names
   carry the run ID. When a new run finds one of its names already taken, the
   resource is deleted and recreated by default
   (`azure_replace_existing_image: true`); set it to `false` to refuse instead.
   A resume always replaces its own run's failed or unfinished images and
   snapshots, whatever that setting says.
5. The staged VHD blobs are deleted however the run ends - a managed image or
   snapshot holds its own copy of the disk, and a resume uploads every pending
   disk again because an interrupted upload can leave an incomplete page blob.
   A failed run keeps the run directory so `-e resume_run_id=<id>` can reuse
   completed images and snapshots and redo only what is left;
   `-e discard_run_id=<id>` (`DISCARD_RUN_ID`) removes that run's images and
   snapshots instead.

Select a subscription with `-e azure_target_project=<vault-key-or-subscription-id>`
(`AZURE_TARGET_PROJECT` for the wrappers); a single-entry vault is selected
automatically. Credentials go to every `azure.azcollection` module through
`module_defaults`, never through the environment, so the service principal's
secret is not visible in `ps` during a multi-GB upload, and the modules never
fall back to a logged-in `az` session.

## Azure Datastore-Direct Migration

`bin/migrate-azure-vm-vddk.sh` (`playbooks/migrate-azure-vm-vddk.yml`), or
the guided `bin/migrate-azure-vddk-dialog.sh`,
streams snapshot disks into the fixed VHDs Azure requires, without a clone or
OVF export. See the [Azure datastore-direct guide](../datastore-direct.md)
for its requirements and limits.

```bash
VM_NAME=my-vm AZURE_TARGET_PROJECT=my-sub ./bin/migrate-azure-vm-vddk.sh
```

## Azure Launch

`playbooks/launch-azure-instance.yml` (through `bin/launch-azure-instance.sh`
or `bin/launch-azure-dialog.sh`)
creates a VM from the newest completed Azure migration of `VM_NAME` in the
selected subscription:

```bash
VM_NAME=my-vm AZURE_TARGET_PROJECT=my-sub ./bin/launch-azure-instance.sh
```

- The boot image becomes the OS disk (`<vm>-osdisk`, `StandardSSD_LRS`), and
  each data snapshot is copied into a new managed disk (`<vm>-data-<n>`)
  attached at LUN `n-1`, so several launches of one migration never share a
  disk.

- A Linux boot image is generalized, so Azure provisions the VM: cloud-init
  with the Azure datasource creates `AZURE_ADMIN_USERNAME` (default
  `azureuser`) with an SSH key, which every Linux launch needs. A guest without it fails with
  `OSProvisioningTimedOut`. The VM can reach `PowerState/running` while Azure
  still reports `provisioningState=Creating`; the launch task waits for Azure's
  provisioning state before it records the deployment. Migration does not
  install or configure cloud-init in the source guest.

- A Windows guest's boot disk is migrated as a snapshot of the specialized
  (not sysprepped) OS disk. The launch copies it into `<vm>-osdisk` and
  attaches it, so nothing is provisioned and no SSH key is needed: sign in
  over RDP with the guest's own accounts. The source prefix below also admits
  RDP (`AZURE_RDP_SOURCE_PREFIX` overrides it), and `AZURE_LICENSE_TYPE`
  (`Windows_Server` or `Windows_Client`) sets the licence benefit. Before
  upload the migration enables Remote Desktop and its firewall rules for
  every profile and disables VMware Tools in the disk's registry (libguestfs,
  as for OpenStack); see
  [doc/windows.md](../windows.md#azure).

- Like the AWS and OpenStack key pairs, the key is an Azure SSH public key
  resource, `AZURE_SSH_KEY_NAME` (default `cloud`), in the vault's resource
  group. A missing key stops the launch before anything is created. Register
  one once with
  `az sshkey create --resource-group <rg> --name cloud --public-key @<file>.pub`.
  `AZURE_SSH_KEY_FILE=<file>.pub` supplies the key from a local file instead.
  `./bin/azure-project-facts.py <subscription>` lists the key resources with
  their SHA256 fingerprints (as `ssh-keygen -l` prints them), and the launch
  dialog offers them as a picker.

- Networking lives in the vault's resource group: the VNet
  `migrate-v2v-vnet` (`10.80.0.0/16`), subnet `migrate-v2v-subnet`, and NSG
  `migrate-v2v-nsg` (SSH allowed from `azure_ssh_source_prefix`) are created
  only when missing and otherwise used as they are. A Windows VM's NIC also
  joins the application security group `migrate-v2v-rdp-asg`, the only
  destination of the NSG's RDP rule
  ([doc/windows.md](../windows.md#azure)). These names can be changed
  (`AZURE_VNET_NAME`, `AZURE_SUBNET_NAME`, `AZURE_NSG_NAME`). Set
  `AZURE_SSH_SOURCE_PREFIX` (the dialog asks when the VM gets a public IP) to
  choose the SSH source. Supply a CIDR or service tag;
  `*` explicitly allows SSH from anywhere. An existing NSG keeps its own
  rules, so the prefix is required only when a public-IP launch has to
  create the NSG. Each VM gets its own NIC and, unless
  `AZURE_NO_PUBLIC_IP=true`, a static Standard Public IP. Set
  `AZURE_PUBLIC_IP_NAME` to attach an existing unattached static Standard IPv4
  resource in the configured resource group and region. The launch forms list
  compatible addresses and display the numeric IP while submitting the Azure
  resource name. Leave it blank to create `<vm>-pip`. A selected existing
  Public IP is never deleted by failed-launch cleanup.

- The launch dialog and web form suggest VM sizes for the chosen subscription
  and its configured region, with vCPU and memory details. Arm64 sizes are
  left out, because migrated guests are x64. So is any size whose vCPUs do not
  fit in the cores left in its family's quota (such as `standardBsv2Family`)
  or in the region's total. A stopped VM that is not deallocated still holds
  its cores. You can also enter a size manually. Run `./bin/azure-project-facts.py <subscription> --vm-sizes`
  to see the list. When `AZURE_VM_SIZE` is unset, the playbook uses `Standard_B2s_v2`.
  The VM name follows
  `INSTANCE_NAME` or `VM_NAME`, lowercased to letters, digits, and hyphens.
  An existing VM of that name is reused only when its tags mark it as a
  launch of the same migration, and is started if it was stopped. When there
  is no such VM but its
  `<vm>-osdisk` or `<vm>-data-N` disks remain (Azure keeps them when a VM is
  deleted), the launch stops before creating anything rather than attaching
  them in place of fresh copies of the snapshots;
  `-e azure_replace_stale_disks=true` deletes the unattached ones and
  continues.

- The launch is recorded in
  `/work/migrate-v2v/catalogs/deployment-catalog.json`.
