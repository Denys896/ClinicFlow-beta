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


class LinkAccountTests(ClinicTest):
    def setUp(self):
        super().setUp()
        self.name = f"Link Me {uuid.uuid4().hex[:6]}"  # patients are not cleared between tests, so every test has its own person

    def walk_in_with_visit(self, name=None, born="1985-05-05", doctor_name="smith", index=0):
        name = name or self.name
        doctor = self.doctor_id(doctor_name)
        r = self.book(self.reception, doctor, self.free_slot(self.reception, doctor, index=index),
                      walk_in={"full_name": name, "date_of_birth": born, "phone": "+380 11 111 11 11"})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["patient_id"], r.json()["id"]

    def link(self, walk_in_id, email, client=None, **flags):
        body = {"email": email, "identity_checked": True, "email_confirmed": True, **flags}
        return (client or self.reception).post(f"/api/patients/{walk_in_id}/link-account", json=body)

    def test_registering_later_creates_a_second_record_that_reception_can_merge(self):
        walk_in_id, appointment = self.walk_in_with_visit()
        account = self.new_patient(self.name, born="1985-05-05")
        self.assertEqual(account.get("/api/appointments").json(), [])  # the account does not see the walk-in visit yet
        found = self.reception.get("/api/patients", params={"q": self.name}).json()
        self.assertEqual(sorted(p["has_account"] for p in found), [False, True])

        r = self.link(walk_in_id, account.email)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([a["id"] for a in account.get("/api/appointments").json()], [appointment])  # visit is on the account now
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE id=%s", walk_in_id)[0][0], 0)       # no duplicate left
        self.assertEqual(len(self.reception.get("/api/patients", params={"q": self.name}).json()), 1)
        self.assertIn("link_patient", [a["action"] for a in self.admin.get("/api/admin/audit").json()])
        self.assertEqual(sql("SELECT phone FROM patients WHERE id=%s", r.json()["id"])[0][0], "+380501112233")  # the account keeps its own phone

    def test_visit_notes_follow_the_visits(self):
        name = f"Note Holder {uuid.uuid4().hex[:6]}"
        walk_in_id, appointment = self.walk_in_with_visit(name, "1970-01-01")
        self.start_soon(appointment)
        self.reception.post(f"/api/appointments/{appointment}/check-in")
        self.smith.post(f"/api/appointments/{appointment}/complete", json={"diagnosis": "Checked and fine"})
        account = self.new_patient(name, born="1970-01-01")
        self.assertEqual(self.link(walk_in_id, account.email).status_code, 200)
        self.assertEqual(account.get(f"/api/appointments/{appointment}/note").json()["diagnosis"], "Checked and fine")

    def test_a_different_birth_date_is_refused_so_two_people_are_never_merged(self):
        walk_in_id, _ = self.walk_in_with_visit()
        stranger = self.new_patient(self.name, born="1999-09-09")
        r = self.link(walk_in_id, stranger.email)
        self.assertEqual(r.status_code, 409)
        self.assertIn("date of birth", r.json()["detail"])
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE id=%s", walk_in_id)[0][0], 1)

    def test_unknown_email_staff_email_and_already_linked_patients_are_refused(self):
        walk_in_id, _ = self.walk_in_with_visit()
        self.assertEqual(self.link(walk_in_id, "nobody@example.com").status_code, 404)
        self.assertEqual(self.link(walk_in_id, "dr.smith@riverside-clinic.com").status_code, 404)  # not a patient account
        maria = sql("SELECT id FROM patients WHERE full_name='Maria Kovalenko'")[0][0]
        self.assertEqual(self.link(maria, "john@example.com").status_code, 409)                    # already has an account
        self.assertEqual(self.link(99999, "john@example.com").status_code, 404)

    def test_an_overlapping_appointment_stops_the_merge_and_changes_nothing(self):
        walk_in_id, walk_in_appointment = self.walk_in_with_visit(doctor_name="smith", index=2)
        account = self.new_patient(self.name, born="1985-05-05")
        reed = self.doctor_id("reed")
        start = sql("SELECT start_at FROM appointments WHERE id=%s", walk_in_appointment)[0][0].isoformat()
        self.assertEqual(self.book(account, reed, start).status_code, 201)  # the account is busy at the same time
        r = self.link(walk_in_id, account.email)
        self.assertEqual(r.status_code, 409)
        self.assertIn("overlaps", r.json()["detail"])
        self.assertEqual(sql("SELECT patient_id FROM appointments WHERE id=%s", walk_in_appointment)[0][0], walk_in_id)
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE id=%s", walk_in_id)[0][0], 1)

    def test_both_confirmations_are_required_and_are_written_to_the_audit_log(self):
        walk_in_id, _ = self.walk_in_with_visit()
        account = self.new_patient(self.name, born="1985-05-05")
        for flags in ({"identity_checked": False}, {"email_confirmed": False}, {"identity_checked": False, "email_confirmed": False}):
            self.assertEqual(self.link(walk_in_id, account.email, **flags).status_code, 422, flags)
        self.assertEqual(self.reception.post(f"/api/patients/{walk_in_id}/link-account", json={"email": account.email}).status_code, 422)
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE id=%s", walk_in_id)[0][0], 1)  # nothing happened
        self.assertEqual(self.link(walk_in_id, account.email).status_code, 200)
        entry = next(a for a in self.admin.get("/api/admin/audit", params={"action": "link_patient"}).json())
        self.assertEqual((entry["details"]["identity_checked"], entry["details"]["email_confirmed"], entry["details"]["same_name"]),
                         (True, True, True))

    def test_only_reception_may_link(self):
        walk_in_id, _ = self.walk_in_with_visit()
        account = self.new_patient(self.name, born="1985-05-05")
        for who in (account, self.smith, self.admin, self.anonymous):
            self.assertIn(self.link(walk_in_id, account.email, who).status_code, (401, 403))
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE id=%s", walk_in_id)[0][0], 1)

    def test_a_different_name_is_allowed_but_flagged_in_the_audit_log(self):
        walk_in_id, _ = self.walk_in_with_visit()
        account = self.new_patient(self.name + " Smith", born="1985-05-05")  # e.g. a changed surname
        self.assertEqual(self.link(walk_in_id, account.email).status_code, 200)
        self.assertFalse(self.admin.get("/api/admin/audit", params={"action": "link_patient"}).json()[0]["details"]["same_name"])


