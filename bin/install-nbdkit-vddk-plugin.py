#!/usr/bin/env python3
# bin/install-nbdkit-vddk-plugin.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Build the pinned VDDK plugin under $ARTIFACT_ROOT/tools/nbdkit-vddk-plugin.

Existing installations are never updated or replaced. The operator manages
versions; a first install builds the reviewed release pinned below.
"""

import argparse
import fcntl
import hashlib
import http.client
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "2.0.0"
FILENAME = f"nbdkit-vddk-plugin-{VERSION}.tar.gz"
DOWNLOAD_URL = (
    f"https://github.com/openvddk/nbdkit-vddk-plugin/releases/download/v{VERSION}/{FILENAME}"
)
ARCHIVE_SHA256 = "0d207b24565246071501df769af7db5aefe7adadc34a92cc6d7dc3ebbb5e45f1"
USER_AGENT = "migrate-v2v nbdkit VDDK plugin installer"
PLUGIN = Path("lib/nbdkit/plugins/nbdkit-vddk-plugin.so")

def install_dir(argument=None):
    root = Path(os.environ.get("ARTIFACT_ROOT") or "/work/migrate-v2v")
    # Do not resolve the final component: an existing symlink belongs to the operator.
    return Path(os.path.abspath(Path(argument or root / "tools/nbdkit-vddk-plugin").expanduser()))

def run(argv, source):
    print("Running: " + " ".join(str(arg) for arg in argv), flush=True)
    subprocess.run(argv, cwd=source, check=True)

def download(destination):
    request = urllib.request.Request(DOWNLOAD_URL, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            with destination.open("wb") as output:
                shutil.copyfileobj(response, output)
    except (OSError, http.client.HTTPException, urllib.error.URLError) as error:
        raise SystemExit(f"Could not download nbdkit VDDK plugin {VERSION}: {error}") from error

def verify_archive(archive):
    digest = hashlib.sha256()
    with archive.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    actual = digest.hexdigest()
    if actual != ARCHIVE_SHA256:
        raise SystemExit(
            f"nbdkit VDDK plugin {VERSION} archive checksum mismatch; "
            f"expected SHA-256 {ARCHIVE_SHA256}, got {actual}."
        )

def extract_source(archive, destination):
    with tarfile.open(archive, "r:gz") as package:
        package.extractall(destination, filter="data")
    source = destination / f"nbdkit-vddk-plugin-{VERSION}"
    if not (source / "configure").is_file() or not (source / "LICENSE").is_file():
        raise SystemExit(f"nbdkit VDDK plugin {VERSION} archive has an unexpected layout.")
    return source

def install(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    # Concurrent migrations must not build into the same prefix at once.
    with (target.parent / f".{target.name}.install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.exists() or target.is_symlink():
            if not target.is_dir():
                raise SystemExit(f"Plugin install path exists but is not a directory: {target}")
            print(f"Keeping existing nbdkit VDDK plugin directory at {target}")
            return

        # Upstream's compiler flags do not quote the embedded default libdir.
        if any(character.isspace() for character in str(target)):
            raise SystemExit(
                "The upstream plugin build requires an install prefix without whitespace. "
                "Use an ARTIFACT_ROOT without whitespace, or build at another prefix "
                "and select it with -e vddk_plugin_path=/absolute/path/to/nbdkit-vddk-plugin.so."
            )

        missing = [name for name in ("make", "cc", "pkg-config", "perl")
                   if not shutil.which(name)]
        if missing:
            raise SystemExit(
                "Missing plugin build tools: " + ", ".join(missing)
                + ". Install build-essential, pkg-config, perl and "
                  "nbdkit-plugin-dev (Ubuntu)."
            )

        with tempfile.TemporaryDirectory(prefix=".nbdkit-vddk-build-", dir=target.parent) as directory:
            temporary = Path(directory)
            archive = temporary / FILENAME
            print(f"Downloading pinned nbdkit VDDK plugin {VERSION} from GitHub...", flush=True)
            download(archive)
            verify_archive(archive)
            source = extract_source(archive, temporary)
            run(["./configure", f"--prefix={target}", f"NBDKIT_PLUGINDIR={target / PLUGIN.parent}"], source)
            run(["make", "-j2"], source)
            # Stage the complete install so a failed build leaves no partial prefix.
            staging = temporary / "stage"
            run(["make", "install", f"DESTDIR={staging}"], source)
            installed = staging / target.relative_to(target.anchor)
            if not (installed / PLUGIN).is_file():
                raise SystemExit("Plugin build did not install nbdkit-vddk-plugin.so at the configured path.")
            shutil.copy2(source / "LICENSE", installed / "LICENSE")
            (installed / "SOURCE").write_text(
                f"{DOWNLOAD_URL}\nsha256 {ARCHIVE_SHA256}\n",
                encoding="utf-8",
            )
            if target.exists() or target.is_symlink():
                raise SystemExit(f"Plugin install path appeared during the build; leaving it untouched: {target}")
            os.rename(installed, target)
        print(f"Installed nbdkit VDDK plugin at {target}")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", help="install prefix (default: $ARTIFACT_ROOT/tools/nbdkit-vddk-plugin)")
    args = parser.parse_args()
    install(install_dir(args.install_dir))
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.CalledProcessError, tarfile.TarError) as error:
        sys.exit(f"nbdkit VDDK plugin installation failed: {error}")
