"""Shared test setup: a fresh real PostgreSQL database built by Alembic, and one logged-in client per user."""
import os
import subprocess
import sys
import unittest
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg

ADMIN_URL = os.getenv("TEST_ADMIN_URL", "postgresql://clinic:clinic@localhost:5434/postgres")
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/clinicflow_test"
os.environ["DATABASE_URL"] = TEST_URL  # must be set before the app is imported
ROOT = os.path.join(os.path.dirname(__file__), "..")


def build_database():
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS clinicflow_test WITH (FORCE)")
        c.execute("CREATE DATABASE clinicflow_test")
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True)


build_database()  # runs once per test run, when the first test module imports this file

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

os.chdir(ROOT)  # the app reads templates/ and static/ relative to the project folder
_lifespan = TestClient(app).__enter__()  # starts the app once: this seeds the demo data

KYIV = ZoneInfo("Europe/Kyiv")


def login_client(email, password="password123"):
    """A browser of its own: it keeps the login cookie, so each user needs a separate client."""
    client = TestClient(app, follow_redirects=False)
    r = client.post("/login", data={"email": email, "password": password})
    assert r.status_code == 303, r.text
    return client


def sql(query, *args):
    with psycopg.connect(TEST_URL, autocommit=True) as c:
        cur = c.execute(query, args)
        return cur.fetchall() if cur.description else None


class ClinicTest(unittest.TestCase):
    """Every test starts without appointments, notes, notifications, audit rows, time off, account claims and failed log-ins."""

    @classmethod
    def setUpClass(cls):
        cls.admin = login_client("admin@riverside-clinic.com")
        cls.reception = login_client("reception@riverside-clinic.com")
        cls.smith = login_client("dr.smith@riverside-clinic.com")
        cls.reed = login_client("dr.reed@riverside-clinic.com")
        cls.lee = login_client("dr.lee@riverside-clinic.com")
        cls.anonymous = TestClient(app, follow_redirects=False)

    def setUp(self):
        sql("TRUNCATE appointments, visit_notes, notifications, audit_log, time_off, account_claims, login_attempts RESTART IDENTITY CASCADE")

    # ----- helpers -----
    def new_patient(self, name="Test Patient", born="1990-01-01"):
        """Register through the real form; registration logs the new patient in. The client remembers its email."""
        client = TestClient(app, follow_redirects=False)
        client.email = f"p{uuid.uuid4().hex[:8]}@example.com"
        r = client.post("/register", data={"full_name": name, "email": client.email,
                                           "password": "password123", "date_of_birth": born, "phone": "0501112233"})
        self.assertEqual(r.status_code, 303, r.text)
        return client

    def doctor_id(self, fragment):
        return next(d["id"] for d in self.anonymous.get("/api/doctors").json() if fragment in d["full_name"].lower())

    def free_slot(self, client, doctor_id, days_ahead=5, index=0):
        """The index-th free slot on the first day, at least `days_ahead` days from now, that has enough slots."""
        day = datetime.now(KYIV).date() + timedelta(days=days_ahead)
        for _ in range(14):
            r = client.get(f"/api/doctors/{doctor_id}/slots", params={"day": day.isoformat()})
            if r.status_code == 200 and len(r.json()) > index:
                return r.json()[index]
            day += timedelta(days=1)
        raise AssertionError("no free slot found")

    def book(self, client, doctor_id, start, **extra):
        return client.post("/api/appointments", json={"doctor_id": doctor_id, "start_at": start, **extra})

    def booked(self, client, doctor_name="smith", **kwargs):
        doctor = self.doctor_id(doctor_name)
        r = self.book(client, doctor, self.free_slot(client, doctor, **kwargs))
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def start_soon(self, appointment_id):
        """Move an appointment to 'now' (check-in and no-show are refused for other days)."""
        # never earlier than midnight in the clinic's zone, so the test also passes in the first minutes after midnight
        sql("UPDATE appointments SET start_at=GREATEST(now()-interval '10 minutes', date_trunc('day', now() AT TIME ZONE 'Europe/Kyiv') AT TIME ZONE 'Europe/Kyiv'), "
            "end_at=now()+interval '20 minutes' WHERE id=%s", appointment_id)

    def same_time(self, a, b):
        self.assertEqual(datetime.fromisoformat(a), datetime.fromisoformat(b))
