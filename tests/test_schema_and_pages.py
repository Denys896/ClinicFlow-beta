import unittest

import psycopg

from base import TEST_URL, ClinicTest, sql


def raw(query, *args):
    with psycopg.connect(TEST_URL) as c:
        c.execute(query, args)


class SchemaTests(ClinicTest):
    """The rules the database enforces on its own, tried with plain SQL that skips the application."""

    def test_patient_record_cannot_point_at_a_doctor_account(self):
        doctor_user = sql("SELECT id FROM users WHERE email='dr.smith@riverside-clinic.com'")[0][0]
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            raw("INSERT INTO patients(user_id,full_name,date_of_birth) VALUES (%s,'Wrong Role','1990-01-01')", doctor_user)

    def test_doctor_profile_cannot_point_at_a_patient_account(self):
        patient_user = sql("SELECT id FROM users WHERE email='maria@example.com'")[0][0]
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            raw("INSERT INTO doctors(user_id,specialty) VALUES (%s,'Cardiology')", patient_user)

    def test_patient_and_doctor_accounts_must_have_a_profile(self):
        for role in ("patient", "doctor"):
            with self.assertRaises(psycopg.errors.IntegrityConstraintViolation):
                raw("INSERT INTO users(email,password_hash,role,full_name) VALUES (%s,'x',%s,'Orphan')", f"orphan-{role}@example.com", role)

    def test_role_of_an_account_with_a_profile_cannot_change(self):
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            raw("UPDATE users SET role='admin' WHERE email='maria@example.com'")

    def test_staff_name_is_stored_once(self):
        doctor = self.doctor_id("smith")
        self.admin.patch(f"/api/admin/doctors/{doctor}", json={"full_name": "Dr. Anna Smith-Jones"})
        self.assertTrue(any(d["full_name"] == "Dr. Anna Smith-Jones" for d in self.anonymous.get("/api/doctors").json()))
        self.admin.patch(f"/api/admin/doctors/{doctor}", json={"full_name": "Dr. Anna Smith"})

    def test_deleting_a_user_deletes_their_login_sessions(self):
        """Deleting a user removes their login sessions in the database (ON DELETE CASCADE)."""
        raw("INSERT INTO users(email,password_hash,role,full_name) VALUES ('rec2@riverside-clinic.com','x','receptionist','Temp')")
        raw("INSERT INTO login_sessions(token,user_id,expires_at) SELECT 'tok-cascade', id, now()+interval '1 hour' FROM users WHERE email='rec2@riverside-clinic.com'")
        raw("DELETE FROM users WHERE email='rec2@riverside-clinic.com'")
        self.assertEqual(sql("SELECT count(*) FROM login_sessions WHERE token='tok-cascade'")[0][0], 0)


class PageTests(ClinicTest):
    """Each role opens its own pages (200), and the others get the 403 page."""

    def test_public_pages_open_without_login(self):
        for path in ("/", "/about", "/doctors", "/doctors?specialty=Dentist", "/contact", "/login", "/register"):
            self.assertEqual(self.anonymous.get(path).status_code, 200, path)
        self.assertIn("Dr. Paul Lee", self.anonymous.get("/doctors?specialty=dent").text)
        self.assertNotIn("Dr. Anna Smith", self.anonymous.get("/doctors?specialty=dent").text)

    def test_navigation_follows_permissions(self):
        patient = self.new_patient()
        self.assertIn('href="/book"', patient.get("/book").text)
        self.assertNotIn('href="/admin"', patient.get("/book").text)
        self.assertIn('href="/admin/audit"', self.admin.get("/admin").text)
        self.assertNotIn('href="/book"', self.admin.get("/admin").text)

    def test_every_role_opens_its_pages(self):
        patient = self.new_patient()
        for client, paths in ((patient, ("/book", "/appointments", "/notifications")),
                              (self.reception, ("/reception", "/reception?day=2030-01-01", "/notifications")),
                              (self.smith, ("/doctor", "/doctor/schedule", "/notifications")),
                              (self.admin, ("/admin", "/admin/audit", "/admin/audit?action=book&offset=0", "/admin/reports"))):
            for path in paths:
                self.assertEqual(client.get(path).status_code, 200, path)

    def test_pages_of_other_roles_are_forbidden(self):
        patient = self.new_patient()
        for client, paths in ((patient, ("/reception", "/doctor", "/admin")), (self.reception, ("/book", "/doctor", "/admin/audit")),
                              (self.smith, ("/reception", "/book", "/admin")), (self.admin, ("/book", "/reception", "/doctor"))):
            for path in paths:
                self.assertEqual(client.get(path).status_code, 403, path)

    def test_logged_in_user_is_sent_away_from_the_login_page(self):
        r = self.admin.get("/login")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/admin"))

    def test_text_from_users_is_escaped_in_pages(self):
        patient = self.new_patient("<script>alert(1)</script>")
        self.assertNotIn("<script>alert(1)</script>", patient.get("/book").text)
        self.assertIn("&lt;script&gt;", patient.get("/book").text)


if __name__ == "__main__":
    unittest.main()
