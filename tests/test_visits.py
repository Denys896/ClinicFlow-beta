import unittest
import uuid
from datetime import datetime, timedelta

import psycopg

from base import KYIV, TEST_URL, ClinicTest, sql

NOTE = {"diagnosis": "Common cold", "notes": "Rest and fluids.", "follow_up": "Return in a week."}


class VisitTests(ClinicTest):
    def test_state_machine_rejects_illegal_transitions(self):
        patient = self.new_patient()
        appointment = self.booked(patient)
        self.assertEqual(self.smith.post(f"/api/appointments/{appointment}/complete", json=NOTE).status_code, 409)  # not checked in
        self.assertEqual(patient.post(f"/api/appointments/{appointment}/cancel").status_code, 200)
        for action in ("check-in", "no-show"):
            self.assertEqual(self.reception.post(f"/api/appointments/{appointment}/{action}").status_code, 409)
        self.assertEqual(self.smith.post(f"/api/appointments/{appointment}/complete", json=NOTE).status_code, 409)

    def test_database_trigger_also_refuses_an_illegal_status_change(self):
        patient = self.new_patient()
        appointment = self.booked(patient)
        patient.post(f"/api/appointments/{appointment}/cancel")
        with psycopg.connect(TEST_URL) as c:
            with self.assertRaises(psycopg.errors.CheckViolation):
                c.execute("UPDATE appointments SET status='booked' WHERE id=%s", (appointment,))

    def test_check_in_only_on_the_day_and_no_show_only_after_start(self):
        appointment = self.booked(self.new_patient())
        self.assertEqual(self.reception.post(f"/api/appointments/{appointment}/check-in").status_code, 409)  # a future day
        self.assertEqual(self.reception.post(f"/api/appointments/{appointment}/no-show").status_code, 409)   # not started yet
        self.start_soon(appointment)
        self.assertEqual(self.reception.post(f"/api/appointments/{appointment}/no-show").status_code, 200)

    def test_full_visit_flow_and_note_visibility(self):
        patient, stranger = self.new_patient(), self.new_patient()
        appointment = self.booked(patient)
        self.start_soon(appointment)
        self.assertEqual(self.reception.post(f"/api/appointments/{appointment}/check-in").status_code, 200)
        complete = lambda who: who.post(f"/api/appointments/{appointment}/complete", json=NOTE).status_code
        self.assertEqual(complete(self.lee), 403)      # another doctor
        self.assertEqual(complete(patient), 403)
        self.assertEqual(complete(self.smith), 201)
        note = lambda who: who.get(f"/api/appointments/{appointment}/note")
        self.assertEqual(note(patient).json()["diagnosis"], "Common cold")
        self.assertIn("read_note", [a["action"] for a in self.admin.get("/api/admin/audit").json()])  # reading a note is audited
        self.assertEqual(note(self.smith).status_code, 200)
        for blocked in (self.lee, self.reception, self.admin, stranger):
            self.assertEqual(note(blocked).status_code, 403)
        # reception sees that the visit happened, but the list carries no note text
        day = datetime.fromisoformat(self.reception.get(f"/api/appointments/{appointment}").json()["start_at"]).astimezone(KYIV).date()
        row = next(a for a in self.reception.get("/api/appointments", params={"day": day.isoformat()}).json() if a["id"] == appointment)
        self.assertEqual(row["status"], "completed")
        self.assertNotIn("diagnosis", row)

    def test_patient_and_doctor_see_only_their_own_appointments(self):
        patient, other = self.new_patient(), self.new_patient()
        appointment = self.booked(patient)
        self.assertEqual(other.get(f"/api/appointments/{appointment}").status_code, 403)
        self.assertEqual(other.get("/api/appointments").json(), [])
        self.assertEqual(self.lee.get(f"/api/appointments/{appointment}").status_code, 403)  # FR17
        self.assertEqual(len(self.smith.get("/api/appointments").json()), 1)
        self.assertEqual(self.lee.get("/api/appointments").json(), [])
        self.assertEqual(self.smith.get("/api/appointments/99999").status_code, 404)

    def test_bad_input_gives_422_not_500(self):
        start = self.free_slot(self.reception, self.doctor_id("smith"))
        future = self.reception.post("/api/patients", json={"full_name": "Time Traveller", "date_of_birth": "2999-01-01", "phone": "0501112233"})
        nul = self.reception.post("/api/patients", json={"full_name": "Null\u0000Byte", "date_of_birth": "1990-01-01", "phone": "0501112233"})
        walk = self.book(self.reception, self.doctor_id("smith"), start, walk_in={"full_name": "Future Person", "date_of_birth": "2999-01-01", "phone": "0501112233"})
        self.assertEqual((future.status_code, nul.status_code, walk.status_code), (422, 422, 422))


