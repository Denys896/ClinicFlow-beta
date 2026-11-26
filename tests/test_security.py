"""Security: the cookie, rate limiting, redirects, headers, cross-site requests, size limits and a sweep of every route."""
import re
import unittest
from unittest import mock

from base import ClinicTest, sql
from fastapi.testclient import TestClient

from app import pages
from app.main import app
from app.pages import safe_next
from app.routes import admin, appointments, doctors, people

ROUTERS = (doctors.router, appointments.router, people.router, admin.router, pages.router)  # every route of the application


def visitor(address="203.0.113.5"):
    """A browser of its own that the server sees under the given address."""
    return TestClient(app, follow_redirects=False, client=(address, 40000))


def log_in(client, email="maria@example.com", password="password123"):
    return client.post("/login", data={"email": email, "password": password})


class CookieTests(ClinicTest):
    def test_the_cookie_is_secure_only_when_the_site_is_served_over_https(self):
        plain = log_in(visitor()).headers["set-cookie"].lower()
        self.assertNotIn("secure", plain.replace("samesite", ""))
        with mock.patch("app.pages.COOKIE_SECURE", True):
            secure = log_in(visitor("203.0.113.6"))
            self.assertIn("secure", secure.headers["set-cookie"].lower())
            self.assertIn("httponly", secure.headers["set-cookie"].lower())
            self.assertIn("samesite=lax", secure.headers["set-cookie"].lower())
            client = visitor("203.0.113.7")
            log_in(client)
            self.assertIn("secure", client.post("/logout").headers["set-cookie"].lower())  # the deleting cookie matches

    def test_a_secure_site_also_asks_browsers_to_stay_on_https(self):
        self.assertNotIn("strict-transport-security", self.anonymous.get("/").headers)
        with mock.patch("app.main.COOKIE_SECURE", True):
            self.assertIn("max-age=", self.anonymous.get("/").headers["strict-transport-security"])


class RateLimitTests(ClinicTest):
    def test_the_sixth_failed_login_is_refused_even_with_the_right_password(self):
        client = visitor()
        for _ in range(5):
            self.assertEqual(log_in(client, password="wrong-password").status_code, 401)
        blocked = log_in(client)  # the right password
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Too many failed log-in attempts", blocked.text)
        self.assertTrue(1 <= int(blocked.headers["retry-after"]) <= 15 * 60)
        self.assertNotIn("session_token", blocked.cookies)
        self.assertEqual(sql("SELECT count(*) FROM login_attempts")[0][0], 5)  # blocked tries are not counted

    def test_a_blocked_try_does_not_even_check_the_password(self):
        client = visitor()
        for _ in range(5):
            log_in(client, password="wrong-password")
        with mock.patch("app.pages.verify_password") as check:
            self.assertEqual(log_in(client).status_code, 429)
        check.assert_not_called()

    def test_a_stranger_cannot_lock_the_owner_out(self):
        attacker, owner = visitor("203.0.113.5"), visitor("198.51.100.8")
        for _ in range(5):
            log_in(attacker, password="wrong-password")
        self.assertEqual(log_in(attacker).status_code, 429)
        self.assertEqual(log_in(owner).status_code, 303)  # the same email from another address is fine

    def test_one_address_is_also_limited_in_total_across_emails(self):
        sql("INSERT INTO login_attempts(kind,ip,email) SELECT 'login','203.0.113.6','guess'||g||'@example.com' FROM generate_series(1,20) g")
        self.assertEqual(log_in(visitor("203.0.113.6")).status_code, 429)            # 20 different emails: stop
        self.assertEqual(log_in(visitor("203.0.113.9")).status_code, 303)            # other addresses are not affected

    def test_the_answer_does_not_depend_on_whether_the_email_exists(self):
        client = visitor()
        for email in ("maria@example.com", "nobody@example.com"):
            for _ in range(5):
                log_in(client, email, "wrong-password")
        known, unknown = log_in(client, "maria@example.com"), log_in(client, "nobody@example.com")
        self.assertEqual((known.status_code, unknown.status_code), (429, 429))
        self.assertEqual(known.text.replace("maria@example.com", ""), unknown.text.replace("nobody@example.com", ""))

    def test_a_good_login_forgets_earlier_failures_and_old_failures_expire(self):
        client = visitor()
        for _ in range(3):
            log_in(client, password="wrong-password")
        self.assertEqual(log_in(client).status_code, 303)
        self.assertEqual(sql("SELECT count(*) FROM login_attempts")[0][0], 0)
        for _ in range(5):
            log_in(client, password="wrong-password")
        sql("UPDATE login_attempts SET created_at = created_at - interval '16 minutes'")
        self.assertEqual(log_in(client).status_code, 303)  # the window has passed
        log_in(visitor("203.0.113.9"), password="wrong-password")
        self.assertEqual(sql("SELECT count(*) FROM login_attempts")[0][0], 1)  # the expired rows were deleted

    def test_log_in_input_is_bounded(self):
        client = visitor()
        self.assertEqual(log_in(client, password="x" * 129).status_code, 422)   # scrypt time grows with length
        self.assertEqual(log_in(client, email="a" * 256 + "@example.com").status_code, 422)
        self.assertEqual(client.post("/login", data={"email": "maria@example.com", "password": "password123", "next": "/" * 301}).status_code, 422)
        self.assertEqual(sql("SELECT count(*) FROM login_attempts")[0][0], 0)


