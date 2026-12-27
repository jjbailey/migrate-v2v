#!/usr/bin/env python3
# web/tests/test_web_server.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Request handling, validation, the job worker and caches of web/app.py.

Every test runs against a private temporary state, input, vault and catalog
directory, with os.environ restored afterwards, so nothing touches
/work/migrate-v2v or the operator's real vaults. Requests go through
Handler.do_GET/do_POST directly, with the socket replaced by buffers.
"""

import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from web import app, facts, forms
from catalog_common import catalog_record_key
from image_inventory import image_key, inventory

PASSWORD = "sample-password-123"
WRONG_PASSWORD = "incorrect-password"

class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name):
        return next((value for key, value in self.headers if key.lower() == name.lower()), None)

class IsolatedState(unittest.TestCase):
    """A fresh controller state per test, with one account: operator."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.state = self.root / "web-state"
        self.inputs = self.root / "web-inputs"
        self.vaults = self.root / "vaults"
        self.catalogs = self.root / "catalogs"
        self.vaults.mkdir()
        self.catalogs.mkdir()
        self.passfile = self.root / "vault-pass"
        self.passfile.write_text("secret\n")
        for patcher in (
            patch.multiple(app, STATE=self.state, USERS=self.state / "users.json",
                           KEY=self.state / "session.key", DB=self.state / "jobs.sqlite3",
                           INPUT_DIR=self.inputs, VAULT_DIR=self.vaults,
                           CATALOG_DIR=self.catalogs, PASSFILE=self.passfile,
                           ARTIFACT_ROOT=self.root),
            patch.dict(os.environ, {"WEB_SECURE_COOKIE": "true"}),
            patch.dict(app.LOGIN_FAILURES, clear=True),
            patch.dict(app.VAULT_CACHE, clear=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        app.STOP_EVENT.clear()
        self.addCleanup(app.STOP_EVENT.clear)
        app.init_state()
        self.stored = app.password_hash(PASSWORD)
        app.save_users({"operator": self.stored})

    # -- requests -----------------------------------------------------------

    def request(self, method, path, form=None, cookie=None, body=None, headers=None):
        handler = object.__new__(app.Handler)
        handler.headers = Message()
        for key, value in (headers or {}).items():
            handler.headers[key] = value
        if cookie is not None:
            handler.headers["Cookie"] = "session=" + cookie
        handler.client_address = ("127.0.0.1", 50000)
        handler.path = path
        handler.wfile = io.BytesIO()
        sent = []
        status = []
        handler.send_response = status.append
        handler.send_header = lambda key, value: sent.append((key, value))
        handler.end_headers = lambda: None
        if method == "POST":
            data = body if body is not None else urlencode(form or {}, doseq=True).encode()
            handler.rfile = io.BytesIO(data)
            if "Content-Length" not in handler.headers:
                handler.headers["Content-Length"] = str(len(data))
            handler.do_POST()
        else:
            handler.do_GET()
        return Response(status[0], sent, handler.wfile.getvalue().decode(errors="replace"))

    def session(self, user="operator", stored=None, csrf="test-csrf", expires_in=600):
        stored = stored or self.stored
        return app.session_token(user, stored, csrf, time.time() + expires_in)

    def login_page_session(self):
        """The pre-auth cookie and CSRF token GET /login hands out."""
        response = self.request("GET", "/login")
        token = response.header("Set-Cookie").split(";", 1)[0].split("=", 1)[1]
        return token, app.unsign(token)["csrf"]

    def post_login(self, username, password, ip="192.0.2.1"):
        token, csrf = self.login_page_session()
        return self.request("POST", "/login", {"_csrf": csrf, "username": username,
                                               "password": password},
                            cookie=token, headers={"X-Forwarded-For": ip})

class CsrfAndBodyTests(IsolatedState):

    def test_post_without_a_session_is_rejected(self):
        response = self.request("POST", "/logout", {"_csrf": "anything"})
        self.assertEqual(response.status, 403)

    def test_post_with_the_wrong_token_is_rejected(self):
        response = self.request("POST", "/logout", {"_csrf": "wrong"}, cookie=self.session())
        self.assertEqual(response.status, 403)
        self.assertIn("The form expired", response.body)

    def test_post_with_a_missing_or_non_ascii_token_is_rejected(self):
        cookie = self.session(csrf="test-csrf")
        self.assertEqual(self.request("POST", "/logout", {"x": "1"}, cookie=cookie).status, 403)
        self.assertEqual(self.request("POST", "/logout", {"_csrf": "tést-csrf"},
                                      cookie=cookie).status, 403)

    def test_csrf_is_checked_before_any_route(self):
        # A forged queue request never reaches validation or the job table.
        with patch.object(app, "validate") as validate, patch.object(app, "enqueue") as enqueue:
            response = self.request("POST", "/new/migrate/aws/standard",
                                    {"_csrf": "forged", "VM_NAME": "vm1"},
                                    cookie=self.session())
        self.assertEqual(response.status, 403)
        validate.assert_not_called()
        enqueue.assert_not_called()

    def test_body_size_and_encoding_limits(self):
        cookie = self.session()
        self.assertEqual(self.request("POST", "/logout", body=b"", cookie=cookie).status, 400)
        self.assertEqual(self.request("POST", "/logout", body=b"x=1", cookie=cookie,
                                      headers={"Content-Length": "-1"}).status, 400)
        big = b"_csrf=test-csrf&x=" + b"a" * app.MAX_BODY
        self.assertEqual(self.request("POST", "/logout", body=big, cookie=cookie).status, 413)
        self.assertEqual(self.request("POST", "/logout", body=b"_csrf=\xff\xfe",
                                      cookie=cookie).status, 400)
        self.assertEqual(self.request("POST", "/logout", body=b"x=1", cookie=cookie,
                                      headers={"Content-Length": "many"}).status, 400)

class LoginTests(IsolatedState):

    def test_login_page_sets_a_secure_short_lived_cookie(self):
        cookie = self.request("GET", "/login").header("Set-Cookie")
        for flag in ("HttpOnly", "SameSite=Strict", "Secure", "Max-Age=600"):
            self.assertIn(flag, cookie)

    def test_second_login_page_keeps_first_form_valid(self):
        token, csrf = self.login_page_session()
        second = self.request("GET", "/login", cookie=token)
        self.assertEqual(second.status, 200)
        self.assertIsNone(second.header("Set-Cookie"))
        self.assertIn(f'value="{csrf}"', second.body)
        response = self.request("POST", "/login",
                                {"_csrf": csrf, "username": "nobody",
                                 "password": WRONG_PASSWORD}, cookie=token)
        self.assertEqual(response.status, 401)
        self.assertNotIn("The form expired", response.body)

    def test_valid_login_issues_a_session(self):
        response = self.post_login("operator", PASSWORD)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.header("Location"), "/")
        token = response.header("Set-Cookie").split(";", 1)[0].split("=", 1)[1]
        self.assertEqual(app.unsign(token)["user"], "operator")
        self.assertEqual(self.request("GET", "/", cookie=token).status, 200)

    def test_wrong_password_and_unknown_user_both_fail_the_same_way(self):
        wrong = self.post_login("operator", "not-the-password")
        unknown = self.post_login("nobody", PASSWORD)
        self.assertEqual((wrong.status, unknown.status), (401, 401))
        self.assertEqual(wrong.body, unknown.body)

    def test_unknown_user_still_runs_the_password_hash(self):
        # Skipping scrypt for unknown names would reveal which names exist.
        with patch.object(app, "verify_password", return_value=False) as verify:
            self.post_login("nobody", PASSWORD)
        verify.assert_called_once_with(PASSWORD, app.DUMMY_PASSWORD_HASH)

    def test_ten_failures_lock_that_user_from_every_address(self):
        for index in range(10):
            # A new forwarded address per attempt does not reset the count.
            self.assertEqual(self.post_login("operator", WRONG_PASSWORD,
                                             ip=f"192.0.2.{index + 1}").status, 401)
        self.assertEqual(self.post_login("operator", PASSWORD, ip="192.0.2.7").status, 429)
        self.assertEqual(self.post_login("operator", PASSWORD, ip="198.51.100.8").status, 429)
        # Another user is not locked out.
        self.assertEqual(self.post_login("someone", WRONG_PASSWORD, ip="192.0.2.7").status, 401)

    def test_thirty_failures_lock_the_address(self):
        for index in range(30):
            self.assertEqual(self.post_login(f"user{index}", WRONG_PASSWORD,
                                             ip="192.0.2.20").status, 401)
        self.assertEqual(self.post_login("operator", PASSWORD, ip="192.0.2.20").status, 429)
        self.assertEqual(self.post_login("operator", PASSWORD, ip="192.0.2.21").status, 303)

    def test_forwarded_address_counts_only_from_a_trusted_proxy(self):
        def client_ip(peer, forwarded, trusted=None):
            handler = object.__new__(app.Handler)
            handler.headers = Message()
            if forwarded:
                handler.headers["X-Forwarded-For"] = forwarded
            handler.client_address = (peer, 40000)
            with patch.dict(os.environ):
                os.environ.pop("WEB_TRUSTED_PROXIES", None)
                if trusted is not None:
                    os.environ["WEB_TRUSTED_PROXIES"] = trusted
                return app.trusted_client_ip(handler)
        # Default: loopback (Caddy on a host install) is trusted; the last
        # entry is the one Caddy appended.
        self.assertEqual(client_ip("127.0.0.1", "203.0.113.9, 192.0.2.5"), "192.0.2.5")
        self.assertEqual(client_ip("::1", "192.0.2.5"), "192.0.2.5")
        self.assertEqual(client_ip("127.0.0.1", "not-an-ip"), "127.0.0.1")
        # Anyone else's header is ignored.
        self.assertEqual(client_ip("192.0.2.50", "192.0.2.5"), "192.0.2.50")
        self.assertEqual(client_ip("::ffff:192.0.2.50", "192.0.2.5"), "192.0.2.50")
        # A configured proxy subnet (Caddy on the compose network).
        self.assertEqual(client_ip("172.18.0.3", "192.0.2.5", "172.16.0.0/12"), "192.0.2.5")
        self.assertEqual(client_ip("127.0.0.1", "192.0.2.5", "172.16.0.0/12"), "127.0.0.1")
        with self.assertRaises(ValueError):
            client_ip("127.0.0.1", "192.0.2.5", "127.0.0.1, bogus")

    def test_the_limit_holds_for_parallel_attempts(self):
        # Every attempt is counted before the slow password check, so a burst
        # of parallel requests cannot all slip under the limit.
        results = []
        def slow_verify(password, encoded):
            time.sleep(0.05)
            return False
        # Give every worker a hash slot so this checks the account/IP limiter,
        # not the separate defensive cap on concurrent scrypt operations.
        with patch.object(app, "LOGIN_HASH_SLOTS", threading.BoundedSemaphore(15)), \
                patch.object(app, "verify_password", side_effect=slow_verify):
            threads = [threading.Thread(target=lambda: results.append(
                self.post_login("operator", WRONG_PASSWORD, ip="192.0.2.9").status)) for _ in range(15)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(results.count(401), 10)
        self.assertEqual(results.count(429), 5)

    def test_success_clears_earlier_failures(self):
        for _ in range(9):
            self.assertEqual(self.post_login("operator", WRONG_PASSWORD, ip="192.0.2.10").status, 401)
        self.assertIn(("account", "operator"), app.LOGIN_FAILURES)
        self.assertEqual(self.post_login("operator", PASSWORD, ip="192.0.2.10").status, 303)
        self.assertNotIn(("account", "operator"), app.LOGIN_FAILURES)

    def test_successes_do_not_lock_the_address(self):
        for _ in range(app.LOGIN_IP_LIMIT + 1):
            self.assertEqual(self.post_login("operator", PASSWORD, ip="192.0.2.30").status, 303)
        self.assertNotIn(("ip", "192.0.2.30"), app.LOGIN_FAILURES)

    def test_success_keeps_the_address_failures(self):
        for index in range(app.LOGIN_IP_LIMIT - 1):
            self.assertEqual(self.post_login(f"user{index}", WRONG_PASSWORD,
                                             ip="192.0.2.31").status, 401)
        self.assertEqual(self.post_login("operator", PASSWORD, ip="192.0.2.31").status, 303)
        self.assertEqual(len(app.LOGIN_FAILURES[("ip", "192.0.2.31")]), app.LOGIN_IP_LIMIT - 1)
        self.assertEqual(self.post_login("another", WRONG_PASSWORD, ip="192.0.2.31").status, 401)
        self.assertEqual(self.post_login("operator", PASSWORD, ip="192.0.2.31").status, 429)

    def test_logout_expires_the_cookie(self):
        response = self.request("POST", "/logout", {"_csrf": "test-csrf"}, cookie=self.session())
        self.assertEqual(response.status, 303)
        self.assertEqual(response.header("Location"), "/login")
        self.assertIn("Max-Age=0", response.header("Set-Cookie"))

    def test_logout_ends_the_session_server_side(self):
        cookie = self.session()
        other_browser = self.session(csrf="other-csrf")
        self.assertEqual(self.request("GET", "/", cookie=cookie).status, 200)
        self.assertEqual(self.request("POST", "/logout", {"_csrf": "test-csrf"},
                                      cookie=cookie).status, 303)
        # A copy of the old cookie no longer works, nor does another browser's.
        for token in (cookie, other_browser):
            response = self.request("GET", "/", cookie=token)
            self.assertEqual(response.status, 303)
            self.assertEqual(response.header("Location"), "/login")
        # Signing in again works.
        response = self.post_login("operator", PASSWORD)
        self.assertEqual(response.status, 303)
        token = response.header("Set-Cookie").split(";", 1)[0].split("=", 1)[1]
        self.assertEqual(self.request("GET", "/", cookie=token).status, 200)

class HealthTests(IsolatedState):

    def test_healthz_needs_no_session_and_sets_no_cookie(self):
        response = self.request("GET", "/healthz")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, "ok\n")
        self.assertIsNone(response.header("Set-Cookie"))
        self.assertTrue(response.header("Content-Type").startswith("text/plain"))

class SessionTokenTests(IsolatedState):

    def assert_signed_out(self, cookie):
        response = self.request("GET", "/", cookie=cookie)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.header("Location"), "/login")

    def test_valid_session_is_accepted(self):
        self.assertEqual(self.request("GET", "/", cookie=self.session()).status, 200)

    def test_tampered_payload_is_rejected(self):
        raw, mac = self.session(user="operator").rsplit(".", 1)
        other_raw = self.session(user="admin").rsplit(".", 1)[0]
        self.assert_signed_out(f"{other_raw}.{mac}")
        self.assert_signed_out(f"{raw}.{'0' * len(mac)}")
        self.assert_signed_out("not-a-token")

    def test_expired_session_is_rejected(self):
        self.assert_signed_out(self.session(expires_in=-1))

    def test_session_from_before_generations_is_signed_out(self):
        self.assert_signed_out(app.sign({
            "user": "operator", "auth": hashlib.sha256(self.stored.encode()).hexdigest(),
            "csrf": "test-csrf", "exp": int(time.time()) + 600}))

    def test_password_change_revokes_existing_sessions(self):
        cookie = self.session()
        app.save_users({"operator": app.password_hash("a-new-password-456")})
        self.assert_signed_out(cookie)

    def test_deleted_account_is_signed_out(self):
        cookie = self.session()
        app.save_users({})
        self.assert_signed_out(cookie)

