# Windows guests

[Documentation index](README.md) · [Project overview](../README.md)

Azure, Google Cloud, and datastore-direct OpenStack prepare the Windows boot
disk offline. OpenStack also injects the Fedora `virtio-win` drivers through
guest conversion. Azure attaches a specialized Windows OS disk, while Google
Cloud and AWS use their providers' Windows import workflows.
Everything else about migrating a VM is covered in the
[provider guides](README.md#migrate-and-launch) and [datastore-direct.md](datastore-direct.md).

## Support at a glance

| Target                                                | What this repository does                                                          | Validation status                                                                                     |
| ----------------------------------------------------- | ---------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| AWS                                                   | Passes the OVA to EC2 VM Import/Export; the playbook does not inject `virtio-win`. | Tested with **Windows 10 Pro** only, including RDP; the launch gives it no key pair.                  |
| Azure                                                 | Enables RDP and disables VMware Tools offline; the launch attaches the snapshot.   | Tested with **Windows 10 Pro** only, including RDP; prepare the guest first (see [Azure](#azure)).    |
| Google Cloud                                          | Disables VMware Tools and enables RDP offline, then uses M2VM image import.        | Tested with **Windows 10 Pro** only, including RDP.                                                   |
| OpenStack, datastore-direct with `GUEST_CONVERT=true` | Injects virtio drivers, removes VMware tools and enables RDP (details below).      | Tested with **Windows 10 Pro** only, including RDP.                                                   |
| OpenStack, standard (OVF) path                        | Refuses a Windows guest before taking a snapshot.                                  | Unsupported by this path because it cannot perform the required KVM driver conversion.                |
| OpenStack, datastore-direct without `GUEST_CONVERT`   | Refuses a Windows guest before taking a snapshot.                                  | Unsupported without guest conversion because the resulting image would lack the required KVM drivers. |

The project has tested Windows 10 Pro end to end, including RDP, on all four
clouds. Other Windows versions remain unverified here. Each provider's import
requirements and guest adaptations still apply.

## Guest preparation (automatic)

Before uploading the boot disk, the Azure, Google Cloud and datastore-direct
OpenStack migrations edit its Windows registry offline with
`bin/prepare-windows-guest.sh` and libguestfs's `virt-win-reg`. AWS hands the
disk to EC2 VM Import unchanged. The preparation sets:

- **Remote Desktop on** (`fDenyTSConnections=0`), TermService automatic.
- **The built-in Remote Desktop firewall rules** (TCP and UDP 3389) enabled
  for **every profile**. The cloud's network is new to the guest, so Windows puts
  it in the _Public_ profile, where these rules are usually off; Windows
  Firewall then drops RDP silently and a connection times out. The rules stay
  in the _Remote Desktop_ group, so the Settings switch still controls them.
- **SAN policy OnlineAll**, so data disks on the new controller come online.
- **VMware Tools off.** Off VMware its hypervisor calls fault, and every
  sign-in shows "VMware Tools unrecoverable error ... Exception 0xc0000096".
  Its services (`VMTools`, `VGAuthService`, `vm3dservice` and the CAF agents,
  whichever the guest has) are set to _Disabled_ and its "VMware User
  Process" sign-in entry is removed. Tools stays installed, so you can
  uninstall it from _Settings → Apps_ later; its drivers load only for VMware
  devices and are left alone. If an earlier Azure or Google Cloud migration
  missed installed VMware Tools services, re-migrate to build a boot artifact
  with the corrected service detection.

Other firewall rules and settings are left as they are. The tools are the ones
the OpenStack conversion uses (`libguestfs-tools` and a fixed appliance under
`$ARTIFACT_ROOT/libguestfs-appliance`); a host installs and builds them before
the snapshot, which needs sudo, and the container image already has them. A
disk whose registry cannot be read, such as a BitLocker-encrypted system
volume, fails the migration before upload. To upload the disk without this
preparation, set `-e azure_windows_prepare=false`,
`-e gcp_windows_prepare=false`, or `-e openstack_windows_prepare=false`.

## Remote Desktop on AWS and Google Cloud

The OpenStack, Azure and Google Cloud migrations enable Remote Desktop in the
disk's registry before upload (`bin/prepare-windows-guest.sh`; see
[Guest preparation](#guest-preparation-automatic)). The AWS migration hands
the OVA to EC2 VM Import unchanged, so it does not. That was enough in
testing: the same Windows 10 Pro guest whose RDP timed out on OpenStack and
Azure without the preparation answered RDP after EC2 VM Import, and after
Google's image import before this migration prepared the disk, with nothing
changed in the guest first.

Every cloud gives the guest a network adapter it has never seen,
and Windows usually puts that network in the _Public_ profile, where the
built-in Remote Desktop firewall rules are often off: RDP then times out even
when the cloud's firewall admits it. If RDP does not answer on AWS or
Google Cloud, run in the guest before migrating:

```powershell
Set-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' fDenyTSConnections 0
Enable-NetFirewallRule -DisplayGroup "Remote Desktop"
```

`Enable-NetFirewallRule` turns on every rule in the group, including any that
apply only to the Public profile; check with
`Get-NetFirewallRule -DisplayGroup "Remote Desktop" | ft DisplayName,Enabled,Profile`.
Google documents enabling RDP among its
[Windows adaptations](https://docs.cloud.google.com/migrate/virtual-machines/docs/5.0/resources/vm-adaptations);
what EC2 VM Import changes has not been checked here.

Google's adaptations say they disable VMware Tools and try to uninstall it,
but after a Google Cloud migration in testing, every sign-in still showed
"VMware Tools unrecoverable error ... Exception 0xc0000096" (see
[Guest preparation](#guest-preparation-automatic)): Tools was neither
uninstalled nor fully stopped. So the Google Cloud migration now prepares a
Windows boot disk itself before staging it, as the Azure migration does: the
OVF export's VMDK (streamOptimized, which libguestfs cannot write) is
expanded to a sparse raw file in the run directory, `bin/prepare-windows-guest.sh`
edits its registry, and it is compressed back to a streamOptimized VMDK,
which is what is uploaded. The run directory needs space for the sparse raw
working copy and the recompressed VMDK alongside the original export. Resume
reuses the prepared VMDK when it is already complete. The Windows path sets
up libguestfs before the snapshot.
`-e gcp_windows_prepare=false` uploads the exported VMDK unchanged.

The AWS migration does not disable VMware Tools. The error is harmless. To
get rid of it, uninstall VMware Tools from _Settings → Apps_, after launch or
in the source VM before migrating.

The AWS launch gives a Windows guest no key pair: EC2 uses a Windows key
pair only to encrypt an administrator password it generates, a migrated
guest keeps the accounts it had in vSphere instead, and EC2 refuses ED25519
key pairs for Windows AMIs outright. Sign in with the source VM's
credentials. When launching from an explicit Windows AMI outside the migration
catalog, leave the key-pair field empty.

## Azure

Both Azure migrations (`migrate-azure-vm.sh` and `migrate-azure-vm-vddk.sh`)
write fixed VHDs and prepare Windows boot disks offline before uploading them.
A Linux boot disk becomes a
generalized managed image that Azure provisions with cloud-init. A Windows
disk has not been through sysprep, so it is a _specialized_ disk that Azure
must not provision. Instead:

- **Migration** records the boot disk as a managed snapshot tagged
  `os_type=Windows` (data disks are snapshots as before). The catalog row
  carries `azure_os_type: Windows`, and its `azure_boot_image_id` names that
  snapshot. The Hyper-V generation follows the source firmware, as for Linux:
  BIOS → Gen1 (`V1`), EFI → Gen2 (`V2`).
- **Launch** copies the snapshot into `<vm>-osdisk` with `osType=Windows` and
  the recorded generation, then creates the VM by attaching that disk
  (the equivalent of `az vm create --attach-os-disk`). Azure creates no admin
  user, sets no password or host name and needs no SSH key; the guest keeps
  the accounts, host name and settings it had in vSphere.

### Before you migrate (in the guest)

1. **Know a local administrator password.** Azure has nothing to reset it
   with (no VM Agent, see below), and domain sign-in needs a reachable domain
   controller.
2. **Prefer DHCP.** The Azure network adapter appears to Windows as new
   hardware and starts on DHCP. A static address on the old VMware adapter
   does not carry over, but it can cause a "the IP address is already
   assigned" warning; switching to DHCP first avoids it.
3. Optional: **uninstall VMware Tools.** The migration disables it, so this
   only tidies up; it is simplest while the guest still runs on VMware.
4. Optional: install the [Azure VM Agent](https://learn.microsoft.com/azure/virtual-machines/extensions/agent-windows).
   Without it the VM runs normally, but the portal shows the agent as _Not
   ready_, and extensions, Run Command and password reset do not work. Also
   optional: `bcdedit /ems {current} on` so the Azure serial console works.
5. Windows 10/11 **Home** has no Remote Desktop server; use Pro or later.

Keep the quiesced snapshot (`QUIESCE_SNAPSHOT`, the default) so NTFS is
consistent.

### Launch

```sh
VM_NAME=my-win-vm AZURE_TARGET_PROJECT=my-sub \
  AZURE_SSH_SOURCE_PREFIX=203.0.113.10/32 \
  AZURE_LICENSE_TYPE=Windows_Client ./bin/launch-azure-instance.sh
```

- **RDP access.** For a Windows guest the source prefix admits RDP (TCP 3389).
  `AZURE_RDP_SOURCE_PREFIX` sets it separately; otherwise
  `AZURE_SSH_SOURCE_PREFIX` is used. The web form labels these fields _Allow RDP
  from (Windows only)_ and _Allow SSH (Windows: RDP) from_; the dialog asks for
  the RDP source and the license type under **Set Windows guest options**. A new NSG gets an SSH rule and an `allow-rdp`
  rule (priority 1010).
  An **existing** NSG with no inbound rule for 3389 gets that `allow-rdp` rule
  added when a source is given (no other rule changes); without a source the
  launch only warns. The launch log prints `mstsc /v:<address>` and
  `xfreerdp /v:<address>`; the SSH probe is skipped.
- **Which VMs RDP reaches.** The NSG is shared by every launched VM, so
  `allow-rdp` admits 3389 only to the members of the application security
  group `migrate-v2v-rdp-asg` (`azure_rdp_asg_name`). Each Windows VM's NIC
  joins it, and Linux VMs do not. Earlier launches wrote `allow-rdp` for every
  NIC on the NSG. The next Windows launch narrows that rule to the group and
  keeps its source, and its log prints the `az network nic ip-config update`
  command that adds a Windows VM launched before the change to the group. A
  rule you wrote yourself for 3389 is left as it is.
- **Licensing.** `AZURE_LICENSE_TYPE=Windows_Client` declares the multitenant
  hosting rights Windows 10/11 needs on Azure (for example through Microsoft
  365 E3/E5); `Windows_Server` applies Azure Hybrid Benefit. Unset, a Windows
  Server VM is billed pay-as-you-go for its licence. Whether your licences
  qualify is for you to check.
- **Size.** The default is `Standard_B2s_v2`; pick a
  larger `AZURE_VM_SIZE` for a heavier guest.
- The SSH key settings (`AZURE_SSH_KEY_NAME`, `AZURE_SSH_KEY_FILE`,
  `AZURE_ADMIN_USERNAME`) are ignored for a Windows guest.
- A launch from an explicit `-e azure_boot_image_id=<snapshot ID>` (no catalog
  lookup) treats a snapshot as Windows and also needs
  `-e azure_hyper_v_generation=V1|V2`.

### Azure troubleshooting

- **No RDP connection:** boot diagnostics are enabled, so check the VM's
  screenshot in the portal (_Help → Boot diagnostics_) or
  `az vm boot-diagnostics get-boot-log`. A login screen means Windows booted
  and the problem is the network path. A timeout (rather than "connection
  refused") with the NSG allowing 3389 means Windows Firewall dropped it:
  check the migration log for "Prepare the Windows boot disk for Azure" and
  that it was not turned off, and whether a domain Group Policy manages the
  firewall. The serial console works only if the guest has Special
  Administration Console (`bcdedit /ems on`) enabled.
- **`INACCESSIBLE_BOOT_DEVICE` or a UEFI/boot-manager error:** the Hyper-V
  generation does not match how the guest boots. Check the migration's
  `azure_hyper_v_generation` against the vSphere VM's firmware (BIOS → V1, EFI
  → V2) and re-migrate with `-e azure_hyper_v_generation=V1|V2` if needed.
- **Windows 11 or Secure Boot dependent guests:** the VM is created as a
  standard (not Trusted Launch) Gen2 VM, so there is no vTPM. This has not
  been tested.

## Why OpenStack needs drivers

OpenStack on KVM presents virtio disks and network adapters. A Windows VM
migrated from vSphere (which uses VMware's SCSI and network hardware) needs the
OpenStack virtio drivers installed before it can boot and use its network.
This repository injects those drivers only on the OpenStack conversion path.

AWS and Google Cloud use provider-managed import adaptation for Windows:
[EC2 VM Import/Export](https://docs.aws.amazon.com/vm-import/latest/userguide/import-modify-vm.html)
modifies Windows boot settings, and [Google Migrate to Virtual Machines](https://cloud.google.com/migrate/virtual-machines/docs/5.0/resources/vm-adaptations)
performs Windows OS adaptations during image import. Google Compute Engine
also maintains its own Windows storage and network drivers, including
VirtIO-based drivers; these are distinct from the Fedora `virtio-win` ISO used
by this project's OpenStack conversion. Azure runs on Hyper-V, whose storage
and network drivers are built into Windows (7 / Server 2008 R2 and later), so
the Azure path uses Windows's built-in drivers and performs its own offline
registry preparation (see [Guest preparation](#guest-preparation-automatic)).

## OpenStack: how the conversion works

With `GUEST_CONVERT=true`, the migration runs libguestfs's `virt-v2v-in-place`
over every disk of the VM before anything is uploaded. For a Windows guest it:

- installs the virtio drivers from the **virtio-win** ISO into the offline
  Windows image,
- removes VMware Tools and its drivers, and
- installs a first-boot helper (`rhsrvany`, a Windows service wrapper) so the
  conversion's first-boot work runs when Windows first starts under KVM.

The migration then makes the same registry changes on the boot disk as the
Azure migration ([Guest preparation](#guest-preparation-automatic)): Remote
Desktop on, its firewall rules enabled for every profile, SAN policy
OnlineAll and VMware Tools disabled. `virt-v2v-in-place` leaves Remote Desktop
as the guest had it, and the new network starts in Windows's _Public_ profile,
where the RDP rules are usually off, so RDP would otherwise time out even
with the security group open. `-e openstack_windows_prepare=false` skips this.

The boot disk's Glance image is then tagged `os_type=windows`,
`hw_disk_bus=virtio` and `hw_vif_model=virtio`, so Nova presents the hardware
the conversion assumed. See
[Guest conversion](datastore-direct.md#guest-conversion-virt-v2v-in-place) for
the flow, staging and resume behaviour.

## OpenStack: before you migrate

1. **Use the datastore-direct OpenStack migration** with guest conversion
   enabled:

   ```sh
   GUEST_CONVERT=true VM_NAME=my-win-vm ./bin/migrate-openstack-vm-vddk.sh
   ```

   The interactive `migrate-openstack-vddk-dialog.sh` and the web form ask the
   same question; answer **Yes** to guest conversion.

2. **Provide the virtio-win drivers.** If you do nothing, the play downloads
   Fedora's stable `virtio-win.iso` to
   `$ARTIFACT_ROOT/web-inputs/virtio-win.iso` before the snapshot is taken
   (normally `/work/migrate-v2v/web-inputs/virtio-win.iso`). To use your own
   copy, or on a controller without internet access, download the ISO from the
   [Fedora virtio-win project](https://github.com/virtio-win/virtio-win-pkg-scripts#downloads)
   and set `VIRTIO_WIN=/path/to/virtio-win.iso` (or
   `-e openstack_virtio_win=...`). An unpacked driver directory also works. In
   the web form, the file must be under `WEB_INPUT_DIR`.

   The download is not checksum-verified, so use your own vetted ISO if that
   matters in your environment. A `VIRTIO_WIN` path you set that does not exist
   fails preflight, before any snapshot or upload.

3. **Controller requirements.** The play installs `virt-v2v`,
   `libguestfs-tools` and `rhsrvany` (Ubuntu packages) if missing and builds a
   libguestfs appliance under `$ARTIFACT_ROOT/libguestfs-appliance`, which needs
   sudo on a host. The container image already includes the packages and a
   prebuilt appliance. `/dev/kvm` is optional but makes the conversion much
   faster; see [web/docker.md](../web/docker.md#optional-compose-overrides).

4. **Keep the quiesced snapshot** (`QUIESCE_SNAPSHOT`, the default). A
   crash-consistent NTFS volume can fail to mount cleanly for the conversion.

5. **Allow extra staging space and time.** Every disk is converted before any is
   uploaded, so the staging area must hold the whole VM's QCOW2 files.

## OpenStack: after launch

- Launch with a **Windows-capable flavor** (enough RAM and disk for the guest).
- Expect **one or more reboots** on first boot while Windows installs the
  drivers.
- Connect with **RDP** (TCP 3389), not SSH: make sure the instance's security
  group allows it, ideally from your own address only. When the migration records a Windows guest ID, the launch
  log prints `mstsc /v:<address>` for Windows clients and
  `xfreerdp /v:<address>` for Linux clients.
- This tool does nothing at launch to set a Windows administrator password or
  hostname. Sign in with the credentials the VM had in vSphere. Static IP
  settings, domain membership and licensing/activation after the move have not
  been checked.

## OpenStack: troubleshooting

- **Fails before the snapshot with "no virtio-win drivers":** the ISO path does
  not exist or the download failed. Supply `VIRTIO_WIN`.
- **Conversion fails:** the full output is saved as `virt-v2v-in-place.log` in
  the run directory, and its last lines appear in the play's error. Failed runs
  that can be resumed keep the log; a successful migration removes the run
  directory.
- **Windows boots to a recovery screen or `INACCESSIBLE_BOOT_DEVICE`:** guest
  conversion was almost certainly off, or the image was launched without the
  virtio properties. Check the image has `hw_disk_bus=virtio`,
  `hw_vif_model=virtio` and `os_type=windows`, and re-migrate with
  `GUEST_CONVERT=true`.
- **No network after boot:** give Windows time to finish its first boot and any
  reboots; then check the instance's port and security groups.
- **RDP times out with the security group open:** the guest firewall is
  dropping it. Check the migration log for "Prepare the converted Windows
  boot disk for remote access" (a migration made before that step existed
  never had it) and whether a domain Group Policy manages the firewall. From
  the console, `Enable-NetFirewallRule -DisplayGroup "Remote Desktop"` fixes
  the running guest.
