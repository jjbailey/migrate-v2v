# Troubleshooting

[Documentation index](README.md) · [Project overview](../README.md)

<!-- markdownlint-disable MD013 -->

Common failures:

- Missing AWS `vmimport` role or staging bucket: run
  `playbooks/bootstrap-aws-import.yml` first.

- GCP M2VM rejects the guest OS: verify the source OS is on Google's supported
  list.

- Snapshot quiescing fails because VMware Tools are unavailable: use
  `-e quiesce_snapshot=false`.

- A VM name matches more than one vSphere object: use a unique VM name.

- A resume reports an exported OVF disk (VMDK) missing or incomplete: do not
  delete it, because a resume never exports again. Restore the file in the run
  directory from a valid copy and resume, or discard the run
  (`-e discard_run_id=<id>`) and start a new migration. Converted disk files
  need no attention: each attempt makes its own from the VMDKs.

- An OpenStack resume fails because an existing Glance image is not `active`
  (an interrupted upload left it `queued`, `saving`, or `killed`): delete that
  image and resume again.

- A migration stops with "disk order is not usable" or "out of manifest disk
  order": the manifest's disks must be numbered 0..n-1 with only disk 0 as the
  boot disk, and imported image names must end `-disk-<index>` in that order.

- AWS refuses to upload because the boot disk is not first in the OVF: see
  [`aws_allow_boot_order_mismatch`](providers/aws.md#aws-migration).

- Datastore-direct: "nbdkit's vddk plugin is not installed" or "found no
  VixDiskLib" (with `BACKEND=vddk`, or in `auto`'s fall-back-to-curl message):
  build the plugin or link the library as
  [doc/datastore-direct.md](datastore-direct.md) describes, or use
  `BACKEND=curl`.

- Datastore-direct: "vCenter would not serve ... (HTTP 500)" with the curl
  backend: the VM is powered on and its disks are on VMFS, which ESXi locks.
  Power it off, or install the `vddk` backend.

- Datastore-direct: "already has snapshots ... the curl backend cannot read
  them": delete or consolidate the VM's snapshots, or use the `vddk` backend.

- Datastore-direct: a failed run keeps its migration snapshot on the source VM
  as the resume checkpoint. Resume with the printed `resume_run_id`, or discard
  the run (snapshot, default run directory, uploaded images) with
  `-e discard_run_id=<id>` (wrapper: `DISCARD_RUN_ID`); a retained snapshot keeps
  growing.

- "Could not list images in OpenStack project": preflight could not reach the
  image service, so nothing was exported. Check the credentials, `auth_url`, and
  region in `openstack.yml`.

- Datastore-direct with `validate_certs: true`: "Could not verify the
  certificate": install the vCenter's CA on the control host, or pass its SHA-1
  thumbprint with `-e vddk_thumbprint=<thumbprint>`.

- Azure: "not a multiple of 1 MiB": Azure cannot image a disk whose virtual
  size is not a whole number of MiB. Resize the source disk to a whole MiB
  multiple and migrate again.

- Azure: "Storage account ... is in `<region>`, but images are created in
  `<region>`": point the vault's `storage_account` at an account in the same
  region as `location`, because Azure only creates an image from a VHD staged
  in the image's region.

- Azure: an imported UEFI guest will not boot from its Gen1 image: the source
  VM's firmware decides the Hyper-V generation; override it for one run with
  `-e azure_hyper_v_generation=V2` (or `V1` for a BIOS guest).
