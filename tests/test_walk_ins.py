import unittest
import uuid

from base import ClinicTest, sql
from app.services import clean_phone, format_phone


class DuplicatePatientTests(ClinicTest):
    def test_same_name_and_birth_date_is_refused_however_it_is_typed(self):
        body = {"full_name": "Dora Duplicate", "date_of_birth": "1983-03-03", "phone": "0501112233"}
        self.assertEqual(self.reception.post("/api/patients", json=body).status_code, 201)
        for again in ({**body}, {**body, "full_name": "  dora DUPLICATE "}):
            r = self.reception.post("/api/patients", json=again)
            self.assertEqual(r.status_code, 409, again)
            self.assertIn("already exists", r.json()["detail"])
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE lower(full_name)='dora duplicate'")[0][0], 1)
        maria = self.reception.post("/api/patients", json={"full_name": "Maria Kovalenko", "date_of_birth": "1988-03-14", "phone": "0501112233"})
        self.assertEqual(maria.status_code, 409)  # someone who already has an account is a duplicate too

    def test_booking_with_a_walk_in_checks_for_duplicates_too(self):
        doctor = self.doctor_id("reed")
        walk_in = {"full_name": "Booked Twice", "date_of_birth": "1975-07-07", "phone": "0501112233"}
        first = self.book(self.reception, doctor, self.free_slot(self.reception, doctor, index=0), walk_in=walk_in)
        second = self.book(self.reception, doctor, self.free_slot(self.reception, doctor, index=1), walk_in=walk_in)
        self.assertEqual((first.status_code, second.status_code), (201, 409))

    def test_two_people_with_the_same_name_but_different_birth_dates_are_allowed(self):
        for born in ("1990-01-01", "1991-01-01"):
            r = self.reception.post("/api/patients", json={"full_name": "Common Name", "date_of_birth": born, "phone": "0501112233"})
            self.assertEqual(r.status_code, 201)


class PatientBookingsPageTests(ClinicTest):
    """Reception can look at every booking of one patient (but never at visit notes)."""

    def test_page_lists_upcoming_and_past_bookings_without_notes(self):
        patient = self.new_patient(f"Bookings Person {uuid.uuid4().hex[:6]}")
        pid = sql("SELECT id FROM patients WHERE user_id=(SELECT max(id) FROM users)")[0][0]
        doctor = self.doctor_id("smith")
        kept = self.book(patient, doctor, self.free_slot(patient, doctor, index=0), reason="Check-up").json()["id"]
        cancelled = self.book(patient, doctor, self.free_slot(patient, doctor, index=1)).json()["id"]
        patient.post(f"/api/appointments/{cancelled}/cancel")
        done = self.book(patient, doctor, self.free_slot(patient, doctor, index=2)).json()["id"]
        self.start_soon(done)
        self.reception.post(f"/api/appointments/{done}/check-in")
        self.smith.post(f"/api/appointments/{done}/complete", json={"diagnosis": "TopSecretDiagnosis"})

        html = self.reception.get(f"/reception/patient/{pid}").text
        self.assertEqual(self.reception.get(f"/reception/patient/{pid}").status_code, 200)
        for text in ("Upcoming", "History", "Check-up", "Booked", "Cancelled", "Completed", "Dr. Anna Smith", "Has an online account"):
            self.assertIn(text, html)
        self.assertIn(f'data-post="/api/appointments/{kept}/cancel"', html)        # reception can cancel or move a booked one
        self.assertNotIn(f'data-post="/api/appointments/{cancelled}/cancel"', html)  # but not one that is already cancelled
        self.assertNotIn("TopSecretDiagnosis", html)                               # notes stay private

    def test_page_of_a_patient_without_an_account_offers_to_add_an_email(self):
        name = f"Walk Page {uuid.uuid4().hex[:6]}"
        pid = self.reception.post("/api/patients", json={"full_name": name, "date_of_birth": "1979-09-09", "phone": "0501112233"}).json()["id"]
        html = self.reception.get(f"/reception/patient/{pid}").text
        self.assertIn("No online account", html)
        self.assertIn('id="email-form"', html)
        self.assertIsNone(sql("SELECT user_id FROM patients WHERE id=%s", pid)[0][0])  # no email, so no account in the database
        self.assertIn("No upcoming appointments.", html)
        self.assertEqual(self.reception.get("/reception/patient/99999").status_code, 404)
        for who in (self.new_patient(), self.smith, self.admin):
            self.assertEqual(who.get(f"/reception/patient/{pid}").status_code, 403)
        self.assertEqual(self.anonymous.get(f"/reception/patient/{pid}").status_code, 303)

    def test_the_schedule_links_each_patient_to_that_page(self):
        patient = self.new_patient(f"Linked Name {uuid.uuid4().hex[:6]}")
        pid = sql("SELECT id FROM patients WHERE user_id=(SELECT max(id) FROM users)")[0][0]
        doctor = self.doctor_id("reed")
        start = self.free_slot(patient, doctor)
        self.book(patient, doctor, start)
        self.assertIn(f'href="/reception/patient/{pid}"', self.reception.get("/reception", params={"day": start[:10]}).text)


