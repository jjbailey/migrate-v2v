# Controller Web UI

[Documentation index](../doc/README.md) · [Getting started](../doc/getting-started.md)

![The controller overview: migrate and launch cards for AWS, Azure, Google Cloud, and OpenStack, with recent jobs below](overview.svg)

The overview puts every destination one click away. Choose a cloud to migrate
a vSphere VM, then launch from its completed image. Azure and OpenStack also
offer datastore-direct migration. Recent jobs keep the controller's activity
in view. The SVG shows a new controller before its first job.

The site queues the repository's existing `bin/` migrate and launch wrappers.
A completed migration in the image catalog is required before launch. Each
controller uses its own vaults, and every local web account can use the
environments in those vaults.

Migrate and launch both begin with a vault project selector. Migration then
asks for the source vCenter and VM. Launch loads the selected project's
available subnets, security groups, key pairs, VM sizes, flavors, zones, machine
types, and networks using the same `bin/*-project-facts.py` tools as the
dialogs. Suggestions can be typed over when a known value is absent. AWS
security groups depend on the selected subnet; GCP machine types and
subnetworks depend on the selected zone and network. Use **Update choices**
after changing those fields. If a cloud lookup fails, the form offers
manual entry.

The form field set and wrapper names are read from the corresponding
`bin/*-dialog.sh` scripts when a page is requested. `web/forms.py` supplies
input labels, defaults, and validation. When changing a dialog, run `python3 -m
unittest discover -s web/tests -v` and review the web metadata. The test checks
hashes of all dialog scripts; after reconciling any changed wording, defaults,
and behavior, update `web/dialog-checksums.json`. If a dialog exports a new
variable without web metadata, the form refuses to load rather than silently
dropping it. The dialog script is authoritative if wording or behavior differs.

## Running the controller

The controller is a Python process, `python3 web/app.py serve`, that listens on
plain HTTP (`127.0.0.1:8080` by default). It needs HTTPS in front of it because
its login cookie is `Secure`. Two choices are independent of each other:

- **Where the app runs.** In a container, from the Compose stack in
  [docker.md](docker.md), which bundles every runtime dependency. Or directly on
  the Ansible control host, below.

- **Where Caddy runs.** In the Compose stack, or on the control host (as a
  script for testing or as a systemd service). See [caddy.md](caddy.md).

For a first-time host deployment,
[`examples/controller-v2v.sh`](../examples/controller-v2v.sh) prepares the
host Python/Ansible environment and web account, installs Caddy if missing,
and enables both host services.

### On the control host

The Python process can use the repository dependencies installed on the host.
From the repository root, set `VAULT_PASSWORD_FILE` to the existing readable
vault password file, then create a local account:

```sh
export VAULT_PASSWORD_FILE="$HOME/.dib-vault-pass"
python3 web/app.py user add operator
```

Start the web backend:

```sh
python3 web/app.py serve
```

