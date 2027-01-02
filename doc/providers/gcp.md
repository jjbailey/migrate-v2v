# GCP

[Documentation index](../README.md) · [Project overview](../../README.md)

<!-- markdownlint-disable MD013 -->

Complete [installation](../installation.md) and [access configuration](../configuration.md)
first. [Getting started](../getting-started.md) explains preflight and the shared
migration-to-launch sequence. Run command examples from the repository root.
After cloud resources are removed, see [catalog reconciliation](../operations.md#gcp-project-reconciliation).

## GCP Migration

`playbooks/migrate-gcp-vm.yml` exports the VM as an OVF package, uploads
its VMDKs to Cloud Storage, and imports each disk through Migrate to
Virtual Machines. The boot disk receives guest OS adaptation; data disks
skip it. Before creating a snapshot or exporting, preflight verifies that
the configured Cloud Storage staging bucket is accessible. The bucket must
already exist; the workflow does not create it. Check the [supported guest OS
list](https://docs.cloud.google.com/migrate/virtual-machines/docs/5.0/discover/supported-os-versions)
before migrating. The playbook submits each disk for import as soon as it
is staged, so imports can run while later disks upload. The guest must be
on Google's supported list because M2VM adapts the boot disk for Compute
Engine. Image names embed the run ID and are truncated to Compute Engine's
63-character limit. The staged VMDKs live at
`gs://<gcs_bucket>/migrate-v2v/<run-id>/` and are deleted after success or
retained after failure until the run is resumed or discarded. Existing same-named images are replaced
by default (`gcp_replace_existing_image=true`).

Use `bin/migrate-gcp-vm.sh` or `bin/migrate-gcp-dialog.sh` as alternatives to
the playbook command below. For a failed run, see
[resume and discard](../operations.md#resume-and-discard).

```bash
./bin/run-playbook.sh playbooks/migrate-gcp-vm.yml \
  -e vm_name=my-vm -e datacenter=Datacenter
```

A clean Ubuntu 24.04.5 controller migrated a one-disk, 40 GiB UEFI Ubuntu
26.04.1 VM to GCP. The 1.65 GiB stream-optimized VMDK uploaded to the configured
Cloud Storage bucket at 3.5 MiB/s; M2VM OS adaptation and image creation
succeeded, and the controller removed the staging object, local export,
snapshot, and clone after cataloging the image.

## GCP Launch

`playbooks/launch-gcp-instance.yml` launches a Compute Engine instance from
the newest completed GCP migration and attaches persistent disks made from
the data images. Use `bin/launch-gcp-instance.sh` or the guided
`bin/launch-gcp-dialog.sh` as alternatives to the playbook command below.

```bash
./bin/run-playbook.sh playbooks/launch-gcp-instance.yml \
  -e vm_name=my-vm \
  -e gcp_target_project=my-project-a \
  -e gcp_zone=us-central1-a \
  -e gcp_machine_type=e2-standard-2 \
  -e gcp_network=default
```

GCP uses the selected VPC network and subnet. It has no named key-pair
resource: project or instance `ssh-keys` metadata supplies access. Migrated
images do not have `google-guest-agent`, so use ordinary `ssh` with an
inherited key; `gcloud compute ssh` and the Console's temporary-key flow depend
on that agent. A failed launch deletes the data disks it created (disks an
earlier attempt left and this one reused are kept, so a retry can use them
again). A launch retry reuses an instance only when its metadata identifies
the same VM and migration and its disks come from the selected images, and
starts it if it was stopped or suspended. Launch
accepts `gcp_disk_type` and network and tag options. The wrapper reads
`GCP_TARGET_PROJECT`, `GCP_ZONE`, `GCP_MACHINE_TYPE`, `GCP_NETWORK` (default
`default`), `GCP_SUBNETWORK`, `GCP_STATIC_ADDRESS`, and `GCP_TAGS_JSON`
(a JSON array of network tags). The launch forms list unused regional
static external IPv4 addresses for the selected zone. They display the IP
address but pass the address resource name to GCP. Leave `GCP_STATIC_ADDRESS`
blank to receive an ephemeral external address. Set `GCP_NO_ADDRESS=true`
to create an instance without an external IP. With an external IP, the launch
warns when a firewall rule on the network admits SSH (or RDP for a Windows
guest) from `0.0.0.0/0` to the instance (the `default` network's `default-allow-ssh` does): the migrated
guest keeps its source credentials. The clean-controller test launched
`gcp-controller-test-ubuntu26041` as an `e2-standard-2` in `us-central1-a`
this way; its private IP was `10.128.0.17`, and the serial console reached
the Ubuntu login prompt. SSH was not tested from the controller because the
instance has no external IP.

## GCP SSH Access

Register the standing key once at project level, the way an AWS or OpenStack
keypair is registered once in the cloud. Every launched instance then inherits
it and no per-launch key argument is needed:

```bash
# merge, do not overwrite: this metadata key holds every project SSH key.
# Each step runs only if the previous one succeeded, and nothing is written
# unless the existing keys were read back one per line.
keys=$(mktemp) &&
gcloud compute project-info describe --project=my-project \
  --format='value(commonInstanceMetadata.items.filter("key:ssh-keys").extract(value).flatten())' \
  > "$keys" &&
grep -q . "$keys" &&
printf 'cloudinit:%s\n' "$(cat ~/.ssh/id_ed25519.pub)" >> "$keys" &&
gcloud compute project-info add-metadata --project=my-project \
  --metadata-from-file=ssh-keys="$keys"
rm -f "$keys"
```

Keep `.flatten()`: without it `value()` prints the key list as one Python-style
`['...\n...']` string, and writing that back replaces every project key,
including the `cloudinit:` entry, with an unusable value. The `grep -q .` guard
stops when no existing keys were read (a failed or mistyped `describe`). Only
if the project genuinely has no `ssh-keys` yet, write the new `cloudinit:`
line to the file yourself and run just the `add-metadata` step.

The `cloudinit:` prefix is required. cloud-init's GCE datasource accepts
only `cloudinit` or the image's own default user (`debian`, `ubuntu`) and
**silently discards every other prefix**, including `root`, leaving an empty
`authorized_keys` with no error anywhere but the serial console. Entries
for real usernames are honored only by `google-guest-agent`, which migrated
images do not have. Where the image sets `disable_root: false`, cloud-init
applies the key to both the image's default user and `root`.

A Linux launch without a key file checks the project for a `cloudinit:` entry
(or one for the image's default user) and prints a warning when there is none,
or when it cannot read the project's metadata. The launch still goes ahead,
because the image may have a login of its own.

To add an extra key for a single launch, set `gcp_ssh_public_key_file`
(wrapper: `GCP_SSH_KEY_FILE`) to a public key file. It is injected as instance
`ssh-keys` metadata and cloud-init merges it with the inherited project
keys rather than replacing them. `gcp_ssh_user` (wrapper: `GCP_SSH_USER`)
sets its prefix and defaults to `cloudinit`.

Keys are applied by cloud-init's `cc_ssh` module, whose frequency is
`PER_INSTANCE`. Changing project or instance metadata therefore has no effect
on an already-launched instance, and neither does a reboot or `instances
reset`: the instance ID is unchanged, so the module does not re-run. To
change an instance's keys, delete and relaunch it.
