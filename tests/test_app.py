from io import BytesIO
from datetime import datetime, timedelta, timezone
import json
import os
import re
import ssl
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4

import pg8000.dbapi
from PIL import Image

from app import create_app
from postgres_store import PostgresStore, _uuid
from store import FileStore
from werkzeug.security import check_password_hash, generate_password_hash
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = FileStore(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_create_update_export_delete_and_path_validation(self):
        record = {"id": "p1", "name": "Sample provider"}
        self.assertTrue(self.store.create("providers", "p1", record))
        self.assertFalse(self.store.create("providers", "p1", record))
        self.assertEqual(self.store.get("providers", "p1"), record)
        self.assertEqual(self.store.list("providers"), [record])
        self.assertEqual(self.store.export_all("providers"), [record])

        updated = {**record, "name": "Updated provider"}
        self.store.put("providers", "p1", updated)
        self.assertEqual(self.store.list("providers"), [updated])
        self.store.delete("providers", "p1")
        self.assertEqual(self.store.list("providers"), [])
        with self.assertRaises(ValueError):
            self.store.get("../outside", "record")
        with self.assertRaises(ValueError):
            self.store.put_config("../outside.json", {})


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConnection:
    """Stand-in for _Connection that counts opens without a live database."""

    PROVIDER_ROW = {
        "app_data": {},
        "id": "11111111-1111-1111-1111-111111111111",
        "owner_account_id": None,
        "name": "Test Salon",
        "category": "Salon",
        "tagline": "Test",
        "address": "1 Test Street",
        "status": "open",
        "public_email": "",
        "public_phone_e164": "",
        "approval_status": "approved",
        "approval_note": "",
        "approval_updated_at": None,
    }

    def __init__(self, fail_on=None):
        self.raw = type("Raw", (), {"_usock": object()})()
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.fail_on = fail_on
        self.executed = []

    def execute(self, query, params=None):
        self.executed.append(query)
        if self.fail_on and self.fail_on in query:
            raise pg8000.dbapi.InterfaceError("connection is closed")
        if query.strip().upper().startswith("SELECT 1"):
            return _FakeResult([{"?column?": 1}])
        if "FROM provider_services" in query:
            return _FakeResult([])
        if "FROM providers" in query:
            return _FakeResult([dict(self.PROVIDER_ROW)])
        return _FakeResult([])

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True
        self.raw._usock = None


class PostgresStoreTests(unittest.TestCase):
    def test_postgres_backend_is_opt_in_and_legacy_ids_map_stably_to_uuids(self):
        self.assertEqual(_uuid("legacy-provider-5"), _uuid("legacy-provider-5"))
        self.assertNotEqual(_uuid("legacy-provider-5"), _uuid("legacy-provider-6"))
        self.assertEqual(len(_uuid("legacy-provider-5")), 36)
        store = PostgresStore("postgresql://user:password@localhost/smartqueue")
        self.assertEqual(store.dsn, "postgresql://user:password@localhost/smartqueue")
        ssl_context = store._create_ssl_context("require", None)
        self.assertTrue(ssl_context.check_hostname)
        self.assertEqual(ssl_context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(
            PostgresStore(
                "postgresql://user:password@localhost/smartqueue",
                ssl_root_cert="root-ca.pem",
            ).ssl_root_cert
        )
        with self.assertRaises(ValueError):
            store._create_ssl_context("disable", None)
        with self.assertRaises(ValueError):
            PostgresStore("file:///tmp/store")

    def test_postgres_store_reuses_one_connection_across_operations(self):
        store = PostgresStore("postgresql://user:password@localhost/smartqueue")
        opened = []

        def opener():
            connection = _FakeConnection()
            opened.append(connection)
            return connection

        store._open_connection = opener
        self.assertEqual(len(store.list("providers")), 1)
        self.assertEqual(len(store.list("providers")), 1)
        self.assertEqual(
            store.get("providers", "11111111-1111-1111-1111-111111111111")["name"],
            "Test Salon",
        )
        with store.transaction():
            self.assertEqual(len(store.list("providers")), 1)
        self.assertEqual(len(opened), 1)
        self.assertFalse(opened[0].closed)
        self.assertGreaterEqual(opened[0].commits, 3)
        store.close()
        self.assertTrue(opened[0].closed)
        self.assertEqual(len(store.list("providers")), 1)
        self.assertEqual(len(opened), 2)

    def test_postgres_store_replaces_a_closed_connection(self):
        store = PostgresStore("postgresql://user:password@localhost/smartqueue")
        opened = []

        def opener():
            connection = _FakeConnection()
            opened.append(connection)
            return connection

        store._open_connection = opener
        self.assertEqual(len(store.list("providers")), 1)
        opened[0].raw._usock = None
        self.assertEqual(len(store.list("providers")), 1)
        self.assertEqual(len(opened), 2)
        self.assertTrue(opened[0].closed)

    def test_postgres_store_discards_broken_connection_and_probes_after_idle(self):
        store = PostgresStore("postgresql://user:password@localhost/smartqueue")
        opened = []

        def opener():
            connection = _FakeConnection()
            opened.append(connection)
            return connection

        store._open_connection = opener
        self.assertEqual(len(store.list("providers")), 1)
        # Simulate the pooler closing an idle connection: the next
        # operation must probe, replace it, and succeed.
        store._local.persistent_last_used = time.monotonic() - 3600
        opened[0].fail_on = "SELECT 1"
        self.assertEqual(len(store.list("providers")), 1)
        self.assertEqual(len(opened), 2)
        # A failure mid-operation discards the broken connection so the
        # following operation reconnects instead of reusing a dead socket.
        opened[1].fail_on = "FROM providers"
        with self.assertRaises(pg8000.dbapi.InterfaceError):
            store.list("providers")
        self.assertTrue(opened[1].closed)
        self.assertEqual(len(store.list("providers")), 1)
        self.assertEqual(len(opened), 3)

    def test_app_selects_postgres_only_when_database_url_is_configured(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            app = create_app({
                "TESTING": True,
                "DATA_DIR": Path(temp_dir) / "store",
                "SEED_DIR": ROOT / "data" / "seed" / "providers",
                "DATABASE_URL": "postgresql://user:password@localhost/smartqueue",
            })
            self.assertTrue(app.config["POSTGRES_ENABLED"])
            self.assertIsInstance(app.extensions["smartqueue_store"], PostgresStore)

    def test_provider_registration_works_when_postgres_is_enabled(self):
        # Regression: with Postgres enabled, provider IDs are UUID strings.
        # Registration used to crash building the provider record with
        # int(provider_id) on a UUID, so every live provider signup 500'd.
        import contextlib

        with tempfile.TemporaryDirectory() as temp_dir:
            app = create_app({
                "TESTING": True,
                "DATA_DIR": Path(temp_dir) / "store",
                "SEED_DIR": ROOT / "data" / "seed" / "providers",
                "DATABASE_URL": "postgresql://user:password@localhost/smartqueue",
            })
            self.assertTrue(app.config["POSTGRES_ENABLED"])
            store = app.extensions["smartqueue_store"]
            records = {"users": {}, "providers": {}}

            def fake_list(collection):
                return [dict(record) for record in records[collection].values()]

            def fake_create(collection, record_id, record, index_entry):
                if record_id in records[collection]:
                    return False
                records[collection][record_id] = dict(record)
                return True

            def fake_get(collection, record_id):
                record = records[collection].get(str(record_id))
                return dict(record) if record else None

            def fake_delete(collection, record_id):
                records[collection].pop(str(record_id), None)

            store.list = fake_list
            store.create = fake_create
            store.get = fake_get
            store.delete = fake_delete
            store.transaction = lambda: contextlib.nullcontext()

            client = app.test_client()
            page = client.get("/register")
            token = re.search(rb'name="csrf-token" content="([^"]+)"', page.data).group(1).decode()
            client.environ_base["HTTP_X_CSRF_TOKEN"] = token
            response = client.post("/register", data={
                "name": "Jamie Rivera",
                "email": "jamie@example.com",
                "phone": "",
                "password": "correct horse battery",
                "confirm_password": "correct horse battery",
                "role": "provider",
                "business_name": "Jamie's Service",
                "category": "Salon",
                "address": "123 Main Street, Seattle",
                "country": "USA",
                "state": "Washington",
                "city": "Seattle",
                "postal_code": "98008",
                "services": "Cut, Color",
            })
            self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
            self.assertEqual(len(records["providers"]), 1)
            provider = next(iter(records["providers"].values()))
            # The provider ID must stay the UUID string Postgres uses.
            self.assertEqual(_uuid(provider["id"]), provider["id"])
            self.assertEqual(provider["country"], "USA")
            self.assertEqual(provider["state"], "Washington")
            self.assertEqual(provider["city"], "Seattle")
            self.assertEqual(provider["approvalStatus"], "pending")
            user = next(iter(records["users"].values()))
            self.assertEqual(user["providerId"], provider["id"])

    def test_ad_creation_saves_ad_before_its_media_when_postgres_is_enabled(self):
        # Regression: ad_media references advertisements with a foreign key,
        # so creating media before the advertisement row fails on Postgres
        # and the upload silently falls back to ephemeral file storage.
        import contextlib

        with tempfile.TemporaryDirectory() as temp_dir:
            app = create_app({
                "TESTING": True,
                "DATA_DIR": Path(temp_dir) / "store",
                "SEED_DIR": ROOT / "data" / "seed" / "providers",
                "DATABASE_URL": "postgresql://user:password@localhost/smartqueue",
                "ADMIN_PASSWORD": "test-admin-password",
            })
            self.assertTrue(app.config["POSTGRES_ENABLED"])
            store = app.extensions["smartqueue_store"]
            records = {"users": {}, "providers": {}, "advertisements": {}, "ad_media": {}}

            def fake_list(collection):
                return [dict(record) for record in records[collection].values()]

            def fake_create(collection, record_id, record, index_entry):
                if record_id in records[collection]:
                    return False
                records[collection][record_id] = dict(record)
                return True

            def fake_put(collection, record_id, record, index_entry):
                if collection == "ad_media" and record["adId"] not in records["advertisements"]:
                    raise RuntimeError("foreign key violation: ad_media_ad_id_fkey")
                records[collection][record_id] = dict(record)
                return True

            def fake_get(collection, record_id):
                record = records[collection].get(str(record_id))
                return dict(record) if record else None

            def fake_delete(collection, record_id):
                records[collection].pop(str(record_id), None)

            store.list = fake_list
            store.create = fake_create
            store.put = fake_put
            store.get = fake_get
            store.delete = fake_delete
            store.transaction = lambda: contextlib.nullcontext()

            client = app.test_client()
            page = client.get("/admin/login")
            token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
            login = client.post("/admin/login", data={"password": "test-admin-password", "csrf_token": token})
            self.assertEqual(login.status_code, 303, login.get_data(as_text=True))
            with client.session_transaction() as browser_session:
                client.environ_base["HTTP_X_CSRF_TOKEN"] = browser_session["csrf_token"]

            image_buffer = BytesIO()
            Image.new("RGB", (64, 40), color=(200, 90, 40)).save(image_buffer, format="PNG")
            image_buffer.seek(0)
            created = client.post(
                "/api/admin/ads",
                data={
                    "name": "Banner",
                    "contentType": "image",
                    "durationSeconds": "5",
                    "categories": json.dumps(["Salon"]),
                    "placements": json.dumps(["home"]),
                    "active": "true",
                    "media": (image_buffer, "banner.png", "image/png"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
            ad = created.json["ad"]
            self.assertTrue(ad["mediaId"])
            # The media must have landed in the (stub) database, which only
            # accepts it once the advertisement row exists — not in the
            # file-storage fallback under DATA_DIR.
            self.assertEqual(len(records["ad_media"]), 1)
            media_record = next(iter(records["ad_media"].values()))
            self.assertEqual(media_record["adId"], ad["id"])
            self.assertFalse((Path(temp_dir) / "store" / "ad_media").exists())


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app({
            "TESTING": True,
            "DATA_DIR": Path(self.temp_dir.name) / "store",
            "SEED_DIR": ROOT / "data" / "seed" / "providers",
            "ADMIN_PASSWORD": "test-admin-password",
        })
        self.client = self.app.test_client()
        self.store = self.app.extensions["smartqueue_store"]
        response = self.client.get("/register")
        self.csrf_token = re.search(rb'name="csrf-token" content="([^"]+)"', response.data).group(1).decode()
        self.client.environ_base["HTTP_X_CSRF_TOKEN"] = self.csrf_token

    def tearDown(self):
        self.temp_dir.cleanup()

    def create_account(self, role="customer", identifier="jamie@example.com", password="another-long-password"):
        data = {
            "name": "Jamie Rivera",
            "email": identifier if "@" in identifier else "",
            "phone": identifier if identifier.startswith("+") else "",
            "password": password,
            "confirm_password": password,
            "role": role,
        }
        if role == "provider":
            data.update({
                "business_name": "Jamie's Service",
                "category": "Salon",
                "address": "123 Main Street, Seattle",
                "country": "USA",
                "state": "Washington",
                "city": "Seattle",
                "postal_code": "98008",
                "services": "Cut, Color",
            })
        response = self.client.post("/register", data=data)
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        user = next(user for user in self.store.list("users") if user.get("email") == data["email"] or user.get("phone") == data["phone"])
        if role == "provider":
            provider_id = str(user["providerId"])
            provider = self.store.get("providers", provider_id)
            provider["approvalStatus"] = "approved"
            self.store.put("providers", provider_id, provider, provider)
        return user

    def login_account(self, identifier, password="another-long-password"):
        page = self.client.get("/login")
        token = re.search(rb'name="csrf-token" content="([^"]+)"', page.data).group(1).decode()
        response = self.client.post("/login", data={
            "identifier": identifier,
            "password": password,
            "csrf_token": token,
        })
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        with self.client.session_transaction() as browser_session:
            self.client.environ_base["HTTP_X_CSRF_TOKEN"] = browser_session["csrf_token"]
        return response

    def login_admin(self, password="test-admin-password"):
        page = self.client.get("/admin/login")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        response = self.client.post("/admin/login", data={
            "password": password,
            "csrf_token": token,
        })
        expected_status = 303 if password == "test-admin-password" else 401
        self.assertEqual(response.status_code, expected_status, response.get_data(as_text=True))
        if response.status_code == 303:
            with self.client.session_transaction() as browser_session:
                self.client.environ_base["HTTP_X_CSRF_TOKEN"] = browser_session["csrf_token"]
        return response

    def test_seed_and_home_render(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Willow &amp; Sage", response.data)
        self.assertIn(b"Queue snapshots \xc2\xb7 Live", response.data)
        self.assertNotIn(b"Queue snapshots \xc2\xb7 Seattle", response.data)
        self.assertIn(b"Sign up", response.data)
        self.assertIn(b"\xc2\xa9 2026 YouAreNext", response.data)
        self.assertNotIn(b"\xc2\xa9 2025", response.data)
        dictionary = self.client.get("/static/i18n.js")
        self.assertEqual(dictionary.status_code, 200)
        self.assertIn(b"\xc2\xa9 2026 YouAreNext", dictionary.data)
        self.assertNotIn(b"\xc2\xa9 2025", dictionary.data)
        dictionary.close()
        self.assertEqual(len(self.store.list("providers")), 4)

    def test_seo_robots_sitemap_meta_and_card_links(self):
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.status_code, 200)
        self.assertIn(b"Sitemap: https://youarenext.in/sitemap.xml", robots.data)
        self.assertIn(b"Disallow: /api/", robots.data)
        self.assertIn(b"Disallow: /profile", robots.data)
        self.assertIn(b"Disallow: /add-business", robots.data)
        robots.close()
        sitemap = self.client.get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, 200)
        self.assertIn(b"<loc>https://youarenext.in/</loc>", sitemap.data)
        self.assertIn(b"<loc>https://youarenext.in/how-to-use</loc>", sitemap.data)
        # Sample providers stay out of the sitemap.
        self.assertNotIn(b"/providers/", sitemap.data)
        sitemap.close()
        home = self.client.get("/")
        self.assertIn(b'<link rel="canonical" href="https://youarenext.in/" />', home.data)
        self.assertIn(b'property="og:image"', home.data)
        self.assertIn(b'"@type": "Organization"', home.data)
        self.assertIn(b'"@type": "WebSite"', home.data)
        # Provider card names link to the provider's walk-in page.
        provider = self.store.list("providers")[0]
        self.assertIn(f'href="/providers/{provider["id"]}/walk-in"'.encode(), home.data)
        login = self.client.get("/login")
        self.assertIn(b'content="noindex, nofollow"', login.data)
        login.close()

    def test_provider_admin_and_static_pages_render(self):
        self.create_account("provider")
        self.login_account("jamie@example.com")
        provider = self.client.get("/?view=provider")
        admin = self.client.get("/?view=admin")
        script = self.client.get("/static/app.js")
        styles = self.client.get("/static/styles.css")
        self.assertEqual(provider.status_code, 200)
        self.assertIn(b"Here\xe2\x80\x99s how things are moving at Jamie&#39;s Service.", provider.data)
        self.assertIn(b"Start next", provider.data)
        self.assertIn(b"Add walk-in", provider.data)
        self.assertIn(b'id="toggle-presentation"', provider.data)
        self.assertIn(b"Expand display", provider.data)
        self.assertIn(b"Join the queue", provider.data)
        self.assertNotIn(b"dashboard-disclaimer", provider.data)
        self.assertNotIn(b"dashboard-footer-links", provider.data)
        self.assertEqual(admin.status_code, 302)
        self.login_admin()
        admin = self.client.get("/?view=admin")
        self.assertEqual(admin.status_code, 200)
        self.assertIn(b"Provider approvals", admin.data)
        self.assertEqual(script.status_code, 200)
        self.assertEqual(styles.status_code, 200)
        script.close()
        styles.close()

    def test_how_to_use_guide_page(self):
        page = self.client.get("/how-to-use")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"data-guide-tab", page.data)
        self.assertIn(b"For customers", page.data)
        self.assertIn(b"For providers", page.data)
        self.assertIn(b"Register your business", page.data)
        self.assertIn(b"how-diagram", page.data)
        home = self.client.get("/")
        self.assertIn(b'href="/how-to-use"', home.data)
        script = self.client.get("/static/i18n.js")
        self.assertIn("अपना व्यवसाय रजिस्टर करें".encode(), script.data)

    def test_language_picker_assets_are_served(self):
        for path in ("/", "/login", "/register", "/reset-password", "/admin/login"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200, path)
            self.assertIn(b"/static/i18n.js", page.data, path)
        script = self.client.get("/static/i18n.js")
        self.assertEqual(script.status_code, 200)
        body = script.get_data(as_text=True)
        self.assertIn("smartqueue.lang", body)
        self.assertIn("कतार में शामिल हों", body)  # "Join queue" in Hindi
        self.assertIn("language-picker", body)
        script.close()

    def test_theme_picker_assets_are_served(self):
        for path in ("/", "/login", "/register", "/reset-password", "/admin/login"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200, path)
            self.assertIn(b"/static/theme.js", page.data, path)
            self.assertIn(b"smartqueue.theme", page.data, path)
        script = self.client.get("/static/theme.js")
        self.assertEqual(script.status_code, 200)
        body = script.get_data(as_text=True)
        self.assertIn("smartqueue.theme", body)
        for theme_id in ("aurora", "sunset", "ocean", "ultraviolet", "citrus", "cosmic"):
            self.assertIn(theme_id, body)
        # Theme labels are English-only and shielded from the Hindi translator.
        for hindi_label in ("क्लासिक", "ब्रांड", "गेंदा", "सिंदूर", "रानी गुलाबी", "मोर पंख"):
            self.assertNotIn(hindi_label, body)
        self.assertIn("data-no-i18n", body)
        self.assertIn("LEGACY_THEMES", body)
        script.close()
        styles = self.client.get("/static/styles.css")
        css = styles.get_data(as_text=True)
        for theme_id in ("sunset", "ocean", "ultraviolet", "citrus", "cosmic"):
            self.assertIn(f'[data-theme="{theme_id}"]', css)
        self.assertIn("--page-bg", css)
        self.assertIn("--accent-gradient: linear-gradient", css)
        self.assertIn("--hero-gradient: linear-gradient", css)
        self.assertIn("background: var(--accent-gradient)", css)
        styles.close()

    def test_logo_assets_are_served_and_used_in_header(self):
        home = self.client.get("/")
        self.assertIn(b"/branding/logo.png?v=3", home.data)
        self.assertIn(b"/branding/favicon.png?v=3", home.data)
        self.assertNotIn(b"brand-mark", home.data)
        for asset in ("logo.png", "logo-icon.png", "favicon.png"):
            response = self.client.get(f"/branding/{asset}")
            self.assertEqual(response.status_code, 200, asset)
            self.assertEqual(response.mimetype, "image/png", asset)
            self.assertTrue(response.data.startswith(b"\x89PNG"), asset)
            response.close()

    def test_new_provider_hidden_from_discovery_but_queue_works_before_approval(self):
        registration = self.client.post("/register", data={
            "name": "Pending Provider Owner",
            "email": "pending-owner@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "Pending Sample Service",
            "category": "Healthcare",
            "address": "Mumbai, India",
            "country": "India",
            "state": "Maharashtra",
            "city": "Mumbai",
            "postal_code": "400001",
            "services": "Consultation",
        })
        self.assertEqual(registration.status_code, 303)
        owner = next(user for user in self.store.list("users") if user.get("email") == "pending-owner@example.com")
        provider_id = str(owner["providerId"])
        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["approvalStatus"], "pending")

        # Approval gates discovery only: hidden from home and the public
        # list until approved...
        listing = self.client.get("/")
        public_api = self.client.get("/api/providers")
        self.assertNotIn(b"Pending Sample Service", listing.data)
        self.assertNotIn(
            provider_id,
            [str(provider["id"]) for provider in json.loads(public_api.data)],
        )
        # ...but the QR code, join page, and queue work from minute one.
        self.assertEqual(self.client.get(f"/providers/{provider_id}/qr.svg").status_code, 200)
        self.assertEqual(self.client.get(f"/providers/{provider_id}/walk-in").status_code, 200)

        self.create_account("customer", "approval-customer@example.com")
        self.login_account("approval-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))

        self.client.post("/logout")
        self.assertEqual(self.client.get("/?view=admin").status_code, 302)
        admin_login_page = self.client.get("/admin/login")
        admin_csrf = re.search(rb'name="csrf_token" value="([^"]+)"', admin_login_page.data).group(1).decode()
        self.client.environ_base["HTTP_X_CSRF_TOKEN"] = admin_csrf
        self.assertEqual(
            self.client.patch(f"/api/admin/providers/{provider_id}/approval", json={"action": "approve"}).status_code,
            403,
        )
        self.login_admin(password="incorrect-admin-password")

    def test_pending_provider_dashboard_qr_walkin_and_readiness(self):
        provider_user = self.create_account("provider", "instant-owner@example.com")
        provider_id = str(provider_user["providerId"])
        # create_account approves the listing; put it back to pending.
        provider = self.store.get("providers", provider_id)
        provider["approvalStatus"] = "pending"
        self.store.put("providers", provider_id, provider, provider)

        self.login_account("instant-owner@example.com")
        dashboard = self.client.get("/?view=provider")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Your queue is live", dashboard.data)
        self.assertIn(b"provider-qr-code", dashboard.data)
        self.assertIn(b'id="walk-in-form"', dashboard.data)
        self.assertIn(b"ready</h2>", dashboard.data)
        self.assertIn(b"Add a photo of your shop", dashboard.data)

        added = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={})
        self.assertEqual(added.status_code, 201, added.get_data(as_text=True))
        started = self.client.post(f"/api/providers/{provider_id}/call-next")
        self.assertEqual(started.status_code, 200, started.get_data(as_text=True))

    def test_rejected_provider_cannot_operate_queue(self):
        provider_user = self.create_account("provider", "rejected-owner@example.com")
        provider_id = str(provider_user["providerId"])
        provider = self.store.get("providers", provider_id)
        provider["approvalStatus"] = "rejected"
        provider["status"] = "Paused"
        self.store.put("providers", provider_id, provider, provider)

        self.assertEqual(self.client.get(f"/providers/{provider_id}/qr.svg").status_code, 403)
        self.assertEqual(self.client.get(f"/providers/{provider_id}/walk-in").status_code, 403)
        self.login_account("rejected-owner@example.com")
        added = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={})
        self.assertEqual(added.status_code, 403)
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b"QR code is paused", dashboard.data)

    def test_provider_registration_without_address_or_postal_code(self):
        registration = self.client.post("/register", data={
            "name": "Minimal Provider",
            "email": "minimal-owner@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "Minimal Cuts",
            "category": "Salon",
            "address": "",
            "country": "India",
            "state": "Bihar",
            "city": "Bettiah",
            "postal_code": "",
            "services": "",
        })
        self.assertEqual(registration.status_code, 303, registration.get_data(as_text=True))
        owner = next(user for user in self.store.list("users") if user.get("email") == "minimal-owner@example.com")
        provider = self.store.get("providers", str(owner["providerId"]))
        self.assertEqual(provider["address"], "")
        self.assertEqual(provider["approvalStatus"], "pending")

    def test_your_week_card_counts_views_joins_served_and_milestones(self):
        provider_user = self.create_account("provider", "week-owner@example.com")
        provider_id = str(provider_user["providerId"])

        # Two join-page views (QR scans) from a fresh visitor.
        visitor = self.app.test_client()
        self.assertEqual(visitor.get(f"/providers/{provider_id}/walk-in").status_code, 200)
        self.assertEqual(visitor.get(f"/providers/{provider_id}/walk-in").status_code, 200)
        provider = self.store.get("providers", provider_id)
        self.assertEqual(sum(provider["joinPageViews"].values()), 2)

        # One QR join, served and completed by the provider.
        joined = self.public_join(visitor, provider_id, {"name": "Week Guest"})
        self.assertEqual(joined.status_code, 303)
        self.login_account("week-owner@example.com")
        self.assertEqual(
            self.client.post(f"/api/providers/{provider_id}/call-next").status_code, 200
        )
        queue_id = self.store.list("queues")[0]["id"]
        completed = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_id}",
            json={"action": "complete"},
        )
        self.assertEqual(completed.status_code, 200)

        dashboard = self.client.get("/?view=provider")
        self.assertIn(b"YOUR WEEK", dashboard.data)
        self.assertIn(b"customers served", dashboard.data)
        self.assertIn(b"join-page views", dashboard.data)
        self.assertIn(b"joined by QR", dashboard.data)
        self.assertIn(b"First customer served", dashboard.data)
        self.assertIn(b"Next milestone: 10 customers served", dashboard.data)
        self.assertIn(b"Share on WhatsApp", dashboard.data)

    def test_late_customer_moves_to_end_and_provider_upgrade_needs_reason(self):
        provider_user = self.create_account("provider", "reorder-owner@example.com")
        provider_id = str(provider_user["providerId"])
        provider = self.store.get("providers", provider_id)
        provider["serviceDuration"] = 10
        self.store.put("providers", provider_id, provider, provider)

        entries = {}
        for name in ("Late Guest", "Second Guest", "Third Guest"):
            visitor = self.app.test_client()
            joined = self.public_join(visitor, provider_id, {"name": name})
            self.assertEqual(joined.status_code, 303)
            entries[name] = next(
                entry for entry in self.store.list("queues")
                if entry["customerName"] == name
            )
        late = entries["Late Guest"]
        # QR joiners are not checked in until the provider marks them.
        self.assertNotIn("arrivedAt", late)

        # Predicted turn 30 minutes ago with a 10-minute service: late by
        # more than 2x service time, at the front, not arrived.
        late["predictedTurnAt"] = (
            datetime.now(timezone.utc) - timedelta(minutes=30)
        ).isoformat()
        self.store.put("queues", late["id"], late, late)

        self.login_account("reorder-owner@example.com")
        queues = self.client.get(f"/api/providers/{provider_id}/queues").json["queues"]
        self.assertEqual(
            [entry["customerName"] for entry in queues],
            ["Second Guest", "Third Guest", "Late Guest"],
        )
        demoted = queues[-1]
        self.assertTrue(demoted["movedToEnd"])
        self.assertEqual(demoted["lateDemotions"], 1)
        self.assertEqual(demoted["orderHistory"][-1]["type"], "late_demotion")
        self.assertEqual(demoted["orderHistory"][-1]["from"], 1)
        self.assertEqual(demoted["orderHistory"][-1]["to"], 3)

        # The customer shows up: provider marks arrived, then upgrades
        # them back to next with a justification.
        arrived = self.client.post(
            f"/api/providers/{provider_id}/queues/{late['id']}/arrived",
            json={"arrived": True},
        )
        self.assertEqual(arrived.status_code, 200)
        no_reason = self.client.post(
            f"/api/providers/{provider_id}/queues/{late['id']}/move",
            json={"target": "next"},
        )
        self.assertEqual(no_reason.status_code, 400)
        other_no_note = self.client.post(
            f"/api/providers/{provider_id}/queues/{late['id']}/move",
            json={"target": "next", "reason": "Other"},
        )
        self.assertEqual(other_no_note.status_code, 400)
        moved = self.client.post(
            f"/api/providers/{provider_id}/queues/{late['id']}/move",
            json={
                "target": "next",
                "reason": "Customer arrived — genuine delay",
            },
        )
        self.assertEqual(moved.status_code, 200, moved.get_data(as_text=True))
        self.assertEqual(moved.json["fromPosition"], 3)
        self.assertEqual(moved.json["toPosition"], 1)
        queues = self.client.get(f"/api/providers/{provider_id}/queues").json["queues"]
        self.assertEqual(
            [entry["customerName"] for entry in queues],
            ["Late Guest", "Second Guest", "Third Guest"],
        )
        self.assertTrue(queues[0]["arrived"])
        self.assertFalse(queues[0]["movedToEnd"])

        # The audit trail is in Reports with the justification.
        report = self.client.get(
            f"/api/providers/{provider_id}/reports?period=all"
        ).json["report"]
        change_types = [change["type"] for change in report["queueChanges"]]
        self.assertIn("late_demotion", change_types)
        self.assertIn("arrived", change_types)
        upgrade = next(
            change for change in report["queueChanges"]
            if change["type"] == "upgrade"
        )
        self.assertEqual(upgrade["reason"], "Customer arrived — genuine delay")
        self.assertEqual((upgrade["from"], upgrade["to"]), (3, 1))

        # Arrived customers are never demoted, even when very late.
        late = self.store.get("queues", late["id"])
        late["predictedTurnAt"] = (
            datetime.now(timezone.utc) - timedelta(hours=2)
        ).isoformat()
        self.store.put("queues", late["id"], late, late)
        queues = self.client.get(f"/api/providers/{provider_id}/queues").json["queues"]
        self.assertEqual(queues[0]["customerName"], "Late Guest")

        # After two demotions the system stops and leaves it to the shop.
        late = self.store.get("queues", late["id"])
        late.pop("arrivedAt", None)
        late["lateDemotions"] = 2
        self.store.put("queues", late["id"], late, late)
        queues = self.client.get(f"/api/providers/{provider_id}/queues").json["queues"]
        self.assertEqual(queues[0]["customerName"], "Late Guest")
        self.assertFalse(queues[0]["movedToEnd"])

        # Provider-added walk-ins are checked in by definition.
        walk_in = self.client.post(
            f"/api/providers/{provider_id}/walk-ins",
            json={"name": "Counter Guest"},
        )
        self.assertEqual(walk_in.status_code, 201, walk_in.get_data(as_text=True))
        counter = next(
            entry for entry in self.store.list("queues")
            if entry["customerName"] == "Counter Guest"
        )
        self.assertIn("arrivedAt", counter)

    def test_undo_pack_arrived_move_unserve_and_restore_completed(self):
        provider_user = self.create_account("provider", "undo-owner@example.com")
        provider_id = str(provider_user["providerId"])
        entries = {}
        for name in ("First Guest", "Second Guest", "Third Guest"):
            visitor = self.app.test_client()
            self.assertEqual(
                self.public_join(visitor, provider_id, {"name": name}).status_code, 303
            )
            entries[name] = next(
                entry for entry in self.store.list("queues")
                if entry["customerName"] == name
            )
        self.login_account("undo-owner@example.com")

        def names():
            queues = self.client.get(
                f"/api/providers/{provider_id}/queues"
            ).json["queues"]
            return [entry["customerName"] for entry in queues], queues

        # Mark arrived by mistake, then undo it.
        first_id = entries["First Guest"]["id"]
        self.client.post(
            f"/api/providers/{provider_id}/queues/{first_id}/arrived",
            json={"arrived": True},
        )
        _, queues = names()
        self.assertTrue(queues[0]["arrived"])
        self.client.post(
            f"/api/providers/{provider_id}/queues/{first_id}/arrived",
            json={"arrived": False},
        )
        _, queues = names()
        self.assertFalse(queues[0]["arrived"])

        # Move Third to next, then undo: original order restored.
        third_id = entries["Third Guest"]["id"]
        moved = self.client.post(
            f"/api/providers/{provider_id}/queues/{third_id}/move",
            json={"target": "next", "reason": "Regular customer"},
        )
        self.assertEqual(moved.status_code, 200)
        order, queues = names()
        self.assertEqual(order, ["Third Guest", "First Guest", "Second Guest"])
        self.assertTrue(queues[0]["canUndoMove"])
        undone = self.client.post(
            f"/api/providers/{provider_id}/queues/{third_id}/undo-move"
        )
        self.assertEqual(undone.status_code, 200)
        order, queues = names()
        self.assertEqual(order, ["First Guest", "Second Guest", "Third Guest"])
        self.assertFalse(queues[2]["canUndoMove"])
        # Nothing left to undo.
        self.assertEqual(
            self.client.post(
                f"/api/providers/{provider_id}/queues/{third_id}/undo-move"
            ).status_code,
            409,
        )

        # Move down with a reason works too.
        moved_down = self.client.post(
            f"/api/providers/{provider_id}/queues/{first_id}/move",
            json={"target": "end", "reason": "Our mistake"},
        )
        self.assertEqual(moved_down.status_code, 200)
        order, _ = names()
        self.assertEqual(order, ["Second Guest", "Third Guest", "First Guest"])
        self.client.post(f"/api/providers/{provider_id}/queues/{first_id}/undo-move")
        order, _ = names()
        self.assertEqual(order, ["First Guest", "Second Guest", "Third Guest"])

        # Start service by mistake, send back to waiting (front).
        self.assertEqual(
            self.client.post(f"/api/providers/{provider_id}/call-next").status_code, 200
        )
        back = self.client.patch(
            f"/api/providers/{provider_id}/queues/{first_id}",
            json={"action": "unserve"},
        )
        self.assertEqual(back.status_code, 200)
        order, queues = names()
        self.assertEqual(order, ["First Guest", "Second Guest", "Third Guest"])
        self.assertEqual(queues[0]["status"], "waiting")

        # Complete by mistake, restore from completed to end of queue.
        self.client.post(f"/api/providers/{provider_id}/call-next")
        self.client.patch(
            f"/api/providers/{provider_id}/queues/{first_id}",
            json={"action": "complete"},
        )
        order, _ = names()
        self.assertEqual(order, ["Second Guest", "Third Guest"])
        restored = self.client.patch(
            f"/api/providers/{provider_id}/queues/{first_id}",
            json={"action": "restore"},
        )
        self.assertEqual(restored.status_code, 200, restored.get_data(as_text=True))
        order, queues = names()
        self.assertEqual(order, ["Second Guest", "Third Guest", "First Guest"])
        self.assertTrue(queues[-1]["arrived"])

        # Every undo is in the audit trail.
        report = self.client.get(
            f"/api/providers/{provider_id}/reports?period=all"
        ).json["report"]
        change_types = [change["type"] for change in report["queueChanges"]]
        for expected in (
            "arrival_removed", "undo_move", "move_down",
            "back_to_waiting", "restored_from_completed",
        ):
            self.assertIn(expected, change_types)

    def test_seo_landing_pages_sitemap_and_home_content(self):
        for path, needle in [
            ("/queue-for-salons", b"Salon Queue Management"),
            ("/queue-for-clinics", b"Clinic Queue Management"),
            ("/queue-for-shops", b"Business Queue Management"),
        ]:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn(needle, response.data)
            self.assertIn(b"FAQPage", response.data)
            self.assertIn(b"SoftwareApplication", response.data)
            response.close()
        hindi = self.client.get("/hi/queue-management")
        self.assertEqual(hindi.status_code, 200)
        self.assertIn('lang="hi"'.encode(), hindi.data)
        self.assertIn("कतार".encode(), hindi.data)
        hindi.close()
        sitemap = self.client.get("/sitemap.xml")
        for path in [b"/queue-for-salons", b"/queue-for-clinics",
                     b"/queue-for-shops", b"/hi/queue-management"]:
            self.assertIn(path, sitemap.data)
        sitemap.close()
        robots = self.client.get("/robots.txt")
        self.assertNotIn(b"Disallow: /queue-for", robots.data)
        robots.close()
        home = self.client.get("/")
        self.assertIn(b"Smart Queue Management for Salons", home.data)
        self.assertIn(b"What is a smart queue?", home.data)
        self.assertIn(b"/queue-for-salons", home.data)
        home.close()

    def test_static_assets_are_cache_busted(self):
        home = self.client.get("/")
        self.assertIn(b"styles.css?v=", home.data)
        self.assertIn(b"app.js?v=", home.data)
        home.close()

    def test_profile_page_updates_name_contact_and_address(self):
        # Signed out: profile sends you to login.
        visitor = self.app.test_client()
        self.assertEqual(visitor.get("/profile").status_code, 302)

        user = self.create_account("customer", "profile-user@example.com")
        self.create_account("customer", "profile-other@example.com")
        self.login_account("profile-user@example.com")

        page = self.client.get("/profile")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"YOUR PROFILE", page.data)
        self.assertIn(b"Jamie Rivera", page.data)
        # Header chip links to the profile.
        home = self.client.get("/")
        self.assertIn(b'href="/profile"', home.data)

        form_page = self.client.get("/profile")
        token = re.search(
            r'name="csrf_token" value="([^"]+)"',
            form_page.get_data(as_text=True),
        ).group(1)
        saved = self.client.post("/profile", data={
            "csrf_token": token,
            "name": "Jamie R. Updated",
            "email": "jamie.updated@example.com",
            "phone": "+91 98765 43210",
            "address": "12 Station Road",
            "city": "Bettiah",
            "state": "Bihar",
            "postal_code": "845438",
        })
        self.assertEqual(saved.status_code, 303, saved.get_data(as_text=True))
        updated = self.store.get("users", user["id"])
        self.assertEqual(updated["name"], "Jamie R. Updated")
        self.assertEqual(updated["email"], "jamie.updated@example.com")
        self.assertEqual(updated["phone"], "+919876543210")
        self.assertEqual(updated["address"], "12 Station Road")
        self.assertEqual(updated["city"], "Bettiah")
        self.assertEqual(updated["postalCode"], "845438")

        # Someone else's email is rejected; bad PIN too.
        clash = self.client.post("/profile", data={
            "csrf_token": token,
            "name": "Jamie R. Updated",
            "email": "profile-other@example.com",
            "phone": "",
            "address": "",
            "city": "",
            "state": "",
            "postal_code": "123",
        })
        self.assertEqual(clash.status_code, 400)
        self.assertIn(b"valid PIN", clash.data)

        # New email works for login.
        self.login_account("jamie.updated@example.com")

    def test_admin_can_approve_reject_and_provider_can_request_rereview(self):
        provider_owner = self.create_account(
            "provider",
            "review-owner@example.com",
        )
        provider_id = str(provider_owner["providerId"])
        provider = self.store.get("providers", provider_id)
        provider["approvalStatus"] = "pending"
        self.store.put("providers", provider_id, provider, provider)

        self.assertEqual(self.client.get("/?view=admin").status_code, 302)
        login_page = self.client.get("/admin/login")
        self.assertEqual(login_page.status_code, 200)
        bad_login_token = re.search(rb'name="csrf_token" value="([^"]+)"', login_page.data).group(1).decode()
        self.client.environ_base["HTTP_X_CSRF_TOKEN"] = bad_login_token
        self.assertEqual(self.client.patch(
            f"/api/admin/providers/{provider_id}/approval",
            json={"action": "approve"},
        ).status_code, 403)
        self.assertIn(b"Administrator password", login_page.data)
        bad_login = self.client.post("/admin/login", data={
            "password": "wrong-admin-password",
            "csrf_token": bad_login_token,
        })
        self.assertEqual(bad_login.status_code, 401)

        self.login_admin()
        dashboard = self.client.get("/?view=admin")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Jamie&#39;s Service", dashboard.data)
        approved = self.client.patch(
            f"/api/admin/providers/{provider_id}/approval",
            json={"action": "approve", "note": "Business details reviewed."},
        )
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.json["provider"]["approvalStatus"], "approved")
        self.assertEqual(self.store.list("provider_reviews")[-1]["decision"], "approved")
        self.assertIn(
            provider_id,
            [str(provider["id"]) for provider in self.client.get("/api/providers").json],
        )

        rejected = self.client.patch(
            f"/api/admin/providers/{provider_id}/approval",
            json={"action": "reject", "note": "Please verify your business address."},
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.json["provider"]["approvalStatus"], "rejected")
        self.assertEqual(rejected.json["provider"]["status"], "Paused")
        self.assertNotIn(
            provider_id,
            [str(provider["id"]) for provider in self.client.get("/api/providers").json],
        )

        owner_client = self.app.test_client()
        owner_login_page = owner_client.get("/login")
        owner_csrf = re.search(rb'name="csrf_token" value="([^"]+)"', owner_login_page.data).group(1).decode()
        owner_client.post("/login", data={
            "identifier": "review-owner@example.com",
            "password": "another-long-password",
            "csrf_token": owner_csrf,
        })
        with owner_client.session_transaction() as browser_session:
            owner_client.environ_base["HTTP_X_CSRF_TOKEN"] = browser_session["csrf_token"]
        provider_dashboard = owner_client.get("/?view=provider")
        self.assertIn(b"Please verify your business address.", provider_dashboard.data)
        resubmitted = owner_client.post(f"/api/providers/{provider_id}/request-review")
        self.assertEqual(resubmitted.status_code, 200)
        self.assertEqual(resubmitted.json["provider"]["approvalStatus"], "pending")
        self.assertNotIn(
            provider_id,
            [str(provider["id"]) for provider in owner_client.get("/api/providers").json],
        )

    def test_provider_qr_and_live_queue_are_owner_scoped(self):
        owner = self.create_account("provider", "owner@example.com")
        other_owner = self.create_account("provider", "other-owner@example.com")
        self.login_account("owner@example.com")

        qr = self.client.get(f"/providers/{owner['providerId']}/qr.svg")
        self.assertEqual(qr.status_code, 200)
        self.assertEqual(qr.mimetype, "image/svg+xml")
        self.assertIn(b"<svg", qr.data)
        self.assertEqual(
            self.client.get(f"/api/providers/{owner['providerId']}/queues").json,
            {"queues": []},
        )

        self.login_account("other-owner@example.com")
        self.assertEqual(self.client.get(f"/api/providers/{owner['providerId']}/queues").status_code, 403)

    def test_public_walk_in_form_and_qr_join_without_account(self):
        provider_user = self.create_account("provider", "public-walkin-owner@example.com")
        provider_id = str(provider_user["providerId"])
        public_client = self.app.test_client()

        qr = public_client.get(f"/providers/{provider_id}/qr.svg")
        form = public_client.get(f"/providers/{provider_id}/walk-in")
        self.assertEqual(qr.status_code, 200)
        self.assertEqual(qr.mimetype, "image/svg+xml")
        self.assertEqual(form.status_code, 200)
        self.assertIn(b"No sign-up needed", form.data)
        self.assertIn(b"Your name", form.data)
        token = re.search(rb'name="csrf_token" value="([^"]+)"', form.data).group(1).decode()

        submitted = public_client.post(f"/providers/{provider_id}/walk-in", data={
            "csrf_token": token,
            "name": "Public Walk-in",
            "phone": "+1 206 555 0145",
            "service": "Cut",
        })
        self.assertEqual(submitted.status_code, 303)
        self.assertIn("/queue/", submitted.headers["Location"])
        confirmation = public_client.get(submitted.headers["Location"])
        self.assertIn(b"YOU\xe2\x80\x99RE ON THE LIST", confirmation.data)
        self.assertIn(b"queue-token", confirmation.data)
        queue = self.store.list("queues")[0]
        self.assertEqual(queue["customerId"], None)
        self.assertEqual(queue["phone"], "+12065550145")
        self.assertEqual(queue["source"], "qr")
        self.assertEqual(queue["tokenNumber"], 1)
        self.assertTrue(queue["publicToken"])
        self.assertEqual(public_client.get("/api/providers").status_code, 200)
        self.assertNotIn(b"+12065550145", public_client.get("/api/providers").data)
        self.assertEqual(public_client.get(f"/api/providers/{provider_id}/queues").status_code, 401)

    def test_customer_join_queue_with_service_selection_and_default(self):
        provider_user = self.create_account("provider", "services-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.create_account("customer", "services-customer@example.com")
        self.login_account("services-customer@example.com")

        joined = self.client.post("/api/queues", json={
            "providerId": provider_id,
            "services": ["Color", "Cut"],
        })
        self.assertEqual(joined.status_code, 201)
        self.assertEqual(joined.json["queue"]["service"], "Color, Cut")

        self.assertEqual(self.client.delete(f"/api/queues/{joined.json['queue']['id']}").status_code, 200)
        rejoined = self.client.post("/api/queues", json={"providerId": provider_id, "services": []})
        self.assertEqual(rejoined.status_code, 201)
        self.assertEqual(rejoined.json["queue"]["service"], "Cut")

        self.assertEqual(self.client.delete(f"/api/queues/{rejoined.json['queue']['id']}").status_code, 200)
        filtered = self.client.post("/api/queues", json={
            "providerId": provider_id,
            "services": ["Not offered", "Color"],
        })
        self.assertEqual(filtered.status_code, 201)
        self.assertEqual(filtered.json["queue"]["service"], "Color")

    def test_customer_can_join_multiple_queues_and_leave_one(self):
        self.create_account()
        self.login_account("jamie@example.com")
        first = self.client.post("/api/queues", json={"providerId": 1, "services": ["Haircut"]})
        second = self.client.post("/api/queues", json={"providerId": 3})
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(self.store.get("providers", "1")["people"], 1)
        self.assertEqual(self.store.get("providers", "3")["people"], 1)

        current = self.client.get("/api/queues/current")
        self.assertEqual(len(current.json["queues"]), 2)

        landing = self.client.get("/")
        self.assertEqual(landing.data.count(b"Leave queue"), 2)
        self.assertIn(b"Willow &amp; Sage", landing.data)
        self.assertIn(b"Little Bird Coffee", landing.data)
        self.assertIn(b"Haircut", landing.data)

        left = self.client.delete(f"/api/queues/{first.json['queue']['id']}")
        self.assertEqual(left.status_code, 200)
        self.assertIsNone(self.store.get("queues", first.json["queue"]["id"]))
        self.assertIsNotNone(self.store.get("queues", second.json["queue"]["id"]))
        current = self.client.get("/api/queues/current")
        self.assertEqual(
            [item["providerId"] for item in current.json["queues"]],
            [second.json["queue"]["providerId"]],
        )

    def test_queue_events_and_errors_are_logged(self):
        self.create_account()
        self.login_account("jamie@example.com")
        with self.assertLogs("smartqueue", level="INFO") as captured:
            joined = self.client.post("/api/queues", json={"providerId": 1, "services": ["Haircut"]})
            self.assertEqual(joined.status_code, 201)
            left = self.client.delete(f"/api/queues/{joined.json['queue']['id']}")
            self.assertEqual(left.status_code, 200)
            rejected = self.client.post("/api/queues", json={"providerId": 999})
            self.assertEqual(rejected.status_code, 404)
        messages = [record.getMessage() for record in captured.records]
        self.assertTrue(any(message.startswith("queue.join") for message in messages))
        self.assertTrue(any(message.startswith("queue.leave") for message in messages))
        self.assertTrue(any(message.startswith("api error status=404") for message in messages))

    def test_log_file_is_written_next_to_data_dir(self):
        log_path = Path(self.temp_dir.name) / "logs" / "smartqueue.log"
        self.assertTrue(log_path.exists())
        contents = log_path.read_text(encoding="utf-8")
        self.assertIn("SmartQueue app created: store=json-file", contents)

    def test_header_shows_signed_in_user_and_admin_link(self):
        signed_out = self.client.get("/")
        self.assertNotIn(b"signed-in-chip", signed_out.data)
        self.assertIn(b">Admin<", signed_out.data)
        self.assertNotIn(b"avatar-button", signed_out.data)

        self.create_account()
        self.login_account("jamie@example.com")
        landing = self.client.get("/")
        self.assertIn(b"signed-in-chip", landing.data)
        self.assertIn(b"Jamie Rivera", landing.data)
        self.assertIn(b">JR<", landing.data)
        self.assertIn(b">Admin<", landing.data)
        self.assertNotIn(b"avatar-button", landing.data)

    def test_header_chip_survives_a_missing_user_name(self):
        user = self.create_account()
        record = self.store.get("users", user["id"])
        record["name"] = ""
        index_entry = {key: value for key, value in record.items() if key != "passwordHash"}
        self.store.put("users", user["id"], record, index_entry)
        self.login_account("jamie@example.com")
        landing = self.client.get("/")
        self.assertEqual(landing.status_code, 200)
        self.assertIn(b"signed-in-chip", landing.data)
        self.assertIn(b"Guest", landing.data)

    def test_mobile_layout_rules_are_in_place(self):
        styles = self.client.get("/static/styles.css").get_data(as_text=True)
        self.assertIn(".header-inner { width: calc(100% - 24px); flex-wrap: wrap;", styles)
        self.assertIn(".header-actions { flex-basis: 100%; flex-wrap: wrap;", styles)
        self.assertIn(".theme-picker, .language-picker { font-size: 11px;", styles)
        self.assertIn(".customer-cell small { font-size: 9.5px; }", styles)
        # Compact one-row mobile header: pickers move into the hamburger
        # dropdown (theme.js relocates them), actions stay on the logo row.
        self.assertIn(".site-header:has(.menu-toggle) .header-actions", styles)
        self.assertIn(".main-nav .header-pickers", styles)
        theme_js = self.client.get("/static/theme.js").get_data(as_text=True)
        self.assertIn("placePickers", theme_js)
        self.assertIn("nav.append(pickers)", theme_js)

    def test_tagline_hero_card_and_info_pages(self):
        home = self.client.get("/")
        self.assertIn(b"Smart Queue Management for Salons", home.data)
        self.assertIn(b"<em>Without the wait.</em>", home.data)
        self.assertNotIn(b"Your time, better spent.", home.data)
        self.assertNotIn(b"YOUR SPOT IS SAVED", home.data)
        self.assertIn(b"how-diagram", home.data)
        self.assertIn(b"Scan or tap", home.data)
        self.assertIn(b'href="/contact"', home.data)
        self.assertIn(b'href="/privacy-terms"', home.data)

        contact = self.client.get("/contact")
        self.assertEqual(contact.status_code, 200)
        self.assertIn(b"info@youarenext.in", contact.data)
        self.assertIn(b"Ward No 37", contact.data)
        self.assertIn(b"Bettiah, Pin - 845438", contact.data)

        legal = self.client.get("/privacy-terms")
        self.assertEqual(legal.status_code, 200)
        self.assertIn(b"Privacy Policy", legal.data)
        self.assertIn(b"Terms of Service", legal.data)
        self.assertIn(b"Digital Personal Data Protection Act, 2023", legal.data)

    def test_current_queues_skips_entries_whose_provider_is_gone(self):
        self.create_account()
        self.login_account("jamie@example.com")
        joined = self.client.post("/api/queues", json={"providerId": 1})
        self.assertEqual(joined.status_code, 201)
        self.store.delete("providers", "1")
        current = self.client.get("/api/queues/current")
        self.assertEqual(current.status_code, 200)
        self.assertEqual(current.json["queues"], [])

    def test_join_conflict_is_logged_with_a_clear_message(self):
        self.create_account()
        self.login_account("jamie@example.com")
        original_create = self.store.create

        def failing_create(collection, *args, **kwargs):
            if collection == "queues":
                return False
            return original_create(collection, *args, **kwargs)

        self.store.create = failing_create
        try:
            with self.assertLogs("smartqueue", level="WARNING") as captured:
                response = self.client.post("/api/queues", json={"providerId": 1})
        finally:
            self.store.create = original_create
        self.assertEqual(response.status_code, 409)
        self.assertIn("couldn't add you", response.json["error"])
        messages = [record.getMessage() for record in captured.records]
        self.assertTrue(any(message.startswith("queue.join_conflict") for message in messages))

    def test_provider_dashboard_shows_booked_services_and_view_options(self):
        provider_user = self.create_account("provider", "view-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.create_account("customer", "view-customer@example.com")
        self.login_account("view-customer@example.com")
        joined = self.client.post("/api/queues", json={
            "providerId": provider_id,
            "services": ["Color", "Cut"],
        })
        self.assertEqual(joined.status_code, 201)

        self.login_account("view-owner@example.com")
        queues = self.client.get(f"/api/providers/{provider_id}/queues")
        self.assertEqual(queues.json["queues"][0]["customerService"], "Color, Cut")
        dashboard = self.client.get("/?view=provider")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"heading-service", dashboard.data)
        self.assertIn(b'class="service-pill"', dashboard.data)
        self.assertIn(b"queue-service-filter", dashboard.data)
        self.assertIn(b"data-view-toggle", dashboard.data)

    def test_public_walk_in_multiple_services_and_default(self):
        provider_user = self.create_account("provider", "multi-walkin-owner@example.com")
        provider_id = str(provider_user["providerId"])
        public_client = self.app.test_client()

        form = public_client.get(f"/providers/{provider_id}/walk-in")
        self.assertIn(b'name="services"', form.data)
        token = re.search(rb'name="csrf_token" value="([^"]+)"', form.data).group(1).decode()
        submitted = public_client.post(f"/providers/{provider_id}/walk-in", data={
            "csrf_token": token,
            "name": "Multi Service",
            "phone": "+1 206 555 0146",
            "services": ["Cut", "Color"],
        })
        self.assertEqual(submitted.status_code, 303)
        self.assertEqual(self.store.list("queues")[0]["service"], "Cut, Color")

        form = public_client.get(f"/providers/{provider_id}/walk-in")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', form.data).group(1).decode()
        # Same device again: "another" marks this as adding a second
        # person, otherwise the duplicate guard returns the first place.
        submitted = public_client.post(f"/providers/{provider_id}/walk-in", data={
            "csrf_token": token,
            "name": "No Selection",
            "phone": "+1 206 555 0147",
            "another": "1",
        })
        self.assertEqual(submitted.status_code, 303)
        self.assertEqual(self.store.list("queues")[1]["service"], "Cut")

    def public_join(self, client, provider_id, data=None):
        form = client.get(f"/providers/{provider_id}/walk-in")
        token = re.search(rb'name="csrf-token" content="([^"]+)"', form.data).group(1).decode()
        return client.post(
            f"/providers/{provider_id}/walk-in",
            data={"csrf_token": token, **(data or {})},
        )

    def test_anonymous_join_with_no_details_gets_token_and_status_link(self):
        provider_user = self.create_account("provider", "anon-owner@example.com")
        provider_id = str(provider_user["providerId"])
        public_client = self.app.test_client()

        # Zero fields filled: still joins, identified by token number.
        submitted = self.public_join(public_client, provider_id)
        self.assertEqual(submitted.status_code, 303)
        status_url = submitted.headers["Location"]
        self.assertIn("/queue/", status_url)
        entry = self.store.list("queues")[0]
        self.assertEqual(entry["customerName"], "Token 1")
        self.assertEqual(entry["tokenNumber"], 1)
        self.assertIsNone(entry["phone"])

        status_page = public_client.get(status_url)
        self.assertEqual(status_page.status_code, 200)
        self.assertIn(b"queue-token", status_page.data)
        self.assertIn(b"Leave queue", status_page.data)

        api = public_client.get(status_url.replace("/queue/", "/api/queue-status/"))
        self.assertEqual(api.status_code, 200)
        self.assertEqual(api.json["status"], "waiting")
        self.assertEqual(api.json["position"], 1)
        self.assertEqual(api.json["tokenNumber"], 1)

        # Leaving via the private link removes the entry.
        token = re.search(rb'name="csrf-token" content="([^"]+)"', status_page.data).group(1).decode()
        left = public_client.post(
            status_url + "/leave", data={"csrf_token": token}
        )
        self.assertEqual(left.status_code, 303)
        self.assertIn("left=1", left.headers["Location"])
        self.assertEqual(self.store.list("queues"), [])
        gone = public_client.get(status_url)
        self.assertIn(b"no longer active", gone.data)

    def test_anonymous_duplicate_device_and_add_another_person(self):
        provider_user = self.create_account("provider", "dup-owner@example.com")
        provider_id = str(provider_user["providerId"])
        public_client = self.app.test_client()

        first = self.public_join(public_client, provider_id, {"name": "First"})
        self.assertEqual(first.status_code, 303)
        # Same device joining again returns the existing place.
        second = self.public_join(public_client, provider_id, {"name": "Again"})
        self.assertEqual(second.status_code, 303)
        self.assertEqual(second.headers["Location"], first.headers["Location"])
        self.assertEqual(len(self.store.list("queues")), 1)
        # The join page offers the existing place.
        form = public_client.get(f"/providers/{provider_id}/walk-in")
        self.assertIn(b"already in line", form.data)
        # Adding another person from the same phone still works.
        third = self.public_join(
            public_client, provider_id, {"name": "Family", "another": "1"}
        )
        self.assertEqual(third.status_code, 303)
        self.assertNotEqual(third.headers["Location"], first.headers["Location"])
        self.assertEqual(len(self.store.list("queues")), 2)
        self.assertEqual(
            sorted(entry["tokenNumber"] for entry in self.store.list("queues")),
            [1, 2],
        )

    def test_anonymous_join_honeypot_and_rate_limit(self):
        provider_user = self.create_account("provider", "spam-owner@example.com")
        provider_id = str(provider_user["providerId"])
        public_client = self.app.test_client()

        bot = self.public_join(
            public_client, provider_id, {"name": "Bot", "website": "http://spam.example"}
        )
        self.assertEqual(bot.status_code, 303)
        self.assertEqual(self.store.list("queues"), [])

        # Eight joins from one IP to one provider in an hour is the cap.
        for index in range(8):
            joined = self.public_join(
                public_client, provider_id, {"name": f"Guest {index}", "another": "1"}
            )
            self.assertEqual(joined.status_code, 303)
        blocked = self.public_join(
            public_client, provider_id, {"name": "One Too Many", "another": "1"}
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(len(self.store.list("queues")), 8)

    def test_anonymous_status_complete_after_being_called(self):
        provider_user = self.create_account("provider", "called-owner@example.com")
        provider_id = str(provider_user["providerId"])
        public_client = self.app.test_client()
        submitted = self.public_join(public_client, provider_id, {"name": "Next Please"})
        status_url = submitted.headers["Location"]

        self.login_account("called-owner@example.com")
        started = self.client.post(f"/api/providers/{provider_id}/call-next")
        self.assertEqual(started.status_code, 200)

        status_page = public_client.get(status_url)
        self.assertIn(b"YOUR TURN", status_page.data)
        token = re.search(rb'name="csrf-token" content="([^"]+)"', status_page.data).group(1).decode()
        completed = public_client.post(
            status_url + "/complete", data={"csrf_token": token}
        )
        self.assertEqual(completed.status_code, 303)
        entry = self.store.list("queues")[0]
        self.assertEqual(entry["status"], "completed")
        self.assertEqual(entry["completedBy"], "customer")
        done_page = public_client.get(status_url)
        self.assertIn(b"VISIT COMPLETED", done_page.data)

    def test_home_anonymous_join_links_to_join_page_not_login(self):
        provider_user = self.create_account("provider", "home-anon-owner@example.com")
        provider_id = str(provider_user["providerId"])
        public_client = self.app.test_client()
        home = public_client.get("/")
        self.assertNotIn(b"Log in to join", home.data)
        self.assertIn(
            f'href="/providers/{provider_id}/walk-in"'.encode(), home.data
        )

    def test_customer_registration_persists_hashed_password(self):
        page = self.client.get("/register")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Create your account", page.data)

        response = self.client.post("/register", data={
            "name": "Jamie Rivera",
            "email": "Jamie@example.com",
            "password": "a-long-test-password",
            "confirm_password": "a-long-test-password",
            "role": "customer",
        })
        self.assertEqual(response.status_code, 303)
        self.assertIn("created=1", response.headers["Location"])

        users = self.store.list("users")
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0]["email"], "jamie@example.com")
        self.assertNotIn("passwordHash", users[0])
        record = self.store.get("users", users[0]["id"])
        self.assertNotEqual(record["passwordHash"], "a-long-test-password")
        self.assertTrue(check_password_hash(record["passwordHash"], "a-long-test-password"))
        self.assertNotIn("a-long-test-password", json.dumps(self.store.export_all("users")))

    def test_registration_rejects_mismatched_password_confirmation(self):
        response = self.client.post("/register", data={
            "name": "Jamie Rivera",
            "email": "jamie@example.com",
            "password": "a-long-test-password",
            "confirm_password": "a-different-long-password",
            "role": "customer",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"The passwords do not match", response.data)
        self.assertEqual(self.store.list("users"), [])

    def test_provider_registration_creates_provider_listing(self):
        response = self.client.post("/register", data={
            "name": "Taylor Lee",
            "email": "taylor@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "Taylor's Salon",
            "category": "Salon",
            "address": "123 Main Street, Seattle",
            "country": "USA",
            "state": "Washington",
            "city": "Seattle",
            "postal_code": "98008",
            "services": "Cut, Color",
        })
        self.assertEqual(response.status_code, 303)

        user = self.store.list("users")[0]
        self.assertEqual(user["role"], "provider")
        provider = self.store.get("providers", str(user["providerId"]))
        self.assertEqual(provider["ownerId"], user["id"])
        self.assertEqual(provider["name"], "Taylor's Salon")
        self.assertEqual(provider["services"], ["Cut", "Color"])
        self.assertEqual(provider["people"], 0)
        self.assertEqual(provider["contactEmail"], "taylor@example.com")
        self.assertIsNone(provider["contactPhone"])
        self.login_admin()
        approval = self.client.patch(
            f"/api/admin/providers/{provider['id']}/approval",
            json={"action": "approve"},
        )
        self.assertEqual(approval.status_code, 200)
        public_provider = next(
            item for item in self.client.get("/api/providers").json
            if item["id"] == provider["id"]
        )
        self.assertEqual(public_provider["contactEmail"], "taylor@example.com")
        self.assertIsNone(public_provider["contactPhone"])

        self.login_account("taylor@example.com")
        listing = self.client.get("/")
        self.assertIn(b'mailto:taylor@example.com', listing.data)
        self.assertIn(b'taylor@example.com</a>', listing.data)
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b'name="contactEmail"', dashboard.data)
        self.assertIn(b'value="taylor@example.com"', dashboard.data)

    def test_provider_location_fields_validate_and_update(self):
        # A state that does not belong to the chosen country is rejected at
        # registration and no account is created.
        mismatched = self.client.post("/register", data={
            "name": "Taylor Lee",
            "email": "mismatch@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "Mismatch Salon",
            "category": "Salon",
            "address": "123 Main Street",
            "country": "USA",
            "state": "Bihar",
            "city": "Seattle",
            "postal_code": "98008",
            "services": "Cut",
        })
        self.assertEqual(mismatched.status_code, 400)
        self.assertIn(b"Choose the state for the selected country", mismatched.data)
        self.assertEqual(self.store.list("users"), [])

        owner = self.create_account("provider", "location-owner@example.com")
        provider_id = str(owner["providerId"])
        self.relogin("location-owner@example.com")
        provider = self.store.get("providers", provider_id)
        self.assertEqual(
            (provider["country"], provider["state"], provider["city"]),
            ("USA", "Washington", "Seattle"),
        )
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b'name="country"', dashboard.data)
        self.assertIn(b'name="state"', dashboard.data)
        self.assertIn(b'name="city"', dashboard.data)
        self.assertIn(b"Bihar", dashboard.data)
        self.assertIn(b"Washington", dashboard.data)

        moved = self.client.patch(f"/api/providers/{provider_id}", json={
            "country": "India", "state": "Bihar", "city": "Bettiah",
            "postalCode": "845438",
        })
        self.assertEqual(moved.status_code, 200, moved.get_data(as_text=True))
        provider = self.store.get("providers", provider_id)
        self.assertEqual(
            (provider["country"], provider["state"], provider["city"], provider["postalCode"]),
            ("India", "Bihar", "Bettiah", "845438"),
        )
        bad_move = self.client.patch(f"/api/providers/{provider_id}", json={
            "country": "India", "state": "Washington", "city": "Bettiah",
            "postalCode": "845438",
        })
        self.assertEqual(bad_move.status_code, 400)
        bad_pin = self.client.patch(f"/api/providers/{provider_id}", json={"postalCode": "84543"})
        self.assertEqual(bad_pin.status_code, 400)

        listing = self.client.get("/")
        self.assertIn(b"Bettiah, Bihar 845438, India", listing.data)

    def test_registration_defaults_india_and_validates_pin(self):
        page = self.client.get("/register")
        self.assertIn(b'<option value="India" selected>India</option>', page.data)
        bad = self.client.post("/register", data={
            "name": "Bad Pin",
            "email": "badpin@example.com",
            "phone": "",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "Bad Pin Salon",
            "category": "Salon",
            "address": "1 Station Road",
            "country": "India",
            "state": "Bihar",
            "city": "Bettiah",
            "postal_code": "84543",
            "services": "Cut",
        })
        self.assertEqual(bad.status_code, 400)
        self.assertIn(b"6-digit PIN code", bad.data)

    def test_provider_operation_days_drive_display_hours(self):
        owner = self.create_account("provider", "days@example.com")
        provider_id = str(owner["providerId"])
        self.relogin("days@example.com")
        dashboard = self.client.get("/?view=provider")
        self.assertNotIn(b'name="hours"', dashboard.data)
        self.assertIn(b'name="operationDays"', dashboard.data)
        self.assertIn(b'name="postalCode"', dashboard.data)

        saved = self.client.patch(f"/api/providers/{provider_id}", json={
            "operationDays": ["Sat", "Mon", "Tue", "Wed", "Thu", "Fri"],
            "openTime": "09:00", "closeTime": "18:00",
        })
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["operationDays"], ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"])
        listing = self.client.get("/")
        self.assertIn("Mon–Sat · 9:00 AM – 6:00 PM".encode(), listing.data)

        bad_days = self.client.patch(f"/api/providers/{provider_id}", json={"operationDays": ["Funday"]})
        self.assertEqual(bad_days.status_code, 400)

    def test_admin_can_view_edit_provider_settings_and_see_visits(self):
        owner = self.create_account("provider", "managed@example.com")
        provider_id = str(owner["providerId"])
        customer = self.create_account("customer", "managed-customer@example.com")
        self.relogin("managed-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": int(provider_id)})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))

        # Non-admins are locked out of every management endpoint.
        self.assertEqual(self.client.get(f"/api/admin/providers/{provider_id}").status_code, 403)
        self.assertEqual(self.client.patch(f"/api/admin/providers/{provider_id}", json={"name": "Nope"}).status_code, 403)
        self.assertEqual(self.client.get(f"/api/admin/providers/{provider_id}/queues").status_code, 403)

        self.login_admin()
        detail = self.client.get(f"/api/admin/providers/{provider_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json["provider"]["name"], "Jamie's Service")
        self.assertEqual(detail.json["provider"]["postalCode"], "98008")

        edited = self.client.patch(f"/api/admin/providers/{provider_id}", json={
            "city": "Tacoma", "postalCode": "98402", "staffCount": 3,
            "operationDays": ["Mon", "Tue", "Wed", "Thu", "Fri"],
        })
        self.assertEqual(edited.status_code, 200, edited.get_data(as_text=True))
        provider = self.store.get("providers", provider_id)
        self.assertEqual((provider["city"], provider["postalCode"], provider["staffCount"]), ("Tacoma", "98402", 3))
        self.assertEqual(provider["operationDays"], ["Mon", "Tue", "Wed", "Thu", "Fri"])

        bad = self.client.patch(f"/api/admin/providers/{provider_id}", json={"postalCode": "123"})
        self.assertEqual(bad.status_code, 400)

        visits = self.client.get(f"/api/admin/providers/{provider_id}/queues?status=all")
        self.assertEqual(visits.status_code, 200)
        self.assertEqual(len(visits.json["queues"]), 1)
        self.assertEqual(visits.json["queues"][0]["customerName"], "Jamie Rivera")
        self.assertEqual(visits.json["queues"][0]["status"], "waiting")
        active = self.client.get(f"/api/admin/providers/{provider_id}/queues?status=active")
        self.assertEqual(len(active.json["queues"]), 1)
        completed = self.client.get(f"/api/admin/providers/{provider_id}/queues?status=completed")
        self.assertEqual(completed.json["queues"], [])

        admin_page = self.client.get("/?view=admin")
        self.assertIn(b"data-admin-manage", admin_page.data)
        self.assertIn(b"data-admin-manage-panel", admin_page.data)
        self.assertIn(b"provider-locations-data", admin_page.data)

    def test_provider_nav_points_to_guide_for_customers_and_dashboard_for_providers(self):
        # Anonymous and customer visitors land on the provider guide tab,
        # not on a provider dashboard they do not have.
        home = self.client.get("/")
        nav = re.search(rb'<nav class="main-nav".*?</nav>', home.data, re.DOTALL)
        self.assertIn(b'href="/how-to-use?for=providers"', nav.group(0))
        guide = self.client.get("/how-to-use?for=providers")
        self.assertEqual(guide.status_code, 200)
        self.assertIn(b'href="/register?role=provider"', guide.data)
        self.assertIn(b"Register your business", guide.data)

        owner = self.create_account("provider", "nav-owner@example.com")
        self.relogin("nav-owner@example.com")
        provider_home = self.client.get("/")
        provider_nav = re.search(rb'<nav class="main-nav".*?</nav>', provider_home.data, re.DOTALL)
        self.assertIn(b'data-view="provider"', provider_nav.group(0))
        self.assertIn(b">Provider</button>", provider_nav.group(0))

    def test_add_business_requires_sign_in(self):
        response = self.client.get("/add-business")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_customer_can_add_business_and_use_provider_dashboard(self):
        customer = self.create_account("customer", "dual-customer@example.com")
        self.relogin("dual-customer@example.com")
        # The nav sends a signed-in customer without a listing to add one.
        home = self.client.get("/")
        nav = re.search(rb'<nav class="main-nav".*?</nav>', home.data, re.DOTALL)
        self.assertIn(b'href="/add-business"', nav.group(0))
        form_page = self.client.get("/add-business")
        self.assertEqual(form_page.status_code, 200)
        self.assertIn(b"Business name", form_page.data)
        # Invalid details come back as errors and create nothing.
        invalid = self.client.post("/add-business", data={
            "business_name": "", "category": "Nope", "address": "", "country": "India",
            "state": "Bihar", "city": "", "postal_code": "123", "services": "",
        })
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(
            [p for p in self.store.list("providers") if p.get("ownerId") == customer["id"]],
            [],
        )
        created = self.client.post("/add-business", data={
            "business_name": "Dual Cuts", "category": "Salon", "address": "12 MG Road",
            "country": "India", "state": "Bihar", "city": "Bettiah", "postal_code": "845438",
            "services": "Haircut, Shave",
        })
        self.assertEqual(created.status_code, 303)
        account = self.store.get("users", customer["id"])
        provider_id = str(account["providerId"])
        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["name"], "Dual Cuts")
        self.assertEqual(provider["approvalStatus"], "pending")
        self.assertEqual(provider["contactEmail"], "dual-customer@example.com")
        # The new owner reaches the provider dashboard, and the add-business
        # page now sends them there instead of offering a second listing.
        dashboard = self.client.get("/?view=provider")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Dual Cuts", dashboard.data)
        again = self.client.get("/add-business")
        self.assertEqual(again.status_code, 302)
        self.assertIn("view=provider", again.headers["Location"])

    def test_provider_can_join_another_business_queue(self):
        owner = self.create_account("provider", "host-shop@example.com")
        host_id = str(owner["providerId"])
        provider = self.store.get("providers", host_id)
        provider["approvalStatus"] = "approved"
        self.store.put("providers", host_id, provider, provider)
        self.create_account("provider", "guest-shop@example.com")
        self.relogin("guest-shop@example.com")
        joined = self.client.post("/api/queues", json={"providerId": host_id})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
        current = self.client.get("/api/queues/current")
        self.assertEqual(current.status_code, 200)
        self.assertEqual(len(current.get_json()["queues"]), 1)
        # A provider account also gets the customer sections on the home page.
        home = self.client.get("/")
        self.assertIn(b"data-customer-tab", home.data)
        self.assertIn(b"My queues", home.data)

    def test_my_queues_filters_cover_active_completed_removed_dequeued(self):
        owner = self.create_account("provider", "buckets-owner@example.com")
        provider_id = str(owner["providerId"])
        self.create_account("customer", "buckets-customer@example.com")

        def join_and_act(action_body):
            self.relogin("buckets-customer@example.com")
            joined = self.client.post("/api/queues", json={"providerId": int(provider_id)})
            self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
            visit_id = joined.json["queue"]["id"]
            if action_body is None:
                return
            self.client.post("/logout")
            self.relogin("buckets-owner@example.com")
            for body in action_body:
                acted = self.client.patch(
                    f"/api/providers/{provider_id}/queues/{visit_id}", json=body
                )
                self.assertEqual(acted.status_code, 200, acted.get_data(as_text=True))
            self.client.post("/logout")

        join_and_act([{"action": "serve"}, {"action": "complete"}])
        join_and_act([{"action": "remove", "reason": "removed"}])
        join_and_act([{"action": "remove", "reason": "no_show"}])
        join_and_act(None)  # stays active

        self.relogin("buckets-customer@example.com")
        home = self.client.get("/")
        for bucket in (b"active", b"completed", b"removed", b"dequeued"):
            self.assertIn(b'data-my-queue-filter="' + bucket + b'"', home.data)
            self.assertIn(b'data-my-queue-bucket="' + bucket + b'"', home.data)
        self.assertIn(b"VISIT COMPLETED", home.data)
        self.assertIn(b"REMOVED BY THE SHOP", home.data)
        self.assertIn(b"DEQUEUED (NO-SHOW)", home.data)

    def test_my_queues_is_a_section_title_not_a_header_shortcut(self):
        owner = self.create_account("provider", "title-owner@example.com")
        provider_id = str(owner["providerId"])
        self.create_account("customer", "title-customer@example.com")
        self.relogin("title-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": int(provider_id)})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
        home = self.client.get("/")
        self.assertIn(b'class="my-queue-title">My queues</h2>', home.data)
        self.assertNotIn(b"queue-shortcut", home.data)

    def test_register_role_can_be_preselected_from_query(self):
        page = self.client.get("/register?role=provider")
        self.assertEqual(page.status_code, 200)
        self.assertRegex(page.data, rb'value="provider"[^>]*checked')
        self.assertNotRegex(page.data, rb'value="customer"[^>]*checked')
        default_page = self.client.get("/register")
        self.assertRegex(default_page.data, rb'value="customer"[^>]*checked')

    def test_admin_approvals_have_status_filter_markup(self):
        owner = self.create_account("provider", "filterable@example.com")
        provider_id = str(owner["providerId"])
        provider = self.store.get("providers", provider_id)
        provider["approvalStatus"] = "pending"
        self.store.put("providers", provider_id, provider, provider)
        self.login_admin()
        admin_page = self.client.get("/?view=admin")
        for marker in (
            b'data-approval-filter="pending"',
            b'data-approval-filter="approved"',
            b'data-approval-filter="rejected"',
            b'data-approval-filter="all"',
            b"Needs attention",
            b'data-approval-status="pending"',
            b"admin-provider-delete",
            b"data-approval-filter-empty",
        ):
            self.assertIn(marker, admin_page.data)

    def test_admin_user_stats_counts_signups_by_period(self):
        # The endpoint is admin-only.
        self.assertEqual(self.client.get("/api/admin/user-stats").status_code, 403)
        self.login_admin()
        baseline = self.client.get("/api/admin/user-stats").get_json()["users"]
        tz = ZoneInfo("Asia/Kolkata")
        now = datetime.now(tz)

        def add_user(user_id, role, days_ago):
            created = (now - timedelta(days=days_ago)).isoformat()
            self.store.create("users", user_id, {
                "id": user_id, "name": "Stats User", "role": role,
                "email": f"{user_id}@example.com", "phone": None,
                "passwordHash": "unused", "createdAt": created, "updatedAt": created,
            })

        add_user("stats-customer-today", "customer", 0)
        add_user("stats-provider-today", "provider", 0)
        add_user("stats-customer-3d", "customer", 3)
        add_user("stats-provider-40d", "provider", 40)
        add_user("stats-customer-200d", "customer", 200)
        stats = self.client.get("/api/admin/user-stats").get_json()["users"]
        self.assertEqual(stats["totals"]["total"], baseline["totals"]["total"] + 5)
        self.assertEqual(stats["totals"]["customers"], baseline["totals"]["customers"] + 3)
        self.assertEqual(stats["totals"]["providers"], baseline["totals"]["providers"] + 2)
        self.assertEqual(stats["newToday"]["total"], baseline["newToday"]["total"] + 2)
        self.assertEqual(stats["newThisMonth"]["total"], baseline["newThisMonth"]["total"] + 3)
        self.assertEqual(len(stats["daily"]), 14)
        self.assertEqual(len(stats["weekly"]), 8)
        self.assertEqual(len(stats["monthly"]), 12)
        self.assertEqual(stats["daily"][0]["total"], baseline["daily"][0]["total"] + 2)
        self.assertEqual(
            sum(row["total"] for row in stats["monthly"]),
            sum(row["total"] for row in baseline["monthly"]) + 5,
        )
        self.assertEqual(
            sum(row["total"] for row in stats["daily"]),
            sum(row["total"] for row in baseline["daily"]) + 3,
        )
        self.assertEqual(
            sum(row["total"] for row in stats["weekly"]),
            sum(row["total"] for row in baseline["weekly"]) + 4,
        )
        # The admin page carries the Users tab and panel.
        admin_page = self.client.get("/?view=admin")
        self.assertIn(b'data-admin-tab="users"', admin_page.data)
        self.assertIn(b'data-admin-panel="users"', admin_page.data)
        self.assertIn(b"admin-user-daily", admin_page.data)

    def test_admin_can_search_users_and_set_their_password(self):
        account = self.create_account("customer", "forgotten@example.com")
        user_id = str(account["id"])
        # Admin-only: search and password-set both refuse anonymous calls.
        self.assertEqual(self.client.get("/api/admin/users?q=forgotten").status_code, 403)
        self.assertEqual(
            self.client.post(
                f"/api/admin/users/{user_id}/password",
                json={"password": "admin-set-password", "confirmPassword": "admin-set-password"},
            ).status_code,
            403,
        )
        self.login_admin()
        found = self.client.get("/api/admin/users?q=forgotten@example").get_json()["users"]
        self.assertEqual([user["id"] for user in found], [user_id])
        self.assertEqual(found[0]["email"], "forgotten@example.com")
        by_phone = self.client.get("/api/admin/users?q=5550134").get_json()["users"]
        self.assertEqual(by_phone, [])
        # Too short and mismatched passwords are rejected.
        short = self.client.post(
            f"/api/admin/users/{user_id}/password",
            json={"password": "short", "confirmPassword": "short"},
        )
        self.assertEqual(short.status_code, 400)
        mismatch = self.client.post(
            f"/api/admin/users/{user_id}/password",
            json={"password": "admin-set-password", "confirmPassword": "different-password"},
        )
        self.assertEqual(mismatch.status_code, 400)
        missing = self.client.post(
            "/api/admin/users/00000000-0000-0000-0000-000000000000/password",
            json={"password": "admin-set-password", "confirmPassword": "admin-set-password"},
        )
        self.assertEqual(missing.status_code, 404)
        # A valid set replaces the password: old login fails, new one works.
        updated = self.client.post(
            f"/api/admin/users/{user_id}/password",
            json={"password": "admin-set-password", "confirmPassword": "admin-set-password"},
        )
        self.assertEqual(updated.status_code, 200)
        self.client.post("/logout")
        login_page = self.client.get("/login")
        login_token = re.search(rb'name="csrf_token" value="([^"]+)"', login_page.data).group(1).decode()
        with self.client.session_transaction() as browser_session:
            self.client.environ_base["HTTP_X_CSRF_TOKEN"] = browser_session["csrf_token"]
        stale = self.client.post("/login", data={
            "identifier": "forgotten@example.com",
            "password": "another-long-password",
            "csrf_token": login_token,
        })
        self.assertEqual(stale.status_code, 401)
        self.login_account("forgotten@example.com", password="admin-set-password")
        # The reset page guides users who forgot their current password.
        self.client.post("/logout")
        reset_page = self.client.get("/reset-password")
        self.assertIn(b"Forgot your current password?", reset_page.data)
        self.assertIn(b'href="/contact"', reset_page.data)

    def test_admin_can_delete_provider_and_related_data(self):
        owner = self.create_account("provider", "deletable@example.com")
        provider_id = str(owner["providerId"])
        owner_id = str(owner["id"])
        self.create_account("customer", "deletable-customer@example.com")
        self.relogin("deletable-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": int(provider_id)})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))

        # Non-admins cannot delete providers.
        self.assertEqual(self.client.delete(f"/api/admin/providers/{provider_id}").status_code, 403)
        self.assertIsNotNone(self.store.get("providers", provider_id))

        self.login_admin()
        deleted = self.client.delete(f"/api/admin/providers/{provider_id}")
        self.assertEqual(deleted.status_code, 200, deleted.get_data(as_text=True))
        self.assertIsNone(self.store.get("providers", provider_id))
        remaining_queues = [
            entry for entry in self.store.export_all("queues")
            if str(entry.get("providerId")) == provider_id
        ]
        self.assertEqual(remaining_queues, [])
        self.assertEqual(self.client.get(f"/api/admin/providers/{provider_id}").status_code, 404)
        # The owner account survives but is unlinked from the listing.
        owner_record = self.store.get("users", owner_id)
        self.assertIsNotNone(owner_record)
        self.assertIsNone(owner_record.get("providerId"))
        # Deleting again is a clean 404.
        self.assertEqual(self.client.delete(f"/api/admin/providers/{provider_id}").status_code, 404)

    def test_admin_can_replace_and_remove_provider_photo(self):
        owner = self.create_account("provider", "admin-photo@example.com")
        provider_id = str(owner["providerId"])

        image_buffer = BytesIO()
        Image.new("RGB", (40, 30), color=(40, 100, 60)).save(image_buffer, format="PNG")
        image_buffer.seek(0)
        # Non-admins cannot touch provider photos through the admin API.
        self.assertEqual(
            self.client.post(
                f"/api/admin/providers/{provider_id}/photo",
                data={"photo": (image_buffer, "business.png", "image/png")},
                content_type="multipart/form-data",
            ).status_code,
            403,
        )

        self.login_admin()
        image_buffer = BytesIO()
        Image.new("RGB", (40, 30), color=(40, 100, 60)).save(image_buffer, format="PNG")
        image_buffer.seek(0)
        uploaded = self.client.post(
            f"/api/admin/providers/{provider_id}/photo",
            data={"photo": (image_buffer, "business.png", "image/png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.get_data(as_text=True))
        photo_id = uploaded.json["provider"]["photoId"]
        self.assertEqual(self.store.get("providers", provider_id)["photoId"], photo_id)
        self.assertEqual(self.client.get(f"/media/providers/{photo_id}").status_code, 200)

        removed = self.client.delete(f"/api/admin/providers/{provider_id}/photo")
        self.assertEqual(removed.status_code, 200, removed.get_data(as_text=True))
        self.assertNotIn("photoId", self.store.get("providers", provider_id))
        self.assertEqual(self.client.get(f"/media/providers/{photo_id}").status_code, 404)

        self.assertEqual(self.client.post("/api/admin/providers/999999/photo", data={}, content_type="multipart/form-data").status_code, 404)

    def test_provider_dashboard_has_copy_and_share_queue_link(self):
        owner = self.create_account("provider", "share-link@example.com")
        provider_id = str(owner["providerId"])
        self.relogin("share-link@example.com")
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b'id="provider-share-link" type="hidden"', dashboard.data)
        self.assertNotIn(b"Your queue link", dashboard.data)
        self.assertIn(f"/providers/{provider_id}/walk-in".encode(), dashboard.data)
        self.assertIn(b'id="copy-provider-link"', dashboard.data)
        self.assertIn(b'id="share-provider-link"', dashboard.data)
        self.assertIn(b"https://wa.me/?text=", dashboard.data)
        self.assertIn(b"Skip%20the%20line%20at", dashboard.data)
        script = self.client.get("/static/app.js")
        self.assertIn(b"navigator.share", script.data)
        self.assertIn(b"copy-provider-link", script.data)
        self.assertIn(b"print-qr-poster", script.data)
        script.close()
        self.assertIn(b'id="print-qr-poster"', dashboard.data)
        self.assertIn(b'class="qr-poster"', dashboard.data)
        self.assertIn("कतार में शामिल होने के लिए स्कैन करें".encode(), dashboard.data)

    def test_registered_healthcare_provider_is_discoverable_and_joinable_outside_default_location(self):
        response = self.client.post("/register", data={
            "name": "Sam Provider",
            "email": "sam@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "Sample provider",
            "category": "Healthcare",
            "address": "44 Oak Road, Portland, OR",
            "country": "USA",
            "state": "Oregon",
            "city": "Portland",
            "postal_code": "98008",
            "services": "Consultation, Follow-up",
        })
        self.assertEqual(response.status_code, 303)
        provider = self.store.list("providers")[-1]
        self.assertEqual(provider["name"], "Sample provider")
        self.assertEqual(provider["category"], "Healthcare")
        self.assertEqual(self.store.get("providers", str(provider["id"])), provider)
        self.assertNotIn(
            provider["id"],
            [item["id"] for item in self.client.get("/api/providers").json],
        )

        self.login_admin()
        approval = self.client.patch(
            f"/api/admin/providers/{provider['id']}/approval",
            json={"action": "approve"},
        )
        self.assertEqual(approval.status_code, 200)
        public_provider = next(
            item for item in self.client.get("/api/providers").json
            if str(item["id"]) == str(provider["id"])
        )
        self.assertEqual(public_provider["name"], "Sample provider")
        self.assertEqual(public_provider["category"], "Healthcare")

        self.create_account("customer", "patient@example.com")
        self.login_account("patient@example.com")
        discovery = self.client.get("/")
        self.assertEqual(discovery.status_code, 200)
        self.assertIn(b'data-category="Healthcare"', discovery.data)
        self.assertIn(b"Sample provider", discovery.data)
        self.assertIn(b'id="location-input" aria-label="Location" placeholder="City, state, or ZIP" value=""', discovery.data)

        joined = self.client.post("/api/queues", json={"providerId": provider["id"]})
        self.assertEqual(joined.status_code, 201)
        self.assertEqual(joined.json["queue"]["providerId"], provider["id"])
        self.assertEqual(self.store.get("providers", str(provider["id"]))["people"], 1)

    def test_registration_validation_preserves_fields_and_uploaded_photo_for_retry(self):
        image_buffer = BytesIO()
        Image.new("RGB", (40, 30), color=(40, 100, 60)).save(image_buffer, format="PNG")
        image_buffer.seek(0)
        details = {
            "name": "Taylor Lee",
            "email": "taylor@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "",
            "category": "Salon",
            "address": "123 Main Street, Seattle",
            "country": "USA",
            "state": "Washington",
            "city": "Seattle",
            "postal_code": "98008",
            "services": "Cut, Color",
            "photo": (image_buffer, "salon.png", "image/png"),
        }
        invalid = self.client.post("/register", data=details, content_type="multipart/form-data")
        self.assertEqual(invalid.status_code, 400)
        self.assertIn(b'value="Taylor Lee"', invalid.data)
        self.assertIn(b'value="taylor@example.com"', invalid.data)
        self.assertIn(b'value="123 Main Street, Seattle"', invalid.data)
        self.assertIn(b'value="Cut, Color"', invalid.data)
        self.assertNotIn(b"another-long-password", invalid.data)
        self.assertIn(b"Your selected photo is saved", invalid.data)
        self.assertEqual(len(list((Path(self.app.config["DATA_DIR"]) / "registration_drafts").glob("*.jpg"))), 1)

        details["business_name"] = "Taylor's Salon"
        details.pop("photo")
        retried = self.client.post("/register", data=details)
        self.assertEqual(retried.status_code, 303)
        user = self.store.list("users")[0]
        provider = self.store.get("providers", str(user["providerId"]))
        self.assertTrue(user.get("photoId"))
        self.assertEqual(provider["photoId"], user["photoId"])
        self.assertTrue((Path(self.app.config["DATA_DIR"]) / "provider_photos" / user["photoId"]).is_file())
        self.assertEqual(list((Path(self.app.config["DATA_DIR"]) / "registration_drafts").glob("*.jpg")), [])

    def test_registration_discards_expired_staged_photos(self):
        draft_dir = Path(self.app.config["DATA_DIR"]) / "registration_drafts"
        draft_dir.mkdir(parents=True)
        draft_path = draft_dir / f"{'a' * 32}.jpg"
        draft_path.write_bytes(b"expired")
        os.utime(draft_path, (0, 0))
        with self.client.session_transaction() as browser_session:
            browser_session["registration_photo_draft"] = draft_path.name

        page = self.client.get("/register")

        self.assertEqual(page.status_code, 200)
        self.assertFalse(draft_path.exists())
        self.assertNotIn(b"Your selected photo is saved", page.data)
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("registration_photo_draft", browser_session)

    def test_phone_only_registration_and_duplicate_phone(self):
        response = self.client.post("/register", data={
            "name": "Alex Customer",
            "phone": "+1 (206) 555-0134",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "customer",
        })
        self.assertEqual(response.status_code, 303)
        user = self.store.list("users")[0]
        self.assertIsNone(user["email"])
        self.assertEqual(user["phone"], "+12065550134")

        duplicate = self.client.post("/register", data={
            "name": "Another Customer",
            "phone": "+12065550134",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "customer",
        })
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn(b"phone number already exists", duplicate.data)
        self.assertEqual(len(self.store.list("users")), 1)

    def test_registration_accepts_email_and_phone_together(self):
        response = self.client.post("/register", data={
            "name": "Jamie Rivera",
            "email": "jamie@example.com",
            "phone": "+1 206 555 0134",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "customer",
        })
        self.assertEqual(response.status_code, 303)
        user = self.store.list("users")[0]
        self.assertEqual(user["email"], "jamie@example.com")
        self.assertEqual(user["phone"], "+12065550134")

    def test_provider_photo_is_saved_and_displayed_on_business_card(self):
        image_buffer = BytesIO()
        Image.new("RGB", (40, 30), color=(40, 100, 60)).save(image_buffer, format="PNG")
        image_buffer.seek(0)
        response = self.client.post("/register", data={
            "name": "Taylor Lee",
            "email": "taylor@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "Taylor's Salon",
            "category": "Salon",
            "address": "123 Main Street, Seattle",
            "country": "USA",
            "state": "Washington",
            "city": "Seattle",
            "postal_code": "98008",
            "services": "Cut, Color",
            "photo": (image_buffer, "salon.png", "image/png"),
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 303)

        user = self.store.list("users")[0]
        provider = self.store.get("providers", str(user["providerId"]))
        self.assertEqual(provider["photoId"], user["photoId"])
        provider["approvalStatus"] = "approved"
        self.store.put("providers", str(provider["id"]), provider, provider)
        photo = self.client.get(f"/media/providers/{provider['photoId']}")
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.mimetype, "image/jpeg")
        self.assertEqual(photo.headers["X-Content-Type-Options"], "nosniff")
        photo.get_data()
        photo.close()
        card = self.client.get("/")
        self.assertIn(provider["photoId"].encode(), card.data)
        self.assertIn(b"provider-photo", card.data)

    def test_customer_photo_is_saved_without_public_media_route(self):
        image_buffer = BytesIO()
        Image.new("RGB", (20, 20), color=(70, 90, 110)).save(image_buffer, format="JPEG")
        image_buffer.seek(0)
        response = self.client.post("/register", data={
            "name": "Jamie Rivera",
            "phone": "+12065550134",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "customer",
            "photo": (image_buffer, "profile.jpg", "image/jpeg"),
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 303)
        user = self.store.list("users")[0]
        photo_path = Path(self.app.config["DATA_DIR"]) / "customer_photos" / user["photoId"]
        self.assertTrue(photo_path.is_file())
        self.assertEqual(self.client.get(f"/media/providers/{user['photoId']}").status_code, 404)

    def test_registration_rejects_invalid_phone_and_non_image_upload(self):
        invalid_phone = self.client.post("/register", data={
            "name": "Jamie Rivera",
            "phone": "12345",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "customer",
        })
        self.assertEqual(invalid_phone.status_code, 400)
        self.assertIn(b"country code", invalid_phone.data)

        invalid_image = self.client.post("/register", data={
            "name": "Jamie Rivera",
            "email": "jamie@example.com",
            "password": "another-long-password",
            "role": "customer",
            "photo": (BytesIO(b"not an image"), "profile.png", "image/png"),
        }, content_type="multipart/form-data")
        self.assertEqual(invalid_image.status_code, 400)
        self.assertIn(b"not a valid supported image", invalid_image.data)

    def test_registration_rejects_invalid_fields_and_duplicate_email(self):
        invalid = self.client.post("/register", data={
            "name": "Taylor",
            "email": "not-an-email",
            "password": "short",
            "role": "admin",
        })
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.store.list("users"), [])

        valid = {
            "name": "Taylor",
            "email": "taylor@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "customer",
        }
        self.assertEqual(self.client.post("/register", data=valid).status_code, 303)
        duplicate = self.client.post("/register", data={**valid, "email": "TAYLOR@example.com"})
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn(b"already exists", duplicate.data)
        self.assertEqual(len(self.store.list("users")), 1)

    def test_provider_registration_requires_business_details(self):
        response = self.client.post("/register", data={
            "name": "Taylor",
            "email": "taylor@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.store.list("users"), [])
        self.assertEqual(len(self.store.list("providers")), 4)

    def test_registration_rejects_services_that_settings_cannot_represent(self):
        response = self.client.post("/register", data={
            "name": "Taylor",
            "email": "taylor@example.com",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
            "role": "provider",
            "business_name": "Taylor's Salon",
            "category": "Salon",
            "address": "123 Main Street, Seattle",
            "services": ",".join(["A" * 61] + ["Service"] * 20),
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"up to 20 services", response.data)
        self.assertEqual(len(self.store.list("users")), 0)

    def test_join_queue_leave_and_prevent_paused_provider(self):
        self.create_account()
        self.login_account("jamie@example.com")
        joined = self.client.post("/api/queues", json={"providerId": 1})
        self.assertEqual(joined.status_code, 201)
        queue = joined.json["queue"]
        self.assertEqual(queue["peopleAhead"], 0)
        self.assertEqual(self.store.get("providers", "1")["people"], 1)

        current = self.client.get("/api/queues/current")
        self.assertEqual([item["id"] for item in current.json["queues"]], [queue["id"]])
        left = self.client.delete(f"/api/queues/{queue['id']}")
        self.assertEqual(left.status_code, 200)
        self.assertEqual(self.store.get("providers", "1")["people"], 0)
        self.assertIsNone(self.store.get("queues", queue["id"]))

        self.assertEqual(self.client.patch("/api/providers/1", json={"status": "Paused"}).status_code, 403)
        provider = self.store.get("providers", "1")
        provider["status"] = "Paused"
        self.store.put("providers", "1", provider, provider)
        rejected = self.client.post("/api/queues", json={"providerId": 1})
        self.assertEqual(rejected.status_code, 409)

    def test_provider_status_controls_customer_join_and_multiple_queues(self):
        first_provider = self.create_account("provider", "first-provider@example.com")
        second_provider = self.create_account("provider", "second-provider@example.com")
        self.create_account("customer", "queue-customer@example.com")

        self.login_account("first-provider@example.com")
        provider_id = str(first_provider["providerId"])
        paused = self.client.patch(f"/api/providers/{provider_id}", json={"status": "Paused"})
        self.assertEqual(paused.status_code, 200)
        self.assertEqual(self.store.get("providers", provider_id)["status"], "Paused")

        self.login_account("queue-customer@example.com")
        paused_dashboard = self.client.get("/")
        self.assertIn(b"Queue paused", paused_dashboard.data)
        self.assertEqual(
            self.client.post("/api/queues", json={"providerId": first_provider["providerId"]}).status_code,
            409,
        )
        second_join = self.client.post("/api/queues", json={"providerId": second_provider["providerId"]})
        self.assertEqual(second_join.status_code, 201)
        second_queue_id = second_join.json["queue"]["id"]

        self.login_account("first-provider@example.com")
        reopened = self.client.patch(f"/api/providers/{provider_id}", json={"status": "Open"})
        self.assertEqual(reopened.status_code, 200)
        self.assertEqual(self.store.get("providers", provider_id)["status"], "Open")

        self.login_account("queue-customer@example.com")
        first_join = self.client.post("/api/queues", json={"providerId": first_provider["providerId"]})
        self.assertEqual(first_join.status_code, 201)
        # Joining another provider no longer leaves the earlier queue: the
        # customer now waits in both at once.
        self.assertIsNotNone(self.store.get("queues", second_queue_id))
        self.assertEqual(self.store.get("providers", str(second_provider["providerId"]))["people"], 1)
        self.assertEqual(self.store.get("providers", provider_id)["people"], 1)
        current = self.client.get("/api/queues/current")
        self.assertEqual(
            {str(item["providerId"]) for item in current.json["queues"]},
            {str(first_provider["providerId"]), str(second_provider["providerId"])},
        )

    def test_call_next_serves_oldest_and_updates_provider(self):
        provider_user_id = str(uuid4())
        provider_user = {
            "id": provider_user_id,
            "name": "Taylor Provider",
            "email": "taylor-provider@example.com",
            "phone": None,
            "role": "provider",
            "providerId": 1,
            "passwordHash": generate_password_hash("another-long-password"),
        }
        self.store.create("users", provider_user_id, provider_user, {key: value for key, value in provider_user.items() if key != "passwordHash"})
        provider = {"id": 1, "ownerId": provider_user_id, "name": "Sample", "status": "Open", "people": 2, "wait": 30, "serviceDuration": 15}
        self.store.put("providers", "1", provider, provider)
        customer_ids = [str(uuid4()), str(uuid4())]
        for customer_id in customer_ids:
            customer = {"id": customer_id, "name": "Queue Customer", "role": "customer", "passwordHash": "unused"}
            self.store.create("users", customer_id, customer, {key: value for key, value in customer.items() if key != "passwordHash"})
        for queue_id, created_at in [("later", "2026-01-02T00:00:00+00:00"), ("first", "2026-01-01T00:00:00+00:00")]:
            queue = {
                "id": queue_id,
                "customerId": customer_ids[0 if queue_id == "later" else 1],
                "providerId": 1,
                "status": "waiting",
                "createdAt": created_at,
            }
            self.store.put("queues", queue_id, queue, queue)

        self.login_account("taylor-provider@example.com")
        response = self.client.post("/api/providers/1/call-next")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.get("queues", "first")["status"], "serving")
        self.assertEqual(self.store.get("queues", "later")["status"], "waiting")
        self.assertEqual(response.json["providers"][0]["people"], 2)

        completed = self.client.patch("/api/providers/1/queues/first", json={"action": "complete"})
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(self.store.get("queues", "first")["status"], "completed")
        self.assertEqual(self.store.get("providers", "1")["people"], 1)

    def test_customer_can_login_save_favorites_and_see_live_queue_estimate(self):
        self.create_account()
        self.login_account("JAMIE@example.com")
        favorited = self.client.post("/api/favorites/1")
        self.assertEqual(favorited.status_code, 200)
        self.assertEqual(favorited.json["favoriteProviderIds"], ["1"])

        joined = self.client.post("/api/queues", json={"providerId": 1})
        self.assertEqual(joined.status_code, 201)
        current = self.client.get("/api/queues/current")
        self.assertEqual(current.status_code, 200)
        self.assertEqual(current.json["queues"][0]["position"], 1)
        self.assertEqual(current.json["queues"][0]["wait"], 0)
        landing = self.client.get("/")
        self.assertIn(b"Favorites", landing.data)
        self.assertIn(b"aria-pressed=\"true\"", landing.data)

        removed = self.client.delete("/api/favorites/1")
        self.assertEqual(removed.json["favoriteProviderIds"], [])

    def test_provider_settings_are_owner_only_and_update_listing(self):
        user = self.create_account("provider")
        self.login_account("jamie@example.com")
        provider_id = str(user["providerId"])
        updated = self.client.patch(f"/api/providers/{provider_id}", json={
            "name": "Jamie Studio",
            "category": "Healthcare",
            "address": "500 Pine Street",
            "description": "Thoughtful neighborhood care, with less waiting.",
            "contactEmail": "contact@jamie.example",
            "contactPhone": "98765 43210",
            "services": ["Consultation", "Follow-up"],
            "hours": "Mon-Fri 8 AM-5 PM",
            "serviceDuration": 25,
        })
        self.assertEqual(updated.status_code, 200)
        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["name"], "Jamie Studio")
        self.assertEqual(provider["serviceDuration"], 25)
        self.assertEqual(provider["services"], ["Consultation", "Follow-up"])
        self.assertEqual(provider["hours"], "Mon-Fri 8 AM-5 PM")
        self.assertEqual(provider["description"], "Thoughtful neighborhood care, with less waiting.")
        self.assertEqual(provider["contactEmail"], "contact@jamie.example")
        self.assertEqual(provider["contactPhone"], "+919876543210")
        public_provider = next(
            item for item in self.client.get("/api/providers").json
            if str(item["id"]) == provider_id
        )
        self.assertEqual(public_provider["contactEmail"], "contact@jamie.example")
        self.assertEqual(public_provider["contactPhone"], "+919876543210")
        listing = self.client.get("/")
        self.assertIn(b'mailto:contact@jamie.example', listing.data)
        self.assertIn(b'tel:+919876543210', listing.data)
        self.assertIn(b"Thoughtful neighborhood care, with less waiting.", listing.data)
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b'name="description"', dashboard.data)
        self.assertIn(b'Thoughtful neighborhood care, with less waiting.', dashboard.data)
        self.assertEqual(self.client.patch("/api/providers/1", json={"status": "Paused"}).status_code, 403)
        invalid = self.client.patch(f"/api/providers/{provider_id}", json={"serviceDuration": 181})
        self.assertEqual(invalid.status_code, 400)
        invalid_services = self.client.patch(f"/api/providers/{provider_id}", json={"services": [""]})
        self.assertEqual(invalid_services.status_code, 400)
        invalid_email = self.client.patch(f"/api/providers/{provider_id}", json={"contactEmail": "bad-email"})
        invalid_phone = self.client.patch(f"/api/providers/{provider_id}", json={"contactPhone": "555-0100"})
        invalid_description = self.client.patch(f"/api/providers/{provider_id}", json={"description": "x" * 161})
        self.assertEqual(invalid_email.status_code, 400)
        self.assertEqual(invalid_phone.status_code, 400)
        self.assertEqual(invalid_description.status_code, 400)

    def test_provider_can_set_time_per_service(self):
        user = self.create_account("provider")
        self.login_account("jamie@example.com")
        provider_id = str(user["providerId"])
        updated = self.client.patch(f"/api/providers/{provider_id}", json={
            "serviceDurations": {"Cut": 15, "Color": 45},
        })
        self.assertEqual(updated.status_code, 200)
        provider = self.store.get("providers", provider_id)
        # "Cut" matches the 15-minute average, so only "Color" needs storing.
        self.assertEqual(provider["serviceDurations"], {"Color": 45})
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b"Time per service", dashboard.data)
        self.assertIn(b'data-service="Color"', dashboard.data)
        self.assertIn(b'value="45"', dashboard.data)
        for payload in (
            {"serviceDurations": {"Color": 0}},
            {"serviceDurations": {"Color": 181}},
            {"serviceDurations": {"Color": "45"}},
            {"serviceDurations": ["Color"]},
        ):
            self.assertEqual(
                self.client.patch(f"/api/providers/{provider_id}", json=payload).status_code,
                400,
                payload,
            )
        # Times for services that do not exist are dropped, not stored.
        self.client.patch(f"/api/providers/{provider_id}", json={"serviceDurations": {"Massage": 30}})
        self.assertNotIn("serviceDurations", self.store.get("providers", provider_id))
        # Removing a service drops its stored time.
        self.client.patch(f"/api/providers/{provider_id}", json={"serviceDurations": {"Color": 45}})
        self.client.patch(f"/api/providers/{provider_id}", json={"services": ["Cut"]})
        self.assertNotIn("serviceDurations", self.store.get("providers", provider_id))

    def test_wait_estimates_use_each_services_time(self):
        provider_user = self.create_account("provider", "salon@example.com")
        provider_id = str(provider_user["providerId"])
        self.login_account("salon@example.com")
        updated = self.client.patch(f"/api/providers/{provider_id}", json={
            "services": ["Haircut", "Facial", "Eyebrow"],
            "serviceDurations": {"Facial": 45, "Eyebrow": 5},
        })
        self.assertEqual(updated.status_code, 200)
        # Customers see the configured times before joining.
        walk_in = self.client.get(f"/providers/{provider_id}/walk-in")
        self.assertIn(b">45 min<", walk_in.data)
        self.assertIn(b">5 min<", walk_in.data)

        self.create_account("customer", "ana@example.com")
        self.login_account("ana@example.com")
        first = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Facial"]})
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.json["queue"]["wait"], 0)
        listing = self.client.get("/")
        self.assertIn(b'data-minutes="45"', listing.data)

        self.create_account("customer", "ben@example.com")
        self.login_account("ben@example.com")
        second = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Haircut"]})
        self.assertEqual(second.status_code, 201)
        # Haircut falls back to the 15-minute average, but Ben waits behind
        # Ana's 45-minute Facial — not behind one 15-minute average slot.
        self.assertEqual(second.json["queue"]["wait"], 45)
        current = self.client.get("/api/queues/current")
        self.assertEqual(current.json["queues"][0]["wait"], 45)
        self.assertEqual(current.json["queues"][0]["peopleAhead"], 1)

        self.create_account("customer", "cyd@example.com")
        self.login_account("cyd@example.com")
        third = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Haircut", "Facial"]})
        self.assertEqual(third.status_code, 201)
        self.assertEqual(third.json["queue"]["wait"], 60)

        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["people"], 3)
        self.assertEqual(provider["wait"], 120)

        self.login_account("salon@example.com")
        queues = self.client.get(f"/api/providers/{provider_id}/queues?status=active").json["queues"]
        by_service = {entry["service"]: entry for entry in queues}
        self.assertEqual(by_service["Facial"]["duration"], 45)
        self.assertEqual(by_service["Facial"]["estimatedWait"], 0)
        self.assertEqual(by_service["Haircut"]["duration"], 15)
        self.assertEqual(by_service["Haircut"]["estimatedWait"], 45)
        self.assertEqual(by_service["Haircut, Facial"]["duration"], 60)
        self.assertEqual(by_service["Haircut, Facial"]["estimatedWait"], 60)

    def test_provider_can_update_listing_photo_and_only_owner_can_upload(self):
        owner = self.create_account("provider", "photo-owner@example.com")
        other_owner = self.create_account("provider", "photo-other@example.com")
        provider_id = str(owner["providerId"])
        self.login_account("photo-owner@example.com")
        page = self.client.get("/?view=provider")
        self.assertIn(b'name="description"', page.data)
        self.assertIn(b'id="provider-photo-form"', page.data)
        self.assertIn(b'name="contactEmail"', page.data)
        self.assertIn(b'name="contactPhone"', page.data)
        self.assertIn(b'name="services"', page.data)
        self.assertNotIn(b'name="hours"', page.data)
        self.assertIn(b'name="operationDays"', page.data)
        self.assertIn(b'name="serviceDuration"', page.data)

        image_buffer = BytesIO()
        Image.new("RGB", (40, 30), color=(40, 100, 60)).save(image_buffer, format="PNG")
        image_buffer.seek(0)
        uploaded = self.client.post(
            f"/api/providers/{provider_id}/photo",
            data={"photo": (image_buffer, "business.png", "image/png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.get_data(as_text=True))
        photo_id = uploaded.json["provider"]["photoId"]
        # Photos are stored in the database (provider_photos), not as
        # local files, so they survive hosts with ephemeral disks.
        self.assertIsNotNone(self.store.get("provider_photos", photo_id.removesuffix(".jpg")))
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertIn(photo_id.encode(), self.client.get("/").data)

        invalid = self.client.post(
            f"/api/providers/{provider_id}/photo",
            data={"photo": (BytesIO(b"not an image"), "business.png", "image/png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.store.get("providers", provider_id)["photoId"], photo_id)

        self.login_account("photo-other@example.com")
        image_buffer = BytesIO()
        Image.new("RGB", (20, 20), color=(70, 90, 110)).save(image_buffer, format="JPEG")
        image_buffer.seek(0)
        forbidden = self.client.post(
            f"/api/providers/{provider_id}/photo",
            data={"photo": (image_buffer, "other.jpg", "image/jpeg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(self.store.get("providers", provider_id)["photoId"], photo_id)

    def test_provider_cannot_manage_another_provider_or_queue(self):
        owner_one = self.create_account("provider", "one@example.com")
        owner_two = self.create_account("provider", "two@example.com")
        customer = self.create_account("customer", "queue-customer@example.com")
        self.login_account("queue-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": owner_one["providerId"]})
        queue_id = joined.json["queue"]["id"]

        self.login_account("two@example.com")
        forbidden_settings = self.client.patch(f"/api/providers/{owner_one['providerId']}", json={"status": "Paused"})
        forbidden_queue = self.client.patch(
            f"/api/providers/{owner_one['providerId']}/queues/{queue_id}",
            json={"action": "serve"},
        )
        self.assertEqual(forbidden_settings.status_code, 403)
        self.assertEqual(forbidden_queue.status_code, 403)
        self.assertNotEqual(owner_one["providerId"], owner_two["providerId"])
        self.assertEqual(self.store.get("queues", queue_id)["status"], "waiting")

    def test_provider_adds_walkin_with_private_contact_and_owner_only_access(self):
        owner = self.create_account("provider", "walkin-owner@example.com")
        other_owner = self.create_account("provider", "walkin-other@example.com")
        self.login_account("walkin-owner@example.com")
        provider_id = str(owner["providerId"])

        added = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Walk-in Visitor",
            "email": "visitor@example.com",
            "phone": "98765 43210",
            "address": "7 Pine Street",
            "service": "Cut",
        })
        self.assertEqual(added.status_code, 201)
        queue = added.json["queue"]
        self.assertEqual(queue["status"], "waiting")
        self.assertEqual(queue["source"], "walk-in")
        self.assertEqual(queue["email"], "visitor@example.com")
        self.assertEqual(queue["phone"], "+919876543210")
        self.assertEqual(queue["address"], "7 Pine Street")
        self.assertEqual(queue["service"], "Cut")
        self.assertEqual(self.store.get("queues", queue["id"])["customerName"], "Walk-in Visitor")
        self.assertEqual(self.store.get("providers", provider_id)["people"], 1)

        private_queues = self.client.get(f"/api/providers/{provider_id}/queues")
        self.assertEqual(private_queues.status_code, 200)
        self.assertEqual(private_queues.json["queues"][0]["customerPhone"], "+919876543210")
        self.assertEqual(private_queues.json["queues"][0]["customerEmail"], "visitor@example.com")
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b"Walk-in Visitor", dashboard.data)
        self.assertIn(b"visitor@example.com", dashboard.data)
        self.assertIn(b"+919876543210", dashboard.data)
        self.assertIn(b'data-queue-filter="completed"', dashboard.data)

        public_providers = self.client.get("/api/providers")
        self.assertNotIn(b"visitor@example.com", public_providers.data)
        self.assertNotIn(b"+919876543210", public_providers.data)
        discovery = self.client.get("/")
        self.assertNotIn(b"visitor@example.com", discovery.data)
        self.assertNotIn(b"+919876543210", discovery.data)

        # Contact details are optional now: a name alone is enough, and
        # even a blank name works (the token number identifies them).
        no_contact = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Missing contact",
            "service": "Cut",
        })
        self.assertEqual(no_contact.status_code, 201)
        self.assertEqual(no_contact.json["queue"]["tokenNumber"], 2)
        blank = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "service": "Cut",
        })
        self.assertEqual(blank.status_code, 201)
        self.assertEqual(blank.json["queue"]["customerName"], "Token 3")
        self.assertEqual(len(self.store.list("queues")), 3)

        self.login_account("walkin-other@example.com")
        forbidden_add = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Not authorized",
            "phone": "+12065550198",
            "service": "Cut",
        })
        forbidden_list = self.client.get(f"/api/providers/{provider_id}/queues")
        self.assertEqual(forbidden_add.status_code, 403)
        self.assertEqual(forbidden_list.status_code, 403)
        self.assertEqual(
            self.client.get(f"/api/providers/{provider_id}/queues?status=completed").status_code,
            403,
        )
        self.assertEqual(len(self.store.list("queues")), 3)

        self.login_account("walkin-owner@example.com")
        started = self.client.post(f"/api/providers/{provider_id}/call-next")
        self.assertEqual(started.status_code, 200)
        self.assertEqual(self.store.get("queues", queue["id"])["status"], "serving")
        completed = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue['id']}",
            json={"action": "complete"},
        )
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(self.store.get("queues", queue["id"])["status"], "completed")
        self.assertEqual(self.store.get("providers", provider_id)["people"], 2)
        completed_history = self.client.get(f"/api/providers/{provider_id}/queues?status=completed")
        self.assertEqual(completed_history.status_code, 200)
        self.assertEqual([entry["id"] for entry in completed_history.json["queues"]], [queue["id"]])
        self.assertEqual(completed_history.json["queues"][0]["customerEmail"], "visitor@example.com")
        self.assertTrue(completed_history.json["queues"][0]["completedAt"])
        remaining = self.client.get(f"/api/providers/{provider_id}/queues").json["queues"]
        self.assertEqual(
            [entry["customerName"] for entry in remaining],
            ["Missing contact", "Token 3"],
        )
        self.assertEqual(
            self.client.get(f"/api/providers/{provider_id}/queues?status=unknown").status_code,
            400,
        )

    def test_queue_service_transitions_reject_invalid_actions(self):
        provider_user = self.create_account("provider", "provider@example.com")
        self.create_account("customer", "first@example.com")
        self.create_account("customer", "second@example.com")
        provider_id = provider_user["providerId"]
        self.login_account("first@example.com")
        first = self.client.post("/api/queues", json={"providerId": provider_id}).json["queue"]
        self.login_account("second@example.com")
        second = self.client.post("/api/queues", json={"providerId": provider_id}).json["queue"]

        self.login_account("provider@example.com")
        out_of_order = self.client.patch(
            f"/api/providers/{provider_id}/queues/{second['id']}",
            json={"action": "serve"},
        )
        self.assertEqual(out_of_order.status_code, 200)
        already_serving = self.client.patch(
            f"/api/providers/{provider_id}/queues/{first['id']}",
            json={"action": "serve"},
        )
        complete_waiting = self.client.patch(
            f"/api/providers/{provider_id}/queues/{first['id']}",
            json={"action": "complete"},
        )
        self.assertEqual(already_serving.status_code, 409)
        self.assertEqual(complete_waiting.status_code, 409)
        self.assertEqual(self.store.get("queues", second["id"])["status"], "serving")
        self.assertEqual(self.store.get("queues", first["id"])["status"], "waiting")

    def test_wait_estimate_updates_after_provider_completes_service(self):
        provider_user = self.create_account("provider", "provider@example.com")
        provider_id = provider_user["providerId"]
        first_customer = self.create_account("customer", "first@example.com")
        second_customer = self.create_account("customer", "second@example.com")

        self.login_account("first@example.com")
        first_join = self.client.post("/api/queues", json={"providerId": provider_id})
        self.assertEqual(first_join.status_code, 201)
        self.login_account("second@example.com")
        second_join = self.client.post("/api/queues", json={"providerId": provider_id})
        self.assertEqual(second_join.status_code, 201)
        self.assertEqual(second_join.json["queue"]["wait"], 15)

        self.login_account("provider@example.com")
        serving = self.client.post(f"/api/providers/{provider_id}/call-next")
        self.assertEqual(serving.status_code, 200)
        first_queue_id = serving.json["queue"]["id"]
        self.assertEqual(serving.json["queue"]["customerId"], first_customer["id"])
        completed = self.client.patch(
            f"/api/providers/{provider_id}/queues/{first_queue_id}",
            json={"action": "complete"},
        )
        self.assertEqual(completed.status_code, 200)

        self.login_account("second@example.com")
        current = self.client.get("/api/queues/current")
        self.assertEqual(len(current.json["queues"]), 1)
        self.assertEqual(current.json["queues"][0]["customerId"], second_customer["id"])
        self.assertEqual(current.json["queues"][0]["position"], 1)
        self.assertEqual(current.json["queues"][0]["wait"], 0)

    def test_login_accepts_phone_and_bad_credentials_fail(self):
        self.create_account(identifier="+12065550134")
        self.login_account("+1 (206) 555-0134")
        bad = self.client.post("/login", data={
            "identifier": "+12065550134",
            "password": "not-the-password",
        })
        self.assertEqual(bad.status_code, 401)

    def test_indian_phone_defaults_apply_to_registration_login_and_password_reset(self):
        registered = self.client.post("/register", data={
            "name": "Asha Customer",
            "email": "asha@example.com",
            "phone": "98765 43210",
            "password": "a-long-test-password",
            "confirm_password": "a-long-test-password",
            "role": "customer",
        })
        self.assertEqual(registered.status_code, 303)
        account = self.store.list("users")[0]
        self.assertEqual(account["phone"], "+919876543210")

        self.login_account("09876543210", password="a-long-test-password")
        self.assertEqual(self.client.get("/").status_code, 200)

        self.client.post("/logout")
        reset_page = self.client.get("/reset-password")
        reset_token = re.search(rb'name="csrf-token" content="([^"]+)"', reset_page.data).group(1).decode()
        self.client.environ_base["HTTP_X_CSRF_TOKEN"] = reset_token
        reset = self.client.post("/reset-password", data={
            "identifier": "9876543210",
            "old_password": "a-long-test-password",
            "password": "another-long-password",
            "confirm_password": "another-long-password",
        })
        self.assertEqual(reset.status_code, 200)
        self.assertTrue(check_password_hash(
            self.store.get("users", account["id"])["passwordHash"],
            "another-long-password",
        ))
        self.login_account("+91 98765 43210", password="another-long-password")

    def test_password_reset_requires_current_password_and_updates_password(self):
        response = self.client.post("/register", data={
            "name": "Jamie Rivera",
            "email": "jamie@example.com",
            "phone": "+1 206 555 0134",
            "password": "old-long-password",
            "confirm_password": "old-long-password",
            "role": "customer",
        })
        self.assertEqual(response.status_code, 303)
        record = self.store.get("users", self.store.list("users")[0]["id"])
        old_hash = record["passwordHash"]

        page = self.client.get("/reset-password")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Reset password", page.data)
        self.assertIn(b"Email or phone number", page.data)
        self.assertIn(b"Current password", page.data)

        # Wrong current password: clear error, password unchanged.
        mismatch = self.client.post("/reset-password", data={
            "identifier": "jamie@example.com",
            "old_password": "not-the-password",
            "password": "new-long-password",
            "confirm_password": "new-long-password",
        })
        self.assertEqual(mismatch.status_code, 401)
        self.assertIn(b"Email/phone or current password is incorrect.", mismatch.data)
        self.assertEqual(self.store.get("users", record["id"])["passwordHash"], old_hash)

        # Unknown identifier: same error, nothing changes.
        unknown = self.client.post("/reset-password", data={
            "identifier": "nobody@example.com",
            "old_password": "old-long-password",
            "password": "new-long-password",
            "confirm_password": "new-long-password",
        })
        self.assertEqual(unknown.status_code, 401)
        self.assertEqual(self.store.get("users", record["id"])["passwordHash"], old_hash)

        # Correct current password via the email identifier (any case).
        reset = self.client.post("/reset-password", data={
            "identifier": "JAMIE@example.com",
            "old_password": "old-long-password",
            "password": "new-long-password",
            "confirm_password": "new-long-password",
        })
        self.assertEqual(reset.status_code, 200)
        self.assertIn(b"Your password has been changed.", reset.data)
        updated_record = self.store.get("users", record["id"])
        self.assertNotEqual(updated_record["passwordHash"], old_hash)
        self.assertTrue(check_password_hash(updated_record["passwordHash"], "new-long-password"))
        self.assertNotIn("passwordHash", self.store.list("users")[0])
        self.login_account("jamie@example.com", password="new-long-password")

    def test_password_reset_rejects_mismatched_confirmation(self):
        response = self.client.post("/reset-password", data={
            "identifier": "jamie@example.com",
            "old_password": "old-long-password",
            "password": "new-long-password",
            "confirm_password": "another-long-password",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"The passwords do not match", response.data)
        self.assertEqual(self.store.list("users"), [])

    def test_login_csrf_failure_renders_login_form_and_success_rotates_token(self):
        self.create_account()
        page = self.client.get("/login")
        token = re.search(rb'name="csrf-token" content="([^"]+)"', page.data).group(1).decode()
        invalid = self.client.post(
            "/login",
            data={"identifier": "jamie@example.com", "password": "wrong"},
            headers={"X-CSRF-Token": "invalid-token"},
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertIn(b"Email address or phone number", invalid.data)
        self.assertNotIn(b"Create your account", invalid.data)

        logged_in = self.client.post("/login", data={
            "identifier": "jamie@example.com",
            "password": "another-long-password",
            "csrf_token": token,
        })
        self.assertEqual(logged_in.status_code, 303)
        with self.client.session_transaction() as browser_session:
            self.assertNotEqual(browser_session["csrf_token"], token)
            self.assertTrue(browser_session.get("user_id"))

    def test_mutating_api_requires_csrf_token_and_signed_in_role(self):
        no_token = self.client.post("/api/queues", json={"providerId": 1}, headers={"X-CSRF-Token": ""})
        self.assertEqual(no_token.status_code, 400)
        self.assertEqual(no_token.json["error"], "The request token is missing or invalid. Refresh and retry.")

        not_logged_in = self.client.post("/api/queues", json={"providerId": 1})
        self.assertEqual(not_logged_in.status_code, 401)

    def test_logout_clears_session_and_provider_view_requires_login(self):
        self.create_account()
        self.login_account("jamie@example.com")
        signed_out = self.client.post("/logout")
        self.assertEqual(signed_out.status_code, 303)
        self.assertEqual(self.client.get("/?view=provider").status_code, 302)
        self.assertIn("/login", self.client.get("/?view=provider").headers["Location"])
        self.assertEqual(self.client.post("/logout").status_code, 400)

    def test_provider_page_uses_one_status_region_and_login_link_is_present(self):
        self.create_account("provider")
        self.login_account("jamie@example.com")
        page = self.client.get("/?view=provider")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.data.count(b'id="provider-settings-notice"'), 1)
        self.assertNotIn(b'id="provider-notice"', page.data)

        self.client.post("/logout")
        register = self.client.get("/register?created=1")
        self.assertIn(b"Log in to YouAreNext", register.data)
        self.assertNotIn(b"will be added separately", register.data)

    def relogin(self, identifier):
        # After a logout the session CSRF token is regenerated; refresh the
        # header token from a fresh page so it does not shadow the form token.
        page = self.client.get("/login")
        token = re.search(rb'name="csrf-token" content="([^"]+)"', page.data).group(1).decode()
        self.client.environ_base["HTTP_X_CSRF_TOKEN"] = token
        return self.login_account(identifier)

    def fresh_csrf(self):
        # After a logout the session has no CSRF token until a page is
        # fetched; sync the header token so form posts are accepted again.
        page = self.client.get("/register")
        token = re.search(rb'name="csrf-token" content="([^"]+)"', page.data).group(1).decode()
        self.client.environ_base["HTTP_X_CSRF_TOKEN"] = token

    def day_zone(self):
        # Pick a supported timezone whose local time is comfortably inside
        # one day, so open/close windows computed from "now" never cross
        # midnight during the test.
        from zoneinfo import ZoneInfo

        for name in ("Asia/Kolkata", "UTC", "Europe/London", "America/New_York", "America/Los_Angeles"):
            local_now = datetime.now(ZoneInfo(name))
            if 6 <= local_now.hour <= 16:
                return name, local_now
        raise AssertionError("No usable timezone found")

    def set_provider_hours(self, provider_id, **overrides):
        zone_name, local_now = self.day_zone()
        settings = {
            "openTime": (local_now - timedelta(hours=2)).strftime("%H:%M"),
            "closeTime": (local_now + timedelta(hours=2)).strftime("%H:%M"),
            "timezone": zone_name,
            "bufferMinutes": 60,
            "carryForwardQueue": False,
        }
        settings.update(overrides)
        return self.client.patch(f"/api/providers/{provider_id}", json=settings)

    def test_provider_day_settings_validation_and_dashboard(self):
        provider_user = self.create_account("provider", "hours-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.relogin("hours-owner@example.com")

        only_open = self.client.patch(f"/api/providers/{provider_id}", json={"openTime": "09:00"})
        self.assertEqual(only_open.status_code, 400)
        backwards = self.client.patch(
            f"/api/providers/{provider_id}",
            json={"openTime": "18:00", "closeTime": "09:00"},
        )
        self.assertEqual(backwards.status_code, 400)
        bad_buffer = self.client.patch(f"/api/providers/{provider_id}", json={"bufferMinutes": 500})
        self.assertEqual(bad_buffer.status_code, 400)

        saved = self.set_provider_hours(provider_id)
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["bufferMinutes"], 60)
        self.assertFalse(provider["carryForwardQueue"])
        self.assertIn("openTime", provider)

        page = self.client.get("/?view=provider")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Dequeued", page.data)
        self.assertIn(b'name="openTime"', page.data)
        self.assertIn(b'name="carryForwardQueue"', page.data)
        self.assertIn(b"PREDICTED", page.data)
        self.assertIn(b"data-i18n-name", page.data)

    def test_capacity_buffer_waitlist_and_promotion(self):
        provider_user = self.create_account("provider", "capacity-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.relogin("capacity-owner@example.com")
        self.assertEqual(
            self.client.patch(f"/api/providers/{provider_id}", json={"serviceDuration": 5}).status_code,
            200,
        )
        zone_name, local_now = self.day_zone()
        saved = self.client.patch(f"/api/providers/{provider_id}", json={
            "openTime": (local_now - timedelta(hours=1)).strftime("%H:%M"),
            "closeTime": (local_now + timedelta(minutes=13)).strftime("%H:%M"),
            "timezone": zone_name,
            "bufferMinutes": 0,
        })
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
        self.client.post("/logout")

        queue_ids = []
        for index in range(3):
            email = f"capacity-customer-{index}@example.com"
            self.fresh_csrf()
            self.create_account("customer", email)
            self.relogin(email)
            joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
            self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
            queue_ids.append(joined.json["queue"]["id"])
            if index < 2:
                self.assertFalse(joined.json["queue"]["buffer"])
            self.client.post("/logout")

        # Third join exceeds today's remaining minutes: buffer waitlist.
        third = self.store.get("queues", queue_ids[2])
        self.assertTrue(third["buffer"])
        self.assertIn("predictedTurnAt", third)

        self.relogin("capacity-customer-2@example.com")
        current = self.client.get("/api/queues/current")
        self.assertTrue(current.json["queues"][0]["buffer"])
        landing = self.client.get("/")
        self.assertIn(b"BUFFER WAITLIST", landing.data)
        self.assertIn(b"Predicted turn", landing.data)
        self.assertIn(b'id="refresh-my-queue"', landing.data)
        self.client.post("/logout")

        # Serving and completing the first customer frees capacity, and the
        # buffer entry is promoted into the regular queue.
        self.relogin("capacity-owner@example.com")
        served = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_ids[0]}",
            json={"action": "serve"},
        )
        self.assertEqual(served.status_code, 200, served.get_data(as_text=True))
        completed = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_ids[0]}",
            json={"action": "complete"},
        )
        self.assertEqual(completed.status_code, 200, completed.get_data(as_text=True))
        self.assertFalse(self.store.get("queues", queue_ids[2])["buffer"])

    def test_remove_restore_and_dequeued_tab(self):
        provider_user = self.create_account("provider", "remove-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.create_account("customer", "remove-customer@example.com")
        self.relogin("remove-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        queue_id = joined.json["queue"]["id"]
        self.client.post("/logout")

        self.relogin("remove-owner@example.com")
        removed = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_id}",
            json={"action": "remove", "reason": "no_show"},
        )
        self.assertEqual(removed.status_code, 200, removed.get_data(as_text=True))
        entry = self.store.get("queues", queue_id)
        self.assertEqual(entry["status"], "no_show")
        self.assertEqual(entry["removeReason"], "no_show")

        dequeued = self.client.get(f"/api/providers/{provider_id}/queues?status=dequeued")
        self.assertEqual([item["id"] for item in dequeued.json["queues"]], [queue_id])
        active = self.client.get(f"/api/providers/{provider_id}/queues?status=active")
        self.assertEqual(active.json["queues"], [])

        restored = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_id}",
            json={"action": "restore"},
        )
        self.assertEqual(restored.status_code, 200, restored.get_data(as_text=True))
        self.assertEqual(self.store.get("queues", queue_id)["status"], "waiting")
        active = self.client.get(f"/api/providers/{provider_id}/queues?status=active")
        self.assertEqual([item["id"] for item in active.json["queues"]], [queue_id])

    def test_day_rollover_clears_or_carries_waiting_entries(self):
        from zoneinfo import ZoneInfo

        provider_user = self.create_account("provider", "rollover-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.relogin("rollover-owner@example.com")
        saved = self.set_provider_hours(provider_id, openTime="00:00", closeTime="23:59")
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
        zone_name = self.store.get("providers", provider_id)["timezone"]
        self.client.post("/logout")

        self.fresh_csrf()
        self.create_account("customer", "rollover-customer@example.com")
        self.relogin("rollover-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        queue_id = joined.json["queue"]["id"]
        self.client.post("/logout")

        # Age the entry to yesterday in the provider's timezone.
        entry = self.store.get("queues", queue_id)
        joined_local = datetime.now(ZoneInfo(zone_name)) - timedelta(days=1)
        entry["createdAt"] = joined_local.astimezone(timezone.utc).isoformat()
        self.store.put("queues", queue_id, entry, entry)

        self.relogin("rollover-owner@example.com")
        dequeued = self.client.get(f"/api/providers/{provider_id}/queues?status=dequeued")
        self.assertEqual([item["id"] for item in dequeued.json["queues"]], [queue_id])
        self.assertEqual(dequeued.json["queues"][0]["removeReason"], "day_end")

        # With carry-forward on, a stale entry stays in the queue, flagged.
        restored = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_id}",
            json={"action": "restore"},
        )
        self.assertEqual(restored.status_code, 200)
        entry = self.store.get("queues", queue_id)
        entry["createdAt"] = joined_local.astimezone(timezone.utc).isoformat()
        self.store.put("queues", queue_id, entry, entry)
        self.assertEqual(
            self.client.patch(
                f"/api/providers/{provider_id}",
                json={"carryForwardQueue": True},
            ).status_code,
            200,
        )
        active = self.client.get(f"/api/providers/{provider_id}/queues?status=active")
        self.assertEqual([item["id"] for item in active.json["queues"]], [queue_id])
        self.assertTrue(active.json["queues"][0]["carriedOver"])

    def test_measured_service_times_drive_predictions_and_are_logged(self):
        provider_user = self.create_account("provider", "stats-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.create_account("customer", "stats-customer@example.com")

        for _ in range(3):
            self.relogin("stats-customer@example.com")
            joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
            self.assertEqual(joined.status_code, 201)
            self.assertEqual(joined.json["queue"]["predictedWaitMinutes"], 0)
            queue_id = joined.json["queue"]["id"]
            self.client.post("/logout")
            self.relogin("stats-owner@example.com")
            with self.assertLogs("smartqueue", level="INFO") as captured:
                served = self.client.patch(
                    f"/api/providers/{provider_id}/queues/{queue_id}",
                    json={"action": "serve"},
                )
                self.assertEqual(served.status_code, 200)
            messages = [record.getMessage() for record in captured.records]
            self.assertTrue(any(m.startswith("queue.prediction_outcome") for m in messages))
            completed = self.client.patch(
                f"/api/providers/{provider_id}/queues/{queue_id}",
                json={"action": "complete"},
            )
            self.assertEqual(completed.status_code, 200)
            self.client.post("/logout")

        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["serviceStats"]["Cut"]["count"], 3)
        self.assertEqual(provider["overallStats"]["count"], 3)

        # With three measured (near-instant) services, the estimate for the
        # next Cut is the measured ~1 minute, not the configured 15.
        self.relogin("stats-owner@example.com")
        walk_in = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Walk In", "phone": "98765 43210", "service": "Cut",
        })
        self.assertEqual(walk_in.status_code, 201, walk_in.get_data(as_text=True))
        self.relogin("stats-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        self.assertEqual(joined.status_code, 201)
        self.assertEqual(joined.json["queue"]["predictedWaitMinutes"], 1)

    def test_forgotten_completion_does_not_poison_wait_estimates(self):
        provider_user = self.create_account("provider", "forgot-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.create_account("customer", "forgot-customer@example.com")

        self.relogin("forgot-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        self.assertEqual(joined.status_code, 201)
        queue_id = joined.json["queue"]["id"]
        self.client.post("/logout")
        self.relogin("forgot-owner@example.com")
        served = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_id}",
            json={"action": "serve"},
        )
        self.assertEqual(served.status_code, 200)
        # The shop forgets to complete the visit for three days.
        entry = self.store.get("queues", queue_id)
        started = datetime.fromisoformat(entry["startedAt"]) - timedelta(days=3)
        entry["startedAt"] = started.isoformat()
        self.store.put("queues", queue_id, entry, entry)
        completed = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_id}",
            json={"action": "complete"},
        )
        self.assertEqual(completed.status_code, 200)

        provider = self.store.get("providers", provider_id)
        self.assertFalse(provider.get("overallStats"))
        self.assertFalse(provider.get("serviceStats"))

    def test_poisoned_stored_averages_fall_back_to_configured_times(self):
        provider_user = self.create_account("provider", "poison-owner@example.com")
        provider_id = str(provider_user["providerId"])
        # Simulate averages poisoned before the cap existed (the live
        # Mangalam listing showed a ~3851-minute estimated wait).
        provider = self.store.get("providers", provider_id)
        provider["overallStats"] = {"avg": 3850.9, "count": 3}
        provider["serviceStats"] = {"Cut": {"avg": 4993.6, "count": 3}}
        self.store.put("providers", provider_id, provider, provider)

        self.relogin("poison-owner@example.com")
        walk_in = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Walk In", "service": "Cut",
        })
        self.assertEqual(walk_in.status_code, 201, walk_in.get_data(as_text=True))
        queues = self.client.get(f"/api/providers/{provider_id}/queues").json["queues"]
        self.assertEqual(queues[0]["duration"], 15)
        # Stored metrics go stale; public listings must recompute live.
        provider = self.store.get("providers", provider_id)
        provider["wait"] = 3851
        provider["people"] = 99
        self.store.put("providers", provider_id, provider, provider)
        listed = next(
            item for item in self.client.get("/api/providers").json
            if str(item["id"]) == provider_id
        )
        self.assertEqual(listed["wait"], 15)
        self.assertEqual(listed["people"], 1)
        home = self.client.get("/")
        self.assertNotIn(b"3851", home.data)

    def test_hindi_name_transliteration_assets(self):
        script = self.client.get("/static/i18n.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn(b"transliterateName", script.data)
        self.assertIn(b"data-i18n-name", script.data)
        self.assertIn("कुमार".encode(), script.data)
        app_script = self.client.get("/static/app.js")
        self.assertEqual(app_script.status_code, 200)
        self.assertIn(b"refresh-my-queue", app_script.data)
        self.assertIn(b"refresh-dashboard", app_script.data)
        self.assertIn(b"300000", app_script.data)

    def test_multi_staff_serving_up_to_staff_count(self):
        provider_user = self.create_account("provider", "staff-owner@example.com")
        provider_id = str(provider_user["providerId"])
        queue_ids = []
        for index in range(3):
            email = f"staff-customer-{index}@example.com"
            self.fresh_csrf()
            self.create_account("customer", email)
            self.relogin(email)
            joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
            self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
            queue_ids.append(joined.json["queue"]["id"])
            self.client.post("/logout")

        def serve(queue_id):
            return self.client.patch(
                f"/api/providers/{provider_id}/queues/{queue_id}",
                json={"action": "serve"},
            )

        self.relogin("staff-owner@example.com")
        # Default is one at a time.
        self.assertEqual(serve(queue_ids[0]).status_code, 200)
        blocked = serve(queue_ids[1])
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("All your staff are busy", blocked.get_data(as_text=True))

        # Staff count validates and persists.
        self.assertEqual(
            self.client.patch(f"/api/providers/{provider_id}", json={"staffCount": 0}).status_code, 400
        )
        self.assertEqual(
            self.client.patch(f"/api/providers/{provider_id}", json={"staffCount": 21}).status_code, 400
        )
        saved = self.client.patch(f"/api/providers/{provider_id}", json={"staffCount": 2})
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
        self.assertEqual(self.store.get("providers", provider_id)["staffCount"], 2)

        # Two can now be served in parallel; the third still waits.
        self.assertEqual(serve(queue_ids[1]).status_code, 200)
        self.assertEqual(serve(queue_ids[2]).status_code, 409)
        call_next = self.client.post(f"/api/providers/{provider_id}/call-next")
        self.assertEqual(call_next.status_code, 409)

        # Completing one frees a slot for the third customer.
        completed = self.client.patch(
            f"/api/providers/{provider_id}/queues/{queue_ids[0]}",
            json={"action": "complete"},
        )
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(serve(queue_ids[2]).status_code, 200)

        page = self.client.get("/?view=provider")
        self.assertIn(b'name="staffCount"', page.data)
        self.assertIn(b'data-staff-count="2"', page.data)
        self.assertIn(b'id="reports-card"', page.data)
        self.assertIn(b'id="refresh-dashboard"', page.data)

    def test_multi_staff_migration_drops_one_serving_index(self):
        migration = Path("migrations/003_multi_staff_serving.sql").read_text()
        self.assertIn("DROP INDEX IF EXISTS queue_one_serving_visit_per_provider", migration)

    def test_customer_review_updates_provider_rating(self):
        provider_user = self.create_account("provider", "review-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.client.post("/logout")
        self.fresh_csrf()
        self.create_account("customer", "review-customer@example.com")
        self.relogin("review-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
        visit_id = joined.json["queue"]["id"]

        # A waiting visit cannot be reviewed yet.
        early = self.client.post(
            f"/api/providers/{provider_id}/reviews", json={"visitId": visit_id, "rating": 5}
        )
        self.assertEqual(early.status_code, 409)
        self.client.post("/logout")

        # The provider serves and completes the visit.
        self.relogin("review-owner@example.com")
        served = self.client.patch(
            f"/api/providers/{provider_id}/queues/{visit_id}", json={"action": "serve"}
        )
        self.assertEqual(served.status_code, 200, served.get_data(as_text=True))
        completed = self.client.patch(
            f"/api/providers/{provider_id}/queues/{visit_id}", json={"action": "complete"}
        )
        self.assertEqual(completed.status_code, 200, completed.get_data(as_text=True))
        self.client.post("/logout")

        # Another customer cannot review this visit.
        self.fresh_csrf()
        self.create_account("customer", "review-other@example.com")
        self.relogin("review-other@example.com")
        forbidden = self.client.post(
            f"/api/providers/{provider_id}/reviews", json={"visitId": visit_id, "rating": 1}
        )
        self.assertEqual(forbidden.status_code, 403)
        self.client.post("/logout")

        # The visit's own customer reviews it; the listing rating updates.
        self.relogin("review-customer@example.com")
        created = self.client.post(
            f"/api/providers/{provider_id}/reviews",
            json={"visitId": visit_id, "rating": 5, "comment": "Great cut"},
        )
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        self.assertEqual(created.json["rating"], 5.0)
        self.assertEqual(created.json["reviews"], 1)
        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["rating"], 5.0)
        self.assertEqual(provider["reviews"], 1)

        # One review per visit, and ratings must be 1-5.
        duplicate = self.client.post(
            f"/api/providers/{provider_id}/reviews", json={"visitId": visit_id, "rating": 4}
        )
        self.assertEqual(duplicate.status_code, 409)
        bad = self.client.post(
            f"/api/providers/{provider_id}/reviews", json={"visitId": visit_id, "rating": 9}
        )
        self.assertEqual(bad.status_code, 400)

        # The public list shows the review, and the home page shows the
        # visit as already rated.
        listed = self.client.get(f"/api/providers/{provider_id}/reviews")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json["total"], 1)
        self.assertEqual(listed.json["reviews"][0]["comment"], "Great cut")
        self.assertEqual(listed.json["reviews"][0]["rating"], 5)
        home = self.client.get("/")
        self.assertIn(b"You rated this visit", home.data)

        # Migration 006 creates the backing table.
        migration = Path("migrations/006_customer_reviews.sql").read_text()
        self.assertIn("customer_reviews", migration)

    def test_review_prompt_tab_and_dismiss(self):
        provider_user = self.create_account("provider", "dismiss-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.client.post("/logout")
        self.fresh_csrf()
        self.create_account("customer", "dismiss-customer@example.com")
        self.relogin("dismiss-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
        visit_id = joined.json["queue"]["id"]
        self.client.post("/logout")
        self.relogin("dismiss-owner@example.com")
        self.assertEqual(
            self.client.patch(
                f"/api/providers/{provider_id}/queues/{visit_id}", json={"action": "serve"}
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/providers/{provider_id}/queues/{visit_id}", json={"action": "complete"}
            ).status_code,
            200,
        )
        self.client.post("/logout")

        # Another customer cannot dismiss this customer's prompt.
        self.fresh_csrf()
        self.create_account("customer", "dismiss-other@example.com")
        self.relogin("dismiss-other@example.com")
        self.assertEqual(self.client.post(f"/api/queues/{visit_id}/dismiss-review").status_code, 404)
        self.client.post("/logout")

        # The prompt sits behind the Rate & review tab, and dismissing it
        # removes the prompt for good; the (now permanent) tab bar stays and
        # the reviews tab falls back to its empty state.
        self.relogin("dismiss-customer@example.com")
        home = self.client.get("/")
        self.assertIn(b"data-customer-tab", home.data)
        self.assertIn(b"data-review-panel", home.data)
        dismissed = self.client.post(f"/api/queues/{visit_id}/dismiss-review")
        self.assertEqual(dismissed.status_code, 200, dismissed.get_data(as_text=True))
        self.assertTrue(self.store.get("queues", visit_id)["reviewDismissed"])
        home = self.client.get("/")
        self.assertNotIn(b"data-review-panel", home.data)
        self.assertIn(b"data-customer-tab", home.data)
        self.assertIn(b"data-reviews-empty", home.data)

    def test_admin_nav_link_only_when_admin_signed_in(self):
        # Visitors and regular users never see the Admin nav item.
        self.assertNotIn(b'href="/?view=admin"', self.client.get("/").data)
        self.assertNotIn(b'href="/?view=admin"', self.client.get("/contact").data)
        self.login_admin()
        home = self.client.get("/")
        self.assertIn(b'href="/?view=admin"', home.data)
        self.assertIn(b'href="/?view=admin"', self.client.get("/contact").data)
        self.assertIn(b'href="/?view=admin"', self.client.get("/how-to-use").data)
        admin_page = self.client.get("/?view=admin")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn(b'href="/?view=admin"', admin_page.data)

    def test_leave_queue_is_a_full_button_on_waiting_cards(self):
        owner = self.create_account("provider", "leavebtn-owner@example.com")
        provider_id = str(owner["providerId"])
        self.create_account("customer", "leavebtn-customer@example.com")
        self.relogin("leavebtn-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": int(provider_id)})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
        home = self.client.get("/")
        self.assertIn(b'class="button button-dark leave-queue"', home.data)
        self.assertNotIn(b"text-button leave-queue", home.data)

    def test_customer_can_complete_own_serving_visit(self):
        owner = self.create_account("provider", "selfcomplete-owner@example.com")
        provider_id = str(owner["providerId"])
        self.create_account("customer", "selfcomplete-customer@example.com")
        self.relogin("selfcomplete-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": int(provider_id)})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
        visit_id = joined.json["queue"]["id"]

        # Still waiting: the customer cannot complete yet.
        self.assertEqual(self.client.post(f"/api/queues/{visit_id}/complete").status_code, 409)

        self.client.post("/logout")
        self.relogin("selfcomplete-owner@example.com")
        self.assertEqual(
            self.client.patch(
                f"/api/providers/{provider_id}/queues/{visit_id}", json={"action": "serve"}
            ).status_code,
            200,
        )
        self.client.post("/logout")

        # Another customer cannot complete this visit.
        self.fresh_csrf()
        self.create_account("customer", "selfcomplete-other@example.com")
        self.relogin("selfcomplete-other@example.com")
        self.assertEqual(self.client.post(f"/api/queues/{visit_id}/complete").status_code, 404)
        self.client.post("/logout")

        # The visit's own customer can complete it when the shop forgets to.
        self.relogin("selfcomplete-customer@example.com")
        done = self.client.post(f"/api/queues/{visit_id}/complete")
        self.assertEqual(done.status_code, 200, done.get_data(as_text=True))
        entry = self.store.get("queues", visit_id)
        self.assertEqual(entry["status"], "completed")
        self.assertEqual(entry["completedBy"], "customer")
        # The (unreliable) duration is not folded into the shop's averages.
        provider = self.store.get("providers", provider_id)
        stats = provider.get("overallStats") or {}
        self.assertEqual(stats.get("count", 0), 0)
        # And the visit becomes rateable.
        home = self.client.get("/")
        self.assertIn(b"data-review-panel", home.data)

    def test_customer_tabs_are_permanent_for_customers_only(self):
        # Anonymous visitors get no tab bar.
        self.assertNotIn(b"data-customer-tab", self.client.get("/").data)
        # A brand-new customer with no queues and no visits to rate still
        # sees all three tabs, with empty states behind My queues and
        # Rate & review.
        self.create_account("customer", "tabs-customer@example.com")
        self.relogin("tabs-customer@example.com")
        home = self.client.get("/")
        self.assertIn(b'data-customer-tab="discover"', home.data)
        self.assertIn(b'data-customer-tab="queues"', home.data)
        self.assertIn(b'data-customer-tab="reviews"', home.data)
        self.assertIn(b'data-customer-panel="queues"', home.data)
        self.assertIn(b'data-my-queue-empty="active"', home.data)
        self.assertIn(b"data-reviews-empty", home.data)
        self.assertNotIn(b"data-review-count>(", home.data)

    def contact_csrf(self):
        page = self.client.get("/contact")
        self.assertEqual(page.status_code, 200)
        return re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()

    def test_contact_page_shows_email_phone_and_form(self):
        page = self.client.get("/contact")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"info@youarenext.in", page.data)
        self.assertIn(b"+91 99711 12174", page.data)
        self.assertIn(b'tel:+919971112174', page.data)
        self.assertIn(b'name="message"', page.data)
        self.assertIn(b"Send message", page.data)

    def test_header_nav_has_contact_us_not_how_it_works(self):
        home = self.client.get("/")
        nav = re.search(rb'<nav class="main-nav".*?</nav>', home.data, re.DOTALL)
        self.assertIsNotNone(nav)
        self.assertIn(b'href="/contact"', nav.group(0))
        self.assertIn(b"Contact us", nav.group(0))
        self.assertNotIn(b"How it works", nav.group(0))
        self.assertIn(b'href="/how-to-use?for=providers"', nav.group(0))
        self.assertIn(b">Provider</a>", nav.group(0))
        self.assertNotIn(b"For providers", nav.group(0))
        self.assertIn(b"header-pickers", home.data)
        for path in ("/contact", "/how-to-use"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            page_nav = re.search(rb'<nav class="main-nav".*?</nav>', page.data, re.DOTALL)
            self.assertIsNotNone(page_nav, path)
            self.assertIn(b"Discover", page_nav.group(0))
            self.assertIn(b"How to use", page_nav.group(0))
            self.assertIn(b"Contact us", page_nav.group(0))
            self.assertIn(b">Provider</a>", page_nav.group(0))
            self.assertNotIn(b"For providers", page_nav.group(0))
            self.assertIn(b"header-pickers", page.data)

    def test_contact_inquiry_is_stored_and_admin_can_read_and_delete(self):
        token = self.contact_csrf()
        response = self.client.post("/contact", data={
            "csrf_token": token,
            "name": "Priya Sharma",
            "email": "priya@example.com",
            "phone": "98110 12345",
            "message": "Please help me list my clinic.",
        })
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertIn(b"Message sent", response.data)
        inquiries = self.store.list("contact_inquiries")
        self.assertEqual(len(inquiries), 1)
        self.assertEqual(inquiries[0]["name"], "Priya Sharma")
        self.assertEqual(inquiries[0]["email"], "priya@example.com")
        self.assertEqual(inquiries[0]["phone"], "+919811012345")
        self.assertEqual(inquiries[0]["message"], "Please help me list my clinic.")

        denied = self.client.get("/api/admin/contact-inquiries")
        self.assertEqual(denied.status_code, 403)
        self.login_admin()
        listing = self.client.get("/api/admin/contact-inquiries")
        self.assertEqual(listing.status_code, 200, listing.get_data(as_text=True))
        self.assertEqual(len(listing.json["inquiries"]), 1)
        self.assertEqual(listing.json["inquiries"][0]["name"], "Priya Sharma")
        inquiry_id = listing.json["inquiries"][0]["id"]
        deleted = self.client.delete(f"/api/admin/contact-inquiries/{inquiry_id}")
        self.assertEqual(deleted.status_code, 200, deleted.get_data(as_text=True))
        self.assertEqual(self.store.list("contact_inquiries"), [])
        missing = self.client.delete(f"/api/admin/contact-inquiries/{inquiry_id}")
        self.assertEqual(missing.status_code, 404)

    def test_contact_inquiry_validation_and_honeypot(self):
        token = self.contact_csrf()
        no_contact = self.client.post("/contact", data={
            "csrf_token": token,
            "name": "Priya Sharma",
            "email": "",
            "phone": "",
            "message": "Hello, I have a question.",
        })
        self.assertEqual(no_contact.status_code, 400)
        self.assertIn(b"so we can reply", no_contact.data)
        bad_email = self.client.post("/contact", data={
            "csrf_token": token,
            "name": "Priya Sharma",
            "email": "not-an-email",
            "phone": "",
            "message": "Hello, I have a question.",
        })
        self.assertEqual(bad_email.status_code, 400)
        self.assertEqual(self.store.list("contact_inquiries"), [])
        bot = self.client.post("/contact", data={
            "csrf_token": token,
            "name": "Spam Bot",
            "email": "bot@example.com",
            "phone": "",
            "message": "Buy followers now please.",
            "website": "http://spam.example",
        })
        self.assertEqual(bot.status_code, 200)
        self.assertIn(b"Message sent", bot.data)
        self.assertEqual(self.store.list("contact_inquiries"), [])

    def test_freeze_blocks_joins_and_close_day_clears_waiting(self):
        provider_user = self.create_account("provider", "freeze-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.client.post("/logout")
        self.fresh_csrf()
        self.create_account("customer", "freeze-customer@example.com")
        self.relogin("freeze-customer@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
        first_visit = joined.json["queue"]["id"]
        self.client.post("/logout")

        self.relogin("freeze-owner@example.com")
        bad = self.client.patch(f"/api/providers/{provider_id}", json={"queueFrozen": "yes"})
        self.assertEqual(bad.status_code, 400)
        frozen = self.client.patch(f"/api/providers/{provider_id}", json={"queueFrozen": True})
        self.assertEqual(frozen.status_code, 200, frozen.get_data(as_text=True))
        self.client.post("/logout")

        # While frozen: app joins and walk-ins are refused, serving continues.
        self.relogin("freeze-customer@example.com")
        blocked = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("frozen", blocked.json["error"])
        self.client.post("/logout")
        self.relogin("freeze-owner@example.com")
        walk_in = self.client.post(
            f"/api/providers/{provider_id}/walk-ins",
            json={"name": "Frozen Walk In", "phone": "98765 43210", "services": ["Cut"]},
        )
        self.assertEqual(walk_in.status_code, 409, walk_in.get_data(as_text=True))
        served = self.client.patch(
            f"/api/providers/{provider_id}/queues/{first_visit}", json={"action": "serve"}
        )
        self.assertEqual(served.status_code, 200, served.get_data(as_text=True))

        # Unfreeze: a new customer can join again.
        unfrozen = self.client.patch(f"/api/providers/{provider_id}", json={"queueFrozen": False})
        self.assertEqual(unfrozen.status_code, 200)
        self.client.post("/logout")
        self.fresh_csrf()
        self.create_account("customer", "freeze-customer2@example.com")
        self.relogin("freeze-customer2@example.com")
        joined2 = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Color"]})
        self.assertEqual(joined2.status_code, 201, joined2.get_data(as_text=True))
        second_visit = joined2.json["queue"]["id"]
        self.client.post("/logout")

        # Another provider cannot close this provider's day.
        self.fresh_csrf()
        self.create_account("provider", "freeze-other@example.com")
        self.relogin("freeze-other@example.com")
        denied = self.client.post(f"/api/providers/{provider_id}/close-day")
        self.assertIn(denied.status_code, (403, 404))
        self.client.post("/logout")

        # Close for the day: waiting entries are dequeued as day_end, the
        # serving visit is untouched, and the provider ends up Paused.
        self.relogin("freeze-owner@example.com")
        closed = self.client.post(f"/api/providers/{provider_id}/close-day")
        self.assertEqual(closed.status_code, 200, closed.get_data(as_text=True))
        self.assertEqual(closed.json["cleared"], 1)
        waiting_entry = self.store.get("queues", second_visit)
        self.assertEqual(waiting_entry["status"], "no_show")
        self.assertEqual(waiting_entry["removeReason"], "day_end")
        serving_entry = self.store.get("queues", first_visit)
        self.assertEqual(serving_entry["status"], "serving")
        provider = self.store.get("providers", provider_id)
        self.assertEqual(provider["status"], "Paused")
        self.assertFalse(provider["queueFrozen"])
        self.assertTrue(provider["lastClosedDate"])

    def test_provider_reports_periods_and_services(self):
        provider_user = self.create_account("provider", "reports-owner@example.com")
        provider_id = str(provider_user["providerId"])

        self.fresh_csrf()
        self.create_account("customer", "reports-customer-a@example.com")
        self.relogin("reports-customer-a@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Cut"]})
        served_id = joined.json["queue"]["id"]
        self.client.post("/logout")

        self.fresh_csrf()
        self.create_account("customer", "reports-customer-b@example.com")
        self.relogin("reports-customer-b@example.com")
        joined = self.client.post("/api/queues", json={"providerId": provider_id, "services": ["Color"]})
        removed_id = joined.json["queue"]["id"]
        self.client.post("/logout")

        self.relogin("reports-owner@example.com")
        self.assertEqual(
            self.client.patch(
                f"/api/providers/{provider_id}/queues/{served_id}", json={"action": "serve"}
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/providers/{provider_id}/queues/{served_id}", json={"action": "complete"}
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.patch(
                f"/api/providers/{provider_id}/queues/{removed_id}",
                json={"action": "remove", "reason": "no_show"},
            ).status_code,
            200,
        )

        for period in ("day", "week", "month", "all"):
            response = self.client.get(f"/api/providers/{provider_id}/reports?period={period}")
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            report = response.json["report"]
            self.assertEqual(report["period"], period)
            self.assertEqual(report["served"], 1)
            self.assertEqual(report["joined"], 2)
            self.assertEqual(report["noShows"], 1)
            self.assertEqual(report["removed"], 0)
            self.assertEqual(report["services"][0]["name"], "Cut")
            self.assertEqual(report["services"][0]["count"], 1)
            self.assertIsNotNone(report["services"][0]["avgMinutes"])
        day = self.client.get(f"/api/providers/{provider_id}/reports?period=day").json["report"]
        self.assertTrue(day["label"].startswith("Today"))
        bad = self.client.get(f"/api/providers/{provider_id}/reports?period=year")
        self.assertEqual(bad.status_code, 400)

        # Another provider cannot read these reports.
        self.client.post("/logout")
        self.fresh_csrf()
        other = self.create_account("provider", "reports-other@example.com")
        self.relogin("reports-other@example.com")
        denied = self.client.get(f"/api/providers/{provider_id}/reports?period=day")
        self.assertEqual(denied.status_code, 403)
        own = self.client.get(f"/api/providers/{other['providerId']}/reports?period=all")
        self.assertEqual(own.status_code, 200)
        self.assertEqual(own.json["report"]["served"], 0)
        self.assertEqual(own.json["report"]["services"], [])

    def test_admin_reports_require_admin(self):
        denied = self.client.get("/api/admin/reports?period=day")
        self.assertEqual(denied.status_code, 403)
        self.create_account("provider", "admin-reports-gate@example.com")
        self.relogin("admin-reports-gate@example.com")
        denied = self.client.get("/api/admin/reports?period=day")
        self.assertEqual(denied.status_code, 403)

    def test_admin_reports_aggregate_by_category_and_provider(self):
        salon_user = self.create_account("provider", "admin-reports-salon@example.com")
        salon_id = str(salon_user["providerId"])
        clinic_user = self.create_account("provider", "admin-reports-clinic@example.com")
        clinic_id = str(clinic_user["providerId"])
        clinic = self.store.get("providers", clinic_id)
        clinic["category"] = "Healthcare"
        self.store.put("providers", clinic_id, clinic, clinic)

        self.fresh_csrf()
        self.create_account("customer", "admin-reports-customer-a@example.com")
        self.relogin("admin-reports-customer-a@example.com")
        salon_served = self.client.post(
            "/api/queues", json={"providerId": salon_id, "services": ["Cut"]}
        ).json["queue"]["id"]
        self.client.post("/logout")

        self.fresh_csrf()
        self.create_account("customer", "admin-reports-customer-b@example.com")
        self.relogin("admin-reports-customer-b@example.com")
        salon_removed = self.client.post(
            "/api/queues", json={"providerId": salon_id, "services": ["Color"]}
        ).json["queue"]["id"]
        clinic_served = self.client.post(
            "/api/queues", json={"providerId": clinic_id, "services": ["Cut"]}
        ).json["queue"]["id"]
        self.client.post("/logout")

        self.relogin("admin-reports-salon@example.com")
        for action in ("serve", "complete"):
            self.assertEqual(
                self.client.patch(
                    f"/api/providers/{salon_id}/queues/{salon_served}", json={"action": action}
                ).status_code,
                200,
            )
        self.assertEqual(
            self.client.patch(
                f"/api/providers/{salon_id}/queues/{salon_removed}",
                json={"action": "remove", "reason": "no_show"},
            ).status_code,
            200,
        )
        self.client.post("/logout")

        self.relogin("admin-reports-clinic@example.com")
        for action in ("serve", "complete"):
            self.assertEqual(
                self.client.patch(
                    f"/api/providers/{clinic_id}/queues/{clinic_served}", json={"action": action}
                ).status_code,
                200,
            )
        self.client.post("/logout")

        self.fresh_csrf()
        self.login_admin()
        for period in ("day", "week", "month", "all"):
            response = self.client.get(f"/api/admin/reports?period={period}")
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            report = response.json["report"]
            self.assertEqual(report["period"], period)
            self.assertEqual(report["totals"]["served"], 2)
            self.assertEqual(report["totals"]["joined"], 3)
            self.assertEqual(report["totals"]["noShows"], 1)
            self.assertEqual(report["totals"]["removed"], 0)
            categories = {row["category"]: row for row in report["byCategory"]}
            # The four seed listings add one idle provider to Salon,
            # Healthcare, Food & drink, and Government.
            self.assertTrue({"Salon", "Healthcare"} <= set(categories))
            self.assertEqual(categories["Salon"]["providers"], 2)
            self.assertEqual(categories["Salon"]["served"], 1)
            self.assertEqual(categories["Salon"]["joined"], 2)
            self.assertEqual(categories["Salon"]["noShows"], 1)
            self.assertEqual(categories["Healthcare"]["providers"], 2)
            self.assertEqual(categories["Healthcare"]["served"], 1)
            self.assertEqual(categories["Healthcare"]["joined"], 1)
            if "Food & drink" in categories:
                self.assertEqual(categories["Food & drink"]["served"], 0)
            providers = {row["providerId"]: row for row in report["byProvider"]}
            self.assertTrue({salon_id, clinic_id} <= set(providers))
            self.assertEqual(providers[salon_id]["category"], "Salon")
            self.assertEqual(providers[salon_id]["served"], 1)
            self.assertEqual(providers[clinic_id]["category"], "Healthcare")
            self.assertEqual(providers[clinic_id]["served"], 1)
        bad = self.client.get("/api/admin/reports?period=year")
        self.assertEqual(bad.status_code, 400)
        page = self.client.get("/?view=admin")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"data-admin-reports", page.data)
        self.assertIn(b"Activity reports", page.data)
        for tab in (b"approvals", b"ads", b"reports"):
            self.assertIn(b'data-admin-tab="' + tab + b'"', page.data)
            self.assertIn(b'data-admin-panel="' + tab + b'"', page.data)
        self.assertIn(b'id="admin-health-mix"', page.data)
        self.assertIn(b'id="admin-health-bars"', page.data)
        self.assertIn(b"Business health", page.data)

    def test_private_listing_hides_discovery_but_keeps_qr_walk_in_and_join(self):
        owner = self.create_account("provider", "private-listing@example.com")
        provider_id = str(owner["providerId"])
        self.relogin("private-listing@example.com")
        renamed = self.client.patch(
            f"/api/providers/{provider_id}", json={"name": "Private Test Salon Unique"}
        )
        self.assertEqual(renamed.status_code, 200)

        listed = self.client.get("/api/providers")
        self.assertIn(provider_id, {str(item["id"]) for item in listed.json})

        updated = self.client.patch(
            f"/api/providers/{provider_id}", json={"privateListing": True}
        )
        self.assertEqual(updated.status_code, 200)
        self.assertTrue(self.store.get("providers", provider_id)["privateListing"])
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b'name="privateListing"', dashboard.data)
        self.assertIn(b"Your listing is private", dashboard.data)
        for tab in (b"queue", b"reports", b"settings"):
            self.assertIn(b'data-provider-tab="' + tab + b'"', dashboard.data)
            self.assertIn(b'data-provider-panel="' + tab + b'"', dashboard.data)
        self.assertNotIn(b'data-provider-tab="walk-ins"', dashboard.data)
        # Readiness checklist, your-week card, queue, QR code, and the
        # walk-in form share the Queue tab page.
        self.assertEqual(dashboard.data.count(b'data-provider-panel="queue"'), 5)
        self.assertIn(b'id="report-chart"', dashboard.data)

        listed = self.client.get("/api/providers")
        self.assertNotIn(provider_id, {str(item["id"]) for item in listed.json})
        self.client.post("/logout")

        self.fresh_csrf()
        self.create_account("customer", "private-listing-customer@example.com")
        self.relogin("private-listing-customer@example.com")
        home = self.client.get("/")
        self.assertNotIn(b"Private Test Salon Unique", home.data)

        qr = self.client.get(f"/providers/{provider_id}/qr.svg")
        self.assertEqual(qr.status_code, 200)
        walk_in = self.client.get(f"/providers/{provider_id}/walk-in")
        self.assertEqual(walk_in.status_code, 200)
        joined = self.client.post(
            "/api/queues", json={"providerId": provider_id, "services": ["Cut"]}
        )
        self.assertEqual(joined.status_code, 201, joined.get_data(as_text=True))
        self.client.post("/logout")

        self.relogin("private-listing@example.com")
        bad = self.client.patch(
            f"/api/providers/{provider_id}", json={"privateListing": "yes"}
        )
        self.assertEqual(bad.status_code, 400)
        restored = self.client.patch(
            f"/api/providers/{provider_id}", json={"privateListing": False}
        )
        self.assertEqual(restored.status_code, 200)
        listed = self.client.get("/api/providers")
        self.assertIn(provider_id, {str(item["id"]) for item in listed.json})

    def test_dashboard_walk_in_accepts_multiple_services(self):
        provider_user = self.create_account("provider", "walkin-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.relogin("walkin-owner@example.com")

        page = self.client.get("/?view=provider")
        self.assertEqual(page.status_code, 200)
        # The dashboard walk-in form offers services as checkboxes, the
        # business name heads the dashboard, and it sits under the QR code.
        self.assertIn(b'type="checkbox" name="services"', page.data)
        self.assertIn(b"data-i18n-name>Jamie&#39;s Service", page.data)
        self.assertIn(b"provider-qr-name", page.data)
        # No Admin link on the provider page: not in the header, and the
        # dashboard footer link was removed at the user's request.
        self.assertNotIn(b"nav-link admin-link", page.data)
        self.assertNotIn(b"dashboard-footer-links", page.data)
        landing = self.client.get("/")
        self.assertNotIn(b"nav-link admin-link", landing.data)
        self.assertIn(b">Admin</a>", landing.data)
        # Walk-in feedback appears next to the form (not only in the
        # page-top banner), and the service checkboxes are protected from
        # the settings-form full-width input styling.
        served_js = self.client.get("/static/app.js").data
        self.assertIn(b"walk-in-notice", served_js)
        self.assertIn(b"Walk-in added to the queue.", served_js)
        served_css = self.client.get("/static/styles.css").data
        self.assertIn(b".service-option input { width: auto !important", served_css)

        created = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Counter Guest", "phone": "98765 43210",
            "services": ["Cut", "Color"],
        })
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        entry = self.store.get("queues", created.json["queue"]["id"])
        self.assertEqual(entry["service"], "Cut, Color")

        # Picking none still books the provider's first service.
        created = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "No Pick", "phone": "98765 43211", "services": [],
        })
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        entry = self.store.get("queues", created.json["queue"]["id"])
        self.assertEqual(entry["service"], "Cut")

    def test_walk_in_contact_details_are_optional(self):
        provider_user = self.create_account("provider", "either-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.relogin("either-owner@example.com")

        # Email alone is enough.
        email_only = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Email Only", "email": "guest@example.com",
        })
        self.assertEqual(email_only.status_code, 201, email_only.get_data(as_text=True))

        # Phone alone is enough.
        phone_only = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Phone Only", "phone": "98765 43212",
        })
        self.assertEqual(phone_only.status_code, 201, phone_only.get_data(as_text=True))

        # Neither is required anymore.
        neither = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "No Contact",
        })
        self.assertEqual(neither.status_code, 201, neither.get_data(as_text=True))

        # But a malformed phone is still rejected.
        bad_phone = self.client.post(f"/api/providers/{provider_id}/walk-ins", json={
            "name": "Bad Phone", "phone": "12345",
        })
        self.assertEqual(bad_phone.status_code, 400)

        # The expanded (presentation) dashboard keeps the business name
        # visible: the stylesheet no longer hides the title block.
        served_css = self.client.get("/static/styles.css").data
        self.assertNotIn(b".presentation-expanded .dashboard-top > div:first-child", served_css)

    def test_provider_photo_upload_uses_database_storage(self):
        provider_user = self.create_account("provider", "photo-owner@example.com")
        provider_id = str(provider_user["providerId"])
        self.relogin("photo-owner@example.com")

        image_buffer = BytesIO()
        Image.new("RGB", (48, 36), color=(30, 80, 120)).save(image_buffer, format="PNG")
        image_buffer.seek(0)
        uploaded = self.client.post(
            f"/api/providers/{provider_id}/photo",
            data={"photo": (image_buffer, "shop.png", "image/png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.get_data(as_text=True))
        photo_id = uploaded.json["provider"]["photoId"]
        self.assertTrue(photo_id)

        # The photo lives in the store (the database in production), not
        # only as a file on the server's disk, so it survives redeploys.
        record = self.store.get("provider_photos", photo_id.removesuffix(".jpg"))
        self.assertIsNotNone(record)
        self.assertTrue(record["data"])

        served = self.client.get(f"/media/providers/{photo_id}")
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served.mimetype, "image/jpeg")
        served.get_data()
        served.close()

        # It shows beside the business name on the provider dashboard and
        # on the discover card.
        dashboard = self.client.get("/?view=provider")
        self.assertIn(b"dashboard-top has-photo", dashboard.data)
        self.assertIn(f"--provider-photo: url('/media/providers/{photo_id}')".encode(), dashboard.data)
        card = self.client.get("/")
        self.assertIn(b"provider-photo", card.data)

        # Replacing the photo removes the old one.
        image_buffer = BytesIO()
        Image.new("RGB", (48, 36), color=(120, 40, 30)).save(image_buffer, format="PNG")
        image_buffer.seek(0)
        replaced = self.client.post(
            f"/api/providers/{provider_id}/photo",
            data={"photo": (image_buffer, "shop2.png", "image/png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(replaced.status_code, 200, replaced.get_data(as_text=True))
        new_photo_id = replaced.json["provider"]["photoId"]
        self.assertNotEqual(new_photo_id, photo_id)
        self.assertIsNone(self.store.get("provider_photos", photo_id.removesuffix(".jpg")))
        self.assertEqual(self.client.get(f"/media/providers/{photo_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/media/providers/{new_photo_id}").status_code, 200)

        # Migration 004 creates the backing table.
        migration = Path("migrations/004_provider_photos.sql").read_text()
        self.assertIn("provider_photos", migration)

    # ---- Advertisements ---------------------------------------------------

    def create_ad(self, **overrides):
        self.login_admin()
        data = {
            "name": "Spring offer",
            "description": "Test campaign",
            "contentType": "text",
            "textContent": "20% off haircuts this week",
            "durationSeconds": "6",
            "categories": json.dumps(["Salon"]),
            "placements": json.dumps(["home", "dashboard"]),
            "priority": "0",
            "active": "true",
            "startsAt": "",
            "endsAt": "",
        }
        data.update(overrides)
        response = self.client.post(
            "/api/admin/ads", data=data, content_type="multipart/form-data"
        )
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        return response.json["ad"]

    def eligible(self, query):
        response = self.client.get(f"/api/ads/eligible?{query}")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.json["ads"]

    def test_ads_admin_endpoints_require_admin(self):
        self.assertEqual(self.client.get("/api/admin/ads").status_code, 403)
        response = self.client.post(
            "/api/admin/ads",
            data={"name": "Nope", "contentType": "text", "textContent": "x"},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 403)

    def test_text_ad_eligibility_and_category_targeting(self):
        ad = self.create_ad()
        home_salon = self.eligible("placement=home&category=Salon")
        self.assertEqual([item["id"] for item in home_salon], [ad["id"]])
        self.assertEqual(home_salon[0]["textContent"], "20% off haircuts this week")
        # A different category context does not match.
        self.assertEqual(self.eligible("placement=home&category=Healthcare"), [])
        # No category context on the home page: the ad is eligible.
        self.assertEqual(len(self.eligible("placement=home")), 1)
        # Inactive ads never show.
        self.client.patch(
            f"/api/admin/ads/{ad['id']}",
            data={"active": "false"},
            content_type="multipart/form-data",
        )
        self.assertEqual(self.eligible("placement=home&category=Salon"), [])

    def test_ad_scheduling_window(self):
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        self.create_ad(name="Future", startsAt=future)
        self.create_ad(name="Expired", endsAt=past)
        self.create_ad(name="Current")
        names = [item["id"] for item in self.eligible("placement=home&category=Salon")]
        self.assertEqual(len(names), 1)
        listed = self.client.get("/api/admin/ads").json["ads"]
        current = next(item for item in listed if item["name"] == "Current")
        self.assertEqual(names, [current["id"]])

    def test_ad_priority_orders_rotation(self):
        low = self.create_ad(name="Low", priority="1")
        high = self.create_ad(name="High", priority="9")
        ids = [item["id"] for item in self.eligible("placement=home&category=Salon")]
        self.assertEqual(ids, [high["id"], low["id"]])

    def test_dashboard_ads_follow_provider_category_and_permission(self):
        provider_user = self.create_account("provider", "ads-owner@example.com")
        provider_id = str(provider_user["providerId"])  # category: Salon
        ad = self.create_ad()
        self.create_ad(name="Clinic ad", categories=json.dumps(["Healthcare"]))
        dashboard_ads = self.eligible(f"placement=dashboard&providerId={provider_id}")
        self.assertEqual([item["id"] for item in dashboard_ads], [ad["id"]])
        # Admin turns ads off for this provider: nothing is served anymore.
        self.login_admin()
        response = self.client.patch(
            f"/api/admin/providers/{provider_id}/ads-permission",
            json={"adsEnabled": False},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(self.eligible(f"placement=dashboard&providerId={provider_id}"), [])
        provider = self.store.get("providers", provider_id)
        self.assertIs(provider["adsEnabled"], False)
        # Turning it back on restores eligibility without any re-login.
        self.client.patch(
            f"/api/admin/providers/{provider_id}/ads-permission",
            json={"adsEnabled": True},
        )
        self.assertEqual(
            len(self.eligible(f"placement=dashboard&providerId={provider_id}")), 1
        )

    def test_image_ad_upload_validation_and_serving(self):
        self.login_admin()
        bad = self.client.post(
            "/api/admin/ads",
            data={
                "name": "Bad file",
                "contentType": "image",
                "durationSeconds": "5",
                "categories": json.dumps(["Salon"]),
                "placements": json.dumps(["home"]),
                "active": "true",
                "media": (BytesIO(b"not an image"), "evil.png", "image/png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(bad.status_code, 400, bad.get_data(as_text=True))

        image_buffer = BytesIO()
        Image.new("RGB", (64, 40), color=(200, 90, 40)).save(image_buffer, format="PNG")
        image_buffer.seek(0)
        created = self.client.post(
            "/api/admin/ads",
            data={
                "name": "Banner",
                "contentType": "image",
                "durationSeconds": "5",
                "categories": json.dumps(["Salon"]),
                "placements": json.dumps(["home"]),
                "active": "true",
                "media": (image_buffer, "banner.png", "image/png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        ad = created.json["ad"]
        self.assertTrue(ad["mediaId"])
        record = self.store.get("ad_media", ad["mediaId"])
        self.assertIsNotNone(record)
        self.assertTrue(record["data"])
        served = self.client.get(f"/media/ads/{ad['mediaId']}")
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served.mimetype, "image/png")
        served.close()
        home_ads = self.eligible("placement=home&category=Salon")
        self.assertEqual(home_ads[0]["mediaUrl"], f"/media/ads/{ad['mediaId']}")
        # Deleting the ad removes its media too.
        self.assertEqual(self.client.delete(f"/api/admin/ads/{ad['id']}").status_code, 200)
        self.assertIsNone(self.store.get("ad_media", ad["mediaId"]))
        self.assertEqual(self.client.get(f"/media/ads/{ad['mediaId']}").status_code, 404)

    def test_video_ad_upload_validation(self):
        self.login_admin()
        fake = self.client.post(
            "/api/admin/ads",
            data={
                "name": "Fake video",
                "contentType": "video",
                "durationSeconds": "10",
                "categories": json.dumps(["Other"]),
                "placements": json.dumps(["dashboard"]),
                "active": "true",
                "media": (BytesIO(b"plain text, not a video"), "clip.mp4", "video/mp4"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(fake.status_code, 400, fake.get_data(as_text=True))
        real = self.client.post(
            "/api/admin/ads",
            data={
                "name": "Real video",
                "contentType": "video",
                "durationSeconds": "10",
                "categories": json.dumps(["Other"]),
                "placements": json.dumps(["dashboard"]),
                "active": "true",
                "media": (
                    BytesIO(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64),
                    "clip.mp4",
                    "video/mp4",
                ),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(real.status_code, 201, real.get_data(as_text=True))
        served = self.client.get(f"/media/ads/{real.json['ad']['mediaId']}")
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served.mimetype, "video/mp4")
        served.close()

    def test_ad_events_are_recorded(self):
        ad = self.create_ad()
        self.client.post("/logout")
        self.fresh_csrf()
        response = self.client.post(
            "/api/ads/events",
            json={
                "adId": ad["id"],
                "event": "started",
                "placement": "home",
                "category": "Salon",
                "providerId": None,
            },
        )
        self.assertEqual(response.status_code, 204, response.get_data(as_text=True))
        events = self.store.list("ad_events")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "started")
        bad = self.client.post(
            "/api/ads/events",
            json={"adId": ad["id"], "event": "clicked", "placement": "home"},
        )
        self.assertEqual(bad.status_code, 400)

    def test_admin_ads_filters(self):
        self.create_ad(name="One")
        self.create_ad(
            name="Two", contentType="text", textContent="Clinic offer",
            categories=json.dumps(["Healthcare"]), active="false",
        )
        self.login_admin()
        all_ads = self.client.get("/api/admin/ads").json["ads"]
        self.assertEqual(len(all_ads), 2)
        active = self.client.get("/api/admin/ads?status=active").json["ads"]
        self.assertEqual([item["name"] for item in active], ["One"])
        clinic = self.client.get("/api/admin/ads?category=Healthcare").json["ads"]
        self.assertEqual([item["name"] for item in clinic], ["Two"])

    def test_ads_migration_creates_tables(self):
        migration = Path("migrations/005_advertisements.sql").read_text()
        self.assertIn("advertisements", migration)
        self.assertIn("ad_media", migration)
        self.assertIn("ad_events", migration)



if __name__ == "__main__":
    unittest.main()
