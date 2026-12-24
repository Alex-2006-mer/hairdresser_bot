import hashlib
import hmac
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi.testclient import TestClient

TEST_TIME = 1_800_000_000
TEST_TOKEN = "123456:test-only"
ADMIN = 99
DAY = "2030-01-02"
with patch.dict(
    os.environ,
    {
        "TOKEN": TEST_TOKEN,
        "ADMINS": str(ADMIN),
        "PYTHON_DOTENV_DISABLED": "1",
        "SALON_TIMEZONE": "Europe/Chisinau",
        "DATE_PICK_DAYS_AHEAD": "7",
        "MAX_ACTIVE_BOOKINGS": "2",
        "BOOKING_WRITES_PER_MINUTE": "10",
        "BOOKING_CUTOFF_HOURS": "1",
        "REMINDER_HOURS_BEFORE": "24",
    },
):
    import api
    import background
    from database import database__init__ as database
from deploy.backup_database import backup_database  # noqa: E402


def auth(user_id, offset=0):
    values = {"auth_date": str(TEST_TIME + offset), "user": json.dumps({"id": user_id})}
    data = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    key = hmac.digest(b"WebAppData", TEST_TOKEN.encode(), hashlib.sha256)
    values["hash"] = hmac.digest(key, data.encode(), hashlib.sha256).hex()
    return {"X-Telegram-Init-Data": urlencode(values)}