class RedirectTests(ClinicTest):
    def test_next_is_only_ever_a_path_on_this_site(self):
        for good in ("/book", "/reception?day=2030-01-01", "/doctor/patient/3"):
            self.assertEqual(safe_next(good), good)
        for bad in ("", None, "book", "//evil.example", "http://evil.example", "https://evil.example/x", "/\\evil.example",
                    "/\t/evil.example", "/\n/evil.example", "/a\rb", "\\\\evil.example", "/x\x7f"):
            self.assertIsNone(safe_next(bad), repr(bad))

    def test_a_log_in_with_a_hostile_next_goes_to_the_home_page(self):
        for hostile in ("//evil.example", "/\\evil.example", "https://evil.example"):
            r = visitor().post("/login", data={"email": "maria@example.com", "password": "password123", "next": hostile})
            self.assertEqual((r.status_code, r.headers["location"]), (303, "/book"), hostile)


class HeaderTests(ClinicTest):
    def test_every_answer_carries_the_protective_headers(self):
        for client, path in ((self.anonymous, "/"), (self.anonymous, "/login"), (self.reception, "/reception"), (self.reception, "/api/patients"),
                             (self.anonymous, "/nothing-here")):
            h = client.get(path).headers
            self.assertEqual(h["x-content-type-options"], "nosniff", path)
            self.assertEqual(h["x-frame-options"], "DENY", path)
            self.assertEqual(h["referrer-policy"], "same-origin", path)
            self.assertIn("frame-ancestors 'none'", h["content-security-policy"], path)
            self.assertIn("form-action 'self'", h["content-security-policy"], path)
            self.assertNotIn("http", h["content-security-policy"], path)  # nothing may load from another site
            self.assertEqual(h["cache-control"], "no-store", path)

    def test_pages_and_data_are_never_cached_but_static_files_may_be(self):
        self.assertNotIn("no-store", self.anonymous.get("/static/css/site.css").headers.get("cache-control", ""))
        self.assertEqual(self.anonymous.get("/static/css/site.css").status_code, 200)

    def test_the_api_documentation_keeps_working(self):
        r = self.anonymous.get("/docs")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("content-security-policy", r.headers)  # its viewer loads from a CDN


