# ClinicFlow

**Team 7 (SDT-208):** Denys Konovalov. Solo project: database, API, frontend, tests, documentation. Final release (Stage 4).

ClinicFlow is the appointment system of a small clinic. Patients book online, receptionists run the daily schedule, doctors keep their agenda and visit notes, and the admin manages accounts and sees the audit log and reports. The public website (home, about, doctors, contact) is the clinic's face; the application sits behind the login. All 24 functional requirements of the proposal are implemented (see *Requirements status*).

Stack: FastAPI, SQLAlchemy 2 (ORM) on PostgreSQL 16 (Docker), Alembic, Jinja2 templates with a little JavaScript, `unittest`, GitHub Actions.

**Contents:** [Screenshots](#screenshots) · [Run](#run) · [Test credentials](#test-credentials) · [Code layout](#code-layout) · [Authentication and authorization](#authentication-and-authorization) · [Pages and API](#pages-and-api) · [Data model](#data-model) · [Claiming an account](#patients-registered-at-the-desk-claiming-the-account-instead-of-merging) · [Finding people at scale](#finding-people-when-there-are-many-of-them) · [Double booking](#double-booking-approaches-considered) · [Requirements status](#requirements-status) · [Tests and CI](#automated-tests-ci-and-end-to-end) · [Known limitations](#known-limitations)

## Screenshots

| Patient: booking | Patient at home: claiming an account made at the desk |
|---|---|
| ![Patient books an appointment](docs/screenshots/patient-book.jpg) | ![Claim an account](docs/screenshots/claim-account.jpg) |
| **Receptionist: the daily schedule** | **Doctor: agenda and visit notes** |
| ![Daily schedule](docs/screenshots/reception-schedule.jpg) | ![Doctor agenda](docs/screenshots/doctor-agenda.jpg) |

**Admin: the audit log**

![Audit log](docs/screenshots/admin-audit.jpg)

## Run

Requires Docker Desktop and Python 3.11+ (the pinned dependencies need it).

```bash
docker compose up -d                              # PostgreSQL on 127.0.0.1:5434
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt     # Linux/macOS: .venv/bin/pip
.venv\Scripts\alembic upgrade head                # creates all tables
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000 (API documentation: /docs). Demo data is inserted on the first start. If port 8000 is busy, use another one, for example `--port 8001`.

### Test credentials

Everything here is fictional and for testing only. The demo data creates these accounts on the first start (`app/seed_data.py`); every one has the password `password123`.

| Role | Name | Email | Password |
|---|---|---|---|
| Admin | Olena Marchenko | admin@riverside-clinic.com | password123 |
| Receptionist | Nina Petrenko | reception@riverside-clinic.com | password123 |
| Doctor (General practice) | Dr. Anna Smith | dr.smith@riverside-clinic.com | password123 |
| Doctor (General practice) | Dr. Daniel Reed | dr.reed@riverside-clinic.com | password123 |
| Doctor (Dentist) | Dr. Paul Lee | dr.lee@riverside-clinic.com | password123 |
| Doctor (Physiotherapist) | Dr. Maria Costa | dr.costa@riverside-clinic.com | password123 |
| Doctor (Pediatrician) | Dr. Samuel Okoye | dr.okoye@riverside-clinic.com | password123 |
| Patient | Maria Kovalenko (born 14.03.1988) | maria@example.com | password123 |
| Patient | John Carter (born 02.11.1979) | john@example.com | password123 |

- **Peter Hall** (born 21.07.1964) is a patient registered at the desk without an email, so he has no login. Use him to try *Add email* and the claim flow.
- **Accounts you create yourself** have the password you chose: staff accounts made by the admin, patients who register, and patients who claim an account with a code. There is nothing to read the claim code from except the demo outbox at `/dev/outbox`, which needs no login.
- **Database** (Docker, `docker-compose.yml`): host `127.0.0.1`, port `5434`, user `clinic`, password `clinic`, databases `clinicflow` (the application) and `clinicflow_test` (created and dropped by the tests), plus the maintenance database `postgres`. Connection string: `postgresql://clinic:clinic@127.0.0.1:5434/clinicflow`. Connect with `docker exec -it clinicflow-beta-db-1 psql -U clinic -d clinicflow`. Use `127.0.0.1` and not `localhost`: on some Windows machines `localhost` tries IPv6 first and every connection then waits 10 seconds or more.
- **GitHub Actions** starts its own PostgreSQL with the same user, password and database names. They exist only for the length of the run.
- There are no API keys, tokens, mail-server logins or other secrets: the mail backend is the demo outbox, and the session cookie is a random token created at log-in.

Tests (real PostgreSQL; a separate `clinicflow_test` database is created and built by Alembic): `.venv\Scripts\python -m unittest discover -s tests` (161 tests).
Do not run the tests with `DATABASE_URL` pointing at data you want to keep: the tests set their own database, but the test database is dropped and recreated each run.
Reset the development database: `docker compose down -v`, then run the steps above again. Check that models and database agree: `alembic check`.

Settings (environment variables): `DATABASE_URL` (default `postgresql://clinic:clinic@127.0.0.1:5434/clinicflow`), `CLINIC_TZ` (default Europe/Kyiv), `SEED_DEMO_DATA` (default 1: the demo data is inserted into an empty database), `COOKIE_SECURE` (default 0; set it to 1 when the site is served over HTTPS), `ENABLE_DOCS` (default 1; 0 hides `/docs` and `/openapi.json`), `MAIL_BACKEND` (default `outbox`). The limits for failed log-ins (5 per address and email, 20 per address, over 15 minutes) and the largest request (1 MB) are in `app/config.py`. Clinic name, address, hours and the business rules (24 h cancellation, 30 days ahead, 3 no-shows in 90 days) are in `app/config.py`.

## Code layout

| File | Responsibility |
|---|---|
| `app/models.py` | the data model (SQLAlchemy), compared with the database by Alembic |
| `app/security.py` | scrypt password hashing |
| `app/permissions.py` | the role-to-actions table, `has_permission`, ownership check `can_access` |
| `app/deps.py` | `get_current_user` (never raises), `login_required`, `require_permission(action)` |
| `app/pages.py` | HTML pages, login, logout, registration |
| `app/routes/` | the JSON API (`/api/...`) |
| `app/services.py` | slot computation, status changes, audit log, notifications, the doctor lock, registering a patient at the desk |
| `app/throttle.py` | rate limiting of failed log-ins and claim codes (table `login_attempts`) |
| `app/claims.py`, `app/mail.py` | a patient registered at the desk sets a password with an emailed code; sending email behind one function and a backend switch (today the demo outbox) |
| `templates/`, `static/` | Jinja templates, CSS, JavaScript, photographs |
| `app/seed_data.py`, `app/seed.py` | the demo data as plain values (edit it there) and the code that inserts it once into an empty database; run by hand with `python -m app.seed` |
| `migrations/` | Alembic: `0001` tables generated from the models, `0002` database triggers, `0003` a `link` column on notifications, `0004` the `account_claims` table, an optional password for patients and the `link` column dropped again, `0005` the `login_attempts` table |

## Authentication and authorization

- **Passwords** are stored as `scrypt$salt$digest` (never the password). Login compares in constant time, and an unknown email costs the same time as a wrong password.
- **Login sessions** are rows in `login_sessions`. The browser keeps only a random token in a cookie that is `HttpOnly` (JavaScript cannot read it) and `SameSite=Lax` (cross-site POSTs do not carry it). A session lasts 8 hours; expiry is checked in the query, and a user's expired rows are deleted at their next login. Logout is a POST that deletes the row first and then the cookie, so a copy of the token stops working at once. A deactivated user's open sessions stop working too.
- **The cookie** also gets the `Secure` flag when `COOKIE_SECURE=1` (set it when the site is served over HTTPS); then every answer also carries `Strict-Transport-Security`.
- **Rate limiting** (`app/throttle.py`): a failed log-in, or a wrong claim code, is a row in `login_attempts`. Five failures from one address for one email, or twenty from one address, within 15 minutes, and the answer is **429** with `Retry-After` before the password is checked. The limit is per address *and* email, so a stranger cannot lock a patient out of their own account by failing on purpose. The answer is the same for an email that exists and one that does not. Behind a reverse proxy, start uvicorn with `--proxy-headers --forwarded-allow-ips=<the proxy>`; `X-Forwarded-For` is never read directly because anybody can send it.
- **Registration** never takes a role: the database default `patient` applies, and the form has no role field.
- **Permissions** are one table, `PERMISSIONS`, mapping each role to actions. Routes and templates ask `has_permission(user, "action")`, never for a role name: `require_permission("book_appointment")` gives **401** without a session and **403** without the permission. **Ownership** needs the row, so it is checked in the handler with `can_access(user, appointment)`: another patient's or doctor's appointment answers 403.
- **Errors:** one handler decides by path. `/api/...` answers JSON with the status; a page without a session redirects (303) to `/login?next=...`; other errors render an error page. `next` is only followed if it is a path on this site.
- **Templates** use the same `has_permission`, so the navigation shows only what the user may open; the routes check again.

| | Patient | Receptionist | Doctor | Admin |
|---|---|---|---|---|
| Book / cancel / move appointments | own (cancel and move up to 24 h before) | any patient, no 24 h limit, walk-ins | no | no |
| See appointments | own | the whole day, all doctors | own only | no |
| Check in, mark no-show | no | yes | no | no |
| Complete a visit, write the note | no | no | own checked-in appointments | no |
| Read a visit note | own | no | the ones they wrote | no |
| Working hours, time off | no | no | own | no |
| Create / deactivate accounts, edit doctor profiles | no | no | no | yes |
| Audit log, reports | no | no | no | yes |

## Pages and API

Pages (Jinja, server-rendered; JavaScript only where the page must react without reloading, such as the slot picker): `/`, `/about`, `/doctors`, `/contact`, `/login`, `/register`, `/claim` (set a password after a visit to the clinic), `/dev/outbox` (demo mail); patient `/book`, `/appointments`, `/notifications`; reception `/reception`, `/reception/patient/<id>` (all bookings of one patient, and adding an email to a patient who has none); doctor `/doctor`, `/doctor/patients` and `/doctor/patient/<id>` (the doctor's own patients, with only the notes that doctor wrote; viewing is audited), `/doctor/schedule` (the weekly hours editor, with the next date of each weekday, and a table of the next 14 days showing working hours, time off, days off and bookings); admin `/admin` (accounts: staff by default, search, role filter, 25 per page), `/admin/doctors` (doctor profiles, 10 per page, search), `/admin/audit`, `/admin/reports`.

The JSON API is under `/api` and uses the same session cookie. Status codes: 201 created, 204 no content, 400 date outside the allowed window, 401 not signed in, 403 permission or ownership, 404 missing, 409 conflict (slot taken, illegal status change, 24 h rule), 422 invalid input (one readable message per field).

| Method and path | Needs | Purpose |
|---|---|---|
| GET /api/doctors?specialty=&q=&limit=&offset= | nothing | search the team by specialty and by name or specialty text, one page at a time (`limit` 1 to 100, default 50) |
| GET /api/doctors/{id}/slots?day= | session | free slots, up to 30 days ahead |
| GET, PUT /api/doctors/me/working-hours | `edit_own_schedule` | weekly schedule |
| GET, POST /api/doctors/me/time-off; DELETE .../{id} | `edit_own_schedule` | time off (POST lists clashing appointments, needs `confirm`) |
| POST /api/appointments | `book_appointment` | book |
| GET /api/appointments (`day`) | `view_appointments` | own list / agenda / daily schedule |
| GET /api/appointments/{id}, .../history | `view_appointments`, `complete_visit` + ownership | detail, earlier visits |
| GET /api/appointments/{id}/note | `read_visit_note` + ownership | visit note (the read is audited) |
| POST /api/appointments/{id}/cancel, /reschedule | `change_appointment` + ownership | change |
| POST /api/appointments/{id}/check-in, /no-show | `handle_arrivals` | status |
| POST /api/appointments/{id}/complete | `complete_visit` + ownership | note and completion |
| GET /api/patients?q=&limit=&offset= | `manage_patients` | one search box: a name, an email, a phone number (digits in any form) or a date of birth; names that start with the text first; `limit` 1 to 50, default 10 |
| POST /api/patients | `manage_patients` | register a patient at the desk, with an optional email (a patient with the same name and date of birth, or an email already in use, is refused) |
| POST /api/patients/{id}/email | `manage_patients` | give a patient who has none an email, which creates the account to claim |
| GET /api/notifications; POST .../{id}/read | `use_notifications` | own notifications |
| POST /api/admin/users; PATCH .../{id} | `manage_accounts` | create staff, (de)activate (the account list is the `/admin` page) |
| PATCH /api/admin/doctors/{id} | `edit_doctor_profile` | doctor profile |
| GET /api/admin/audit, /api/admin/reports/doctors | `view_audit`, `view_reports` | audit log (filters, paging), report |

## Data model

![ER diagram](docs/er_diagram.png)

### Every foreign key: which column comes from which

A foreign key is a column whose value is copied from a column of another table, and the database refuses a value that does not exist there. In the diagram a blue row is a foreign key and names its source (`FK → users.id`); the line joins exactly those two columns. A person and a login are different things: `users` is only the login (email, password, role), and `patients` and `doctors` hold what the clinic knows about the person.

| Column that holds the key | Copied from | How many | Why it exists | On delete |
|---|---|---|---|---|
| `patients.user_id` + `user_role` | `users.id` + `role` | 0..1 patient per login | A patient may have a login. The pair is one composite key: the database checks that the account's role is `patient`, so a doctor's login can never own a patient record. `user_id` is empty for a patient registered at the desk without an email, and UNIQUE: one login, at most one patient record. | refused while referenced |
| `doctors.user_id` + `user_role` | `users.id` + `role` | 0..1 doctor per login | Same idea for doctors, with the role fixed to `doctor`. Here `user_id` can never be empty: a doctor profile without a login makes no sense. | refused while referenced |
| `appointments.patient_id` | `patients.id` | N visits : 1 patient | **Whose visit it is.** It points to the patient record, not to the login, because a patient may have no login. When a desk patient later claims an account, this column does not change. | refused: a patient with visits cannot be deleted |
| `appointments.doctor_id` | `doctors.id` | N visits : 1 doctor | **Whose calendar it is.** Specialty, slot length, working hours and time off hang on the doctor row, and the no-overlap rule is on `(doctor_id, time range)`. | refused |
| `appointments.created_by` | `users.id` | N bookings : 1 login | **Who made the booking:** the patient online, or reception at the desk. It points to a login because every booker has one. It is not the patient when reception books. | refused |
| `visit_notes.appointment_id` | `appointments.id` | 0..1 note : 1 visit, UNIQUE | One note per visit. The note is in its own table because it is the most sensitive text: one endpoint decides who may read it, and appointment lists never carry it. | refused |
| `working_hours.doctor_id` | `doctors.id` | N intervals : 1 doctor | The weekly intervals belong to a doctor. | CASCADE: they go with the doctor |
| `time_off.doctor_id` | `doctors.id` | N : 1 | The doctor's days away. | CASCADE |
| `login_sessions.user_id` | `users.id` | N sessions : 1 login | The cookie holds only a random token. This row says whose it is, and deleting it logs the browser out. | CASCADE: a deleted user cannot stay logged in |
| `account_claims.user_id` | `users.id` | N codes : 1 login | The one-time codes belong to the account that is waiting for a password. | CASCADE |
| `notifications.user_id` | `users.id` | N : 1 | The recipient of the message: patient, doctor or reception. | refused |
| `audit_log.actor_id` | `users.id` | N entries : 0..1 login | Who did it. NULL means the system acted (for example, a claim code being sent). | refused |

**Deliberately no foreign key:**

- `login_attempts.email`: plain text, not a key: it must also count tries for emails that do not exist, so it cannot point at `users`.
- `audit_log.entity` + `entity_id`: name a row in any table (an appointment, a patient, a user), so there is no single table to point at. The log also keeps an entry whatever happens to the record later.

### What the database enforces

Twelve tables, defined in `app/models.py` and created by Alembic. `alembic check` reports no difference between the models and the database. What the database enforces by itself:
- `no_doctor_overlap` and `no_patient_overlap`: exclusion constraints, so two active appointments for one doctor or one patient can never overlap, even for simultaneous requests. Cancelled and no-show rows are ignored, so a cancelled slot is free again.
- **Accounts and profiles:** `users` is the one identity table. `patients` and `doctors` are profile tables whose `(user_id, user_role)` is a composite foreign key to `users(id, role)` with a fixed role, so a patient record can only belong to a patient account and a doctor profile only to a doctor account, and the role of an account that has a profile cannot be changed. The reverse is a deferred constraint trigger: a user with role patient or doctor must have its profile row by commit time. `patients.user_id` stays NULL only for a patient registered without an email, and `users.password_hash` is NULL only for a patient account the clinic created and nobody has claimed yet (a `CHECK` allows that for the role `patient` only; see below). Names are stored once, in `users.full_name` (`Doctor.full_name` reads it through the relationship).
- A trigger on `appointments` refuses illegal status changes (the state machine also lives in code, with a clear 409).
- `login_sessions` rows are deleted with their user (`ON DELETE CASCADE`).
- Unique email; role, status and slot length lists as `CHECK`; `start < end`; a doctor's working-hour intervals cannot overlap; one visit note per appointment.
- `login_attempts` holds the failed log-in and claim tries of the last 15 minutes. It has no foreign key on purpose: it must also count emails that do not exist.
- Indexes: doctor specialty, appointments by doctor / patient / start time, time off, notifications, audit log, sessions by user.

## Phone numbers

A phone number is **required** for every patient (registration, walk-in form, booking with a new walk-in): an empty one is refused (400 on the registration page, 422 in the API), and so is one with letters or fewer than 7 or more than 15 digits. Accounts and walk-ins created before this rule may have no phone. Every number is checked and stored in one form, `+` and digits (`+380501112233`). Typing `050 111 22 33`, `+380 (50) 111-22-33` or `0034 552 345 433` all work; a local number starting with 0 is read as a number in `COUNTRY_CODE` (`app/config.py`, default 380). Letters or fewer than 7 or more than 15 digits are refused (422, or 400 on the registration form). Pages show the number readably (`+380 50 111 22 33`).

## Patients registered at the desk: claiming the account instead of merging

A patient who comes to the desk can leave an email. Reception registers them (the new-patient form, booking with a new patient, or **Add email** on the patient's page later) and the system creates **one** patient record and **one** account for it, without a password (`users.password_hash` is NULL). Nobody can log in to that account. The person sets the password themselves:

1. At home they open *Create a patient account* and type the email. The page says *This email is already used* and shows a small link, **Been to the clinic in person?** (the Log in page has the same link). It leads to `/claim`.
2. **Send me a code** (`POST /claim/request`) emails a 6-digit code. The page gives the same answer for every email ("If this email has a clinic record waiting, we sent a code") and sends nothing for an unknown email, an account that already has a password, a staff account or a deactivated one, so the page does not reveal which emails the clinic knows.
3. They enter the email, the code, their **date of birth** and a new password (`POST /claim`). When everything is right the password is stored (scrypt), the code is marked used, the action is audited (`claim_account`) and the person is logged in. The appointments reception booked earlier are already on that record.

Rules that make this safe (all on the server, all tested):
- The code is stored hashed like a password (`account_claims.code_hash`), works for 15 minutes and once. Five wrong tries kill it. The counter is saved even though the page answers with an error, and the row is locked while it is checked, so ten parallel guesses still get five tries in total.
- A new code can be asked for after 60 seconds and replaces the older one.
- The date of birth is required too. If reception mistypes an email and a stranger owns that address, they get the code but not the patient's record.
- Every failure (wrong code, wrong date of birth, old code, unknown email) gives one message. A short password is refused before a try is used.
- Logging in to an unclaimed account gives the usual "Wrong email or password" and takes the same time (the dummy hash). The database refuses a missing password for doctors, receptionists and admins.
- No second record is ever created for a patient with an email: the email is unique, and a patient with the same name and date of birth is refused at the desk. A patient without an email (a child, an older person) stays a record without an account until reception adds one. The only way left to get two records is such a person registering online on their own with a different email.

**Audit:** registering a patient at the desk is written to the audit log as `create_walk_in` (with whether an email was given and who did it), whether reception uses the patient form or books with a new patient. The entry is written in the same transaction as the patient, so a refused booking leaves neither.

**Why this replaced merging:** the old design created a second record, then asked reception to compare the two, tick two boxes and merge them, which deleted a record and relied on a person looking at an ID. Now the patient proves they own the email (the code) and are the patient (the date of birth), and nothing is deleted.

**Email in the demo:** the app sends email through one function, `send_email` (`app/mail.py`), and `MAIL_BACKEND` names where a message goes. There is one backend, `outbox` (the default): the message is kept in memory (the last 50) and shown at `/dev/outbox`, which the claim page links to while the demo backend is active. That page exists only for that backend and answers 404 for any other. The code, its hash, expiry and try limit are the same whatever the backend is.
**Real email later:** write a function with the same three arguments (`to`, `subject`, `body`), add it to `BACKENDS` in `app/mail.py`, and set `MAIL_BACKEND` to its name. Nothing else changes. No SMTP code is included, because it could not be tried without a real mail server; an unknown `MAIL_BACKEND` stops the app at start, and a backend that fails is logged and never turns a request into an error page. The outbox lives in memory, so a restart empties it, and it works with one server process only.

## Finding people when there are many of them

The first version listed every doctor and every account and searched patients by name only. With 100 doctors or thousands of patients that does not work, so every list is filtered and paged **on the server** (checked with 100 doctors and 3,000 patients: each page answers in about 20 ms).

| Where | Before | Now |
|---|---|---|
| Booking page (patient) | one card for every doctor, filter in the browser | specialty list and name box; the server sends 12 doctors at a time and **Show more doctors** asks for the next 12; photos load lazily; the chosen doctor stays chosen while filtering; `/book?doctor=<id>` still opens with that doctor |
| Reception booking | a drop-down with every doctor | the same doctor picker |
| Public `/doctors` page, home page | all doctors (the home page loaded all and kept 4) | specialty and name search, 12 per page with Previous / Next; the home page loads 4 |
| Reception patient search | name only, first 20 alphabetically | **one box**: name, email, phone (digits in any form: `050 111 22 33`, `+380501112233`, or any three digits or more of it) or date of birth (`2001-05-17`, `17.05.2001`, `17/05/2001`); names that start with the text come first; each result shows name, date of birth, phone, email and account badge; 10 at a time, **Show more patients** |
| Doctor's *My patients* | name only, first 50 alphabetically | the same search box, limited to that doctor's own patients, most recently seen first, 25 per page |
| Reception daily schedule | every doctor's appointments, no filter | a filter by doctor or patient name (the day links keep it) |
| Admin *Staff and doctors* | every account including every patient | staff only by default; name or email search; role filter (patients only when asked for); 25 per page |
| Admin doctor profiles | one form per doctor on the accounts page | its own page `/admin/doctors`: search, 10 forms per page |
| Specialties | free text, so "Dentist" and "dentist " became two filter entries | extra spaces are removed and an existing spelling wins (`canonical_specialty`); the admin form suggests the existing ones |
| Audit log, other lists | "Older" showed when a page was exactly full | Previous / Next from "one row more than a page" |
| Doctor report | 3 queries for every doctor | 3 queries in total |

Search text is matched literally: `%` and `_` are ordinary characters, so a search for `%` does not list everybody. Name and email searches use `ILIKE '%text%'`, which PostgreSQL answers with a table scan. That is fast for the tens of thousands of patients one clinic has; a `pg_trgm` index would be the next step for a hundred times more.

## Double booking: approaches considered

| Approach | Verdict |
|---|---|
| Check in the application, then insert | Race condition: two requests can both pass the check. Kept only as a friendly pre-check |
| Unique index on (doctor, start time) | Portable, but only catches identical start times; breaks when slot length changes |
| **Exclusion constraint on the time range (used)** | Correct for any range, no locking code in the happy path. PostgreSQL-specific (`btree_gist`) |
| Row lock on the doctor (`SELECT ... FOR UPDATE`) | **Also used**: booking, rescheduling and adding time off lock the doctor's row first, because a constraint cannot compare an appointment with a row in `time_off` |
| Serializable transactions with retry | Generic, but needs retry logic and costs performance |
| Pre-generated slot table | Simple compare-and-set, but slots can disagree with schedules and time off |

Verified by tests: simultaneous bookings of one slot (exactly one wins), booking versus time off at the same moment (exactly one wins; the test fails without the lock), and a raw SQL insert that PostgreSQL itself refuses. Known limit: changing a doctor's working hours does not touch appointments that already exist.

## Requirements status

| # | Requirement | Status | Note |
|---|---|---|---|
| FR1 | Patient registration | Implemented | unique email (409), password 8+ chars, scrypt hash |
| FR2 | Login with expiring session | Implemented | 401 on wrong credentials, same answer for unknown email; 8 h session |
| FR3 | Admin creates staff, deactivates accounts | Implemented | deactivated users cannot log in; open sessions stop working |
| FR4 | Role enforced on every endpoint | Implemented | permission table, 401 / 403, covered by tests |
| FR5 | Doctor profiles | Implemented | specialty, slot length 15/20/30/60, biography |
| FR6 | Weekly working hours | Implemented | overlap refused by the database |
| FR7 | Time off with confirmation | Implemented | lists clashes, cancels only with `confirm`, notifies patients |
| FR8 | Free slots computed | Implemented | clinic time zone, no slot outside working hours |
| FR9 | Search by specialty, 30 days ahead | Implemented | by specialty and by name, a page at a time (see Finding people) |
| FR10 | Booking, one winner, 409 | Implemented | database constraint; threaded test |
| FR11 | No overlapping appointments per patient | Implemented | database constraint |
| FR12 | Cancel up to 24 h before | Implemented | slot reopens at once |
| FR13 | Reschedule in one request | Implemented | one UPDATE; on failure the original stays |
| FR14 | 3 no-shows in 90 days block self-booking | Implemented | reception can still book |
| FR15 | Reception books, cancels, moves, registers walk-ins | Implemented | no 24 h limit |
| FR16 | Daily schedule, check-in, no-show | Implemented | |
| FR17 | Doctor sees only own appointments | Implemented | another doctor's appointment gives 403 |
| FR18 | Complete visit with note | Implemented | only checked-in, only the own doctor |
| FR19 | Note visible to patient and author only | Implemented | reception and admin get 403; reads are audited |
| FR20 | Patient history and notes | Implemented | |
| FR21 | Status life cycle | Implemented | code plus database trigger |
| FR22 | In-app notifications | Implemented | book, cancel, move, completion; no real email or SMS (out of scope) |
| FR23 | Audit log | Implemented | admin filters by action, entity, dates |
| FR24 | Admin report per doctor | Implemented | appointments, cancellations, no-show rate, booked share |

## Problems found in the Alpha and how they were resolved

| Problem | Resolution |
|---|---|
| Staff demo logins failed with 422: the email validator rejects the reserved `.test` domain | Demo staff use a valid domain; tests log in as every role |
| Password length was not validated | 8 characters enforced when registering; test included |
| Slots used the server's local time zone | Explicit clinic time zone (`CLINIC_TZ`, `zoneinfo`) |
| Only patients had endpoints | All four roles have their routes, pages and tests |
| Authentication used a token kept in the browser that logout could not revoke | Course-style login sessions in the database with an `HttpOnly`, `SameSite=Lax` cookie; logout deletes the row |
| Role checks were repeated per route | One permission table and `require_permission(action)`; ownership in `can_access` |
| Raw SQL and hand-written migrations | SQLAlchemy models; migrations generated from them; `alembic check` in CI |
| Nothing tied a patient or doctor account to its profile row, and names were stored up to three times | Composite foreign keys, deferred profile check, one name per person |
| A booking and a doctor's time off at the same instant could both succeed | Doctor-row lock plus a concurrency test |
| No automated tests | 60 `unittest` tests on real PostgreSQL, including concurrent double booking; GitHub Actions workflow |
| Another patient's appointment answered 404, but FR17 requires 403 | 403 when it exists and is not yours; 404 only when missing |
| Status changes were not guarded | State machine in code and a database trigger |
| Validation errors showed as raw JSON | One readable message per field |
| One-page prototype | Server-rendered public site and pages for each role |

## Found in the Beta review and fixed

- Check-in was allowed for any future day and no-show before the appointment started: check-in is now only on the day, no-show only after the start.
- A future date of birth for a walk-in, or a NUL character in a name, caused a database error and a 500: now 422, and a global handler turns unexpected database errors into 409 or 422.
- A user with no profile row would have crashed the profile lookup: now a clear 403.
- Time off tried to cancel an already checked-in appointment, which the status trigger refuses (a 500): only booked appointments are cancelled.
- Login took longer for a known email than for an unknown one: a dummy hash is checked for unknown emails.
- An error page rendered after a rollback failed because the user object was detached: templates get a plain copy of the user.
- Clean-up: removed an unused helper, four API endpoints no page or script called (`/api/config`, `/api/doctors/specialties`, `GET /api/doctors/{id}`, `GET /api/admin/users`), two unused JSON fields, an unused CSS rule and a `scope` switch; the appointment list is one query instead of two branches; one date parser instead of three; two small database error handlers instead of one with branches.
- Registration now also limits the name (200) and password (128) lengths, so oversized input is a 400 and not a database error or a very slow hash.
- The Beta lists did not scale (every doctor on the booking page, patient search by name only, every patient in the admin account list): see *Finding people when there are many of them*.

## Automated tests, CI and end-to-end

`tests/` holds 161 `unittest` tests that drive the real application (FastAPI test client, one client per user, because each keeps its own cookie) against a real PostgreSQL database built by Alembic: password hashing and the permission table, login, logout, expiry and deactivation, registration, every role's pages and 403 pages, booking rules, the concurrency tests, the state machine, note privacy, rules the database enforces on raw SQL, and the security tests (rate limiting, redirects, headers, cross-site requests, a sweep that every route asks for a login).
There is **no browser end-to-end suite**; the pages were checked by hand in a browser. `.github/workflows/ci.yml` starts PostgreSQL, runs `alembic upgrade head` and `alembic check`, then the tests, on every push.

## Contribution

Denys Konovalov: all of it, including database design and migrations, API, authorization, frontend, tests and this documentation.

## Known limitations

Stated plainly, so nobody has to find them:

- **Not deployed.** The application runs locally (Docker for PostgreSQL, uvicorn for the app). There is no HTTPS, hosting or backup; `COOKIE_SECURE=1` and `--proxy-headers` are ready for when there is.
- **Email is a demo.** Account codes go to an outbox page (`/dev/outbox`) instead of a real mailbox. The mail backend switch exists; no SMTP code is included because it could not be tried against a real server. SMS reminders are not implemented.
- **Open security items:** session tokens are stored unhashed in `login_sessions`, the scrypt cost is modest (N = 2^14), the content policy still allows inline scripts, there is no password change or reset, registering with an email that already has an account says so (so someone can check which emails are registered, and registration is not rate limited), and reading the earlier visits of a patient through the history endpoint is not written to the audit log. Everything else found in the security review (dependency vulnerabilities, password guessing, open redirect, headers, the open database port) is fixed and covered by tests.
- **No browser end-to-end suite.** The 161 tests drive the application and a real PostgreSQL; the pages were checked by hand in a browser.
- **Data are fictional:** the clinic, people, address and phone number. Photographs are Unsplash stock images (see `static/img/CREDITS.txt`).
- Changing a doctor's working hours does not touch appointments that already exist.