class DoctorPatientsTests(ClinicTest):
    """A doctor looks up their own patients and reads only the notes they wrote."""

    def treated(self, who, doctor_client, doctor_name, note):
        """A completed visit with a note, made the normal way (book, check in, complete)."""
        appointment = self.booked(who, doctor_name)
        self.start_soon(appointment)
        self.reception.post(f"/api/appointments/{appointment}/check-in")
        self.assertEqual(doctor_client.post(f"/api/appointments/{appointment}/complete", json={"diagnosis": note}).status_code, 201)
        return appointment

    def patient_id(self, client):
        return sql("SELECT p.id FROM patients p JOIN users u ON u.id=p.user_id WHERE u.email=%s", client.email)[0][0]

    def test_the_list_has_only_the_doctors_own_patients_and_can_be_searched(self):
        mine, theirs = self.new_patient(f"Mine {uuid.uuid4().hex[:6]}"), self.new_patient(f"Theirs {uuid.uuid4().hex[:6]}")
        self.booked(mine, "smith")
        self.booked(theirs, "lee")
        html = self.smith.get("/doctor/patients").text
        self.assertIn("Mine ", html)
        self.assertNotIn("Theirs ", html)
        self.assertIn("Theirs ", self.lee.get("/doctor/patients").text)
        name = sql("SELECT full_name FROM patients WHERE id=%s", self.patient_id(mine))[0][0]
        self.assertIn(name, self.smith.get("/doctor/patients", params={"q": name[:6]}).text)
        self.assertIn("No patient of yours matches", self.smith.get("/doctor/patients", params={"q": "zzzzzz"}).text)

    def test_the_patient_page_shows_only_notes_this_doctor_wrote(self):
        patient = self.new_patient()
        pid = self.patient_id(patient)
        self.treated(patient, self.smith, "smith", "SmithsDiagnosis")
        other = sql("INSERT INTO appointments(doctor_id,patient_id,start_at,end_at,status,created_by) "
                    "VALUES (%s,%s,now()-interval '9 days',now()-interval '9 days'+interval '20 minutes','completed',%s) RETURNING id",
                    self.doctor_id("lee"), pid, sql("SELECT id FROM users WHERE email='reception@riverside-clinic.com'")[0][0])[0][0]
        sql("INSERT INTO visit_notes(appointment_id,diagnosis) VALUES (%s,'LeesDiagnosis')", other)
        smiths = self.smith.get(f"/doctor/patient/{pid}")
        self.assertEqual(smiths.status_code, 200)
        self.assertIn("SmithsDiagnosis", smiths.text)
        self.assertNotIn("LeesDiagnosis", smiths.text)           # another doctor's note stays private to them
        lees = self.lee.get(f"/doctor/patient/{pid}").text
        self.assertIn("LeesDiagnosis", lees)
        self.assertNotIn("SmithsDiagnosis", lees)

    def test_a_patient_of_another_doctor_is_refused(self):
        patient = self.new_patient()
        pid = self.patient_id(patient)
        self.booked(patient, "lee")
        self.assertEqual(self.smith.get(f"/doctor/patient/{pid}").status_code, 403)
        self.assertEqual(self.smith.get("/doctor/patient/99999").status_code, 404)
        self.assertEqual(self.lee.get(f"/doctor/patient/{pid}").status_code, 200)

    def test_other_roles_cannot_open_the_doctor_pages_and_the_view_is_audited(self):
        patient = self.new_patient()
        pid = self.patient_id(patient)
        self.booked(patient, "smith")
        for who in (patient, self.reception, self.admin):
            self.assertEqual(who.get(f"/doctor/patient/{pid}").status_code, 403)
            self.assertEqual(who.get("/doctor/patients").status_code, 403)
        self.assertEqual(self.anonymous.get(f"/doctor/patient/{pid}").status_code, 303)
        self.smith.get(f"/doctor/patient/{pid}")
        entry = self.admin.get("/api/admin/audit", params={"action": "view_patient"}).json()[0]
        self.assertEqual((entry["actor"], entry["entity_id"]), ("dr.smith@riverside-clinic.com", pid))

    def test_the_agenda_and_the_menu_link_to_the_pages(self):
        patient = self.new_patient()
        pid = self.patient_id(patient)
        self.booked(patient, "smith")
        html = self.smith.get("/doctor").text
        self.assertIn(f'href="/doctor/patient/{pid}"', html)
        self.assertIn('href="/doctor/patients"', html)
        self.assertNotIn('href="/doctor/patients"', self.reception.get("/reception").text)


