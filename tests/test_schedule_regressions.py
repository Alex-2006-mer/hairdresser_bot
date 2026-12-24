import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from test_booking import ADMIN, auth


class TestScheduleRegression:
    def setup_method(self):
        with patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}):
            import api
            import database.database__init__ as database

        self.api = api
        self.api.TOKEN = "123456:test-only"
        self.api.ADMINS = {ADMIN}
        self.api.time = type("Clock", (), {"time": staticmethod(lambda: 1_800_000_000)})
        self.database = database
        self.temp = TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "schedule.sqlite3"
        self.patch_db = patch.object(database, "DB_PATH", self.db_path)
        self.patch_db.start()
        self.patch_now = patch.object(api, "now", return_value=datetime(2030, 1, 1, 8, 0))
        self.patch_now.start()
        self.client = TestClient(api.app)
        database.initialize_database()

    def teardown_method(self):
        self.patch_now.stop()
        self.patch_db.stop()
        self.temp.cleanup()

    def test_slots_and_admin_bookings_use_open_connection(self):
        headers = auth(10)
        assert (
            self.client.get(
                "/api/slots", params={"date": "2030-01-02"}, headers=headers
            ).status_code
            == 200
        )
        assert (
            self.client.get(
                "/api/slots", params={"date": "2030-01-02", "admin": "true"}, headers=auth(ADMIN)
            ).status_code
            == 200
        )
        assert (
            self.client.get(
                "/api/admin/bookings",
                params={"user_id": ADMIN, "date": "2030-01-02"},
                headers=auth(ADMIN),
            ).status_code
            == 200
        )

    def test_free_slots_respect_saved_visit_duration(self):
        with self.database.db_connection() as db:
            db.execute("INSERT INTO clients VALUES (10,'','Client','2030-01-01')")
            db.execute("UPDATE work_schedule SET duration_minutes=60")
            db.execute(
                "INSERT INTO bookings(client_id,booking_date,booking_time,created_at,duration_minutes) VALUES(10,'2030-01-02','10:00','2030-01-01',60)"
            )
        response = self.client.get(
            "/api/admin/bookings",
            params={"user_id": ADMIN, "date": "2030-01-02"},
            headers=auth(ADMIN),
        )
        assert response.status_code == 200
        assert "10:00" not in response.json()["free"]
        assert "10:30" not in response.json()["free"]
        assert "11:00" in response.json()["free"]

    def test_started_visit_blocks_schedule_change(self):
        with self.database.db_connection() as db:
            db.execute("INSERT INTO clients VALUES (10,'','Client','2030-01-01')")
            db.execute(
                "INSERT INTO bookings(client_id,booking_date,booking_time,created_at,duration_minutes) VALUES(10,'2030-01-01','10:00','2030-01-01',60)"
            )
        self.patch_now.stop()
        self.patch_now = patch.object(self.api, "now", return_value=datetime(2030, 1, 1, 10, 10))
        self.patch_now.start()
        response = self.client.put(
            "/api/admin/work-schedule",
            headers=auth(ADMIN),
            json={
                "user_id": ADMIN,
                "start": "11:00",
                "end": "18:30",
                "duration": 30,
                "weekdays": [0, 1, 2, 3, 4, 5, 6],
                "revision": 1,
            },
        )
        assert response.status_code == 409

    def test_delete_date_schedule_checks_resulting_base(self):
        with self.database.db_connection() as db:
            db.execute("INSERT INTO clients VALUES (10,'','Client','2030-01-01')")
            db.execute(
                "INSERT INTO date_schedules(date,is_working,start_time,end_time,duration_minutes) VALUES('2030-01-02',1,'07:00','18:30',30)"
            )
            db.execute(
                "INSERT INTO bookings(client_id,booking_date,booking_time,created_at,duration_minutes) VALUES(10,'2030-01-02','07:00','2030-01-01',30)"
            )
        response = self.client.delete(
            "/api/admin/date-schedules/2030-01-02", params={"user_id": ADMIN}, headers=auth(ADMIN)
        )
        assert response.status_code == 409
        with self.database.db_connection() as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM date_schedules WHERE date='2030-01-02'"
                ).fetchone()[0]
                == 1
            )

    def seed_booking(self, booking_time="10:00", duration=30, day="2030-01-02"):
        with self.database.db_connection() as db:
            db.execute("INSERT INTO clients VALUES (10,'','Client','2030-01-01')")
            db.execute(
                "INSERT INTO bookings(client_id,booking_date,booking_time,created_at,duration_minutes) VALUES(?,?,?,?,?)",
                (10, day, booking_time, "2030-01-01", duration),
            )

    def save_date(self, **values):
        payload = {
            "user_id": ADMIN,
            "date": "2030-01-02",
            "is_working": True,
            "start": "08:00",
            "end": "19:00",
            "duration": 30,
            "break_enabled": False,
            "break_start": None,
            "break_end": None,
        }
        payload.update(values)
        return self.client.post("/api/admin/date-schedules", headers=auth(ADMIN), json=payload)

    def test_date_schedule_checks_real_interval_conflicts(self):
        self.seed_booking()
        assert self.save_date().status_code == 200
        assert self.save_date(start="11:00").status_code == 409
        assert (
            self.save_date(break_enabled=True, break_start="10:00", break_end="11:00").status_code
            == 409
        )
        assert (
            self.save_date(break_enabled=True, break_start="10:30", break_end="11:00").status_code
            == 200
        )

    def test_delete_date_schedule_checks_base_break(self):
        with self.database.db_connection() as db:
            db.execute("INSERT INTO clients VALUES (10,'','Client','2030-01-01')")
            db.execute(
                "UPDATE work_schedule SET break_enabled=1, break_start='13:00', break_end='14:00'"
            )
            db.execute(
                "INSERT INTO date_schedules(date,is_working,start_time,end_time,duration_minutes,break_enabled) VALUES('2030-01-02',1,'09:00','18:00',30,0)"
            )
            db.execute(
                "INSERT INTO bookings(client_id,booking_date,booking_time,created_at,duration_minutes) VALUES(10,'2030-01-02','13:00','2030-01-01',30)"
            )
        assert (
            self.client.delete(
                "/api/admin/date-schedules/2030-01-02",
                params={"user_id": ADMIN},
                headers=auth(ADMIN),
            ).status_code
            == 409
        )

    def test_individual_working_day_is_preserved_when_weekday_removed(self):
        with self.database.db_connection() as db:
            db.execute("INSERT INTO clients VALUES (10,'','Client','2030-01-01')")
            db.execute(
                "INSERT INTO date_schedules(date,is_working,start_time,end_time,duration_minutes) VALUES('2030-01-02',1,'09:00','18:00',30)"
            )
            db.execute(
                "INSERT INTO bookings(client_id,booking_date,booking_time,created_at,duration_minutes) VALUES(10,'2030-01-02','10:00','2030-01-01',30)"
            )
        response = self.client.put(
            "/api/admin/work-schedule",
            headers=auth(ADMIN),
            json={
                "user_id": ADMIN,
                "start": "09:00",
                "end": "18:30",
                "duration": 30,
                "weekdays": [0, 1, 3, 4, 5, 6],
                "revision": 1,
            },
        )
        assert response.status_code == 200

    def test_slots_restart_from_break_end(self):
        with self.database.db_connection() as db:
            db.execute(
                "UPDATE work_schedule SET start_time='09:00',end_time='11:00',duration_minutes=30,break_enabled=1,break_start='09:10',break_end='09:20'"
            )
        response = self.client.get("/api/slots", params={"date": "2030-01-02"}, headers=auth(10))
        assert [slot["time"] for slot in response.json()["slots"]] == ["09:20", "09:50", "10:20"]

    def test_finished_visit_does_not_block_individual_schedule(self):
        self.seed_booking(day="2030-01-01", duration=30)
        self.patch_now.stop()
        self.patch_now = patch.object(self.api, "now", return_value=datetime(2030, 1, 1, 12, 0))
        self.patch_now.start()
        assert self.save_date(date="2030-01-01", start="13:00").status_code == 200

    def test_current_visit_blocks_individual_schedule(self):
        self.seed_booking(day="2030-01-01", duration=60)
        self.patch_now.stop()
        self.patch_now = patch.object(self.api, "now", return_value=datetime(2030, 1, 1, 10, 10))
        self.patch_now.start()
        assert self.save_date(date="2030-01-01", start="11:00").status_code == 409

    def test_future_visit_blocks_individual_schedule(self):
        self.seed_booking(day="2030-01-02", duration=30)
        assert self.save_date(start="11:00").status_code == 409

    def test_visit_ending_exactly_now_does_not_block_schedule(self):
        self.seed_booking(day="2030-01-01", duration=30)
        self.patch_now.stop()
        self.patch_now = patch.object(self.api, "now", return_value=datetime(2030, 1, 1, 10, 30))
        self.patch_now.start()
        assert self.save_date(date="2030-01-01", start="13:00").status_code == 200

    @pytest.mark.parametrize("operation", ["dayoff", "vacation", "date_schedule"])
    @pytest.mark.parametrize(
        "clock,expected", [("09:00", 409), ("10:10", 409), ("10:30", 200), ("12:00", 200)]
    )
    def test_unfinished_visit_filter_for_all_closing_operations(self, operation, clock, expected):
        self.seed_booking(day="2030-01-01", duration=30)
        self.patch_now.stop()
        self.patch_now = patch.object(
            self.api, "now", return_value=datetime.fromisoformat(f"2030-01-01T{clock}")
        )
        self.patch_now.start()
        if operation == "dayoff":
            response = self.client.post(
                "/api/admin/dayoff/add",
                headers=auth(ADMIN),
                json={"user_id": ADMIN, "date": "2030-01-01"},
            )
        elif operation == "vacation":
            response = self.client.post(
                "/api/admin/vacations",
                headers=auth(ADMIN),
                json={"user_id": ADMIN, "start_date": "2030-01-01", "end_date": "2030-01-01"},
            )
        else:
            response = self.client.post(
                "/api/admin/date-schedules",
                headers=auth(ADMIN),
                json={"user_id": ADMIN, "date": "2030-01-01", "is_working": False},
            )
        assert response.status_code == expected

    def test_vacation_conflict_message_contains_count_only(self):
        with self.database.db_connection() as db:
            db.execute("INSERT INTO clients VALUES (10,'','First','2030-01-01')")
            db.execute("INSERT INTO clients VALUES (11,'','Second','2030-01-01')")
            db.executemany(
                "INSERT INTO bookings(client_id,booking_date,booking_time,created_at,duration_minutes) VALUES(?,?,?,?,?)",
                [
                    (10, "2030-01-02", "10:00", "2030-01-01", 30),
                    (11, "2030-01-02", "11:00", "2030-01-01", 30),
                ],
            )
        response = self.client.post(
            "/api/admin/vacations",
            headers=auth(ADMIN),
            json={"user_id": ADMIN, "start_date": "2030-01-02", "end_date": "2030-01-02"},
        )
        assert response.status_code == 409
        assert response.json()["detail"].endswith("2")
        assert "sqlite3.Row" not in response.text and "object at" not in response.text
