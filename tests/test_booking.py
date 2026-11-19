import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import psycopg

from base import TEST_URL, ClinicTest, sql


class BookingTests(ClinicTest):
    def test_book_then_slot_disappears_and_cancel_reopens_it(self):
        patient, doctor = self.new_patient(), self.doctor_id("smith")
        start = self.free_slot(patient, doctor)
        r = self.book(patient, doctor, start)
        self.assertEqual((r.status_code, r.json()["status"]), (201, "booked"))
        slots = lambda: patient.get(f"/api/doctors/{doctor}/slots", params={"day": start[:10]}).json()
        self.assertNotIn(start, slots())
        self.assertEqual(patient.post(f"/api/appointments/{r.json()['id']}/cancel").status_code, 200)
        self.assertIn(start, slots())

    def test_same_slot_twice_gives_409(self):
        a, b, doctor = self.new_patient(), self.new_patient(), self.doctor_id("smith")
        start = self.free_slot(a, doctor)
        self.assertEqual(self.book(a, doctor, start).status_code, 201)
        self.assertEqual(self.book(b, doctor, start).status_code, 409)

    def test_four_simultaneous_requests_exactly_one_wins(self):
        """FR10, enforced by the database: each person has a client of their own and all send at the same moment."""
        doctor, people = self.doctor_id("reed"), [self.new_patient() for _ in range(4)]
        start = self.free_slot(people[0], doctor)
        gate = threading.Barrier(4)

        def attempt(client):
            gate.wait()
            return self.book(client, doctor, start).status_code
        with ThreadPoolExecutor(4) as pool:
            codes = sorted(pool.map(attempt, people))
        self.assertEqual(codes, [201, 409, 409, 409])
        self.assertEqual(sql("SELECT count(*) FROM appointments")[0][0], 1)

    def test_database_itself_refuses_overlap_even_without_the_api(self):
        self.booked(self.new_patient())
        with psycopg.connect(TEST_URL) as c:
            with self.assertRaises(psycopg.errors.ExclusionViolation) as caught:
                c.execute("INSERT INTO appointments(doctor_id,patient_id,start_at,end_at,created_by) "
                          "SELECT doctor_id,patient_id,start_at,end_at,created_by FROM appointments")
        self.assertIn(caught.exception.diag.constraint_name, ("no_doctor_overlap", "no_patient_overlap"))

    def test_patient_cannot_hold_overlapping_appointments_with_two_doctors(self):
        patient, smith, reed = self.new_patient(), self.doctor_id("smith"), self.doctor_id("reed")
        start = self.free_slot(patient, smith, index=2)
        self.assertEqual(self.book(patient, smith, start).status_code, 201)
        r = self.book(patient, reed, start)
        self.assertEqual(r.status_code, 409)
        self.assertIn("already has an appointment", r.json()["detail"])

    def test_only_computed_free_slots_can_be_booked(self):
        patient, doctor = self.new_patient(), self.doctor_id("smith")
        start = self.free_slot(patient, doctor)
        self.assertEqual(self.book(patient, doctor, start[:11] + "03:00:00" + start[19:]).status_code, 409)  # 03:00

    def test_unknown_doctor_is_404_not_500(self):
        patient = self.new_patient()
        self.assertEqual(patient.get("/api/doctors/99999/slots", params={"day": datetime.now().date().isoformat()}).status_code, 404)
        self.assertEqual(self.book(patient, 99999, "2030-01-01T10:00:00").status_code, 404)

    def test_patient_cancel_rule_24_hours_and_reception_has_no_limit(self):
        patient = self.new_patient()
        appointment = self.booked(patient)
        sql("UPDATE appointments SET start_at=now()+interval '2 hours', end_at=now()+interval '2 hours 30 min' WHERE id=%s", appointment)
        r = patient.post(f"/api/appointments/{appointment}/cancel")
        self.assertEqual(r.status_code, 409)
        self.assertIn("24 hours", r.json()["detail"])
        self.assertEqual(self.reception.post(f"/api/appointments/{appointment}/cancel").status_code, 200)

    def test_reschedule_moves_and_a_failed_move_keeps_the_original(self):
        a, b, doctor = self.new_patient(), self.new_patient(), self.doctor_id("smith")
        s0, s1, s2 = (self.free_slot(a, doctor, index=i) for i in (0, 1, 3))
        appointment = self.book(a, doctor, s0).json()["id"]
        self.book(b, doctor, s1)  # s1 is taken now
        bad = a.post(f"/api/appointments/{appointment}/reschedule", json={"start_at": s1})
        self.assertEqual(bad.status_code, 409)
        self.same_time(a.get(f"/api/appointments/{appointment}").json()["start_at"], s0)  # unchanged
        ok = a.post(f"/api/appointments/{appointment}/reschedule", json={"start_at": s2})
        self.assertEqual(ok.status_code, 200)
        self.same_time(ok.json()["start_at"], s2)

    def test_three_no_shows_block_self_booking_but_not_reception(self):
        patient, doctor = self.new_patient(), self.doctor_id("smith")
        pid = sql("SELECT p.id FROM patients p JOIN users u ON u.id=p.user_id WHERE u.id=(SELECT max(id) FROM users)")[0][0]
        creator = sql("SELECT id FROM users WHERE email='reception@riverside-clinic.com'")[0][0]
        for i in range(1, 4):
            sql("INSERT INTO appointments(doctor_id,patient_id,start_at,end_at,status,created_by) "
                "VALUES (%s,%s,now()-%s*interval '1 day',now()-%s*interval '1 day'+interval '30 min','no_show',%s)", doctor, pid, i, i, creator)
        start = self.free_slot(patient, doctor)
        self.assertEqual(self.book(patient, doctor, start).status_code, 403)
        self.assertEqual(self.book(self.reception, doctor, start, patient_id=pid).status_code, 201)

    def test_patient_cannot_book_for_someone_else(self):
        patient, doctor = self.new_patient(), self.doctor_id("smith")
        r = self.book(patient, doctor, self.free_slot(patient, doctor), patient_id=1)
        self.assertEqual(r.status_code, 403)

    def test_notifications_and_audit_are_written(self):
        patient = self.new_patient()
        appointment = self.booked(patient)
        patient.post(f"/api/appointments/{appointment}/cancel")
        messages = [n["message"] for n in patient.get("/api/notifications").json()]
        self.assertTrue(any("booked" in m for m in messages) and any("cancelled" in m for m in messages))
        actions = [a["action"] for a in self.admin.get("/api/admin/audit").json()]
        self.assertIn("book", actions)
        self.assertIn("cancelled", actions)
        self.assertEqual(self.admin.get("/api/admin/audit", params={"action": "book"}).json()[0]["action"], "book")