class CatalogMaintenanceTests(IsolatedState):
    def write_catalog(self, filename, list_key, rows):
        path = self.catalogs / filename
        path.write_text(json.dumps({"schema_version": 1, list_key: rows}))
        return path

    def test_remove_one_migration_or_launch_from_its_panel(self):
        migration = {"target_platform": "openstack", "vm_name": "windows10-base",
                     "status": "retired", "image_retired_at": "2026-11-28T00:00:00Z",
                     "openstack_image_ids": ["old-image"]}
        kept_migration = {**migration, "openstack_image_ids": ["other-image"]}
        launch = {"target_platform": "gcp", "vm_name": "windows10-base",
                  "gcp_instance_name": "windows10-test", "gcp_project": "one"}
        kept_launch = {**launch, "gcp_project": "two"}
        migrations = self.write_catalog("migration-catalog.json", "migrations", [migration, kept_migration])
        deployments = self.write_catalog("deployment-catalog.json", "deployments", [launch, kept_launch])
        cookie = self.session()
        form = {"_csrf": "test-csrf", "confirm": "yes"}

        for kind, row, identifier, path, list_key, kept, other in (
            ("migration", migration, "old-image", migrations, "migrations", kept_migration, deployments),
            ("launch", launch, "windows10-test", deployments, "deployments", kept_launch, migrations),
        ):
            with self.subTest(kind=kind):
                remove = f"/maintenance/catalog/{kind}/{catalog_record_key(row)}/remove"
                listing = self.request("GET", "/maintenance/catalog", cookie=cookie)
                self.assertIn(f'href="{remove}"', listing.body)
                before = path.read_bytes()
                other_before = other.read_bytes()

                confirmation = self.request("GET", remove, cookie=cookie)
                self.assertEqual(confirmation.status, 200)
                self.assertIn(f"Remove {kind} record", confirmation.body)
                self.assertIn(identifier, confirmation.body)
                self.assertIn("Cloud resources are unaffected", confirmation.body)
                self.assertEqual(path.read_bytes(), before)

                unconfirmed = self.request("POST", remove, {"_csrf": "test-csrf"}, cookie=cookie)
                self.assertEqual(unconfirmed.status, 400)
                self.assertEqual(path.read_bytes(), before)

                result = self.request("POST", remove, form, cookie=cookie)
                self.assertEqual(result.status, 303)
                listing = self.request("GET", result.header("Location"), cookie=cookie)
                self.assertIn("Catalog record removed.", listing.body)
                self.assertNotIn(f'href="{remove}"', listing.body)
                self.assertEqual(json.loads(path.read_text())[list_key], [kept])
                self.assertEqual(other.read_bytes(), other_before)
        with app.db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)

    def test_removal_requires_auth_and_csrf_and_rejects_a_changed_record(self):
        launch = {"target_platform": "aws", "vm_name": "guest", "instance_id": "i-example"}
        path = self.write_catalog("deployment-catalog.json", "deployments", [launch])
        remove = f"/maintenance/catalog/launch/{catalog_record_key(launch)}/remove"
        cookie = self.session()
        before = path.read_bytes()
        self.assertEqual(self.request("GET", remove).header("Location"), "/login")
        denied = self.request("POST", remove, {"_csrf": "forged", "confirm": "yes"}, cookie=cookie)
        self.assertEqual(denied.status, 403)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.request("GET", remove, cookie=cookie).status, 200)

        changed = {**launch, "status": "terminated"}
        self.write_catalog(path.name, "deployments", [changed])
        before = path.read_bytes()
        stale = self.request("POST", remove, {"_csrf": "test-csrf", "confirm": "yes"}, cookie=cookie)
        self.assertEqual(stale.status, 400)
        self.assertIn("no exact match", stale.body)
        self.assertEqual(path.read_bytes(), before)

    def test_migration_with_unfinished_image_deletion_cannot_be_removed(self):
        migration = {"target_platform": "gcp", "vm_name": "guest", "status": "retiring"}
        path = self.write_catalog("migration-catalog.json", "migrations", [migration])
        remove = f"/maintenance/catalog/migration/{catalog_record_key(migration)}/remove"
        before = path.read_bytes()
        cookie = self.session()
        listing = self.request("GET", "/maintenance/catalog", cookie=cookie)
        self.assertIn("retiring", listing.body)
        self.assertNotIn(f'href="{remove}"', listing.body)
        result = self.request("POST", remove, {"_csrf": "test-csrf", "confirm": "yes"}, cookie=cookie)
        self.assertEqual(result.status, 400)
        self.assertIn("finish the image deletion", result.body)
        self.assertEqual(path.read_bytes(), before)

    def test_retained_migration_cannot_be_removed(self):
        migration = {"target_platform": "gcp", "vm_name": "guest", "status": "completed",
                     "gcp_boot_image_name": "img", "image_retained": True}
        path = self.write_catalog("migration-catalog.json", "migrations", [migration])
        remove = f"/maintenance/catalog/migration/{catalog_record_key(migration)}/remove"
        before = path.read_bytes()
        cookie = self.session()
        self.assertNotIn(f'href="{remove}"', self.request("GET", "/maintenance/catalog", cookie=cookie).body)
        result = self.request("POST", remove, {"_csrf": "test-csrf", "confirm": "yes"}, cookie=cookie)
        self.assertEqual(result.status, 400)
        self.assertIn("marked retained", result.body)
        self.assertEqual(path.read_bytes(), before)

    def test_completed_migration_removal_warns_and_waits_for_image_deletion(self):
        migration = {"target_platform": "aws", "status": "completed", "vm_name": "guest",
                     "aws_region": "us-west-2", "aws_account_id": "123456789012",
                     "ami_id": "ami-01234abc"}
        path = self.write_catalog("migration-catalog.json", "migrations", [migration])
        remove = f"/maintenance/catalog/migration/{catalog_record_key(migration)}/remove"
        cookie = self.session()
        confirmation = self.request("GET", remove, cookie=cookie)
        self.assertEqual(confirmation.status, 200)
        self.assertIn("cloud images may still exist", confirmation.body)

        queued = self.request("POST", f"/maintenance/images/{image_key(migration)}/delete",
                              {"_csrf": "test-csrf", "confirm": "yes"}, cookie=cookie)
        self.assertEqual(queued.status, 303)
        before = path.read_bytes()
        result = self.request("POST", remove, {"_csrf": "test-csrf", "confirm": "yes"}, cookie=cookie)
        self.assertEqual(result.status, 400)
        self.assertIn("is queued or running for this record", result.body)
        self.assertEqual(path.read_bytes(), before)

    def test_removed_notice_needs_a_fresh_signed_flash(self):
        cookie = self.session()
        for query in ("removed=1", "notice=forged", "notice=" + self.session()):
            with self.subTest(query=query):
                listing = self.request("GET", "/maintenance/catalog?" + query, cookie=cookie)
                self.assertEqual(listing.status, 200)
                self.assertNotIn("Catalog record removed.", listing.body)
        fresh = app.flash_token("catalog-removed")
        self.assertIn("Catalog record removed.", self.request(
            "GET", "/maintenance/catalog?notice=" + fresh, cookie=cookie).body)
        with patch.object(app.time, "time", return_value=time.time() + app.FLASH_AGE + 1):
            self.assertFalse(app.read_flash(fresh, "catalog-removed"))

    def test_identical_duplicate_rows_are_removed_one_copy_at_a_time(self):
        launch = {"target_platform": "aws", "vm_name": "guest", "instance_id": "i-example"}
        other = {**launch, "instance_id": "i-other"}
        path = self.write_catalog("deployment-catalog.json", "deployments", [launch, other, launch])
        remove = f"/maintenance/catalog/launch/{catalog_record_key(launch)}/remove"
        cookie = self.session()
        form = {"_csrf": "test-csrf", "confirm": "yes"}
        listing = self.request("GET", "/maintenance/catalog", cookie=cookie)
        self.assertEqual(listing.body.count(f'href="{remove}"'), 2)
        confirmation = self.request("GET", remove, cookie=cookie)
        self.assertEqual(confirmation.status, 200)
        self.assertIn("2 identical copies", confirmation.body)
        self.assertEqual(self.request("POST", remove, form, cookie=cookie).status, 303)
        self.assertEqual(sorted(row["instance_id"] for row in json.loads(path.read_text())["deployments"]),
                         ["i-example", "i-other"])
        confirmation = self.request("GET", remove, cookie=cookie)
        self.assertEqual(confirmation.status, 200)
        self.assertNotIn("identical copies", confirmation.body)
        self.assertEqual(self.request("POST", remove, form, cookie=cookie).status, 303)
        self.assertEqual(json.loads(path.read_text())["deployments"], [other])
        gone = self.request("POST", remove, form, cookie=cookie)
        self.assertEqual(gone.status, 400)
        self.assertIn("no exact match", gone.body)

    def test_missing_or_malformed_catalog_is_refused_on_get_and_post(self):
        launch = {"target_platform": "aws", "vm_name": "guest", "instance_id": "i-example"}
        remove = f"/maintenance/catalog/launch/{catalog_record_key(launch)}/remove"
        path = self.catalogs / "deployment-catalog.json"
        cookie = self.session()
        form = {"_csrf": "test-csrf", "confirm": "yes"}
        cases = (
            ("missing", None, "no catalog at"),
            ("not JSON", "{not json", "Expecting property name"),
            ("not an object", "[]", "top level must be a JSON object"),
            ("no list", json.dumps({"schema_version": 1, "deployments": {}}), "expected schema_version 1"),
            ("non-object row", json.dumps({"schema_version": 1, "deployments": ["text", launch]}),
             "must be JSON objects"),
        )
        for label, content, message in cases:
            with self.subTest(case=label):
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(content)
                confirmation = self.request("GET", remove, cookie=cookie)
                self.assertEqual(confirmation.status, 400)
                self.assertIn(message, confirmation.body)
                result = self.request("POST", remove, form, cookie=cookie)
                self.assertEqual(result.status, 400)
                self.assertIn(message, result.body)
                if content is None:
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(path.read_text(), content)

    def test_stale_key_on_the_confirmation_page(self):
        launch = {"target_platform": "aws", "vm_name": "guest", "instance_id": "i-example"}
        remove = f"/maintenance/catalog/launch/{catalog_record_key(launch)}/remove"
        self.write_catalog("deployment-catalog.json", "deployments", [{**launch, "status": "terminated"}])
        confirmation = self.request("GET", remove, cookie=self.session())
        self.assertEqual(confirmation.status, 400)
        self.assertIn("no exact match", confirmation.body)
        self.assertNotIn('name="confirm"', confirmation.body)

    @unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
    def test_write_failure_leaves_the_catalog_unchanged(self):
        launch = {"target_platform": "aws", "vm_name": "guest", "instance_id": "i-example"}
        path = self.write_catalog("deployment-catalog.json", "deployments", [launch])
        lock = path.with_name(path.name + ".lock")
        remove = f"/maintenance/catalog/launch/{catalog_record_key(launch)}/remove"
        cookie = self.session()
        form = {"_csrf": "test-csrf", "confirm": "yes"}
        before = path.read_bytes()

        # A read-only catalog directory: the lock exists, the new file cannot.
        lock.touch()
        os.chmod(self.catalogs, 0o555)
        try:
            self.assertEqual(self.request("GET", remove, cookie=cookie).status, 200)
            result = self.request("POST", remove, form, cookie=cookie)
        finally:
            os.chmod(self.catalogs, 0o755)
        self.assertEqual(result.status, 400)
        self.assertIn("Permission denied", result.body)
        self.assertEqual(path.read_bytes(), before)

        # A lock file this user cannot open for writing.
        os.chmod(lock, 0o444)
        self.addCleanup(os.chmod, lock, 0o644)
        result = self.request("POST", remove, form, cookie=cookie)
        self.assertEqual(result.status, 400)
        self.assertIn("Permission denied", result.body)
        self.assertEqual(path.read_bytes(), before)

    def test_post_from_a_pre_login_session_goes_to_login(self):
        launch = {"target_platform": "aws", "vm_name": "guest", "instance_id": "i-example"}
        path = self.write_catalog("deployment-catalog.json", "deployments", [launch])
        remove = f"/maintenance/catalog/launch/{catalog_record_key(launch)}/remove"
        before = path.read_bytes()
        token, csrf = self.login_page_session()
        result = self.request("POST", remove, {"_csrf": csrf, "confirm": "yes"}, cookie=token)
        self.assertEqual(result.status, 303)
        self.assertEqual(result.header("Location"), "/login")
        self.assertEqual(path.read_bytes(), before)

    def test_confirmation_page_escapes_record_fields(self):
        launch = {"target_platform": "<b>aws</b>", "vm_name": "<script>alert(1)</script>",
                  "status": "\"><img src=x>", "launched_at": "<i>now</i>"}
        self.write_catalog("deployment-catalog.json", "deployments", [launch])
        remove = f"/maintenance/catalog/launch/{catalog_record_key(launch)}/remove"
        confirmation = self.request("GET", remove, cookie=self.session())
        self.assertEqual(confirmation.status, 200)
        for raw in ("<script>", "<img", "<b>aws", "<i>now"):
            self.assertNotIn(raw, confirmation.body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", confirmation.body)
        self.assertIn("&quot;&gt;&lt;img src=x&gt;", confirmation.body)

class JobPageTests(IsolatedState):

    def test_out_of_range_job_ids_are_not_found(self):
        cookie = self.session()
        self.assertEqual(self.request("GET", "/jobs/999", cookie=cookie).status, 404)
        # Larger than SQLite's 64-bit integers: used to raise OverflowError.
        self.assertEqual(self.request("GET", "/jobs/" + "9" * 20, cookie=cookie).status, 404)

    def test_migration_image_inventory_retention_and_confirmation(self):
        entry = {"target_platform": "aws", "status": "completed", "vm_name": "test-vm",
                 "aws_region": "us-west-2", "aws_account_id": "123456789012",
                 "ami_id": "ami-01234abc"}
        catalog = self.catalogs / "migration-catalog.json"
        catalog.write_text(json.dumps({"schema_version": 1, "migrations": [entry]}))
        key = image_key(entry)
        path = f"/maintenance/images/{key}"
        cookie = self.session()
        form = {"_csrf": "test-csrf"}
        self.assertIn('href="/maintenance/images"', self.request("GET", "/maintenance", cookie=cookie).body)
        self.assertIn("ami-01234abc", self.request("GET", "/maintenance/images", cookie=cookie).body)

        response = self.request("POST", path + "/retain", form, cookie=cookie)
        self.assertEqual(response.status, 303)
        self.assertTrue(inventory(catalog)[key]["image_retained"])
        rejected = self.request("POST", path + "/delete", {**form, "confirm": "yes"}, cookie=cookie)
        self.assertEqual(rejected.status, 400)
        self.assertEqual(self.request("POST", path + "/release", form, cookie=cookie).status, 303)

        self.assertEqual(self.request("GET", path + "/delete", cookie=cookie).status, 200)
        self.assertEqual(self.request("POST", path + "/delete", form, cookie=cookie).status, 400)
        queued = self.request("POST", path + "/delete", {**form, "confirm": "yes"}, cookie=cookie)
        self.assertEqual(queued.status, 303)
        duplicate = self.request("POST", path + "/delete", {**form, "confirm": "yes"}, cookie=cookie)
        self.assertEqual(duplicate.status, 400)
        with app.db() as conn:
            job, = conn.execute("SELECT * FROM jobs").fetchall()
        self.assertEqual(job["mode"], "delete-images")
        self.assertEqual(json.loads(job["values_json"]), {"_image_key": key})
        self.assertEqual(queued.header("Location"), f"/jobs/{job['id']}")
        self.assertIn("Deletion queued or running", self.request("GET", "/maintenance/images", cookie=cookie).body)
        with app.db() as conn:
            conn.execute("UPDATE jobs SET status='failed' WHERE id=?", (job["id"],))
        catalog.write_text(json.dumps({"schema_version": 1, "migrations": [{**entry, "status": "retiring"}]}))
        self.assertEqual(app.clear_finished_jobs(), (0, 0))
        self.assertIn("Retry deletion", self.request("GET", "/maintenance/images", cookie=cookie).body)
        retired = {**entry, "status": "retired", "image_retired_at": "2026-11-28T00:00:00Z"}
        catalog.write_text(json.dumps({"schema_version": 1, "migrations": [retired]}))
        self.assertEqual(app.clear_finished_jobs(), (1, 0))
        self.assertIn("Images deleted", self.request("GET", "/maintenance/images", cookie=cookie).body)
        self.assertFalse(app.catalog_migrations("aws"))

    def test_printable_image_inventory_matches_the_cli_filter(self):
        completed = {"target_platform": "aws", "status": "completed", "vm_name": "kept-vm",
                     "aws_region": "us-west-2", "aws_account_id": "123456789012",
                     "ami_id": "ami-0aaa1111", "image_retained": True}
        retired = {"target_platform": "openstack", "status": "retired", "vm_name": "gone-vm",
                   "openstack_image_ids": ["7acd50f1-3ad7-4d04-bf6d-c8cc5c17ba41"]}
        (self.catalogs / "migration-catalog.json").write_text(
            json.dumps({"schema_version": 1, "migrations": [completed, retired]}))
        cookie = self.session()
        self.assertIn('href="/maintenance/images/print"',
                      self.request("GET", "/maintenance/images", cookie=cookie).body)
        response = self.request("GET", "/maintenance/images/print", cookie=cookie)
        self.assertEqual(response.status, 200)
        self.assertIn("ami-0aaa1111", response.body)
        self.assertIn("Retained", response.body)
        self.assertIn("1 entries (completed image sets)", response.body)
        self.assertNotIn("gone-vm", response.body)
        everything = self.request("GET", "/maintenance/images/print?status=all", cookie=cookie).body
        self.assertIn("gone-vm", everything)
        self.assertIn("7acd50f1-3ad7-4d04-bf6d-c8cc5c17ba41", everything)

    def test_printable_image_inventory_without_a_catalog(self):
        body = self.request("GET", "/maintenance/images/print", cookie=self.session()).body
        self.assertIn("No matching catalog entries.", body)

    def test_overview_icons_have_no_duplicate_ids(self):
        body = self.request("GET", "/", cookie=self.session()).body
        self.assertNotIn('id="aws"', body)
        self.assertEqual(body.count("<svg"), 8)

    def test_clear_finished_jobs_keeps_active_and_unreviewed_migrations(self):
        ids = {status: app.enqueue("operator", "migrate", "aws", "standard",
                                   {"VM_NAME": f"vm-{status}", "AWS_TARGET_PROJECT": "site"})
               for status in ("queued", "running", "completed", "failed", "interrupted")}
        with app.db() as conn:
            for status, job_id in ids.items():
                conn.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
        for job_id in ids.values():
            (self.state / f"job-{job_id}.log").write_text("output\n")
        cookie = self.session()
        unconfirmed = self.request("POST", "/maintenance/jobs/clear", {"_csrf": "test-csrf"},
                                   cookie=cookie)
        self.assertEqual(unconfirmed.status, 400)
        response = self.request("POST", "/maintenance/jobs/clear",
                                {"_csrf": "test-csrf", "confirm": "yes"}, cookie=cookie)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.header("Location"), "/maintenance/jobs?cleared=2&log_errors=0")
        with app.db() as conn:
            left = {row["status"] for row in conn.execute("SELECT status FROM jobs")}
        self.assertEqual(left, {"queued", "running", "interrupted"})
        self.assertTrue((self.state / f"job-{ids['running']}.log").exists())
        interrupted_log = self.state / f"job-{ids['interrupted']}.log"
        self.assertTrue(interrupted_log.exists())
        self.assertFalse((self.state / f"job-{ids['failed']}.log").exists())
        review = self.request("POST", f"/maintenance/failed/{ids['interrupted']}/review",
                              {"_csrf": "test-csrf", "confirm_review": "yes"}, cookie=cookie)
        self.assertEqual(review.status, 303)
        self.assertEqual(app.clear_finished_jobs(), (1, 0))
        self.assertFalse(interrupted_log.exists())

    def test_interrupted_datastore_run_recovers_without_log_hints(self):
        job_id = app.enqueue("operator", "migrate", "openstack", "vddk",
                             {"VM_NAME": "vm", "OS_PROJECT_NAME": "site"})
        with app.db() as conn:
            conn.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (job_id,))
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        run_id = json.loads(row["values_json"])["_migration_run_id"]
        run_dir = self.root / "retained"
        run_dir.mkdir()
        checkpoint = app.run_state_path(self.root, "openstack", run_id)
        checkpoint.parent.mkdir()
        state = {"identity": {"run_dir": "retained"}, "status": "started"}
        checkpoint.write_text(json.dumps(state))
        self.assertEqual(app.recovery_actions(row),
                         {"resume_run_id": "", "discard_run_id": run_id})
        (run_dir / "artifact-manifest.json").write_text("{}")
        self.assertEqual(app.recovery_actions(row),
                         {"resume_run_id": run_id, "discard_run_id": run_id})
        self.assertEqual(app.clear_finished_jobs(), (0, 0))
        checkpoint.write_text(json.dumps({**state, "status": "discarded"}))
        self.assertEqual(app.clear_finished_jobs(), (1, 0))

    def test_interrupted_standard_run_can_be_discarded(self):
        for cloud, project in (("azure", "AZURE_TARGET_PROJECT"), ("gcp", "GCP_TARGET_PROJECT"),
                               ("openstack", "OS_PROJECT_NAME")):
            with self.subTest(cloud=cloud):
                job_id = app.enqueue("operator", "migrate", cloud, "standard",
                                     {"VM_NAME": "vm", project: "site"})
                with app.db() as conn:
                    conn.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (job_id,))
                    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                run_id = json.loads(row["values_json"])["_migration_run_id"]
                run_dir = self.root / f"retained-{cloud}"
                run_dir.mkdir()
                checkpoint = app.run_state_path(self.root, cloud, run_id)
                checkpoint.parent.mkdir(exist_ok=True)
                checkpoint.write_text(json.dumps(
                    {"identity": {"run_dir": run_dir.name}, "status": "started"}))
                self.assertEqual(app.recovery_actions(row),
                                 {"resume_run_id": "", "discard_run_id": run_id})
                # A resume needs both the manifest and the OVF descriptor.
                (run_dir / "artifact-manifest.json").write_text("{}")
                self.assertEqual(app.recovery_actions(row)["resume_run_id"], "")
                (run_dir / "export.ovf").write_text("")
                self.assertEqual(app.recovery_actions(row),
                                 {"resume_run_id": run_id, "discard_run_id": run_id})

    def test_legacy_recovery_requires_confirmation(self):
        job_id = app.enqueue("operator", "migrate", "openstack", "vddk",
                             {"VM_NAME": "vm", "OS_PROJECT_NAME": "site"})
        with app.db() as conn:
            conn.execute("UPDATE jobs SET status='failed', values_json=? WHERE id=?",
                         (json.dumps({"VM_NAME": "vm", "OS_PROJECT_NAME": "site"}), job_id))
        (self.state / f"job-{job_id}.log").write_text("Resume with -e resume_run_id=123")
        cookie = self.session()
        route = f"/maintenance/failed/{job_id}/resume"
        unconfirmed = self.request("POST", route, {"_csrf": "test-csrf"}, cookie=cookie)
        self.assertEqual(unconfirmed.status, 400)
        confirmed = self.request("POST", route,
                                 {"_csrf": "test-csrf", "confirm_legacy": "yes"}, cookie=cookie)
        self.assertEqual(confirmed.status, 303)
        with app.db() as conn:
            values, = conn.execute("SELECT values_json FROM jobs WHERE status='queued'").fetchone()
        self.assertTrue(json.loads(values)["_recovery_adopt_legacy"])