class LinkPageTests(ClinicTest):
    """The page where reception compares a walk-in record with the accounts that may be the same person."""

    def setUp(self):
        super().setUp()
        self.name = f"Compare Me {uuid.uuid4().hex[:6]}"
        r = self.reception.post("/api/patients", json={"full_name": self.name, "date_of_birth": "1986-06-06", "phone": "0501112233"})
        self.walk_in_id = r.json()["id"]

    def page(self, client=None, **params):
        return (client or self.reception).get(f"/reception/link/{self.walk_in_id}", params=params)

    def test_page_shows_both_records_side_by_side_with_the_match(self):
        account = self.new_patient(self.name, born="1986-06-06")
        html = self.page().text
        self.assertEqual(self.page().status_code, 200)
        self.assertIn("Walk-in record", html)
        self.assertIn(account.email, html)
        self.assertIn("+380 50 111 22 33", html)                 # the walk-in's phone, readable
        self.assertIn("Link these two records", html)
        self.assertIn("This cannot be undone", html)
        self.assertIn("I checked the person", html)               # the two confirmations are on the page
        self.assertIn("told me that", html)

    def test_a_different_date_of_birth_is_shown_and_cannot_be_linked(self):
        account = self.new_patient(self.name, born="1999-09-09")
        html = self.page().text
        self.assertIn(account.email, html)
        self.assertIn("cannot be linked", html)
        self.assertNotIn("Link these two records", html)

    def test_unrelated_accounts_are_not_suggested_but_can_be_found_by_email(self):
        other = self.new_patient("Somebody Else", born="1950-01-01")
        self.assertNotIn(other.email, self.page().text)
        found = self.page(email=other.email).text
        self.assertIn(other.email, found)
        self.assertIn("Account found by email", found)
        self.assertIn("There is no patient account with that email", self.page(email="nobody@example.com").text)

    def test_a_patient_with_an_account_has_nothing_to_link(self):
        maria = sql("SELECT id FROM patients WHERE full_name='Maria Kovalenko'")[0][0]
        self.assertIn("already has an account", self.reception.get(f"/reception/link/{maria}").text)

    def test_unknown_patient_and_other_roles(self):
        self.assertEqual(self.reception.get("/reception/link/99999").status_code, 404)
        for who in (self.new_patient(), self.smith, self.admin):
            self.assertEqual(self.page(who).status_code, 403)
        r = self.anonymous.get(f"/reception/link/{self.walk_in_id}")
        self.assertEqual((r.status_code, r.headers["location"]), (303, f"/login?next=/reception/link/{self.walk_in_id}"))

    def test_the_schedule_shows_a_message_after_linking(self):
        self.assertIn("is now linked to the account", self.reception.get("/reception", params={"linked": "Anna Test"}).text)
        self.assertNotIn("is now linked", self.reception.get("/reception").text)


