# ClinicFlow - Beta

**Team:** Denys Konovalov (solo project: database, API, frontend, tests, documentation).

ClinicFlow is the appointment system of a small clinic. Patients book online, receptionists run the daily schedule, doctors keep their agenda and visit notes, and the admin manages accounts and sees the audit log and reports. The public website (home, about, doctors, contact) is the clinic's face; the application sits behind the login.

Stack: FastAPI, SQLAlchemy 2 (ORM) on PostgreSQL 16 (Docker), Alembic, Jinja2 templates with a little JavaScript, `unittest`.

## Run

Requires Docker Desktop and Python 3.11+.

```bash
docker compose up -d                              # PostgreSQL on localhost:5434
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt     # Linux/macOS: .venv/bin/pip
.venv\Scripts\alembic upgrade head                # creates all tables
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000 (API documentation: /docs). Demo data is inserted on the first start. If port 8000 is busy, use another one, for example `--port 8001`.

| Role | Email | Password |
|---|---|---|
| Patient | maria@example.com | password123 |
| Receptionist | reception@riverside-clinic.com | password123 |
| Doctor | dr.smith@riverside-clinic.com (also dr.reed, dr.lee, dr.costa, dr.okoye) | password123 |
| Admin | admin@riverside-clinic.com | password123 |

Tests (real PostgreSQL; a separate `clinicflow_test` database is created and built by Alembic): `.venv\Scripts\python -m unittest discover -s tests` (91 tests).
Do not run the tests with `DATABASE_URL` pointing at data you want to keep: the tests set their own database, but the test database is dropped and recreated each run.
Reset the development database: `docker compose down -v`, then run the steps above again. Check that models and database agree: `alembic check`.

Settings (environment variables): `DATABASE_URL`, `CLINIC_TZ` (default Europe/Kyiv), `SEED_DEMO_DATA` (default 1; set it to 0 on a real server, because the demo accounts have a known password). Clinic name, address, hours and the business rules (24 h cancellation, 30 days ahead, 3 no-shows in 90 days) are in `app/config.py`.

## Code layout

| File | Responsibility |
|---|---|
| `app/models.py` | the data model (SQLAlchemy), compared with the database by Alembic |
| `app/security.py` | scrypt password hashing |
| `app/permissions.py` | the role-to-actions table, `has_permission`, ownership check `can_access` |
| `app/deps.py` | `get_current_user` (never raises), `login_required`, `require_permission(action)` |
| `app/pages.py` | HTML pages, login, logout, registration |
| `app/routes/` | the JSON API (`/api/...`) |
| `app/services.py` | slot computation, status changes, audit log, notifications, the doctor lock |
| `templates/`, `static/` | Jinja templates, CSS, JavaScript, photographs |
| `app/seed_data.py`, `app/seed.py` | the demo data as plain values (edit it there) and the code that inserts it once into an empty database; run by hand with `python -m app.seed` |
| `migrations/` | Alembic: `0001` tables generated from the models, `0002` database triggers, `0003` a `link` column on notifications |

## Authentication and authorization

- **Passwords** are stored as `scrypt$salt$digest` (never the password). Login compares in constant time, and an unknown email costs the same time as a wrong password.
- **Login sessions** are rows in `login_sessions`. The browser keeps only a random token in a cookie that is `HttpOnly` (JavaScript cannot read it) and `SameSite=Lax` (cross-site POSTs do not carry it). A session lasts 8 hours; expiry is checked in the query, and a user's expired rows are deleted at their next login. Logout is a POST that deletes the row first and then the cookie, so a copy of the token stops working at once. A deactivated user's open sessions stop working too.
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

Pages (Jinja, server-rendered; JavaScript only where the page must react without reloading, such as the slot picker): `/`, `/about`, `/doctors`, `/contact`, `/login`, `/register`; patient `/book`, `/appointments`, `/notifications`; reception `/reception`, `/reception/patient/<id>` (all bookings of one patient), `/reception/link/<id>` (compare and link a walk-in); doctor `/doctor`, `/doctor/patients` and `/doctor/patient/<id>` (the doctor's own patients, with only the notes that doctor wrote; viewing is audited), `/doctor/schedule` (the weekly hours editor, with the next date of each weekday, and a table of the next 14 days showing working hours, time off, days off and bookings); admin `/admin`, `/admin/audit`, `/admin/reports`.

The JSON API is under `/api` and uses the same session cookie. Status codes: 201 created, 204 no content, 400 date outside the allowed window, 401 not signed in, 403 permission or ownership, 404 missing, 409 conflict (slot taken, illegal status change, 24 h rule), 422 invalid input (one readable message per field).

| Method and path | Needs | Purpose |
|---|---|---|
| GET /api/doctors?specialty= | nothing | search the team |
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
| GET, POST /api/patients | `manage_patients` | find / register walk-in (a patient with the same name and date of birth is refused) |
| POST /api/patients/{id}/link-account | `manage_patients` | join a walk-in record to the account the person registered later |
| GET /api/notifications; POST .../{id}/read | `use_notifications` | own notifications |
| POST /api/admin/users; PATCH .../{id} | `manage_accounts` | create staff, (de)activate (the account list is the `/admin` page) |
| PATCH /api/admin/doctors/{id} | `edit_doctor_profile` | doctor profile |
| GET /api/admin/audit, /api/admin/reports/doctors | `view_audit`, `view_reports` | audit log (filters, paging), report |

## Data model

![ER diagram](docs/er_diagram.png)

Ten tables, defined in `app/models.py` and created by Alembic. `alembic check` reports no difference between the models and the database. What the database enforces by itself:
- `no_doctor_overlap` and `no_patient_overlap`: exclusion constraints, so two active appointments for one doctor or one patient can never overlap, even for simultaneous requests. Cancelled and no-show rows are ignored, so a cancelled slot is free again.
- **Accounts and profiles:** `users` is the one identity table. `patients` and `doctors` are profile tables whose `(user_id, user_role)` is a composite foreign key to `users(id, role)` with a fixed role, so a patient record can only belong to a patient account and a doctor profile only to a doctor account, and the role of an account that has a profile cannot be changed. The reverse is a deferred constraint trigger: a user with role patient or doctor must have its profile row by commit time. `patients.user_id` stays NULL for walk-ins (see below). Names are stored once, in `users.full_name` (`Doctor.full_name` reads it through the relationship).
- A trigger on `appointments` refuses illegal status changes (the state machine also lives in code, with a clear 409).
- `login_sessions` rows are deleted with their user (`ON DELETE CASCADE`).
- Unique email; role, status and slot length lists as `CHECK`; `start < end`; a doctor's working-hour intervals cannot overlap; one visit note per appointment.
- Indexes: doctor specialty, appointments by doctor / patient / start time, time off, notifications, audit log, sessions by user.

## Phone numbers

A phone number is **required** for every patient (registration, walk-in form, booking with a new walk-in): an empty one is refused (400 on the registration page, 422 in the API), and so is one with letters or fewer than 7 or more than 15 digits. Accounts and walk-ins created before this rule may have no phone. Every number is checked and stored in one form, `+` and digits (`+380501112233`). Typing `050 111 22 33`, `+380 (50) 111-22-33` or `0034 552 345 433` all work; a local number starting with 0 is read as a number in `COUNTRY_CODE` (`app/config.py`, default 380). Letters or fewer than 7 or more than 15 digits are refused (422, or 400 on the registration form). Pages show the number readably (`+380 50 111 22 33`).

## Walk-in patients and duplicates

A walk-in is a `patients` row with an empty `user_id` (no account, no login). Two things keep one person from having two records:
- **Creating:** a patient with the same name (ignoring case and spaces) and date of birth is refused with 409, both in the walk-in form and when booking with a new walk-in. This also stops a walk-in being created for someone who already has an account.
- **Warning:** when someone registers online with the same name as a walk-in record that has no account (capitals ignored), every active receptionist gets a notification that says whether the date of birth matches too, with an **Open** button that goes straight to the comparison page for that walk-in (`/reception/link/<id>`). The page also shows a banner while notifications are unread.
- **Linking (its own page):** if the person registers online later, they get a second record. In the patient search on the Daily schedule page, each patient has a badge: green *Has an online account*, or yellow *Walk-in only, no account* with a **Compare and link** button (the notification's Open button leads to the same page). The page `/reception/link/<id>` shows the walk-in record (name, date of birth, phone, visits) and, below it, the accounts that may be the same person (same name or same date of birth, or one found by email). For each account a table compares the two records side by side, with a Match column (Same / Different) for name, date of birth and phone, plus the account's email, creation time and visit count. If the dates of birth differ, linking is not offered. **Link these two records** opens an "Are you sure?" section on the same page; its button stays disabled until reception ticks *I checked the person's ID (name and date of birth)* and *the person told me this is their email address*. A different name is shown in red (a changed surname is allowed, but flagged). The walk-in's appointments (and with them the visit notes) then move to the account's record and the walk-in record is deleted; the server also requires both ticks (`identity_checked`, `email_confirmed`; 422 without them), refuses the merge if the account already has an appointment that overlaps one of the walk-in's, and writes the action with the ticks and whether the names matched to the audit log. Merging cannot be undone except by hand.
- **Why not link automatically:** matching by name and date of birth alone would let anyone who knows those two facts claim another person's medical history, so a person at the desk confirms identity first. Try it with the demo walk-in: register `Peter Hall`, born 1964-07-21, then link him from the reception page.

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
| FR9 | Search by specialty, 30 days ahead | Implemented | |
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

## Automated tests, CI and end-to-end

`tests/` holds 85 `unittest` tests that drive the real application (FastAPI test client, one client per user, because each keeps its own cookie) against a real PostgreSQL database built by Alembic: password hashing and the permission table, login, logout, expiry and deactivation, registration, every role's pages and 403 pages, booking rules, the concurrency tests, the state machine, note privacy, and rules the database enforces on raw SQL.
There is **no browser end-to-end suite**; the pages were checked by hand in a browser. `.github/workflows/ci.yml` starts PostgreSQL, runs `alembic upgrade head` and `alembic check`, then the tests, on every push.

## Contribution

Denys Konovalov: all of it, including database design and migrations, API, authorization, frontend, tests and this documentation.

## Still to do before the final release

The app itself in Docker (one `docker compose up`, with a development mode that reloads on edits), deployment (HTTPS, a secure cookie flag, backups), rate limiting on login, real email or SMS reminders if wanted, accessibility review, final demo script and presentation. Photographs are from Unsplash (see `static/img/CREDITS.txt`).
