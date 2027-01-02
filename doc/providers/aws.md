# AWS

[Documentation index](../README.md) · [Project overview](../../README.md)

<!-- markdownlint-disable MD013 -->

Complete [installation](../installation.md) and [access configuration](../configuration.md)
first. [Getting started](../getting-started.md) explains preflight and the shared
migration-to-launch sequence. Run command examples from the repository root.
After cloud resources are removed, see [catalog reconciliation](../operations.md#aws-catalog-reconciliation).

## AWS Migration

Run `playbooks/bootstrap-aws-import.yml` once per AWS account and region, or
when the staging bucket or import role changes. It creates the S3 bucket and
`vmimport` IAM role, and gives the bucket a rule that aborts incomplete
multipart uploads after 7 days (an existing lifecycle configuration is left
alone). `playbooks/migrate-aws-vm.yml` then exports the VM to an AMI. A failed
import is canceled and its staged OVA is deleted from S3, because AWS runs do
not resume; set `aws_keep_failed_ova=true` to keep it for a manual import.
For migration, use `bin/migrate-aws-vm.sh` or the guided
`bin/migrate-aws-dialog.sh` as alternatives to the playbook command below.

```bash
./bin/run-playbook.sh playbooks/bootstrap-aws-import.yml
./bin/run-playbook.sh playbooks/migrate-aws-vm.yml \
  -e vm_name=my-vm -e datacenter=Datacenter
```

The boot disk must appear first in the OVF because VM Import uses descriptor
order for the root volume. `aws_allow_boot_order_mismatch=true` overrides the
preflight check; the imported snapshot count must still match the manifest.
An EFI source VM imports with `boot_mode=uefi`, from the firmware recorded in
the run's manifest; for other firmware the parameter is left out and AWS
infers the mode. Set `aws_import_boot_mode=uefi` or `legacy-bios` to override.

The local AWS OVA is written under
`/work/migrate-v2v/aws/<vm-name>/<run-id>` by default; set
`migration_run_dir` to place this potentially large file elsewhere, for example:

```bash
./bin/run-playbook.sh playbooks/migrate-aws-vm.yml \
  -e vm_name=my-vm \
  -e migration_run_dir=/mnt/migration-storage/my-vm-run
```

## AWS Launch

`playbooks/launch-aws-instance.yml` launches an EC2 instance from the newest
completed AWS migration catalog entry for the VM in the selected region.
The wrapper is `bin/launch-aws-instance.sh`; for a guided launch, use
`bin/launch-aws-dialog.sh`.

```bash
./bin/run-playbook.sh playbooks/launch-aws-instance.yml \
  -e vm_name=my-vm \
  -e vpc_subnet_id=subnet-0123456789abcdef0 \
  -e security_groups='["sg-0123456789abcdef0"]' \
  -e key_name=my-ssh-key
```

## AWS Launch Networking

AWS uses `assign_public_ip` on the EC2 network interface (enabled by default
in the playbook). Set `AWS_NO_PUBLIC_IP=true`, or answer No to **Public IP** in
the dialog or web form, to launch without a public address; it cannot be
combined with an Elastic IP. The launch dialog and web app also list unassociated VPC
Elastic IPs in the selected account and region. Selecting one passes its
allocation ID as `AWS_ELASTIC_IP_ALLOCATION_ID`; the playbook disables the
temporary automatic public address, revalidates that the Elastic IP is still
available, and associates it after the instance starts. Leave the field blank
for the original automatic-public-IP behavior.

When the instance has a public address, the launch warns if one of its security
groups admits SSH (RDP for a Windows guest) from `0.0.0.0/0` or `::/0`: the migrated guest
keeps its source credentials. The warning needs `ec2:DescribeSecurityGroups`;
without it the launch continues without checking.

`bin/launch-aws-instance.sh` passes `AWS_KEY_NAME` as the EC2 key pair and
defaults it to `cloud`, which must exist in the region. Set it to the key
pair you use, or set `AWS_KEY_NAME=` to omit one. The playbook's `key_name`
has no default. A Windows guest (by the migration's recorded guest ID) is
launched without a key pair: EC2 uses one only to encrypt a password it
generates, which a migrated guest never does, and it refuses ED25519 key
pairs for Windows AMIs. With an explicit `ami_id` there is no recorded guest,
so leave the key pair empty for a Windows AMI. The wrapper also reads
`AWS_TARGET_PROJECT` (vault project or account), `AWS_INSTANCE_TYPE`,
`AWS_SUBNET_ID`, and `AWS_SECURITY_GROUPS_JSON` (default `["default"]`).
Launch also accepts `extra_tags`.
