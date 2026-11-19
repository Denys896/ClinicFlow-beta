import unittest

from base import ClinicTest, login_client, sql  # first: it points the app at the test database
from fastapi.testclient import TestClient

from app.main import app
from app.permissions import PERMISSIONS, has_permission
from app.security import hash_password, verify_password


class PasswordTests(unittest.TestCase):
    def test_same_password_hashes_differently_and_both_verify(self):
        a, b = hash_password("secret-pass-1"), hash_password("secret-pass-1")
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("scrypt$"))
        self.assertTrue(verify_password("secret-pass-1", a) and verify_password("secret-pass-1", b))

    def test_wrong_password_and_malformed_hash_do_not_verify(self):
        stored = hash_password("secret-pass-1")
        self.assertFalse(verify_password("other-pass", stored))
        for bad in ("", "scrypt$zz$zz", "md5$aa$bb", "plain-text"):
            self.assertFalse(verify_password("secret-pass-1", bad))


class PermissionTableTests(unittest.TestCase):
    class User:
        def __init__(self, role):
            self.role = role

    def test_roles_get_only_their_actions(self):
        self.assertTrue(has_permission(self.User("patient"), "book_online"))
        self.assertFalse(has_permission(self.User("patient"), "view_audit"))
        self.assertTrue(has_permission(self.User("admin"), "view_audit"))
        self.assertFalse(has_permission(self.User("admin"), "read_visit_note"))      # admin never reads notes
        self.assertFalse(has_permission(self.User("receptionist"), "read_visit_note"))
        self.assertFalse(has_permission(self.User("receptionist"), "complete_visit"))

    def test_nobody_and_unknown_role_have_no_permissions(self):
        self.assertFalse(has_permission(None, "book_online"))
        self.assertFalse(has_permission(self.User("hacker"), "book_online"))
        self.assertEqual(set(PERMISSIONS), {"patient", "receptionist", "doctor", "admin"})  # no typo in a role name



class LoginSessionTests(ClinicTest):
    def test_login_sets_httponly_samesite_lax_cookie(self):
        r = TestClient(app, follow_redirects=False).post("/login", data={"email": "maria@example.com", "password": "password123"})
        header = r.headers["set-cookie"].lower()
        self.assertEqual(r.status_code, 303)
        self.assertIn("httponly", header)
        self.assertIn("samesite=lax", header)
        self.assertIn("session_token=", header)

    def test_wrong_password_and_unknown_user_give_the_same_401(self):
        a = self.anonymous.post("/login", data={"email": "maria@example.com", "password": "wrong-password"})
        b = self.anonymous.post("/login", data={"email": "nobody@example.com", "password": "wrong-password"})
        self.assertEqual((a.status_code, b.status_code), (401, 401))
        self.assertIn("Wrong email or password", a.text)
        self.assertIn("Wrong email or password", b.text)

    def test_login_creates_a_session_row_and_cookie_holds_only_the_token(self):
        client = login_client("maria@example.com")
        token = client.cookies.get("session_token")
        self.assertEqual(sql("SELECT u.email FROM login_sessions s JOIN users u ON u.id=s.user_id WHERE s.token=%s", token),
                         [("maria@example.com",)])  # the cookie value is the key of a row that points at the user

    def test_expired_session_is_not_accepted(self):
        client = login_client("maria@example.com")
        self.assertEqual(client.get("/api/appointments").status_code, 200)
        sql("UPDATE login_sessions SET expires_at = now() - interval '1 minute' WHERE token=%s", client.cookies.get("session_token"))
        self.assertEqual(client.get("/api/appointments").status_code, 401)

    def test_logout_deletes_the_session_and_the_old_token_stops_working(self):
        client = login_client("maria@example.com")
        token = client.cookies.get("session_token")
        r = client.post("/logout")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/login"))
        self.assertEqual(sql("SELECT count(*) FROM login_sessions WHERE token=%s", token)[0][0], 0)
        stolen = TestClient(app, follow_redirects=False)
        stolen.cookies.set("session_token", token)  # a copy of the old token
        self.assertEqual(stolen.get("/api/appointments").status_code, 401)

    def test_deactivated_user_session_stops_working_and_login_is_refused(self):
        email = f"temp-{self.id()[-6:]}@riverside-clinic.com"
        staff = {"email": email, "password": "password123", "full_name": "Temp Receptionist", "role": "receptionist"}
        created = self.admin.post("/api/admin/users", json=staff)
        self.assertEqual(created.status_code, 201, created.text)
        worker = login_client(email)
        self.assertEqual(worker.get("/api/notifications").status_code, 200)
        self.admin.patch(f"/api/admin/users/{created.json()['id']}", json={"is_active": False})
        self.assertEqual(worker.get("/api/notifications").status_code, 401)
        self.assertEqual(self.anonymous.post("/login", data={"email": email, "password": "password123"}).status_code, 401)

    def test_login_next_only_follows_paths_on_this_site(self):
        for target, expected in (("/appointments", "/appointments"), ("//evil.example", "/book"), ("https://evil.example", "/book")):
            r = TestClient(app, follow_redirects=False).post("/login", data={"email": "maria@example.com", "password": "password123", "next": target})
            self.assertEqual(r.headers["location"], expected)

    def test_login_removes_the_users_expired_sessions(self):
        client = login_client("maria@example.com")
        sql("UPDATE login_sessions SET expires_at = now() - interval '1 day' WHERE token=%s", client.cookies.get("session_token"))
        old = client.cookies.get("session_token")
        login_client("maria@example.com")
        self.assertEqual(sql("SELECT count(*) FROM login_sessions WHERE token=%s", old)[0][0], 0)

    def test_admin_cannot_deactivate_own_account(self):
        me = sql("SELECT id FROM users WHERE email='admin@riverside-clinic.com'")[0][0]
        self.assertEqual(self.admin.patch(f"/api/admin/users/{me}", json={"is_active": False}).status_code, 409)


