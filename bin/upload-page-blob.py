#!/usr/bin/env python3
# bin/upload-page-blob.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Upload a fixed VHD to an Azure page blob, skipping empty pages.

azure_rm_storageblob uploads a page blob as one sequential chain of 4 MiB page
writes, each conditioned (If-Match) on the ETag the previous write returned.
When a write reaches Azure but its response is lost, the SDK's retry fails
with ConditionNotMet, and the whole upload is lost: on a multi-hour upload of
a mostly full disk (a Windows guest) that is likely. Page writes are
idempotent, so this uploader sends them unconditionally, in parallel, and
retries each one on its own.

Like the module, it writes only pages that hold data: holes in a sparse file
are skipped without being read, and all-zero pages read from it are skipped
too. A new page blob reads as zeros.

Credentials come from a JSON file (tenant, client_id, secret,
subscription_id), never the command line or environment, so the service
principal's secret is not visible in ps. The storage account key is fetched
through the management API, as the module's key auth does.
"""

import argparse
import concurrent.futures
import errno
import json
import os
import sys
import threading
import time

PAGE_CHUNK = 4 * 1024 * 1024  # the largest single Put Page request
ZERO_CHUNK = bytes(PAGE_CHUNK)

# lseek errors that mean "this file system cannot answer", not "no data".
SEEK_UNSUPPORTED = {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}

def data_ranges(fd, size):
    """(start, end) extents that may hold data, from SEEK_DATA/SEEK_HOLE.

    Only ENXIO from SEEK_DATA means no data after the offset. If the file
    system cannot report extents, the rest of the file is one range: it is
    read, and its all-zero pages are still skipped. Any other error is
    raised: treating it as the end of the data would upload a disk with
    zeros where its data should be, and report success.
    """
    if not hasattr(os, "SEEK_DATA"):
        yield 0, size
        return
    offset = 0
    while offset < size:
        try:
            start = os.lseek(fd, offset, os.SEEK_DATA)
            end = min(os.lseek(fd, start, os.SEEK_HOLE), size)
        except OSError as error:
            if error.errno == errno.ENXIO:
                return
            if error.errno in SEEK_UNSUPPORTED:
                yield offset, size
                return
            raise
        yield start, end
        offset = end

def chunk_offsets(fd, size):
    """4 MiB-aligned chunk offsets that overlap a data extent, in order.

    Each chunk is yielded once even when several extents share it, and every
    offset is a multiple of PAGE_CHUNK: next_offset only ever advances by
    whole chunks from 0.
    """
    next_offset = 0
    for start, end in data_ranges(fd, size):
        first = max(start - start % PAGE_CHUNK, next_offset)
        for offset in range(first, end, PAGE_CHUNK):
            yield offset
            next_offset = offset + PAGE_CHUNK

def blob_client(args, credentials):
    from azure.identity import ClientSecretCredential
    from azure.mgmt.storage import StorageManagementClient
    from azure.storage.blob import BlobClient

    credential = ClientSecretCredential(
        credentials["tenant"], credentials["client_id"], credentials["secret"])
    storage = StorageManagementClient(credential, credentials["subscription_id"])
    return BlobClient(account_url=args.account_url, container_name=args.container,
                      blob_name=args.blob,
                      credential=account_key(storage.storage_accounts.list_keys(
                          args.resource_group, args.account)),
                      max_page_size=PAGE_CHUNK)

def account_key(result):
    """The first key of a list_keys result.

    azure-mgmt-storage 25 returns a mapping-style model whose .keys is the
    dict method, so the list is result["keys"]; older releases have a .keys
    list attribute. Entries are models (.value) or plain dicts.
    """
    keys = result["keys"] if callable(getattr(result, "keys", None)) else result.keys
    if not keys:
        raise RuntimeError("the storage account returned no access keys")
    first = keys[0]
    return first["value"] if isinstance(first, dict) else first.value

def upload(client, path, workers, attempts, progress_seconds):
    size = os.path.getsize(path)
    if size % 512:
        raise SystemExit(f"upload-page-blob: {path} is {size} bytes, not a multiple of 512")
    client.create_page_blob(size)

    lock = threading.Lock()
    abort = threading.Event()
    state = {"sent": 0, "skipped": 0, "done": 0, "last": time.monotonic()}
    started = time.monotonic()
    fd = os.open(path, os.O_RDONLY)

    def put(offset):
        if abort.is_set():
            return
        length = min(PAGE_CHUNK, size - offset)
        data = os.pread(fd, length, offset)
        if data == ZERO_CHUNK[:length]:
            with lock:
                state["skipped"] += 1
            return
        for attempt in range(1, attempts + 1):
            if abort.is_set():
                return
            try:
                client.upload_page(data, offset=offset, length=length)
                break
            except Exception as error:  # noqa: BLE001 - retried, then raised
                if attempt == attempts:
                    abort.set()
                    raise RuntimeError(
                        f"page write at offset {offset} failed {attempts} times: {error}") from error
                if abort.wait(min(60, 2 ** attempt)):
                    return
        with lock:
            state["sent"] += length
            state["done"] = max(state["done"], offset + length)
            now = time.monotonic()
            if now - state["last"] >= progress_seconds:
                state["last"] = now
                rate = state["sent"] / max(now - started, 1) / 1048576
                print(f"upload-page-blob: {state['sent'] / 1073741824:.1f} GiB sent, "
                      f"about {100 * state['done'] / size:.0f}% through the disk, "
                      f"{rate:.1f} MiB/s", flush=True)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            # Bounded submission keeps memory to a few chunks per worker.
            pending = set()
            try:
                for offset in chunk_offsets(fd, size):
                    pending.add(pool.submit(put, offset))
                    if len(pending) >= workers * 4:
                        finished, pending = concurrent.futures.wait(
                            pending, return_when=concurrent.futures.FIRST_COMPLETED)
                        for future in finished:
                            future.result()
                for future in concurrent.futures.as_completed(pending):
                    future.result()
            except BaseException:
                abort.set()
                for future in pending:
                    future.cancel()
                raise
    finally:
        os.close(fd)

    elapsed = time.monotonic() - started
    print(f"upload-page-blob: uploaded {state['sent'] / 1073741824:.2f} GiB of a "
          f"{size / 1073741824:.2f} GiB disk in {elapsed / 60:.1f} min "
          f"({state['skipped']} empty 4 MiB page(s) skipped after reading)", flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--credentials", required=True,
                        help="JSON file with tenant, client_id, secret, subscription_id")
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--account", required=True, help="storage account name")
    parser.add_argument("--account-url", required=True, help="the account's blob endpoint")
    parser.add_argument("--container", required=True)
    parser.add_argument("--blob", required=True)
    parser.add_argument("--src", required=True, help="fixed VHD to upload")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--attempts", type=int, default=8,
                        help="tries per page write, on top of the SDK's own retries")
    parser.add_argument("--progress-seconds", type=int, default=300)
    args = parser.parse_args()

    with open(args.credentials, encoding="utf-8") as handle:
        credentials = json.load(handle)
    try:
        upload(blob_client(args, credentials), args.src, max(1, args.workers),
               max(1, args.attempts), args.progress_seconds)
    except Exception as error:  # noqa: BLE001 - reported without a traceback
        print(f"upload-page-blob: {args.blob}: {error}", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
