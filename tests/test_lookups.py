"""Finding doctors, patients and accounts when there are many of them: filters, paging and one search box."""
import random
import unittest
import uuid
from datetime import date, timedelta

from base import ClinicTest, sql

LOOKUP = "Lookup Medicine"


def add_lookup_doctors(count=14):
    """Extra doctors with a specialty of their own, so a test can look for exactly them."""
    sql("WITH u AS (INSERT INTO users(email,password_hash,role,full_name) SELECT 'lookup-doc-'||g||'@example.com','x','doctor',"
        "'Dr. Lookup '||lpad(g::text,2,'0') FROM generate_series(1,%s) g RETURNING id) "
        "INSERT INTO doctors(user_id,specialty) SELECT id,%s FROM u", count, LOOKUP)


def remove_lookup_doctors():
    sql("DELETE FROM doctors WHERE specialty=%s", LOOKUP)
    sql("DELETE FROM users WHERE email LIKE 'lookup-doc-%%'")


class DoctorLookupTests(ClinicTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_lookup_doctors()
        cls.addClassCleanup(remove_lookup_doctors)

    def doctors(self, **params):
        r = self.anonymous.get("/api/doctors", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return [d["full_name"] for d in r.json()]

    def test_pages_of_doctors_follow_each_other_without_overlap(self):
        names = []
        for offset in (0, 5, 10):
            names += self.doctors(specialty="Lookup", limit=5, offset=offset)
        self.assertEqual(names, [f"Dr. Lookup {i:02d}" for i in range(1, 15)])
        self.assertEqual(self.doctors(specialty="Lookup", limit=5, offset=14), [])

    def test_search_matches_a_name_or_a_specialty_and_wildcards_are_plain_characters(self):
        self.assertEqual(self.doctors(q="lookup 07"), ["Dr. Lookup 07"])
        self.assertEqual(len(self.doctors(q="lookup medicine")), 14)  # the specialty counts too
        self.assertEqual(self.doctors(q="Dr. Paul"), ["Dr. Paul Lee"])
        self.assertEqual(self.doctors(q="%"), [])  # not "everything"
        self.assertEqual(self.doctors(q="_"), [])
        self.assertEqual(self.doctors(specialty="dentist", q="lee"), ["Dr. Paul Lee"])
        self.assertEqual(self.doctors(specialty="dentist", q="smith"), [])

    def test_bad_paging_values_are_refused(self):
        for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
            self.assertEqual(self.anonymous.get("/api/doctors", params=params).status_code, 422, params)

    def test_the_public_page_shows_twelve_at_a_time(self):
        first = self.anonymous.get("/doctors", params={"specialty": "Lookup"}).text
        self.assertEqual(first.count('class="card doctor"'), 12)
        self.assertIn("Showing 1 to 12", first)
        self.assertIn("&offset=12", first)
        self.assertNotIn(">Previous<", first)
        second = self.anonymous.get("/doctors", params={"specialty": "Lookup", "offset": 12}).text
        self.assertEqual(second.count('class="card doctor"'), 2)
        self.assertIn(">Previous<", second)
        self.assertNotIn(">Next<", second)
        self.assertEqual(self.anonymous.get("/doctors", params={"q": "lookup 03"}).text.count('class="card doctor"'), 1)
        self.assertEqual(self.anonymous.get("/doctors", params={"offset": -5}).status_code, 200)

    def test_the_home_page_loads_four_doctors(self):
        self.assertEqual(self.anonymous.get("/").text.count('class="card doctor"'), 4)

    def test_booking_page_does_not_send_a_card_for_every_doctor(self):
        patient = self.new_patient()
        html = patient.get("/book").text
        self.assertNotIn("Dr. Lookup 05", html)  # the doctors arrive in pages, through /api/doctors
        self.assertIn("Lookup Medicine", html)   # but the specialties are there
        self.assertIn("Dentist", html)

    def test_a_doctor_chosen_on_the_public_page_is_chosen_on_the_booking_page(self):
        patient = self.new_patient()
        lee = self.doctor_id("lee")
        self.assertIn("Dr. Paul Lee", patient.get(f"/book?doctor={lee}").text)
        self.assertEqual(patient.get("/book?doctor=99999").status_code, 200)  # an unknown doctor is just not chosen
        self.assertNotIn("Dr. Paul Lee", patient.get("/book").text)

    def test_a_specialty_keeps_one_spelling(self):
        lee = self.doctor_id("lee")
        r = self.admin.patch(f"/api/admin/doctors/{lee}", json={"specialty": "  DENTIST "})
        self.assertEqual((r.status_code, r.json()["specialty"]), (200, "Dentist"))
        r = self.admin.patch(f"/api/admin/doctors/{lee}", json={"specialty": "lookup    medicine"})
        self.assertEqual(r.json()["specialty"], LOOKUP)  # an existing spelling wins
        self.assertEqual(self.admin.patch(f"/api/admin/doctors/{lee}", json={"specialty": "Dentist"}).json()["specialty"], "Dentist")
        for bad in ("   ", "x"):
            self.assertEqual(self.admin.patch(f"/api/admin/doctors/{lee}", json={"specialty": bad}).status_code, 422, bad)


class PatientSearchTests(ClinicTest):
    def setUp(self):
        super().setUp()
        self.tag = uuid.uuid4().hex[:6]
        number = lambda prefix: prefix + f"{random.randrange(10**7):07d}"  # ten digits, like 0501234567
        day = lambda: date(1950, 1, 1) + timedelta(days=random.randrange(20000))
        self.phone, self.boris_born, self.anna_born = number("050"), day(), day()
        self.anna = self.make(f"Zq{self.tag} Anna", self.anna_born.isoformat(), self.phone, f"anna.{self.tag}@example.com")
        self.boris = self.make(f"Zq{self.tag} Boris", self.boris_born.isoformat(), number("067"))
        self.last = self.make(f"Kovalenko Zq{self.tag}", "1973-03-03", number("093"))

    def make(self, name, born, phone, email=None):
        body = {"full_name": name, "date_of_birth": born, "phone": phone, **({"email": email} if email else {})}
        r = self.reception.post("/api/patients", json=body)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def found(self, q, **params):
        r = self.reception.get("/api/patients", params={"q": q, **params})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def ids(self, q, **params):
        return [p["id"] for p in self.found(q, **params)]

    def test_a_name_matches_anywhere_and_names_that_start_with_it_come_first(self):
        self.assertEqual(self.ids(f"zq{self.tag}"), [self.anna, self.boris, self.last])

    def test_a_phone_number_is_found_however_it_is_typed(self):
        p = self.phone
        for typed in (p, f"{p[:3]} {p[3:6]} {p[6:8]} {p[8:]}", "+38" + p, f"({p[:3]}) {p[3:6]}-{p[6:8]}-{p[8:]}", "38" + p):
            self.assertEqual(self.ids(typed), [self.anna], typed)
        self.assertEqual(self.ids(p[3:]), [self.anna])  # part of a number, three digits or more
        self.assertEqual(self.ids(p[:-1] + str((int(p[-1]) + 1) % 10)), [])

    def test_an_email_is_found_by_any_part_of_it(self):
        self.assertEqual(self.ids(f"anna.{self.tag}@example.com"), [self.anna])
        self.assertEqual(self.ids(f"anna.{self.tag}"), [self.anna])

    def test_a_date_of_birth_is_found_in_the_usual_forms(self):
        d = self.boris_born
        for typed in (d.isoformat(), d.strftime("%d.%m.%Y"), d.strftime("%d/%m/%Y")):
            self.assertEqual(self.ids(typed), [self.boris], typed)

    def test_every_result_says_who_it_is_and_whether_it_can_log_in(self):
        by_id = {p["id"]: p for p in self.found(f"Zq{self.tag}")}
        self.assertEqual((by_id[self.anna]["email"], by_id[self.anna]["has_account"], by_id[self.anna]["invited"]),
                         (f"anna.{self.tag}@example.com", True, True))
        self.assertEqual((by_id[self.boris]["email"], by_id[self.boris]["has_account"], by_id[self.boris]["invited"]), (None, False, False))
        self.assertEqual(by_id[self.anna]["date_of_birth"], self.anna_born.isoformat())

    def test_results_come_in_pages_that_do_not_overlap(self):
        ids = [self.make(f"Zq{self.tag} Page {i:02d}", "1960-06-06", "0501110009") for i in range(12)]
        got = []
        for offset in (0, 5, 10):
            got += self.ids(f"Zq{self.tag} Page", limit=5, offset=offset)
        self.assertEqual(got, ids)
        self.assertEqual(len(self.found("", limit=3)), 3)  # no text: everybody, alphabetically, one page

    def test_wildcards_and_nonsense_match_nothing(self):
        for q in ("%", "_", "%%", "zzzz-nobody-zzzz"):
            self.assertEqual(self.found(q), [], q)

    def test_bad_paging_values_are_refused(self):
        for params in ({"limit": 0}, {"limit": 51}, {"offset": -1}):
            self.assertEqual(self.reception.get("/api/patients", params=params).status_code, 422, params)

    def test_only_reception_may_search(self):
        for who in (self.new_patient(), self.smith, self.admin, self.anonymous):
            self.assertIn(who.get("/api/patients", params={"q": "a"}).status_code, (401, 403))


class DoctorsPatientsTests(ClinicTest):
    """The doctor's own list of patients: their patients only, latest first, 25 at a time, one search box."""

    def setUp(self):
        super().setUp()
        self.tag = uuid.uuid4().hex[:6]
        sql("WITH p AS (INSERT INTO patients(full_name,date_of_birth,phone) SELECT %s||' '||lpad(g::text,2,'0'), date '1980-01-01'+g, "
            "'+3805'||lpad((7000000+g)::text,8,'0') FROM generate_series(1,27) g RETURNING id, full_name) "
            "INSERT INTO appointments(doctor_id,patient_id,start_at,end_at,status,created_by) SELECT %s, id, "
            "now() - right(full_name,2)::int * interval '1 day' - interval '1 hour', now() - right(full_name,2)::int * interval '1 day', 'completed', "
            "(SELECT id FROM users WHERE email='reception@riverside-clinic.com') FROM p",
            self.tag, self.doctor_id("smith"))

    def rows(self, html):
        return html.count('href="/doctor/patient/')

    def test_the_most_recently_seen_patient_is_first_and_pages_hold_25(self):
        first = self.smith.get("/doctor/patients", params={"q": self.tag}).text
        self.assertEqual(self.rows(first), 25)
        self.assertLess(first.index(f"{self.tag} 01"), first.index(f"{self.tag} 02"))  # seen yesterday comes before seen 2 days ago
        self.assertNotIn(f"{self.tag} 26", first)
        self.assertIn("&offset=25", first)
        second = self.smith.get("/doctor/patients", params={"q": self.tag, "offset": 25}).text
        self.assertEqual(self.rows(second), 2)
        self.assertIn(f"{self.tag} 27", second)
        self.assertIn(">Previous<", second)

    def test_one_box_finds_by_phone_and_by_date_of_birth(self):
        by_phone = self.smith.get("/doctor/patients", params={"q": "07000005"}).text
        self.assertEqual((self.rows(by_phone), f"{self.tag} 05" in by_phone), (1, True))
        by_birth = self.smith.get("/doctor/patients", params={"q": "06.01.1980"}).text  # 1980-01-01 + 5 days
        self.assertIn(f"{self.tag} 05", by_birth)

    def test_another_doctor_does_not_see_these_patients(self):
        html = self.reed.get("/doctor/patients", params={"q": self.tag}).text
        self.assertEqual(self.rows(html), 0)
        self.assertIn("No patient of yours matches this search.", html)
        self.assertEqual(self.reed.get("/doctor/patients", params={"q": "07000005"}).text.count(self.tag), 0)


class ScheduleFilterTests(ClinicTest):
    def test_the_day_can_be_narrowed_to_one_doctor_or_one_patient(self):
        tag, smith, lee = uuid.uuid4().hex[:6], self.doctor_id("smith"), self.doctor_id("lee")
        slot = self.free_slot(self.reception, smith)
        day = slot[:10]
        lee_slot = self.reception.get(f"/api/doctors/{lee}/slots", params={"day": day}).json()[0]
        self.assertEqual(self.book(self.reception, smith, slot, walk_in={"full_name": f"Fa{tag} Alpha", "date_of_birth": "1970-01-01", "phone": "0501112233"}).status_code, 201)
        self.assertEqual(self.book(self.reception, lee, lee_slot, walk_in={"full_name": f"Fb{tag} Beta", "date_of_birth": "1971-01-01", "phone": "0501112233"}).status_code, 201)

        both = self.reception.get("/reception", params={"day": day}).text
        self.assertTrue(f"Fa{tag} Alpha" in both and f"Fb{tag} Beta" in both)
        by_doctor = self.reception.get("/reception", params={"day": day, "q": "Smith"}).text
        self.assertTrue(f"Fa{tag} Alpha" in by_doctor and f"Fb{tag} Beta" not in by_doctor)
        by_patient = self.reception.get("/reception", params={"day": day, "q": "beta"}).text
        self.assertTrue(f"Fb{tag} Beta" in by_patient and f"Fa{tag} Alpha" not in by_patient)
        none = self.reception.get("/reception", params={"day": day, "q": "nobody-here"}).text
        self.assertIn("No appointment on this day matches the filter.", none)
        self.assertIn("q=Smith", by_doctor)          # the day links keep the filter
        self.assertIn("Clear filter", by_doctor)
        self.assertEqual(self.reception.get("/reception", params={"day": day, "q": "%"}).text.count(f"Fa{tag}"), 0)  # a plain character


class AdminListTests(ClinicTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_lookup_doctors()
        sql("INSERT INTO users(email,password_hash,role,full_name) SELECT 'bulk-staff-'||lpad(g::text,2,'0')||'@example.com','x',"
            "'receptionist','Bulk Staff '||lpad(g::text,2,'0') FROM generate_series(1,27) g")
        cls.addClassCleanup(remove_lookup_doctors)
        cls.addClassCleanup(lambda: sql("DELETE FROM users WHERE email LIKE 'bulk-staff-%%'"))

    def test_the_account_list_is_staff_only_and_one_page_at_a_time(self):
        first = self.admin.get("/admin").text
        self.assertNotIn("maria@example.com", first)            # 5,000 patients must not become 5,000 rows
        self.assertIn("Bulk Staff 01", first)
        self.assertNotIn("Bulk Staff 27", first)
        self.assertIn("&offset=25", first)
        self.assertEqual(first.count("text-transform:capitalize"), 25)  # one row per account
        second = self.admin.get("/admin", params={"offset": 25}).text
        self.assertIn("Bulk Staff 27", second)
        self.assertIn(">Previous<", second)
        self.assertNotIn(">Next<", second)

    def test_patients_are_found_by_asking_for_them(self):
        patients = self.admin.get("/admin", params={"role": "patient"}).text
        self.assertIn(">patient</td>", patients)
        self.assertNotIn(">doctor</td>", patients)
        self.assertIn("maria@example.com", self.admin.get("/admin", params={"role": "patient", "q": "maria"}).text)
        self.assertIn("No account matches.", self.admin.get("/admin", params={"q": "maria@example.com"}).text)  # staff only by default
        self.assertEqual(self.admin.get("/admin", params={"q": "bulk-staff-03@"}).text.count("data-user="), 1)
        self.assertEqual(self.admin.get("/admin", params={"role": "hacker"}).status_code, 200)       # unknown filter: staff
        self.assertEqual(self.admin.get("/admin", params={"q": "%"}).text.count("data-user="), 0)

    def test_doctor_profiles_have_their_own_searchable_page_with_ten_at_a_time(self):
        first = self.admin.get("/admin/doctors", params={"q": "Lookup"}).text
        self.assertEqual(first.count("data-doctor="), 10)
        self.assertIn("&offset=10", first)
        self.assertEqual(self.admin.get("/admin/doctors", params={"q": "Lookup", "offset": 10}).text.count("data-doctor="), 4)
        self.assertIn("Dr. Paul Lee", self.admin.get("/admin/doctors", params={"q": "dentist"}).text)
        self.assertIn('list="specialties"', first)  # the existing spellings are suggested
        self.assertIn('href="/admin/doctors"', self.admin.get("/admin").text)

    def test_only_an_admin_opens_the_doctor_profiles(self):
        for who in (self.reception, self.smith, self.new_patient()):
            self.assertEqual(who.get("/admin/doctors").status_code, 403)
        self.assertEqual(self.anonymous.get("/admin/doctors").status_code, 303)

    def test_the_audit_log_pages_without_a_false_next_link(self):
        sql("INSERT INTO audit_log(action,entity,entity_id) SELECT 'view_patient','patient',g FROM generate_series(1,25) g")
        exactly = self.admin.get("/admin/audit").text
        self.assertNotIn(">Next<", exactly)  # exactly one full page: nothing beyond it
        sql("INSERT INTO audit_log(action,entity,entity_id) VALUES ('view_patient','patient',99)")
        self.assertIn(">Next<", self.admin.get("/admin/audit").text)


if __name__ == "__main__":
    unittest.main()