class RegistrationTests(ClinicTest):
    FORM = {"full_name": "Ann Lee", "email": "ann@example.com", "password": "password123", "date_of_birth": "1995-04-02", "phone": "0501112233"}

    def test_registration_creates_a_patient_with_the_lowest_role_and_logs_in(self):
        client = TestClient(app, follow_redirects=False)
        r = client.post("/register", data={**self.FORM, "role": "admin"})  # a role field is simply ignored
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/book"))
        self.assertEqual(sql("SELECT role FROM users WHERE email='ann@example.com'")[0][0], "patient")
        self.assertEqual(sql("SELECT count(*) FROM patients p JOIN users u ON u.id=p.user_id WHERE u.email='ann@example.com'")[0][0], 1)
        self.assertEqual(client.get("/api/appointments").status_code, 200)

    def test_duplicate_email_is_409_and_creates_no_second_account(self):
        self.anonymous.post("/register", data={**self.FORM, "email": "dup@example.com"})
        r = self.anonymous.post("/register", data={**self.FORM, "email": "dup@example.com"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(sql("SELECT count(*) FROM users WHERE email='dup@example.com'")[0][0], 1)

    def test_short_password_bad_email_and_future_birth_date_are_400(self):
        for change in ({"password": "short"}, {"password": "x" * 129}, {"email": "not-an-email"}, {"date_of_birth": "2999-01-01"},
                       {"full_name": "A"}, {"full_name": "A" * 201}):
            r = self.anonymous.post("/register", data={**self.FORM, "email": "bad@example.com", **change})
            self.assertEqual(r.status_code, 400, change)
        self.assertEqual(sql("SELECT count(*) FROM users WHERE email='bad@example.com'")[0][0], 0)


class AccessTests(ClinicTest):
    def test_pages_redirect_to_login_and_api_answers_401(self):
        r = self.anonymous.get("/appointments")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/login?next=/appointments"))
        self.assertEqual(self.anonymous.get("/api/appointments").status_code, 401)
        self.assertEqual(self.anonymous.get("/api/appointments").json(), {"detail": "Login required"})

    def test_wrong_role_gets_a_403_page_and_a_403_json(self):
        patient = self.new_patient()
        self.assertEqual(patient.get("/admin").status_code, 403)
        self.assertIn("not allowed", patient.get("/admin").text)
        self.assertEqual(patient.get("/api/admin/audit").status_code, 403)
        self.assertEqual(self.reception.get("/api/admin/audit").status_code, 403)
        self.assertEqual(self.smith.get("/api/admin/audit").status_code, 403)
        self.assertEqual(patient.get("/api/doctors/me/working-hours").status_code, 403)
        self.assertEqual(patient.get("/api/patients").status_code, 403)
        self.assertEqual(self.admin.get("/api/appointments").status_code, 403)  # admin has no appointment list

    def test_unknown_page_is_a_404_page(self):
        r = self.anonymous.get("/no-such-page")
        self.assertEqual(r.status_code, 404)
        self.assertIn("Page not found", r.text)

    def test_the_staff_endpoint_only_creates_doctors_and_receptionists(self):
        r = self.admin.post("/api/admin/users", json={"email": "x@riverside-clinic.com", "password": "password123",
                                                       "full_name": "X Person", "role": "admin"})
        self.assertEqual(r.status_code, 422)


if __name__ == "__main__":
    unittest.main()
