#!/usr/bin/env python3
# tests/test_upload_page_blob.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Tests for bin/upload-page-blob.py's chunk selection and upload."""

import errno
import importlib.util
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "upload_page_blob", ROOT / "bin" / "upload-page-blob.py")
upload_page_blob = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(upload_page_blob)

MIB = 1024 * 1024
CHUNK = upload_page_blob.PAGE_CHUNK

class FakePageBlob:
    """Records page writes into an in-memory blob, like Azure would."""

    def __init__(self):
        self.blob = None
        self.offsets = []
        self.lock = threading.Lock()

    def create_page_blob(self, size):
        self.blob = bytearray(size)

    def upload_page(self, data, offset, length):
        if offset % 512 or length % 512:
            raise ValueError("offset and length must align with 512")
        with self.lock:
            self.offsets.append(offset)
            self.blob[offset:offset + length] = data[:length]

class UploadPageBlobTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "disk.vhd"

    def write_sparse(self, size, pieces):
        """A sparse file of size bytes with the given (offset, bytes) data."""
        with open(self.path, "wb") as handle:
            handle.truncate(size)
            for offset, data in pieces:
                handle.seek(offset)
                handle.write(data)

    def offsets(self, size):
        fd = os.open(self.path, os.O_RDONLY)
        try:
            return list(upload_page_blob.chunk_offsets(fd, size))
        finally:
            os.close(fd)

    def upload(self, size):
        client = FakePageBlob()
        upload_page_blob.upload(client, str(self.path), workers=4, attempts=1,
                                progress_seconds=3600)
        self.assertEqual(bytes(client.blob), self.path.read_bytes())
        return client

    def test_small_extent_at_the_start_of_the_disk_is_uploaded(self):
        # The shape that left a Windows disk without its GPT: a little data
        # at offset 0, a hole up to 4 MiB, then more data.
        size = 16 * MIB
        self.write_sparse(size, [(0, b"\x01" * 34 * 512), (CHUNK, b"\x02" * MIB)])
        self.assertIn(0, self.offsets(size))
        client = self.upload(size)
        self.assertIn(0, client.offsets)

    def test_every_offset_is_chunk_aligned_and_unique(self):
        size = 64 * MIB
        self.write_sparse(size, [
            (0, b"\x01" * 3 * CHUNK),
            (10 * CHUNK + 512, b"\x02" * 512),
            (10 * CHUNK + 3 * MIB, b"\x03" * 512),
            (size - 512, b"\x04" * 512),
        ])
        offsets = self.offsets(size)
        self.assertEqual(offsets, sorted(set(offsets)))
        self.assertTrue(all(offset % CHUNK == 0 for offset in offsets))
        for offset in (0, CHUNK, 2 * CHUNK, 10 * CHUNK, size - CHUNK):
            self.assertIn(offset, offsets)
        self.upload(size)

    def test_dense_file_uploads_every_chunk(self):
        size = 3 * CHUNK + 512
        self.write_sparse(size, [(0, b"\x05" * size)])
        self.assertEqual(self.offsets(size), [0, CHUNK, 2 * CHUNK, 3 * CHUNK])
        self.upload(size)

    def failing_lseek(self, error_number, fail_from):
        """os.lseek whose SEEK_DATA calls fail from the fail_from'th on."""
        real = os.lseek
        calls = {"data": 0}

        def lseek(fd, offset, whence):
            if whence == os.SEEK_DATA:
                calls["data"] += 1
                if calls["data"] >= fail_from:
                    raise OSError(error_number, os.strerror(error_number))
            return real(fd, offset, whence)
        return mock.patch.object(upload_page_blob.os, "lseek", lseek)

    def sparse_disk(self):
        size = 32 * MIB
        self.write_sparse(size, [(0, b"\x01" * MIB), (5 * CHUNK, b"\x02" * MIB),
                                 (size - 512, b"\x03" * 512)])
        return size

    def test_unsupported_extent_lookup_reads_the_whole_rest(self):
        # Before the first extent and after one: the upload must still match.
        for error_number in (errno.EINVAL, errno.EOPNOTSUPP):
            for fail_from in (1, 2):
                with self.subTest(error=errno.errorcode[error_number], fail_from=fail_from):
                    size = self.sparse_disk()
                    with self.failing_lseek(error_number, fail_from):
                        client = self.upload(size)
                    self.assertIn(size - CHUNK, client.offsets)

    def test_other_extent_lookup_errors_fail_the_upload(self):
        for fail_from in (1, 2):
            with self.subTest(fail_from=fail_from):
                self.sparse_disk()
                with self.failing_lseek(errno.EIO, fail_from), \
                        self.assertRaises(OSError) as raised:
                    upload_page_blob.upload(FakePageBlob(), str(self.path), workers=2,
                                            attempts=1, progress_seconds=3600)
                self.assertEqual(raised.exception.errno, errno.EIO)

if __name__ == "__main__":
    unittest.main()