class ScheduleTests(ClinicTest):
    def test_time_off_needs_confirmation_before_it_cancels_appointments(self):
        patient, doctor = self.new_patient(), self.doctor_id("smith")
        start = self.free_slot(patient, doctor)
        appointment = self.book(patient, doctor, start).json()["id"]
        begin = datetime.fromisoformat(start) - timedelta(hours=1)
        body = {"start_at": begin.isoformat(), "end_at": (begin + timedelta(hours=3)).isoformat(), "reason": "Conference"}
        r = self.smith.post("/api/doctors/me/time-off", json=body)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["appointments"][0]["id"], appointment)  # listed, nothing cancelled yet
        self.assertEqual(patient.get(f"/api/appointments/{appointment}").json()["status"], "booked")
        self.assertEqual(self.smith.post("/api/doctors/me/time-off", json={**body, "confirm": True}).status_code, 201)
        self.assertEqual(patient.get(f"/api/appointments/{appointment}").json()["status"], "cancelled")
        self.assertNotIn(start, patient.get(f"/api/doctors/{doctor}/slots", params={"day": start[:10]}).json())

    def test_the_schedule_page_shows_time_off_and_bookings_for_the_next_days(self):
        today = datetime.now(KYIV).date()
        day = next(today + timedelta(days=n) for n in range(2, 9) if (today + timedelta(days=n)).weekday() < 5)  # Smith works Mon-Fri
        before = self.smith.get("/doctor/schedule").text
        self.assertNotIn("Day off", before)
        begin = datetime.combine(day, datetime.min.time(), KYIV)
        r = self.smith.post("/api/doctors/me/time-off", json={"start_at": begin.isoformat(), "end_at": (begin + timedelta(days=1)).isoformat(), "reason": "Conference"})
        self.assertEqual(r.status_code, 201, r.text)
        html = self.smith.get("/doctor/schedule").text
        self.assertIn("Your next 14 days", html)
        self.assertIn(day.strftime("%a %d %b"), html)
        self.assertIn("all day (Conference)", html)
        self.assertEqual(html.count("Day off"), 1)  # only that day is highlighted

    def test_a_checked_in_patient_is_not_cancelled_by_time_off(self):
        patient = self.new_patient()
        appointment = self.booked(patient)
        self.start_soon(appointment)
        self.reception.post(f"/api/appointments/{appointment}/check-in")
        now = datetime.now(KYIV)
        r = self.smith.post("/api/doctors/me/time-off", json={"start_at": now.isoformat(), "end_at": (now + timedelta(hours=1)).isoformat()})
        self.assertEqual(r.status_code, 201)  # no 500 from the status trigger
        self.assertEqual(patient.get(f"/api/appointments/{appointment}").json()["status"], "checked_in")

    def test_working_hours_overlap_is_refused_and_rolled_back(self):
        keep = self.smith.get("/api/doctors/me/working-hours").json()
        bad = [{"weekday": 0, "start_time": "09:00", "end_time": "12:00"}, {"weekday": 0, "start_time": "11:00", "end_time": "13:00"}]
        self.assertEqual(self.smith.put("/api/doctors/me/working-hours", json=bad).status_code, 422)
        self.assertEqual(self.smith.get("/api/doctors/me/working-hours").json(), keep)

    def test_admin_report_and_profile_edit(self):
        self.booked(self.new_patient())
        today = datetime.now().date()
        report = self.admin.get("/api/admin/reports/doctors", params={"from": today.isoformat(), "to": (today + timedelta(days=30)).isoformat()}).json()
        smith = next(r for r in report if "Smith" in r["full_name"])
        self.assertEqual(smith["appointments"], 1)
        self.assertGreater(smith["available_minutes"], 0)
        doctor = self.doctor_id("smith")
        self.assertEqual(self.admin.patch(f"/api/admin/doctors/{doctor}", json={"slot_minutes": 17}).status_code, 422)
        self.assertEqual(self.admin.patch(f"/api/admin/doctors/{doctor}", json={"bio": "Updated bio"}).json()["bio"], "Updated bio")


if __name__ == "__main__":
    unittest.main()
