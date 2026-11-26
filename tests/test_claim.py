"""A patient registered at the desk sets their own password with a code sent to their email (demo mail backend)."""
import re
import threading
import unittest
import uuid
from unittest import mock

from base import ClinicTest, sql
from fastapi.testclient import TestClient

from app import mail
from app.main import app

NEUTRAL = "If this email has a clinic record waiting"
WRONG = "The code or the date of birth is wrong, or the code has expired"


class ClaimTest(ClinicTest):
    def setUp(self):
        super().setUp()
        mail.outbox.clear()
        self.name = f"Claim Person {uuid.uuid4().hex[:6]}"
        self.email = f"claim{uuid.uuid4().hex[:8]}@example.com"
        self.born = "1984-04-04"
        r = self.reception.post("/api/patients", json={"full_name": self.name, "date_of_birth": self.born,
                                                       "phone": "0501112233", "email": self.email})
        self.assertEqual(r.status_code, 201, r.text)
        self.patient_id = r.json()["id"]
        self.browser = TestClient(app, follow_redirects=False)  # the person at home, not logged in

    def ask(self, email=None, browser=None):
        return (browser or self.browser).post("/claim/request", data={"email": email or self.email})

    def code(self):
        """The newest code in the demo outbox for this person."""
        message = next(m for m in mail.outbox if m["to"] == self.email)
        return re.search(r"online account is (\d{6})\.", message["body"]).group(1)  # not the name, which may contain digits

    def claim(self, code, born=None, password="a-new-password", email=None):
        return self.browser.post("/claim", data={"email": email or self.email, "code": code,
                                                 "date_of_birth": born or self.born, "password": password})

    def age_codes(self, seconds):
        sql("UPDATE account_claims SET created_at = created_at - make_interval(secs => %s)", seconds)

    def attempts(self):
        return sql("SELECT attempts FROM account_claims ORDER BY id DESC LIMIT 1")[0][0]


class DeskAccountTests(ClaimTest):
    def test_an_email_at_the_desk_creates_one_patient_with_a_passwordless_account(self):
        row = sql("SELECT u.role, u.password_hash, u.full_name, p.id FROM users u JOIN patients p ON p.user_id=u.id WHERE u.email=%s", self.email)
        self.assertEqual(row, [("patient", None, self.name, self.patient_id)])
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE lower(full_name)=lower(%s)", self.name)[0][0], 1)  # no second record
        found = self.reception.get("/api/patients", params={"q": self.name}).json()
        self.assertEqual([(p["has_account"], p["invited"]) for p in found], [(True, True)])

    def test_nobody_can_log_in_to_an_account_that_has_no_password_yet(self):
        for password in ("x", "password123", "not-a-real-password", "unclaimed", "None"):
            r = self.browser.post("/login", data={"email": self.email, "password": password})
            self.assertEqual(r.status_code, 401, password)
            self.assertIn("Wrong email or password", r.text)

    def test_booking_with_a_new_walk_in_can_carry_an_email_too(self):
        doctor = self.doctor_id("smith")
        email = f"book{uuid.uuid4().hex[:8]}@example.com"
        r = self.book(self.reception, doctor, self.free_slot(self.reception, doctor), walk_in={
            "full_name": f"Booked Email {uuid.uuid4().hex[:6]}", "date_of_birth": "1970-02-02", "phone": "0501112233", "email": email})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertIsNone(sql("SELECT password_hash FROM users WHERE email=%s", email)[0][0])

    def test_an_email_that_belongs_to_somebody_is_refused_and_nothing_is_created(self):
        for email in (self.email, "MARIA@example.com", "dr.smith@riverside-clinic.com"):
            before = sql("SELECT count(*) FROM patients")[0][0]
            r = self.reception.post("/api/patients", json={"full_name": f"Other {uuid.uuid4().hex[:6]}", "date_of_birth": "1990-01-01",
                                                           "phone": "0501112233", "email": email})
            self.assertEqual(r.status_code, 409, email)
            self.assertIn("already belongs to an account", r.json()["detail"])
            self.assertEqual(sql("SELECT count(*) FROM patients")[0][0], before)

    def test_a_bad_email_is_refused(self):
        r = self.reception.post("/api/patients", json={"full_name": "Bad Email", "date_of_birth": "1990-01-01", "phone": "0501112233", "email": "nope"})
        self.assertEqual(r.status_code, 422)

    def test_a_patient_without_an_email_can_get_one_later(self):
        pid = self.reception.post("/api/patients", json={"full_name": f"Later {uuid.uuid4().hex[:6]}", "date_of_birth": "1960-06-06",
                                                         "phone": "0501112233"}).json()["id"]
        email = f"later{uuid.uuid4().hex[:8]}@example.com"
        r = self.reception.post(f"/api/patients/{pid}/email", json={"email": email})
        self.assertEqual((r.status_code, r.json()["invited"]), (200, True))
        self.assertIn("add_patient_email", [a["action"] for a in self.admin.get("/api/admin/audit").json()])
        self.assertEqual(self.reception.post(f"/api/patients/{pid}/email", json={"email": "again@example.com"}).status_code, 409)  # has one now
        other = self.reception.post("/api/patients", json={"full_name": f"Other {uuid.uuid4().hex[:6]}", "date_of_birth": "1961-06-06", "phone": "0501112233"}).json()["id"]
        self.assertEqual(self.reception.post(f"/api/patients/{other}/email", json={"email": email}).status_code, 409)  # taken
        self.assertEqual(self.reception.post("/api/patients/99999/email", json={"email": "x@example.com"}).status_code, 404)

    def test_only_reception_adds_emails(self):
        pid = self.reception.post("/api/patients", json={"full_name": f"Only Rec {uuid.uuid4().hex[:6]}", "date_of_birth": "1962-06-06", "phone": "0501112233"}).json()["id"]
        for who in (self.new_patient(), self.smith, self.admin, self.anonymous):
            self.assertIn(who.post(f"/api/patients/{pid}/email", json={"email": "z@example.com"}).status_code, (401, 403))

    def test_the_database_allows_a_missing_password_only_for_patients(self):
        import psycopg
        from base import TEST_URL
        for role in ("doctor", "receptionist", "admin"):
            with self.assertRaises(psycopg.errors.CheckViolation, msg=role), psycopg.connect(TEST_URL, autocommit=True) as c:
                c.execute("INSERT INTO users(email,password_hash,role,full_name) VALUES (%s,NULL,%s,'No Password')", (f"nopw-{role}@example.com", role))