class CrossSiteTests(ClinicTest):
    def test_a_change_that_comes_from_another_site_is_refused(self):
        doctor = self.doctor_id("smith")
        body = {"doctor_id": doctor, "start_at": self.free_slot(self.reception, doctor)}
        for origin in ("https://evil.example", "http://testserver.evil.example", "null"):
            r = self.reception.post("/api/appointments", json=body, headers={"Origin": origin})
            self.assertEqual(r.status_code, 403, origin)
            self.assertEqual(r.json(), {"detail": "Cross-site request refused"})
        self.assertEqual(sql("SELECT count(*) FROM appointments")[0][0], 0)

    def test_the_same_site_and_a_request_without_origin_work(self):
        doctor = self.doctor_id("smith")
        slots = [self.free_slot(self.reception, doctor, index=i) for i in (0, 1)]
        same = self.reception.post("/api/appointments", json={"doctor_id": doctor, "start_at": slots[0], "walk_in": None, "patient_id": 1},
                                   headers={"Origin": "http://testserver"})
        self.assertNotEqual(same.status_code, 403)
        none = self.reception.post("/api/appointments", json={"doctor_id": doctor, "start_at": slots[1], "patient_id": 1})
        self.assertNotEqual(none.status_code, 403)

    def test_logging_out_cannot_be_forced_from_another_site(self):
        client = visitor("203.0.113.40")
        log_in(client)
        self.assertEqual(client.post("/logout", headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(client.get("/book").status_code, 200)  # still logged in

    def test_reading_is_not_limited_by_origin(self):
        self.assertEqual(self.anonymous.get("/", headers={"Origin": "https://evil.example"}).status_code, 200)


class SizeLimitTests(ClinicTest):
    def test_a_very_large_request_is_refused_before_it_is_read(self):
        r = self.anonymous.post("/login", content=b"x" * 1_000_001, headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual((r.status_code, r.json()["detail"]), (413, "Request too large"))

    def test_a_normal_form_is_fine(self):
        self.assertEqual(self.anonymous.post("/login", data={"email": "nobody@example.com", "password": "x"}).status_code, 401)


class EveryRouteTests(ClinicTest):
    """A route someone forgot to protect would show up here."""

    OPEN = {("GET", "/api/doctors"), ("GET", "/"), ("GET", "/about"), ("GET", "/contact"), ("GET", "/doctors"), ("GET", "/login"),
            ("GET", "/register"), ("GET", "/claim"), ("POST", "/login"), ("POST", "/register"), ("POST", "/claim"),
            ("POST", "/claim/request"), ("GET", "/dev/outbox"), ("POST", "/logout"), ("GET", "/docs"), ("GET", "/openapi.json"), ("GET", "/docs/oauth2-redirect")}

    def routes(self):
        for router in ROUTERS:
            for route in router.routes:
                for method in route.methods - {"HEAD", "OPTIONS"}:
                    if (method, route.path) not in self.OPEN:
                        yield method, route.path

    @staticmethod
    def url(path):
        return re.sub(r"\{[^}]+\}", "1", path)  # a path parameter becomes the number 1

    def test_no_route_answers_without_a_login(self):
        seen = 0
        for method, path in self.routes():
            r = self.anonymous.request(method, self.url(path), json={} if method != "GET" else None)
            if path.startswith("/api"):
                self.assertEqual(r.status_code, 401, f"{method} {path}")
            else:
                self.assertEqual((r.status_code, r.headers.get("location", "").startswith("/login")), (303, True), f"{method} {path}")
            seen += 1
        self.assertGreaterEqual(seen, 35)  # the sweep really looked at the routes

    def test_nobody_below_admin_reaches_the_admin_routes(self):
        for who in (self.new_patient(), self.reception, self.smith):
            for method, path in self.routes():
                if "/admin" in path:
                    r = who.request(method, self.url(path), json={} if method != "GET" else None)
                    self.assertEqual(r.status_code, 403, f"{method} {path}")

    def test_nobody_but_reception_reaches_the_reception_and_patient_search_routes(self):
        for who in (self.new_patient(), self.smith, self.admin):
            for method, path in self.routes():
                if path.startswith(("/reception", "/api/patients")):
                    r = who.request(method, self.url(path), json={} if method != "GET" else None)
                    self.assertEqual(r.status_code, 403, f"{method} {path}")

    def test_the_route_table_has_no_surprise(self):
        paths = {path for _, path in self.routes()}
        self.assertFalse([p for p in paths if "debug" in p or "test" in p or "shell" in p])


class OddInputTests(ClinicTest):
    """Strange input must be answered with a 4xx message, never a 500."""

    def test_huge_numbers_odd_text_and_wrong_types(self):
        patient = self.new_patient()
        huge = "9" * 25
        cases = [
            (patient, "get", f"/api/appointments/{huge}"), (patient, "post", f"/api/appointments/{huge}/cancel"),
            (self.reception, "get", f"/reception/patient/{huge}"), (self.smith, "get", f"/doctor/patient/{huge}"),
            (self.reception, "post", f"/api/patients/{huge}/email"), (self.admin, "patch", f"/api/admin/users/{huge}"),
            (self.anonymous, "get", f"/doctors?offset={huge}"), (self.anonymous, "get", f"/api/doctors?limit={huge}"),
            (self.anonymous, "get", "/api/doctors?limit=abc"), (self.reception, "get", f"/api/patients?offset={huge}"),
            (self.admin, "get", f"/admin?offset={huge}"), (self.admin, "get", f"/admin/audit?offset={huge}"),
            (self.admin, "get", "/admin/reports?date_from=nonsense&date_to=%00"), (self.reception, "get", "/reception?day=%00"),
            (self.reception, "get", "/api/patients?q=" + "%00"), (self.anonymous, "get", "/doctors?q=" + "a" * 5000),
            (self.reception, "get", "/api/patients?q=" + "%25" * 300), (patient, "get", f"/book?doctor={huge}"),
        ]
        for client, method, url in cases:
            r = getattr(client, method)(url, **({"json": {}} if method in ("post", "patch") else {}))
            self.assertLess(r.status_code, 500, f"{method} {url[:70]} -> {r.status_code}")

    def test_json_of_the_wrong_shape_is_a_422(self):
        for body in ([], "text", 5, {"doctor_id": "x"}, {"doctor_id": 1, "start_at": {}}):
            r = self.reception.post("/api/appointments", json=body)
            self.assertEqual(r.status_code, 422, body)


if __name__ == "__main__":
    unittest.main()