class RegistrationNoticeTests(ClinicTest):
    def setUp(self):
        super().setUp()
        self.name = f"Same Name {uuid.uuid4().hex[:6]}"

    def notices(self):
        return [n["message"] for n in self.reception.get("/api/notifications").json() if self.name in n["message"]]

    def test_reception_is_told_when_an_account_has_the_name_of_a_walk_in(self):
        self.reception.post("/api/patients", json={"full_name": self.name, "date_of_birth": "1982-02-02", "phone": "0501112233"})
        self.new_patient(self.name, born="1982-02-02")
        (message,) = self.notices()
        self.assertIn("same name as the walk-in patient", message)
        self.assertIn("date of birth is the same too", message)
        self.assertIn("unread notification", self.reception.get("/reception").text)
        note = next(n for n in self.reception.get("/api/notifications").json() if self.name in n["message"])
        self.assertRegex(note["link"], r"^/reception/link/\d+$")                # the notice opens the comparison page
        self.assertIn(f'href="{note["link"]}"', self.reception.get("/notifications").text)  # with an Open button
        self.assertEqual(self.reception.get(note["link"]).status_code, 200)
        self.assertEqual([n for n in self.smith.get("/api/notifications").json() if self.name in n["message"]], [])  # only reception is told

    def test_a_different_birth_date_is_mentioned_in_the_notice(self):
        self.reception.post("/api/patients", json={"full_name": self.name, "date_of_birth": "1982-02-02", "phone": "0501112233"})
        self.new_patient(self.name.upper(), born="1990-09-09")  # capitals do not matter
        (message,) = self.notices()
        self.assertIn("date of birth is different", message)

    def test_no_notice_without_a_walk_in_of_that_name_or_for_a_linked_patient(self):
        self.new_patient(self.name)                    # nobody else has this name
        self.new_patient("Maria Kovalenko")            # exists, but already has an account
        self.assertEqual(self.notices(), [])
        self.assertEqual([n for n in self.reception.get("/api/notifications").json() if "Maria Kovalenko" in n["message"]], [])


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

    def test_walk_in_page_offers_the_comparison_and_other_roles_are_refused(self):
        name = f"Walk Page {uuid.uuid4().hex[:6]}"
        pid = self.reception.post("/api/patients", json={"full_name": name, "date_of_birth": "1979-09-09", "phone": "0501112233"}).json()["id"]
        html = self.reception.get(f"/reception/patient/{pid}").text
        self.assertIn("Walk-in only, no account", html)
        self.assertIsNone(sql("SELECT user_id FROM patients WHERE id=%s", pid)[0][0])  # a walk-in has no account in the database
        self.assertIn(f"/reception/link/{pid}", html)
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


if __name__ == "__main__":
    unittest.main()