class InputPathTests(IsolatedState):

    def setUp(self):
        super().setUp()
        self.good = self.inputs / "user-data.yaml"
        self.good.write_text("#cloud-config\n")

    def test_file_under_the_input_dir_is_accepted(self):
        self.assertEqual(app.checked_input_path(str(self.good)), self.good.resolve())

    def test_relative_missing_and_outside_paths_are_rejected(self):
        outside = self.root / "elsewhere.yaml"
        outside.write_text("x")
        for value in ("user-data.yaml", str(self.inputs / "missing"), str(outside),
                      str(self.inputs / ".." / "elsewhere.yaml"), str(self.inputs), ""):
            with self.subTest(value=value):
                self.assertIsNone(app.checked_input_path(value))

    def test_symlinks_to_secrets_are_rejected(self):
        for name, target in (("pass", self.passfile), ("key", self.state / "session.key"),
                             ("users", self.state / "users.json")):
            link = self.inputs / name
            link.symlink_to(target)
            with self.subTest(target=target.name):
                self.assertIsNone(app.checked_input_path(str(link)))

    def test_private_dirs_inside_the_input_dir_are_still_rejected(self):
        # Even a deployment that nests state or vaults under WEB_INPUT_DIR
        # must not expose them.
        nested_vaults = self.inputs / "vaults"
        nested_vaults.mkdir()
        secret = nested_vaults / "aws.yml"
        secret.write_text("x")
        with patch.object(app, "VAULT_DIR", nested_vaults):
            self.assertIsNone(app.checked_input_path(str(secret)))
        nested_pass = self.inputs / "vault-pass"
        nested_pass.write_text("x")
        with patch.object(app, "PASSFILE", nested_pass):
            self.assertIsNone(app.checked_input_path(str(nested_pass)))