class BookingTests(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db_path = folder / "bookings.sqlite3"
        self.enterContext(patch.object(database, "DB_PATH", self.db_path))
        self.enterContext(patch.object(api, "now", return_value=datetime(2030, 1, 1, 8)))
        self.clock = SimpleNamespace(time=lambda: TEST_TIME)
        self.enterContext(patch.object(api, "time", self.clock))
        self.send = self.enterContext(patch("bot_in.bot.send_message"))
        self.client = self.enterContext(TestClient(api.app))

    def post(self, path, user_id=10, **body):
        return self.client.post(path, headers=auth(user_id), json={"user_id": user_id, **body})

    def book(self, user_id=10, time_value="12:00", day=DAY):
        return self.post("/api/book", user_id, date=day, time=time_value)

    def seed_clients(self):
        database.initialize_database()
        with database.db_connection() as db:
            db.executemany(
                "INSERT INTO clients(user_id, username, full_name, registered_at) VALUES (?, ?, ?, ?)",
                [(10, "telegram_user", "Telegram User", "2030-01-01T10:00:00"),
                 (-1, "", "Manual User", "2030-01-02T10:00:00")],
            )

    def test_admin_clients_segmentation_and_counts(self):
        self.seed_clients()
        all_clients = self.client.get("/api/admin/clients?user_id=99", headers=auth(ADMIN)).json()
        telegram = self.client.get("/api/admin/clients?user_id=99&source=telegram", headers=auth(ADMIN)).json()
        manual = self.client.get("/api/admin/clients?user_id=99&source=manual", headers=auth(ADMIN)).json()
        self.assertEqual(all_clients["counts"], {"all": 2, "telegram": 1, "manual": 1})
        self.assertEqual([item["source"] for item in all_clients["clients"]], ["manual", "telegram"])
        self.assertEqual(telegram["clients"][0]["source"], "telegram")
        self.assertEqual(manual["clients"][0]["source"], "manual")
        self.assertEqual(manual["clients"][0]["username"], "")

    def test_admin_clients_empty_category_and_default_source(self):
        self.seed_clients()
        response = self.client.get("/api/admin/clients?user_id=99", headers=auth(ADMIN))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["clients"]), 2)
        with database.db_connection() as db:
            db.execute("DELETE FROM clients WHERE user_id < 0")
        response = self.client.get("/api/admin/clients?user_id=99&source=manual", headers=auth(ADMIN))
        self.assertEqual(response.json()["clients"], [])
        self.assertEqual(response.json()["counts"], {"all": 1, "telegram": 1, "manual": 0})

    def test_admin_clients_rejects_invalid_source_and_non_admin(self):
        self.assertEqual(
            self.client.get("/api/admin/clients?user_id=99&source=other", headers=auth(ADMIN)).status_code,
            422,
        )
        self.assertEqual(
            self.client.get("/api/admin/clients?user_id=10", headers=auth(10)).status_code,
            403,
        )

    def test_admin_clients_unicode_search_and_source_filter(self):
        self.seed_clients()
        with database.db_connection() as db:
            db.executemany(
                "INSERT INTO clients(user_id, username, full_name, registered_at) VALUES (?, ?, ?, ?)",
                [(11, "alex_mer", "Александр Мераджи", "2030-01-03T10:00:00"),
                 (12, "ionut", "Ștefan Țăranu", "2030-01-04T10:00:00")],
            )
        def search(value, source="all"):
            return self.client.get(
                "/api/admin/clients", params={"user_id": 99, "source": source, "search": value}, headers=auth(ADMIN)
            ).json()["clients"]
        self.assertEqual([row["id"] for row in search("алек")], [11])
        self.assertEqual([row["id"] for row in search("@ALEX_MER")], [11])
        self.assertEqual([row["id"] for row in search("Țăr")], [12])
        self.assertEqual([row["id"] for row in search("alex", "telegram")], [11])
        self.assertEqual(search("alex", "manual"), [])
        self.assertEqual([row["id"] for row in search("  ИВАН  ")], [])

    def test_admin_clients_search_special_chars_length_and_counts(self):
        self.seed_clients()
        with database.db_connection() as db:
            db.execute("UPDATE clients SET username='100%_user' WHERE user_id=10")
        response = self.client.get(
            "/api/admin/clients", params={"user_id": 99, "search": "%_"}, headers=auth(ADMIN)
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["clients"]), 1)
        self.assertEqual(response.json()["counts"], {"all": 2, "telegram": 1, "manual": 1})
        self.assertEqual(
            self.client.get("/api/admin/clients", params={"user_id": 99, "search": "x" * 101}, headers=auth(ADMIN)).status_code,
            422,
        )

    def test_rebooking_existing_client_preserves_client_row(self):
        self.seed_clients()
        with patch("api.send_notification") as notify:
            response = self.client.post(
                "/api/admin/clients/10/bookings", headers=auth(ADMIN),
                json={"user_id": ADMIN, "date": "2099-01-02", "time": "14:00"},
            )
        self.assertEqual(response.status_code, 200)
        notify.assert_called_once()
        with database.db_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM clients").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings WHERE client_id=10").fetchone()[0], 1)

    def test_manual_duplicate_name_is_rejected(self):
        self.seed_clients()
        response = self.post("/api/admin/add_client", user_id=ADMIN, name="  telegram   user  ", date="2099-01-02", time="14:00")
        self.assertEqual(response.status_code, 409)
        with database.db_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM clients").fetchone()[0], 2)

    def test_reschedule_updates_same_booking_and_resets_reminder(self):
        self.seed_clients()
        with database.db_connection() as db:
            db.execute("INSERT INTO bookings(client_id, booking_date, booking_time, status, created_at, reminder_sent, reminder_attempts) VALUES (10, '2099-01-02', '14:00', 'booked', '2030-01-01T10:00:00', 1, 2)")
            booking_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        with patch("api.send_notification") as notify:
            response = self.client.patch(f"/api/admin/bookings/{booking_id}/reschedule", headers=auth(ADMIN), json={"user_id": ADMIN, "date": "2099-01-03", "time": "11:00", "expected_date": "2099-01-02", "expected_time": "14:00"})
        self.assertEqual(response.status_code, 200)
        notify.assert_called_once()
        with database.db_connection() as db:
            row = db.execute("SELECT id, client_id, booking_date, booking_time, created_at, reminder_sent, reminder_attempts FROM bookings").fetchone()
        self.assertEqual(tuple(row), (booking_id, 10, "2099-01-03", "11:00", "2030-01-01T10:00:00", 0, 0))

    def test_reschedule_rejects_stale_expected_time_and_busy_slot(self):
        self.seed_clients()
        with database.db_connection() as db:
            db.execute("INSERT INTO bookings(client_id, booking_date, booking_time, status, created_at) VALUES (10, '2099-01-02', '14:00', 'booked', '2030-01-01T10:00:00')")
            first = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute("INSERT INTO bookings(client_id, booking_date, booking_time, status, created_at) VALUES (10, '2099-01-03', '11:00', 'booked', '2030-01-01T10:00:00')")
        stale = self.client.patch(f"/api/admin/bookings/{first}/reschedule", headers=auth(ADMIN), json={"user_id": ADMIN, "date": "2099-01-04", "time": "11:00", "expected_date": "2099-01-01", "expected_time": "14:00"})
        self.assertEqual(stale.status_code, 409)
        busy = self.client.patch(f"/api/admin/bookings/{first}/reschedule", headers=auth(ADMIN), json={"user_id": ADMIN, "date": "2099-01-03", "time": "11:00", "expected_date": "2099-01-02", "expected_time": "14:00"})
        self.assertEqual(busy.status_code, 409)

    def seed_profile(self, client_id=10):
        self.seed_clients()
        with database.db_connection() as db:
            db.executemany(
                "INSERT INTO bookings(client_id, booking_date, booking_time, status, created_at) VALUES (?, ?, ?, ?, ?)",
                [(client_id, "2099-01-02", "14:00", "booked", "2030-01-01T10:00:00"),
                 (client_id, "2020-01-02", "14:00", "booked", "2020-01-01T10:00:00"),
                 (client_id, "2020-01-03", "14:00", "done", "2020-01-01T10:00:00"),
                 (client_id, "2020-01-04", "14:00", "canceled", "2020-01-01T10:00:00")],
            )

    def test_client_profile_history_statistics_and_pagination(self):
        self.seed_profile()
        response = self.client.get(
            "/api/admin/clients/10/history?user_id=99&limit=1&offset=0", headers=auth(ADMIN)
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["client"]["source"], "telegram")
        self.assertEqual(data["statistics"], {"total": 4, "upcoming": 1, "completed": 1, "canceled": 1, "past": 1})
        self.assertEqual(data["next_booking"], {"date": "2099-01-02", "time": "14:00"})
        self.assertEqual(len(data["upcoming_bookings"]), 1)
        self.assertEqual(len(data["history"]), 1)
        self.assertTrue(data["pagination"]["has_more"])

    def test_manual_client_profile_and_empty_history(self):
        self.seed_clients()
        response = self.client.get("/api/admin/clients/-1/history?user_id=99", headers=auth(ADMIN))
        self.assertEqual(response.json()["client"]["source"], "manual")
        self.assertEqual(response.json()["client"]["username"], "")
        self.assertEqual(response.json()["statistics"]["total"], 0)
        self.assertIsNone(response.json()["next_booking"])

    def test_client_profile_access_and_not_found(self):
        self.seed_clients()
        self.assertEqual(self.client.get("/api/admin/clients/999/history?user_id=99", headers=auth(ADMIN)).status_code, 404)
        self.assertEqual(self.client.get("/api/admin/clients/10/history?user_id=10", headers=auth(10)).status_code, 403)
        self.assertEqual(self.client.get("/api/admin/clients/10/history?user_id=99&limit=0", headers=auth(ADMIN)).status_code, 422)

    def test_authorization(self):
        path = "/api/admin/clients?user_id=99"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=auth(ADMIN, -86401)).status_code, 401)
        self.assertEqual(self.client.get(path, headers=auth(10)).status_code, 403)
        self.assertEqual(self.client.get(path, headers=auth(ADMIN)).status_code, 200)
        self.assertEqual(
            self.client.get("/api/my_bookings?user_id=11", headers=auth(10)).status_code, 403
        )

    def test_concurrent_booking(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.book, (10, 11)))
        self.assertEqual(sorted(result.json()["ok"] for result in results), [False, True])

    def test_ten_clients_compete_for_one_slot(self):
        with ThreadPoolExecutor(10) as pool:
            results = list(pool.map(self.book, range(10, 20)))
        self.assertEqual(sum(result.json()["ok"] for result in results), 1)

    def test_sqlite_foreign_keys_are_enabled(self):
        with database.db_connection() as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_cancel_only_own_active_booking(self):
        self.assertTrue(self.book().json()["ok"])
        self.assertEqual(self.post("/api/cancel", 11, booking_id=1).status_code, 409)
        self.assertTrue(self.post("/api/cancel", booking_id=1).json()["ok"])
        self.assertTrue(self.book().json()["ok"])
        with database.db_connection() as db:
            db.execute("UPDATE bookings SET status = 'done' WHERE id = 2")
        self.assertEqual(self.post("/api/cancel", booking_id=2).status_code, 409)
        with database.db_connection() as db:
            self.assertEqual(
                db.execute("SELECT status FROM bookings WHERE id = 2").fetchone()[0], "done"
            )

    def test_cannot_cancel_started_visit(self):
        self.assertTrue(self.book(day="2030-01-01").json()["ok"])
        self.enterContext(patch.object(api, "now", return_value=datetime(2030, 1, 1, 12)))
        self.assertEqual(self.post("/api/cancel", booking_id=1).status_code, 409)

    def test_dayoff_validation_and_conflict(self):
        path = "/api/admin/dayoff/add"
        self.assertEqual(self.post(path, ADMIN, date="2030-02-30").status_code, 422)
        self.assertTrue(self.book().json()["ok"])
        self.assertEqual(self.post(path, ADMIN, date=DAY).status_code, 409)
        day_off = "2030-01-03"
        self.assertTrue(self.post(path, ADMIN, date=day_off).json()["ok"])
        self.assertEqual(self.book(day=day_off).status_code, 422)
        self.assertTrue(self.post("/api/admin/dayoff/remove", ADMIN, date=day_off).json()["ok"])
        self.assertTrue(self.book(day=day_off).json()["ok"])

    def test_concurrent_dayoff_and_booking(self):
        with ThreadPoolExecutor(2) as pool:
            booking = pool.submit(self.book)
            dayoff = pool.submit(self.post, "/api/admin/dayoff/add", ADMIN, date=DAY)
        self.assertIn(
            (booking.result().status_code, dayoff.result().status_code), {(200, 409), (422, 200)}
        )

    def test_booking_horizon_and_active_limit(self):
        self.assertEqual(self.book(day="2030-01-08").status_code, 422)
        self.assertTrue(self.book(day="2030-01-07").json()["ok"])
        self.assertTrue(self.book().json()["ok"])
        self.assertEqual(self.book(time_value="12:30").status_code, 409)
        self.assertTrue(self.post("/api/cancel", booking_id=1).json()["ok"])
        self.assertTrue(self.book(time_value="12:30").json()["ok"])

    def test_active_limit_under_concurrent_requests(self):
        self.assertTrue(self.book().json()["ok"])
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda slot: self.book(time_value=slot), ("12:30", "13:00")))
        self.assertEqual(sorted(result.status_code for result in results), [200, 409])

    def test_write_rate_limit(self):
        for _ in range(10):
            self.assertEqual(self.book(day="2030-02-01").status_code, 422)
        rejected = self.post("/api/cancel", booking_id=1)
        self.assertEqual(rejected.status_code, 429)
        self.assertGreater(int(rejected.headers["Retry-After"]), 0)
        self.assertTrue(self.book(11).json()["ok"])
        self.clock.time = lambda: TEST_TIME + 60
        self.assertTrue(self.book(time_value="12:30").json()["ok"])

    def test_notification_failure_is_logged_without_exception_details(self):
        self.send.side_effect = ConnectionError("private detail")
        with self.assertLogs(api.logger, level="WARNING") as logs:
            self.assertTrue(self.book().json()["ok"])
        self.assertEqual(len(logs.output), 4)
        self.assertNotIn("private detail", "\n".join(logs.output))

    def test_reminder_retry(self):
        self.assertTrue(self.book().json()["ok"])
        self.send.reset_mock()
        self.send.side_effect = [ConnectionError(), None]
        now = datetime(2030, 1, 2, 9)
        with self.assertLogs(background.logger, level="WARNING"):
            background.process_bookings(now)
        with database.db_connection() as db:
            self.assertEqual(db.execute("SELECT reminder_sent FROM bookings").fetchone()[0], 0)
        background.process_bookings(now)
        background.process_bookings(now)
        self.assertEqual(self.send.call_count, 2)

    def test_backup_and_restore(self):
        self.assertTrue(self.book().json()["ok"])
        snapshot = self.db_path.with_name("backup.sqlite3")
        restored = self.db_path.with_name("restored.sqlite3")
        backup_database(self.db_path, snapshot)
        backup_database(snapshot, restored)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT booking_date FROM bookings").fetchone()[0], DAY)
        with self.assertRaises(FileExistsError):
            backup_database(self.db_path, snapshot)