class PhoneTests(ClinicTest):
    def test_every_way_of_typing_a_number_gives_one_stored_form(self):
        for typed, stored in (("050 111 22 33", "+380501112233"), ("+380 (50) 111-22-33", "+380501112233"),
                              ("0034 552 345 433", "+34552345433"), ("+34552345433", "+34552345433"), ("  ", None), (None, None)):
            self.assertEqual(clean_phone(typed), stored, typed)

    def test_bad_numbers_are_refused(self):
        for bad in ("abc", "050-111-22-33 ext 5", "123", "+1234567890123456"):
            with self.assertRaises(ValueError, msg=bad):
                clean_phone(bad)

    def test_numbers_are_shown_in_one_readable_form(self):
        self.assertEqual(format_phone("+380501112233"), "+380 50 111 22 33")
        self.assertEqual(format_phone("+380 50 111 22 33"), "+380 50 111 22 33")  # older rows typed with spaces
        self.assertEqual(format_phone("+34552345433"), "+34 552 345 433")
        self.assertEqual(format_phone(None), "")

    def test_walk_in_and_registration_store_the_clean_form_and_refuse_bad_numbers(self):
        name = f"Phone Test {uuid.uuid4().hex[:6]}"
        r = self.reception.post("/api/patients", json={"full_name": name, "date_of_birth": "1980-01-01", "phone": "050 123 45 67"})
        self.assertEqual((r.status_code, r.json()["phone"]), (201, "+380501234567"))
        self.assertEqual(self.reception.post("/api/patients", json={"full_name": name + "x", "date_of_birth": "1980-01-01",
                                                                    "phone": "call me"}).status_code, 422)
        form = {"full_name": name + "y", "email": f"{uuid.uuid4().hex[:8]}@example.com", "password": "password123", "date_of_birth": "1980-01-01", "phone": "0501112233"}
        self.assertEqual(self.anonymous.post("/register", data={**form, "phone": "abc"}).status_code, 400)
        self.assertEqual(self.anonymous.post("/register", data={**form, "phone": "0671234567"}).status_code, 303)
        self.assertEqual(sql("SELECT phone FROM patients WHERE full_name=%s", name + "y")[0][0], "+380671234567")

    def test_a_phone_number_is_required_for_walk_ins_and_for_registration(self):
        name = f"No Phone {uuid.uuid4().hex[:6]}"
        base = {"full_name": name, "date_of_birth": "1980-01-01"}
        doctor = self.doctor_id("smith")
        slot = self.free_slot(self.reception, doctor)
        for missing in ({}, {"phone": ""}, {"phone": "   "}, {"phone": None}):
            r = self.reception.post("/api/patients", json={**base, **missing})
            self.assertEqual(r.status_code, 422, missing)
            self.assertIn("phone", r.json()["detail"])
            self.assertEqual(self.book(self.reception, doctor, slot, walk_in={**base, **missing}).status_code, 422, missing)
        self.assertIn("A phone number is required", self.reception.post("/api/patients", json={**base, "phone": ""}).json()["detail"])
        self.assertNotIn("Value error", self.reception.post("/api/patients", json={**base, "phone": ""}).json()["detail"])
        form = {"full_name": name, "email": f"{uuid.uuid4().hex[:8]}@example.com", "password": "password123", "date_of_birth": "1980-01-01"}
        for missing in ({}, {"phone": ""}, {"phone": "   "}):
            r = self.anonymous.post("/register", data={**form, **missing})
            self.assertEqual(r.status_code, 400, missing)
            self.assertIn("phone number is required", r.text)
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE full_name=%s", name)[0][0], 0)  # nothing was created

    def test_reception_page_shows_the_formatted_number(self):
        doctor = self.doctor_id("reed")
        name = f"Shown Phone {uuid.uuid4().hex[:6]}"
        start = self.free_slot(self.reception, doctor)
        self.book(self.reception, doctor, start, walk_in={"full_name": name, "date_of_birth": "1981-02-03", "phone": "0501112233"})
        day = start[:10]
        self.assertIn("+380 50 111 22 33", self.reception.get(f"/reception?day={day}").text)