Then put HTTPS in front of it with Caddy ([caddy.md](caddy.md)); for testing,
`local/run-caddy.sh` starts both. Create it once from the example as
[caddy.md](caddy.md#for-testing-run-caddy-examplesh) describes. A service install uses the systemd units in
[examples/README.md](../examples/README.md#caddy-on-the-ansible-control-host).

## Accounts, jobs, and security

The site's local accounts use 3 to 32 character usernames and 12 to 16384
character passwords stored as salted scrypt hashes, signed HttpOnly sessions,
and CSRF tokens. Sign-in allows 10 failed attempts per account in five
minutes from any address, and 30 per client address, with at most four
password hashes running at once. Because the account limit does not depend on
the address, anyone who can reach the sign-in page can lock a known account
out for five minutes. The client address comes from Caddy's
`X-Forwarded-For` only when the connection comes from an address in
`WEB_TRUSTED_PROXIES` (comma-separated IPs or CIDRs, default
`127.0.0.0/8,::1`); an invalid value stops the controller at startup. On a
host install, local users of the controller host connect from loopback too and
can set that header, which moves them between per-address counts but not past
the per-account limit.

Signing out ends every session of that user, in every browser: each user has a
session generation, kept in `WEB_STATE_DIR/session-generations.json`, that
sign-out advances. After upgrading to this version everyone signs in once
again. `GET /healthz` needs no sign-in and returns only `ok`; the Compose
healthcheck uses it. To add, reset, or remove accounts, see
[Manage web accounts](#manage-web-accounts).

Jobs are stored in `WEB_STATE_DIR/jobs.sqlite3` and processed one at a time.
`WEB_STATE_DIR` defaults to `ARTIFACT_ROOT/web-state`
(`/work/migrate-v2v/web-state`).
Job output is stored in mode `0600` log files there. On shutdown a running
job gets `WEB_STOP_TIMEOUT` seconds (default 90, 5 to 3600) to clean up after
SIGTERM before it is killed; keep that below the container's
`stop_grace_period` (2 minutes in `compose.yaml`) or the unit's
`TimeoutStopSec`. A running job stopped by a controller shutdown or restart is
marked **interrupted** and is never rerun automatically.
`WEB_MAX_REQUEST_THREADS` (default 64, 8 to 256) caps how many HTTP requests
the controller serves at once; jobs still run one at a time. Review its log and cloud state before submitting another
operation. A queued job can be cancelled from its job page before the worker
claims it. Running jobs cannot be cancelled in the UI because terminating a
migration may leave cloud resources before cleanup runs. The site does not
offer arbitrary shell arguments or a terminal.

The **Maintenance** page shows concise migration and launch catalog entries
grouped by cloud provider in a print-friendly view, with a separate option
to inspect both catalog files as raw JSON. **Image catalog** lists migration
image details in the same format as `bin/list-image-catalog.py`; filter it by
status, provider, VM name, project/account, or region/location, then print or
save it as PDF. Azure region matching ignores spaces and case. In **Catalog**,
choose **Remove record** on a migration or launch panel, review the record, and confirm.
This removes the catalog record without deleting cloud resources. A
migration record cannot be removed while its image set is marked retained,
is being deleted, or has an image deletion queued. For a completed migration
the confirmation page warns that its images may still exist: removing the
record drops them from the **Image inventory** and every lookup, so delete
them there first if they should go too.

**Maintenance** can also clear finished job
records and their output logs. Jobs awaiting recovery or interruption review
are retained, as are failed or interrupted image deletions whose set is still
incomplete. **Manage failed jobs** uses the saved run ID and local
checkpoint to offer resume and discard for Azure, GCP, and OpenStack. After
discarding an interrupted standard migration, check vCenter for the snapshot and
clone its output names. Older jobs may identify the run in
their output. For those runs, verify the original source and destination before
confirming recovery. To recover an older run by entering its ID manually,
use the CLI with `-e allow_legacy_run_scope=true`.

Recovery creates a new queued job and preserves the original record and log.
If an interrupted job has no recovery action, check its vCenter and cloud
artifacts, then use **Mark reviewed** to allow its history to be cleared.

### Manage web accounts

Website accounts are kept in `WEB_STATE_DIR/users.json` (password hashes
only, mode `0600`). They are separate from Linux accounts and from the vault
password. Three commands manage them:

| Command                               | Effect                                                                            |
| ------------------------------------- | --------------------------------------------------------------------------------- |
| `python3 web/app.py user add NAME`    | Prompts twice for the password. Adds `NAME`, or sets a new password if it exists. |
| `python3 web/app.py user delete NAME` | Removes `NAME`. A name that does not exist is not an error.                       |
| `python3 web/app.py user list`        | Prints the account names. Passwords cannot be read back.                          |

The running site reads `users.json` on every request, so changes take effect
without a restart:

- A new account can sign in at once.
- Setting a new password signs that user out of every browser.
- Deleting an account ends its sessions on its next request.
- With no accounts left, no one can sign in, and the controller refuses to
  start until one is added.

Run the commands where the controller runs, as the account it runs as, with
the same `ARTIFACT_ROOT` and `WEB_STATE_DIR`. Otherwise they edit a different
state directory, or leave files the controller cannot read.

**Docker.** From the repository root on the Docker host, run them in a
one-off controller container. Compose runs it as `HOST_UID:HOST_GID` with
the same state volume, so the file keeps the right owner. The site can stay
up:

```sh
sudo docker compose --env-file web/.env -f web/compose.yaml run --rm --no-deps controller python3 web/app.py user add NAME
```

Use `user delete NAME` or `user list` in place of `user add NAME` for the
other two.

**Host install (systemd).** Log in as the account that runs
`migrate-v2v-web.service` (its `User=`; for
[`examples/controller-v2v.sh`](../examples/controller-v2v.sh), the account
that ran the script). From the checkout, run the commands with the unit's
Python and environment; `systemctl cat migrate-v2v-web.service` shows them.
With the script's defaults:

```sh
cd ~/migrate-v2v    # the unit's WorkingDirectory
ARTIFACT_ROOT=/work/migrate-v2v WEB_STATE_DIR=/work/migrate-v2v/web-state \
    ~/.dib7/bin/python3 web/app.py user add NAME
```

Do not run them with `sudo` or as another user. Every `user` command also
creates any missing state file (the session key, job database, and
`users.json` itself), and rewrites `users.json` as a new `0600` file. Run as
root, that leaves files the service account cannot read, and the site stops
working until their ownership is fixed.

### Manage migration images

The **Image inventory** panel on the Maintenance page lists migration image sets and the launches
recorded for each. **Retain** protects a set from deletion in the controller.
**Allow deletion** removes that protection. Image sets stay available until an
operator reviews their destination and resource IDs and confirms deletion.

A deletion job removes the cataloged boot image and associated data images
or snapshots. On AWS it deregisters the AMI, then deletes each backing snapshot
the account owns. Snapshots shared with other accounts (create-volume
permission) or used by another AMI are kept. The operation uses the destination's
vault credentials and their cloud read and delete permissions; Azure needs
exactly one vault project matching the recorded subscription and resource
group. Existing
deployment records and instances stay in place. Check any workflows that
depend on the images for rebuilds or recovery before confirming.

Deleted image sets remain in the inventory as migration history. Catalog
reconciliation preserves those records. A set with an incomplete deletion
is unavailable for new launches and can be retried from the inventory.
Before deleting, the controller verifies cloud scope and ownership. Older
catalog entries with insufficient identifiers are visible in the inventory and
may require cleanup through the provider. A set is also refused while another
catalog entry references one of its images.

Deletion and launch are serialized. A launch fails at its first task while a
deletion job is running, and a deletion job waits for running launches to
finish before it removes anything.

**Image catalog** (`/maintenance/images/print`) lists image sets grouped by
cloud provider in the same order as `bin/list-image-catalog.py`: by VM name,
newest migration first. It shows completed sets by default, marks retained
ones, and provides filters for status, provider, VM name, project/account, and
region/location. Choose all statuses to include sets that are being deleted or
already deleted.

## Files selected in the forms

Files selected in the web forms (a vCenter CA bundle, OpenStack cloud-init
data, or virtio-win driver files) must be placed under `WEB_INPUT_DIR`, which
defaults to `ARTIFACT_ROOT/web-inputs` (`/work/migrate-v2v/web-inputs` in
Compose). Enter just the file name; a full path under that directory also
works. The site resolves symlinks and rejects input paths outside that
directory, including vault and web-state files. Do not put secrets in the input
directory. The virtio-win field accepts an ISO file or an unpacked driver
directory.

SSH public keys are the exception: the site looks for them only in `~/.ssh` of
the user it runs as. Enter the key's name, with or without `.pub`. The name of a
symlink to a private key finds the `.pub` file next to the link's target, but
that file must itself be inside the key directory: a link to a key pair kept
elsewhere is rejected, so copy its public key into the directory. Only `.pub` files are accepted, so the forms cannot read a private key. Set
`WEB_SSH_KEY_DIR` to use another directory. The container has no `~/.ssh`, so
Compose sets it to `WEB_INPUT_DIR`; put only the public keys there.

For an OpenStack datastore-direct migration with guest conversion enabled, the
host play installs Ubuntu's `virt-v2v`, `libguestfs-tools`, and Windows
`rhsrvany` packages if needed, then builds the fixed appliance under
`ARTIFACT_ROOT/libguestfs-appliance`. The container image has those packages
already and uses its baked appliance at `/tmp/libguestfs-appliance`. Windows
conversions download Fedora's stable virtio-win ISO to
`ARTIFACT_ROOT/web-inputs/virtio-win.iso` when missing; the form pre-fills that
path.