class ValidateTests(IsolatedState):

    def launch(self, cloud, **values):
        posted = {name: forms.F[name].default for name in forms.exported_fields("launch", cloud)}
        posted.update({app.target_key(cloud): "site", "VM_NAME": "vm1"}, **values)
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "catalog_vms", return_value=["vm1"]), \
             patch.object(app, "launch_choices", return_value=({}, {}, [])):
            return app.validate("launch", cloud, "standard", posted)

    def migrate(self, cloud, method="standard", confirm=None, **values):
        posted = {name: forms.F[name].default
                  for name in forms.exported_fields("migrate", cloud, method)}
        posted.update({app.target_key(cloud): "site", "VM_NAME": "vm1",
                       "VSPHERE_TARGET_VCENTER": "vc"}, **values)
        if confirm:
            posted["_confirm_discard"] = confirm
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "vault_keys", return_value=["vc"]):
            return app.validate("migrate", cloud, method, posted)

    def test_baseline_forms_are_valid(self):
        self.assertEqual(self.launch("openstack", OS_FLAVOR="small", OS_NETWORK="net")[1], [])
        self.assertEqual(self.migrate("openstack", "vddk")[1], [])

    def test_launch_post_reuses_catalog_when_redisplaying_validation_errors(self):
        run = {
            "vm_name": "vm1", "clone_name": "run-1", "target_platform": "openstack",
            "status": "completed", "openstack_project": "site",
            "artifact_manifest": {
                "source_mac_addresses": ["00:50:56:aa:00:01", "00:50:56:aa:00:02"],
            },
        }
        (self.catalogs / "migration-catalog.json").write_text(
            json.dumps({"schema_version": 1, "migrations": [run]}))
        posted = {name: forms.F[name].default for name in forms.exported_fields("launch", "openstack")}
        posted.update(_csrf="test-csrf", OS_PROJECT_NAME="site", MIGRATION_ID="run-1")

        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "launch_choices", return_value=({}, {}, [])), \
             patch.object(app, "read_launch_catalog", wraps=app.read_launch_catalog) as read_catalog, \
             patch.object(app, "catalog_migrations", wraps=app.catalog_migrations) as sort_migrations:
            response = self.request("POST", "/new/launch/openstack/standard", posted,
                                    cookie=self.session())

        self.assertEqual(response.status, 400)
        self.assertIn("Choose a network for every NIC.", response.body)
        self.assertIn("Source VM had 2 NICs", response.body)
        read_catalog.assert_called_once_with()
        sort_migrations.assert_called_once()

    def test_update_choices_forgets_the_project_facts(self):
        with patch.object(app, "forget_facts") as forget, \
             patch.object(app, "form_html", return_value="<p>form</p>"):
            response = self.request(
                "POST", "/new/launch/gcp/standard",
                {"_csrf": "test-csrf", "GCP_TARGET_PROJECT": "site", "_refresh": "1"},
                cookie=self.session())
        self.assertEqual(response.status, 200)
        forget.assert_called_once_with("gcp", "site")

    def test_unknown_project_and_vm_are_rejected(self):
        _, errors = self.launch("aws", AWS_TARGET_PROJECT="other", AWS_SUBNET_ID="subnet-1")
        self.assertIn("Select an environment from the vault.", errors)
        _, errors = self.launch("aws", VM_NAME="not-migrated", AWS_SUBNET_ID="subnet-1")
        self.assertIn("Select a VM with a completed migration in the catalog.", errors)
        _, errors = self.migrate("aws", VSPHERE_TARGET_VCENTER="unknown-vc")
        self.assertIn("Select a source vCenter from the vault.", errors)

    def test_field_kinds_are_enforced(self):
        _, errors = self.migrate("aws", QUIESCE_SNAPSHOT="maybe")
        self.assertIn("Choose a value for Quiesce snapshot.", errors)
        _, errors = self.migrate("openstack", "vddk", BACKEND="ftp")
        self.assertIn("Choose a valid VDDK transport.", errors)
        _, errors = self.launch("aws", AWS_SUBNET_ID="")
        self.assertIn("Subnet ID is required.", errors)
        _, errors = self.launch("aws", AWS_SUBNET_ID="s", AWS_SECURITY_GROUPS_JSON='{"a": 1}')
        self.assertTrue(any("must be a JSON array" in error for error in errors), errors)
        _, errors = self.launch("aws", AWS_SUBNET_ID="s", AWS_SECURITY_GROUPS_JSON="[1]")
        self.assertTrue(any("must be a JSON array" in error for error in errors), errors)
        _, errors = self.launch("aws", AWS_SUBNET_ID="x" * (app.MAX_FIELD + 1))
        self.assertIn("Subnet ID is too long.", errors)

    def test_path_fields_must_be_under_the_input_dir(self):
        _, errors = self.launch("openstack", OS_FLAVOR="small", OS_NETWORK="net",
                                OS_USER_DATA_FILE=str(self.passfile))
        self.assertTrue(any("must name a readable file under" in error for error in errors), errors)
        good = self.inputs / "init.yaml"
        good.write_text("#cloud-config\n")
        values, errors = self.launch("openstack", OS_FLAVOR="small", OS_NETWORK="net",
                                     OS_USER_DATA_FILE=str(good))
        self.assertEqual(errors, [])
        self.assertEqual(values["OS_USER_DATA_FILE"], str(good.resolve()))

    def test_path_fields_accept_a_name_in_the_input_dir(self):
        (self.inputs / "init.yaml").write_text("#cloud-config\n")
        (self.inputs / "other.pub").write_text("ssh-ed25519 AAAA\n")
        (self.inputs / "sub").mkdir()
        (self.inputs / "sub" / "init.yaml").write_text("#cloud-config\n")
        base = {"OS_FLAVOR": "small", "OS_NETWORK": "net"}
        for name in ("init.yaml", "sub/init.yaml"):
            with self.subTest(name=name):
                values, errors = self.launch("openstack", OS_USER_DATA_FILE=name, **base)
                self.assertEqual(errors, [])
                self.assertEqual(values["OS_USER_DATA_FILE"], str((self.inputs / name).resolve()))
        # Only SSH key fields add .pub, and a name cannot leave the directory.
        outside = os.path.relpath(self.passfile, self.inputs)
        for name in ("missing.yaml", "other", outside):
            with self.subTest(name=name):
                _, errors = self.launch("openstack", OS_USER_DATA_FILE=name, **base)
                self.assertTrue(any("must name a readable file under" in e for e in errors), errors)

    def test_virtio_default_may_be_missing_when_given_by_name(self):
        values, errors = self.migrate("openstack", "vddk", GUEST_CONVERT="true",
                                      VIRTIO_WIN="virtio-win.iso")
        self.assertEqual(errors, [])
        self.assertEqual(values["VIRTIO_WIN"], str((self.inputs / "virtio-win.iso").resolve()))

    def test_ssh_key_file_fields_say_what_blank_means(self):
        for cloud, field, default in (("azure", "AZURE_SSH_KEY_FILE", "Azure SSH key resource"),
                                      ("gcp", "GCP_SSH_KEY_FILE", "ssh-keys metadata")):
            with self.subTest(cloud=cloud):
                meta = forms.F[field]
                self.assertTrue(meta.label.endswith("(optional)"))
                self.assertFalse(meta.required)
                self.assertRegex(meta.help, f"^Blank uses .*{default}")
                values, errors = self.launch(cloud, **{field: ""})
                self.assertFalse([e for e in errors if "SSH public key file" in e], errors)
                self.assertEqual(values[field], "")

    def test_ssh_public_keys_come_only_from_the_ssh_dir(self):
        ssh = self.root / "ssh"
        ssh.mkdir()
        public = ssh / "cloud_ed25519.prod.pub"
        for path in (public, ssh / "plain.pub", self.inputs / "elsewhere.pub"):
            path.write_text("ssh-ed25519 AAAA\n")
        for name in ("cloud_ed25519.prod", "lonely"):
            (ssh / name).write_text("private key\n")
        (ssh / "cloud").symlink_to("cloud_ed25519.prod")
        (ssh / "sneaky.pub").symlink_to("lonely")
        (ssh / "outside.pub").symlink_to(self.inputs / "elsewhere.pub")
        with patch.object(app, "SSH_KEY_DIR", ssh):
            for cloud, field in (("azure", "AZURE_SSH_KEY_FILE"), ("gcp", "GCP_SSH_KEY_FILE")):
                for entered, expected in (("cloud", public), ("cloud.pub", public),
                                          ("cloud_ed25519.prod", public),
                                          ("cloud_ed25519.prod.pub", public), (str(public), public),
                                          ("plain", ssh / "plain.pub")):
                    with self.subTest(cloud=cloud, entered=entered):
                        values, errors = self.launch(cloud, **{field: entered})
                        self.assertFalse([e for e in errors if "SSH public key file" in e], errors)
                        self.assertEqual(values[field], str(expected.resolve()))
                for entered in ("lonely", "sneaky", "sneaky.pub", "outside", "absent", ".", "~/",
                                "../web-inputs/elsewhere", str(self.inputs / "elsewhere.pub")):
                    with self.subTest(cloud=cloud, refused=entered):
                        _, errors = self.launch(cloud, **{field: entered})
                        self.assertIn(f"SSH public key file (optional) must name a readable .pub file in {ssh}.", errors)

    def test_discard_run_needs_digits_and_confirmation(self):
        _, errors = self.migrate("openstack", "vddk", DISCARD_RUN_ID="12a")
        self.assertIn("Failed run ID must contain 1 to 20 digits.", errors)
        _, errors = self.migrate("openstack", "vddk", DISCARD_RUN_ID="123")
        self.assertIn("Confirm that the failed run should be discarded.", errors)
        _, errors = self.migrate("openstack", "vddk", confirm="yes", DISCARD_RUN_ID="123")
        self.assertEqual(errors, [])

    def test_standard_runs_can_be_discarded_except_on_aws(self):
        for cloud in ("azure", "gcp", "openstack"):
            with self.subTest(cloud=cloud):
                _, errors = self.migrate(cloud, DISCARD_RUN_ID="123")
                self.assertIn("Confirm that the failed run should be discarded.", errors)
                values, errors = self.migrate(cloud, confirm="yes", DISCARD_RUN_ID="123")
                self.assertEqual(errors, [])
                self.assertEqual(values["DISCARD_RUN_ID"], "123")
        self.assertNotIn("DISCARD_RUN_ID", forms.exported_fields("migrate", "aws"))

    def test_aws_without_a_public_ip_drops_the_elastic_ip(self):
        address = "eipalloc-0123456789abcdef0"
        values, _ = self.launch("aws", AWS_SUBNET_ID="s", AWS_NO_PUBLIC_IP="true",
                                AWS_ELASTIC_IP_ALLOCATION_ID=address)
        self.assertEqual(values["AWS_ELASTIC_IP_ALLOCATION_ID"], "")
        values, _ = self.launch("aws", AWS_SUBNET_ID="s", AWS_NO_PUBLIC_IP="false",
                                AWS_ELASTIC_IP_ALLOCATION_ID=address)
        self.assertEqual(values["AWS_ELASTIC_IP_ALLOCATION_ID"], address)

    def test_azure_windows_options_are_on_the_form(self):
        with patch.object(app, "targets", return_value=["site"]), \
             patch.object(app, "launch_choices", return_value=({}, {}, [])):
            body = self.request("GET", "/new/launch/azure/standard?project=site", cookie=self.session()).body
        self.assertIn('name="AZURE_RDP_SOURCE_PREFIX"', body)
        license_field = body.split('name="AZURE_LICENSE_TYPE"')[1].split("</select>")[0]
        self.assertIn(">None</option>", license_field)
        self.assertNotIn("Vault default", license_field)
        self.assertIn("Windows_Server", license_field)

    def test_azure_public_ip_requires_an_ssh_source(self):
        required = {name: "x" for name, meta in forms.F.items() if meta.required}
        required = {name: value for name, value in required.items()
                    if name in forms.exported_fields("launch", "azure")}
        _, errors = self.launch("azure", AZURE_NO_PUBLIC_IP="false",
                                AZURE_SSH_SOURCE_PREFIX="", **required)
        self.assertIn("Allow SSH from is required when assigning a public IP.", errors)
        values, errors = self.launch("azure", AZURE_NO_PUBLIC_IP="true",
                                     AZURE_SSH_SOURCE_PREFIX="203.0.113.0/24",
                                     AZURE_PUBLIC_IP_NAME="operator-pip", **required)
        self.assertNotIn("Allow SSH from is required when assigning a public IP.", errors)
        self.assertEqual(values["AZURE_SSH_SOURCE_PREFIX"], "")
        self.assertEqual(values["AZURE_PUBLIC_IP_NAME"], "")

    def test_openstack_cross_field_rules(self):
        base = {"OS_FLAVOR": "small", "OS_NETWORK": "net"}
        cases = [
            ({"OS_FIXED_IPS_JSON": '["192.0.2.5"]', "OS_AUTO_IP": "true",
              "OS_SECURITY_GROUPS_JSON": '["default"]'},
             "Fixed IPs and an automatic floating IP cannot be combined."),
            ({"OS_FIXED_IPS_JSON": '["192.0.2.5"]', "OS_AUTO_IP": "false",
              "OS_SECURITY_GROUPS_JSON": "[]", "OS_SECURITY_GROUP_IDS_JSON": "[]"},
             "Fixed IPs and preserved MACs require a security group."),
            ({"OS_MAC_ADDRESSES_JSON": '["fa:16:3e:00:00:01"]', "OS_PRESERVE_MAC": "false"},
             "Enable preserved MACs when specifying manual MAC addresses."),
            ({"OS_FIXED_IPS_JSON": '["not-an-ip"]', "OS_AUTO_IP": "false",
              "OS_SECURITY_GROUPS_JSON": '["default"]'},
             f"{forms.F['OS_FIXED_IPS_JSON'].label} contains an invalid address."),
            ({"OS_MAC_ADDRESSES_JSON": '["fa:16:3e"]', "OS_PRESERVE_MAC": "true",
              "OS_SECURITY_GROUPS_JSON": '["default"]'},
             f"{forms.F['OS_MAC_ADDRESSES_JSON'].label} contains an invalid address."),
            ({"OS_USER_DATA": "#cloud-config", "OS_USER_DATA_FILE": str(self.inputs / "user-data.yml")},
             "Choose one cloud-init user-data source."),
        ]
        for extra, message in cases:
            with self.subTest(message=message):
                _, errors = self.launch("openstack", **base, **extra)
                self.assertIn(message, errors)