class DoubleBookingRaceTests(ClinicTest):
    def test_booking_and_time_off_at_the_same_moment_never_both_succeed(self):
        """The exclusion constraint cannot compare an appointment with a time-off row; the doctor-row lock can."""
        doctor = self.doctor_id("smith")
        people = [self.new_patient() for _ in range(6)]
        for round_number, patient in enumerate(people):
            start = self.free_slot(patient, doctor, days_ahead=3, index=round_number)
            begin = datetime.fromisoformat(start)
            off = {"start_at": begin.isoformat(), "end_at": (begin + timedelta(minutes=30)).isoformat()}
            gate, out = threading.Barrier(2), {}

            def book():
                gate.wait()
                out["book"] = self.book(patient, doctor, start).status_code

            def add_time_off():
                gate.wait()
                out["off"] = self.smith.post("/api/doctors/me/time-off", json=off).status_code
            threads = [threading.Thread(target=book), threading.Thread(target=add_time_off)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            # time off without confirm is refused when a booking exists, and a booking is refused when time off exists
            self.assertEqual(sorted(out.values()), [201, 409], out)
            sql("TRUNCATE appointments, time_off, visit_notes, notifications, audit_log RESTART IDENTITY CASCADE")

    def test_reschedule_into_time_off_is_refused(self):
        patient, doctor = self.new_patient(), self.doctor_id("smith")
        s0, s1 = self.free_slot(patient, doctor, index=0), self.free_slot(patient, doctor, index=4)
        appointment = self.book(patient, doctor, s0).json()["id"]
        begin = datetime.fromisoformat(s1)
        self.smith.post("/api/doctors/me/time-off", json={"start_at": begin.isoformat(), "end_at": (begin + timedelta(minutes=30)).isoformat()})
        self.assertEqual(patient.post(f"/api/appointments/{appointment}/reschedule", json={"start_at": s1}).status_code, 409)


if __name__ == "__main__":
    import unittest
    unittest.main()