class RegisterHintTests(ClaimTest):
    def test_registering_with_that_email_says_it_is_used_and_offers_the_way_in(self):
        r = self.browser.post("/register", data={"full_name": "Someone", "email": self.email, "password": "password123",
                                                 "date_of_birth": self.born, "phone": "0501112233"})
        self.assertEqual(r.status_code, 409)
        self.assertIn("This email is already used", r.text)
        self.assertIn("Been to the clinic in person?", r.text)
        self.assertIn(f"/claim?email={self.email.replace('@', '%40')}", r.text)
        self.assertIsNone(sql("SELECT password_hash FROM users WHERE email=%s", self.email)[0][0])  # nothing changed

    def test_an_active_account_gets_the_same_answer(self):
        r = self.browser.post("/register", data={"full_name": "Someone", "email": "maria@example.com", "password": "password123",
                                                 "date_of_birth": self.born, "phone": "0501112233"})
        self.assertEqual((r.status_code, "This email is already used" in r.text), (409, True))

    def test_the_login_page_links_to_the_same_place(self):
        self.assertIn('href="/claim"', self.browser.get("/login").text)


class CodeRequestTests(ClaimTest):
    def test_a_code_is_emailed_and_stored_only_as_a_hash(self):
        r = self.ask()
        self.assertEqual(r.status_code, 200)
        self.assertIn(NEUTRAL, r.text)
        (message,) = [m for m in mail.outbox if m["to"] == self.email]
        self.assertIn(self.name, message["body"])
        stored = sql("SELECT code_hash, attempts, used_at FROM account_claims")[0]
        self.assertTrue(stored[0].startswith("scrypt$"))
        self.assertNotIn(self.code(), stored[0])
        self.assertEqual((stored[1], stored[2]), (0, None))

    def test_the_answer_is_the_same_for_every_email_and_nothing_is_sent_for_the_wrong_ones(self):
        known = self.ask().text
        for email in ("nobody@example.com", "maria@example.com", "dr.smith@riverside-clinic.com"):
            mail.outbox.clear()
            self.assertEqual(re.sub(r'value="[^"]*"', "", self.ask(email).text), re.sub(r'value="[^"]*"', "", known), email)
            self.assertEqual(list(mail.outbox), [], email)  # an account with a password, a doctor, or nobody: no message

    def test_a_bad_email_address_is_refused(self):
        r = self.ask("not an email")
        self.assertEqual(r.status_code, 400)
        self.assertIn("valid email", r.text)

    def test_a_second_request_within_a_minute_sends_nothing_new(self):
        self.ask()
        self.ask()
        self.assertEqual(len([m for m in mail.outbox if m["to"] == self.email]), 1)
        self.age_codes(61)
        self.ask()
        self.assertEqual(len([m for m in mail.outbox if m["to"] == self.email]), 2)

    def test_a_new_code_makes_the_old_one_useless(self):
        self.ask()
        old = self.code()
        self.age_codes(61)
        mail.outbox.clear()
        self.ask()
        new = self.code()
        self.assertNotEqual(old, new)
        self.assertEqual(self.claim(old).status_code, 400)
        self.assertEqual(self.claim(new).status_code, 303)

    def test_a_deactivated_account_gets_no_code(self):
        sql("UPDATE users SET is_active=false WHERE email=%s", self.email)
        self.ask()
        self.assertEqual(list(mail.outbox), [])