class WorkerTests(IsolatedState):
    """worker() against small wrapper scripts standing in for bin/*."""

    def wrapper(self, body):
        script = self.root / "wrapper.sh"
        script.write_text("#!/bin/sh\n" + body + "\n")
        script.chmod(0o755)
        patcher = patch.object(app, "wrapper_path", return_value=script)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start_worker(self):
        thread = threading.Thread(target=app.worker, daemon=True)
        thread.start()
        def stop():
            app.STOP_EVENT.set()
            app.stop_active_process()
            thread.join(30)
        self.addCleanup(stop)
        return thread

    def queue(self, values=None):
        return app.enqueue("operator", "migrate", "aws", "standard",
                           values or {"VM_NAME": "vm1", "AWS_TARGET_PROJECT": "site"})

    def job(self, job_id):
        with app.db() as conn:
            return dict(conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def wait_for(self, job_id, statuses, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            row = self.job(job_id)
            if row["status"] in statuses:
                return row
            time.sleep(0.05)
        self.fail(f"job {job_id} stayed {self.job(job_id)['status']}")

    def log(self, job_id):
        return (self.state / f"job-{job_id}.log").read_text()

    def test_successful_job_completes_with_its_output(self):
        self.wrapper('echo "migrating $VM_NAME to $AWS_TARGET_PROJECT"')
        job_id = self.queue()
        self.start_worker()
        row = self.wait_for(job_id, app.TERMINAL_JOB_STATUSES)
        self.assertEqual((row["status"], row["exit_code"]), ("completed", 0))
        self.assertIn("migrating vm1 to site", self.log(job_id))
        self.assertEqual((self.state / f"job-{job_id}.log").stat().st_mode & 0o777, 0o600)

    def test_failing_job_records_its_exit_code(self):
        self.wrapper("exit 3")
        job_id = self.queue()
        self.start_worker()
        row = self.wait_for(job_id, app.TERMINAL_JOB_STATUSES)
        self.assertEqual((row["status"], row["exit_code"]), ("failed", 3))

    def test_wrapper_gets_only_the_allowlisted_environment(self):
        self.wrapper('echo "secret=${SOME_OPERATOR_SECRET-unset} vault=$MIGRATE_V2V_VAULT_DIR"')
        with patch.dict(os.environ, {"SOME_OPERATOR_SECRET": "leak"}):
            job_id = self.queue()
            self.start_worker()
            self.wait_for(job_id, app.TERMINAL_JOB_STATUSES)
        self.assertIn(f"secret=unset vault={self.vaults}", self.log(job_id))

    def test_image_deletion_worker_passes_only_the_catalog_key(self):
        (self.root / "bin").mkdir()
        script = self.root / "bin" / "delete-migration-images.py"
        script.write_text("import sys; print(sys.argv[1:])\n")
        key = "a" * 64
        with app.db() as conn:
            job_id = app.insert_job(conn, "operator", app.IMAGE_DELETE_MODE, "aws", "catalog",
                                    "test-vm", "project", {"_image_key": key})
        with patch.object(app, "ROOT", self.root):
            self.start_worker()
            self.wait_for(job_id, ("completed",))
        self.assertIn(repr([key]), self.log(job_id))

    def test_worker_assigns_and_passes_run_id_for_older_queued_jobs(self):
        self.wrapper('printf "%s\n" "$2"')
        values = {"VM_NAME": "vm", "AZURE_TARGET_PROJECT": "site"}
        job_id = app.enqueue("operator", "migrate", "azure", "standard", values)
        with app.db() as conn:
            conn.execute("UPDATE jobs SET values_json=? WHERE id=?", (json.dumps(values), job_id))
        self.start_worker()
        row = self.wait_for(job_id, ("completed",))
        run_id = json.loads(row["values_json"])["_migration_run_id"]
        self.assertIn(json.dumps({"migration_new_run_id": run_id}), self.log(job_id))

    def test_a_job_that_cannot_start_fails_and_the_queue_moves_on(self):
        with patch.object(app, "wrapper_path", return_value=self.root / "missing-wrapper"):
            first = self.queue()
            self.start_worker()
            row = self.wait_for(first, app.TERMINAL_JOB_STATUSES)
        self.assertEqual(row["status"], "failed")
        self.assertIn("Job failed before completion", self.log(first))

    def test_corrupt_job_values_fail_without_stalling_the_queue(self):
        self.wrapper("exit 0")
        bad = self.queue()
        with app.db() as conn:
            conn.execute("UPDATE jobs SET values_json='[1, 2]' WHERE id=?", (bad,))
        good = self.queue()
        self.start_worker()
        self.assertEqual(self.wait_for(bad, app.TERMINAL_JOB_STATUSES)["status"], "failed")
        self.assertEqual(self.wait_for(good, app.TERMINAL_JOB_STATUSES)["status"], "completed")

    def test_shutdown_stops_the_job_group_and_marks_it_interrupted(self):
        marker = self.root / "child-survived"
        # The wrapper's own child must die with it: the whole process group
        # is signalled, not just the wrapper.
        self.wrapper(f"(sleep 30; touch '{marker}') & echo started; wait")
        job_id = self.queue()
        thread = self.start_worker()
        self.wait_for(job_id, ("running",))
        deadline = time.monotonic() + 10
        while "started" not in self.log(job_id) and time.monotonic() < deadline:
            time.sleep(0.05)
        app.STOP_EVENT.set()
        app.stop_active_process()
        thread.join(30)
        row = self.job(job_id)
        self.assertEqual(row["status"], "interrupted")
        self.assertIn("controller is shutting down", self.log(job_id))
        self.assertFalse(marker.exists())

    def test_a_job_claimed_during_shutdown_is_not_started(self):
        # The stop flag is checked under the same lock stop_active_process
        # takes, immediately before launch.
        started = self.root / "started"
        self.wrapper(f"touch '{started}'")
        job_id = self.queue()
        real_popen = subprocess.Popen
        def popen_after_stop(*args, **kwargs):
            raise AssertionError("Popen must not run after shutdown began")
        with patch.object(app.subprocess, "Popen", side_effect=popen_after_stop):
            app.ACTIVE_LOCK.acquire()
            try:
                thread = self.start_worker()
                self.wait_for(job_id, ("running",))
                app.STOP_EVENT.set()
            finally:
                app.ACTIVE_LOCK.release()
            thread.join(30)
        self.assertIs(subprocess.Popen, real_popen)
        self.assertEqual(self.job(job_id)["status"], "interrupted")
        self.assertFalse(started.exists())

class CacheTests(IsolatedState):

    def test_vault_names_are_cached_until_the_file_changes(self):
        vault = self.vaults / "aws.yml"
        vault.write_text("encrypted\n")
        result = subprocess.CompletedProcess([], 0, stdout=b"aws_projects:\n  site: {}\n  lab: {}\n")
        with patch.object(app.subprocess, "run", return_value=result) as run:
            self.assertEqual(app.vault_keys("aws.yml", "aws_projects"), ["lab", "site"])
            self.assertEqual(app.vault_keys("aws.yml", "aws_projects"), ["lab", "site"])
            self.assertEqual(run.call_count, 1)
            vault.write_text("encrypted, changed\n")
            app.vault_keys("aws.yml", "aws_projects")
            self.assertEqual(run.call_count, 2)

    def test_vault_decrypt_failure_returns_no_names(self):
        (self.vaults / "aws.yml").write_text("encrypted\n")
        error = subprocess.CalledProcessError(1, "ansible-vault", stderr=b"bad password")
        with patch.object(app.subprocess, "run", side_effect=error):
            self.assertEqual(app.vault_keys("aws.yml", "aws_projects"), [])

    def test_a_slow_vault_does_not_block_another(self):
        for name in ("aws.yml", "gcp.yml"):
            (self.vaults / name).write_text("encrypted\n")
        release = threading.Event()
        def run(command, **kwargs):
            if "aws.yml" in command[2]:
                release.wait(10)
            return subprocess.CompletedProcess(command, 0, stdout=b"gcp_projects:\n  p: {}\n")
        with patch.object(app.subprocess, "run", side_effect=run):
            slow = threading.Thread(target=app.vault_keys, args=("aws.yml", "aws_projects"))
            slow.start()
            try:
                started = time.monotonic()
                self.assertEqual(app.vault_keys("gcp.yml", "gcp_projects"), ["p"])
                self.assertLess(time.monotonic() - started, 5)
            finally:
                release.set()
                slow.join(10)

class FactsQueryTests(unittest.TestCase):

    def setUp(self):
        patcher = patch.dict(facts._CACHE, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_option_like_values_never_reach_the_command(self):
        with patch.object(facts.subprocess, "run") as run:
            self.assertIsNone(facts.query("aws", "-p", "--subnets"))
            self.assertIsNone(facts.query("aws", "site", "--subnet", "--profile=x"))
            self.assertIsNone(facts.query("gcp", "site", "--machine-types", "--zone", "-z"))
        run.assert_not_called()

    def test_success_is_cached_and_failure_is_retried_soon(self):
        clock = [1000.0]
        ok = subprocess.CompletedProcess([], 0, stdout='{"zones": []}')
        with patch.object(facts.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(facts.subprocess, "run") as run:
            run.side_effect = subprocess.TimeoutExpired("facts", 60)
            self.assertIsNone(facts.query("gcp", "site", "--zones"))
            self.assertIsNone(facts.query("gcp", "site", "--zones"))
            self.assertEqual(run.call_count, 1)
            clock[0] += facts._NEGATIVE_TTL + 1
            run.side_effect = None
            run.return_value = ok
            self.assertEqual(facts.query("gcp", "site", "--zones"), {"zones": []})
            self.assertEqual(run.call_count, 2)
            clock[0] += facts._TTL - 1
            facts.query("gcp", "site", "--zones")
            self.assertEqual(run.call_count, 2)

    def test_forget_makes_the_next_lookup_ask_again(self):
        ok = subprocess.CompletedProcess([], 0, stdout='{"addresses": []}')
        with patch.object(facts.subprocess, "run", return_value=ok) as run:
            facts.query("gcp", "site", "--addresses")
            facts.query("gcp", "other", "--addresses")
            facts.query("gcp", "site", "--addresses")
            self.assertEqual(run.call_count, 2)
            facts.forget("gcp", "site")
            facts.query("gcp", "site", "--addresses")
            facts.query("gcp", "other", "--addresses")
            self.assertEqual(run.call_count, 3)

if __name__ == "__main__":
    unittest.main()