class RegistrationAuditTests(ClinicTest):
    """Whoever registers a patient at the desk, the audit log says who did it and for whom."""

    def entries(self):
        return self.admin.get("/api/admin/audit", params={"action": "create_walk_in"}).json()

    def test_both_ways_of_registering_a_patient_leave_an_audit_entry(self):
        tag = uuid.uuid4().hex[:6]
        form = self.reception.post("/api/patients", json={"full_name": f"Audit Form {tag}", "date_of_birth": "1980-01-01", "phone": "0501112233"})
        doctor = self.doctor_id("smith")
        booked = self.book(self.reception, doctor, self.free_slot(self.reception, doctor), walk_in={
            "full_name": f"Audit Booking {tag}", "date_of_birth": "1981-02-02", "phone": "0501112233", "email": f"audit{tag}@example.com"})
        self.assertEqual((form.status_code, booked.status_code), (201, 201))
        by_patient = {e["entity_id"]: e for e in self.entries()}
        self.assertEqual(len(by_patient), 2)
        self.assertEqual(by_patient[form.json()["id"]]["details"], {"with_email": False})
        self.assertEqual(by_patient[booked.json()["patient_id"]]["details"], {"with_email": True})
        self.assertEqual({e["actor"] for e in by_patient.values()}, {"reception@riverside-clinic.com"})

    def test_a_registration_that_is_refused_leaves_neither_a_patient_nor_an_entry(self):
        tag = uuid.uuid4().hex[:6]
        doctor = self.doctor_id("smith")
        slot = self.free_slot(self.reception, doctor)
        first = {"full_name": f"Audit First {tag}", "date_of_birth": "1982-03-03", "phone": "0501112233"}
        second = {"full_name": f"Audit Second {tag}", "date_of_birth": "1983-04-04", "phone": "0501112233"}
        self.assertEqual(self.book(self.reception, doctor, slot, walk_in=first).status_code, 201)
        self.assertEqual(self.book(self.reception, doctor, slot, walk_in=second).status_code, 409)  # the slot is taken
        self.assertEqual(self.reception.post("/api/patients", json=first).status_code, 409)         # a duplicate
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE full_name=%s", second["full_name"])[0][0], 0)  # rolled back
        self.assertEqual(len(self.entries()), 1)  # only the first registration


if __name__ == "__main__":
    unittest.main()