class ClaimingTests(ClaimTest):
    def test_the_right_code_and_birth_date_set_the_password_and_log_the_person_in(self):
        doctor = self.doctor_id("smith")
        appointment = self.book(self.reception, doctor, self.free_slot(self.reception, doctor), patient_id=self.patient_id).json()["id"]
        self.ask()
        r = self.claim(self.code())
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/book"))
        self.assertIn("session_token", r.cookies)
        self.assertIn("httponly", r.headers["set-cookie"].lower())
        self.assertTrue(sql("SELECT password_hash FROM users WHERE email=%s", self.email)[0][0].startswith("scrypt$"))
        self.assertEqual([a["id"] for a in self.browser.get("/api/appointments").json()], [appointment])  # the booking made at the desk is there
        self.assertEqual(sql("SELECT count(*) FROM patients WHERE lower(full_name)=lower(%s)", self.name)[0][0], 1)
        self.assertIsNotNone(sql("SELECT used_at FROM account_claims")[0][0])
        self.assertIn("claim_account", [a["action"] for a in self.admin.get("/api/admin/audit").json()])
        again = TestClient(app, follow_redirects=False).post("/login", data={"email": self.email, "password": "a-new-password"})
        self.assertEqual(again.status_code, 303)  # the new password works from now on

    def test_a_code_works_once(self):
        self.ask()
        code = self.code()
        self.assertEqual(self.claim(code).status_code, 303)
        other = TestClient(app, follow_redirects=False)
        r = other.post("/claim", data={"email": self.email, "code": code, "date_of_birth": self.born, "password": "stolen-password"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(TestClient(app).post("/login", data={"email": self.email, "password": "stolen-password"}).status_code, 401)

    def test_a_wrong_code_is_refused_and_counted(self):
        self.ask()
        wrong = "000000" if self.code() != "000000" else "111111"
        r = self.claim(wrong)
        self.assertEqual(r.status_code, 400)
        self.assertIn(WRONG, r.text)
        self.assertEqual(self.attempts(), 1)  # the failed try was saved, although the page was an error
        self.assertIsNone(sql("SELECT password_hash FROM users WHERE email=%s", self.email)[0][0])

    def test_the_right_code_with_a_wrong_birth_date_is_refused_with_the_same_message(self):
        self.ask()
        r = self.claim(self.code(), born="1999-09-09")
        self.assertEqual(r.status_code, 400)
        self.assertIn(WRONG, r.text)
        self.assertEqual(self.attempts(), 1)

    @mock.patch("app.pages.wait_minutes", return_value=0)  # this test is about the code's own limit of five tries
    def test_after_five_wrong_tries_even_the_right_code_is_refused(self, _):
        self.ask()
        right = self.code()
        wrong = "000000" if right != "000000" else "111111"
        for _ in range(5):
            self.assertEqual(self.claim(wrong).status_code, 400)
        self.assertEqual(self.claim(right).status_code, 400)
        self.assertEqual(self.attempts(), 5)  # the refused sixth try is not counted either
        self.age_codes(61)
        mail.outbox.clear()
        self.ask()
        self.assertEqual(self.claim(self.code()).status_code, 303)  # a fresh code starts again

    def test_wrong_codes_from_one_address_are_slowed_down_whatever_the_codes_are(self):
        self.ask()
        right = self.code()
        wrong = "000000" if right != "000000" else "111111"
        for _ in range(5):
            self.assertEqual(self.claim(wrong).status_code, 400)
        self.ask()  # asking again changes nothing for the address
        r = self.claim(right)
        self.assertEqual(r.status_code, 429)
        self.assertIn("Too many wrong codes", r.text)
        self.assertTrue(int(r.headers["retry-after"]) > 0)
        self.assertIsNone(sql("SELECT password_hash FROM users WHERE email=%s", self.email)[0][0])
        other = TestClient(app, follow_redirects=False, client=("198.51.100.77", 40000))  # the patient at home is somewhere else
        mail.outbox.clear()
        self.age_codes(61)
        other.post("/claim/request", data={"email": self.email})
        self.assertEqual(other.post("/claim", data={"email": self.email, "code": self.code(), "date_of_birth": self.born, "password": "a-new-password"}).status_code, 303)

    @mock.patch("app.pages.wait_minutes", return_value=0)
    def test_parallel_guesses_cannot_get_more_than_five_tries(self, _):
        self.ask()
        right = self.code()
        wrong = "000000" if right != "000000" else "111111"
        results = []

        def guess():
            c = TestClient(app, follow_redirects=False)
            results.append(c.post("/claim", data={"email": self.email, "code": wrong, "date_of_birth": self.born, "password": "a-new-password"}).status_code)

        threads = [threading.Thread(target=guess) for _ in range(10)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results, [400] * 10)
        self.assertEqual(self.attempts(), 5)
        self.assertEqual(self.claim(right).status_code, 400)

    def test_an_expired_code_is_refused(self):
        self.ask()
        sql("UPDATE account_claims SET expires_at = now() - interval '1 second'")
        self.assertEqual(self.claim(self.code()).status_code, 400)

    def test_no_code_was_asked_for_unknown_emails_and_active_accounts(self):
        for email in ("nobody@example.com", "maria@example.com", "dr.smith@riverside-clinic.com"):
            r = self.claim("123456", email=email)
            self.assertEqual(r.status_code, 400, email)
            self.assertIn(WRONG, r.text)
        self.assertEqual(self.browser.post("/login", data={"email": "maria@example.com", "password": "password123"}).status_code, 303)

    def test_a_short_password_is_refused_without_using_up_a_try(self):
        self.ask()
        r = self.claim(self.code(), password="short")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Password must be", r.text)
        self.assertEqual(self.attempts(), 0)
        self.assertEqual(self.claim(self.code()).status_code, 303)

    def test_malformed_input_is_a_message_not_a_crash(self):
        self.ask()
        for data in ({"date_of_birth": "soon"}, {"email": "nope"}, {"code": "abc"}, {"code": ""}):
            r = self.browser.post("/claim", data={"email": self.email, "code": "123456", "date_of_birth": self.born,
                                                  "password": "a-new-password", **data})
            self.assertEqual(r.status_code, 400, data)

    def test_the_pages_work_and_a_logged_in_user_is_sent_home(self):
        r = self.browser.get("/claim", params={"email": self.email})
        self.assertEqual(r.status_code, 200)
        self.assertIn(self.email, r.text)
        self.assertIn("Get a code", r.text)
        self.assertEqual(self.reception.get("/claim").headers["location"], "/reception")


class MailTests(ClaimTest):
    def test_the_demo_outbox_page_shows_the_message(self):
        self.ask()
        html = self.browser.get("/dev/outbox").text
        self.assertIn(self.email, html)
        self.assertIn(self.code(), html)
        self.assertIn("Demo mode", self.browser.get("/claim").text)

    def test_a_backend_can_be_added_and_chosen_by_name(self):
        sent = []
        with mock.patch.dict(mail.BACKENDS, {"custom": lambda to, subject, body: sent.append((to, body))}), \
                mock.patch.object(mail, "BACKEND", "custom"):
            self.ask()
            self.assertEqual(self.browser.get("/dev/outbox").status_code, 404)  # the demo page only exists for the demo backend
            self.assertNotIn("Demo mode", self.browser.get("/claim").text)
        self.assertEqual([to for to, _ in sent], [self.email])
        self.assertRegex(sent[0][1], r"online account is \d{6}\.")
        self.assertEqual(list(mail.outbox), [])  # the demo outbox was not used

    def test_a_backend_that_fails_does_not_break_the_page(self):
        def broken(to, subject, body):
            raise ConnectionRefusedError("mail server is down")

        with mock.patch.dict(mail.BACKENDS, {"broken": broken}), mock.patch.object(mail, "BACKEND", "broken"):
            with self.assertLogs("clinicflow.mail", "ERROR"):
                r = self.ask()
        self.assertEqual(r.status_code, 200)
        self.assertIn(NEUTRAL, r.text)

    def test_an_unknown_backend_name_is_refused_at_start(self):
        mail.check_backend("outbox")
        with self.assertRaises(RuntimeError) as caught:
            mail.check_backend("smtp")
        self.assertIn("outbox", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
