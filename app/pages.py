"""The HTML pages: login, logout, registration and one page per screen."""
import re
import secrets
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from urllib.parse import quote

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import mail
from .claims import claim_account, request_code
from .config import CLAIM_CODE_MINUTES, CLINIC, COOKIE, COOKIE_SECURE, MIN_PASSWORD_LENGTH, SESSION_HOURS
from .db import get_session
from .deps import get_current_user, require_permission
from .models import Appointment, Doctor, LoginSession, Notification, Patient, TimeOff, User, WorkingHours
from .permissions import has_permission
from .routes.admin import audit_entries, doctor_report
from .security import DUMMY_HASH, hash_password, verify_password
from .services import (LOAD, TZ, appointments_on, audit, find_doctors, format_phone, now, past_date, patient_filter,
                       required_phone, specialty_list)
from .throttle import clear_failures, client_ip, record_failure, wait_minutes

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory="templates")
templates.env.globals["has_permission"] = has_permission  # templates ask the SAME function the routes use
templates.env.globals["clinic"] = CLINIC
templates.env.filters["phone"] = format_phone
templates.env.filters["clinic_dt"] = lambda v: v.astimezone(TZ).strftime("%a, %d %b %Y, %H:%M")
templates.env.filters["clinic_date"] = lambda v: v.astimezone(TZ).strftime("%a, %d %b %Y")
templates.env.filters["clinic_time"] = lambda v: v.astimezone(TZ).strftime("%H:%M")

HOME = {"patient": "/book", "receptionist": "/reception", "doctor": "/doctor", "admin": "/admin"}
STATUS = {"booked": "Booked", "checked_in": "Checked in", "completed": "Completed", "cancelled": "Cancelled",
          "no_show": "No-show"}
templates.env.filters["status_label"] = lambda s: STATUS.get(s, s)


def render(request: Request, name: str, status_code=200, headers=None, **context):
    return templates.TemplateResponse(request, name, context, status_code=status_code, headers=headers)


def to_date(value, default=None):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


def safe_next(target):
    """Only paths on this site: never an address that sends the user elsewhere. A backslash is refused because browsers
    read `/\\evil.example` as `//evil.example`, and so are control characters (browsers drop a tab inside a link)."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    return None if any(ord(c) < 32 or ord(c) == 127 for c in target) else target


# ---------- login, logout, registration ----------
def start_login(session: Session, user: User, next_url=None):
    """Shared by login and registration: creates the session row and the cookie."""
    token = secrets.token_urlsafe(32)  # 32 random bytes as URL-safe text
    expires_at = datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)
    session.execute(delete(LoginSession).where(LoginSession.user_id == user.id,
                                               LoginSession.expires_at < datetime.now(timezone.utc)))  # tidy up
    session.add(LoginSession(token=token, user_id=user.id, expires_at=expires_at))
    session.commit()
    response = RedirectResponse(safe_next(next_url) or HOME[user.role], status_code=303)  # 303: the browser follows with GET
    response.set_cookie(COOKIE, token, max_age=SESSION_HOURS * 3600,
                        httponly=True,  # JavaScript cannot read it (stops XSS theft)
                        samesite="lax",  # not sent on cross-site POSTs (stops CSRF)
                        secure=COOKIE_SECURE)  # with COOKIE_SECURE=1 the browser sends it only over HTTPS
    return response


@router.get("/login")
def login_page(request: Request, user=Depends(get_current_user)):
    if user:
        return RedirectResponse(HOME[user.role], status_code=303)
    return render(request, "login.html", next=safe_next(request.query_params.get("next")),
                  notice="Account created. You can log in now." if request.query_params.get("registered") else None)


@router.post("/login")
def login(request: Request, email: Annotated[str, Form(min_length=1, max_length=255)],
          password: Annotated[str, Form(min_length=1, max_length=128)],  # no real password is longer, and scrypt time grows with length
          next: Annotated[str, Form(max_length=300)] = "", session: Session = Depends(get_session)):
    email, ip = email.strip().lower(), client_ip(request)
    wait = wait_minutes(session, "login", ip, email)
    if wait:  # the same answer for every email, so it tells nothing about accounts; nothing is checked while blocked
        return render(request, "login.html", status_code=429, headers={"Retry-After": str(wait * 60)}, email=email, next=next,
                      error=f"Too many failed log-in attempts. Try again in about {wait} minute{'s' if wait != 1 else ''}.")
    user = session.scalar(select(User).where(User.email == email))
    ok = verify_password(password, (user.password_hash if user else None) or DUMMY_HASH)
    # unknown email, no password yet (made at the desk), wrong password and deactivated: one answer
    if user is None or user.password_hash is None or not ok or not user.is_active:
        record_failure(session, "login", ip, email)  # saved: the route answers with a page, so get_session commits
        return render(request, "login.html", status_code=401, error="Wrong email or password", email=email, next=next)
    clear_failures(session, "login", ip, email)
    return start_login(session, user, next)


@router.post("/logout")
def logout(request: Request, session: Session = Depends(get_session)):
    token = request.cookies.get(COOKIE)
    if token is not None:
        session.execute(delete(LoginSession).where(LoginSession.token == token))  # the row FIRST: kills every copy
        session.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE, httponly=True, samesite="lax", secure=COOKIE_SECURE)
    return response


@router.get("/register")
def register_page(request: Request, user=Depends(get_current_user)):
    if user:
        return RedirectResponse(HOME[user.role], status_code=303)
    return render(request, "register.html")


@router.post("/register")
def register(request: Request, full_name: Annotated[str, Form()], email: Annotated[str, Form()],
             password: Annotated[str, Form()], date_of_birth: Annotated[str, Form()], phone: Annotated[str, Form()] = "",
             session: Session = Depends(get_session)):
    form = {"full_name": full_name, "email": email, "date_of_birth": date_of_birth, "phone": phone}

    def fail(message, status):
        return render(request, "register.html", status_code=status, error=message, **form)

    full_name = full_name.strip()
    if not 2 <= len(full_name) <= 200:
        return fail("Please enter your full name (2 to 200 characters)", 400)
    try:
        email = validate_email(email.strip(), check_deliverability=False).normalized.lower()
        born = past_date(date.fromisoformat(date_of_birth))
    except EmailNotValidError:
        return fail("Please enter a valid email address", 400)
    except ValueError:
        return fail("Please enter a valid date of birth in the past", 400)
    try:
        phone = required_phone(phone)
    except ValueError as exc:
        return fail(str(exc), 400)
    if not MIN_PASSWORD_LENGTH <= len(password) <= 128:
        return fail(f"Password must be {MIN_PASSWORD_LENGTH} to 128 characters", 400)
    user = User(email=email, password_hash=hash_password(password), full_name=full_name)  # NO role passed: the database default applies
    session.add(user)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        # the same message whether the account is active or waiting for its owner: the page offers the way in for both
        return render(request, "register.html", status_code=409, error="This email is already used", claim_hint=True, **form)
    session.add(Patient(user_id=user.id, full_name=full_name, date_of_birth=born, phone=phone))
    return start_login(session, user)


# ---------- a patient registered at the desk sets a password ----------
def claim_form(request: Request, status_code=200, headers=None, **context):
    return render(request, "claim.html", status_code=status_code, headers=headers, demo_mail=mail.BACKEND == "outbox", **context)


@router.get("/claim")
def claim_page(request: Request, email: str = "", user=Depends(get_current_user)):
    if user:
        return RedirectResponse(HOME[user.role], status_code=303)
    return claim_form(request, email=email.strip())


@router.post("/claim/request")
def claim_request(request: Request, email: Annotated[str, Form()], session: Session = Depends(get_session)):
    try:
        email = validate_email(email.strip(), check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        return claim_form(request, 400, email=email, error="Please enter a valid email address")
    request_code(session, email)
    # the same answer for every email: the page must not reveal which ones the clinic knows
    return claim_form(request, email=email, notice=f"If this email has a clinic record waiting, we sent a 6-digit code to it. "
                                                   f"It works for {CLAIM_CODE_MINUTES} minutes.")


@router.post("/claim")
def claim(request: Request, email: Annotated[str, Form(max_length=255)] = "", code: Annotated[str, Form(max_length=20)] = "",
          date_of_birth: Annotated[str, Form(max_length=20)] = "", password: Annotated[str, Form(max_length=1000)] = "",
          session: Session = Depends(get_session)):
    def fail(message, status=400, **headers):
        return claim_form(request, status, email=email, date_of_birth=date_of_birth, error=message, headers=headers or None)

    try:
        email = validate_email(email.strip(), check_deliverability=False).normalized.lower()
        born = date.fromisoformat(date_of_birth)
    except EmailNotValidError:
        return fail("Please enter a valid email address")
    except ValueError:
        return fail("Please enter your date of birth")
    if not MIN_PASSWORD_LENGTH <= len(password) <= 128:  # checked first, so a typo here does not use up a try
        return fail(f"Password must be {MIN_PASSWORD_LENGTH} to 128 characters")
    ip, code = client_ip(request), code.strip()
    wait = wait_minutes(session, "claim", ip, email)
    if wait:
        return fail(f"Too many wrong codes. Try again in about {wait} minute{'s' if wait != 1 else ''}.", 429, **{"Retry-After": str(wait * 60)})
    user = claim_account(session, email, code, born, password) if re.fullmatch(r"\d{6}", code) else None
    if user is None:  # one message for a wrong code, a wrong date of birth, an old code and an unknown email
        record_failure(session, "claim", ip, email)
        return fail("The code or the date of birth is wrong, or the code has expired. Ask for a new code.")
    clear_failures(session, "claim", ip, email)
    return start_login(session, user)


@router.get("/dev/outbox")
def outbox(request: Request):
    """The emails the app would have sent. Only exists for the outbox backend."""
    if mail.BACKEND != "outbox":
        raise HTTPException(404, "Not found")
    return render(request, "outbox.html", messages=list(mail.outbox))


# ---------- public pages ----------
@router.get("/")
def index(request: Request, session: Session = Depends(get_session)):
    return render(request, "index.html", team=find_doctors(session, limit=4))


@router.get("/about")
def about(request: Request):
    return render(request, "about.html")


@router.get("/contact")
def contact(request: Request):
    return render(request, "contact.html")


@router.get("/doctors")
def doctors(request: Request, specialty: str = "", q: str = "", offset: int = 0, session: Session = Depends(get_session)):
    size, offset = 12, max(offset, 0)
    found = find_doctors(session, specialty, q, size + 1, offset)  # one more than a page tells whether there is a next page
    return render(request, "doctors.html", doctors=found[:size], more=len(found) > size, selected=specialty, q=q.strip(),
                  specialties=specialty_list(session), offset=offset, size=size, shown=len(found[:size]),
                  query=f"specialty={quote(specialty)}&q={quote(q.strip())}")


# ---------- patient ----------
@router.get("/book")
def book(request: Request, doctor: int = 0, user=Depends(require_permission("book_online")),
         session: Session = Depends(get_session)):
    chosen = session.get(Doctor, doctor) if doctor else None  # /book?doctor=3 opens with that doctor chosen
    return render(request, "book.html", specialties=specialty_list(session),
                  initial={"id": chosen.id, "name": chosen.full_name} if chosen else None)


@router.get("/appointments")
def my_appointments(request: Request, user=Depends(require_permission("view_own_history")),
                    session: Session = Depends(get_session)):
    rows = session.scalars(select(Appointment).options(*LOAD).where(Appointment.patient_id == user.patient.id)
                           .order_by(Appointment.start_at.desc())).unique().all()
    upcoming = sorted((a for a in rows if a.status == "booked" and a.end_at > now()), key=lambda a: a.start_at)
    return render(request, "appointments.html", upcoming=upcoming, history=[a for a in rows if a not in upcoming])


@router.get("/notifications")
def notifications(request: Request, user=Depends(require_permission("use_notifications")),
                  session: Session = Depends(get_session)):
    rows = session.scalars(select(Notification).where(Notification.user_id == user.id)
                           .order_by(Notification.created_at.desc()).limit(50)).all()
    return render(request, "notifications.html", items=rows)


# ---------- receptionist ----------
@router.get("/reception")
def reception(request: Request, day: str = "", q: str = "", user=Depends(require_permission("view_day_schedule")),
              session: Session = Depends(get_session)):
    chosen = to_date(day, now().date())
    unread = session.scalar(select(func.count()).where(Notification.user_id == user.id, Notification.is_read.is_(False)))
    return render(request, "reception.html", day=chosen, rows=appointments_on(session, chosen, text=q), unread=unread, q=q.strip(),
                  prev_day=chosen - timedelta(days=1), next_day=chosen + timedelta(days=1), specialties=specialty_list(session))


@router.get("/reception/patient/{patient_id}")
def patient_page(request: Request, patient_id: int, user=Depends(require_permission("manage_patients")),
                 session: Session = Depends(get_session)):
    """All bookings of one patient, for reception. Visit notes are not shown."""
    patient = session.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(404, "Patient not found")
    rows = session.scalars(select(Appointment).options(*LOAD).where(Appointment.patient_id == patient.id)
                           .order_by(Appointment.start_at.desc())).unique().all()
    upcoming = sorted((a for a in rows if a.status in ("booked", "checked_in") and a.end_at > now()), key=lambda a: a.start_at)
    return render(request, "reception_patient.html", patient=patient, upcoming=upcoming, history=[a for a in rows if a not in upcoming])


# ---------- doctor ----------
@router.get("/doctor")
def agenda(request: Request, user=Depends(require_permission("view_agenda")), session: Session = Depends(get_session)):
    start = datetime.combine(now().date(), datetime.min.time(), TZ)
    rows = session.scalars(select(Appointment).options(*LOAD).where(
        Appointment.doctor_id == user.doctor.id, Appointment.start_at >= start).order_by(Appointment.start_at)).unique().all()
    return render(request, "doctor.html", rows=rows)


@router.get("/doctor/patients")
def my_patients(request: Request, q: str = "", offset: int = 0, user=Depends(require_permission("view_own_patients")),
                session: Session = Depends(get_session)):
    """Only patients who have an appointment with this doctor, the most recently seen first."""
    size, offset = 25, max(offset, 0)
    query = (select(Patient, func.count(Appointment.id), func.max(Appointment.start_at))
             .join(Appointment, Appointment.patient_id == Patient.id).outerjoin(User, Patient.user_id == User.id)
             .where(Appointment.doctor_id == user.doctor.id).group_by(Patient.id)
             .order_by(func.max(Appointment.start_at).desc(), Patient.id).limit(size + 1).offset(offset))
    if q.strip():
        query = query.where(patient_filter(q))
    rows = session.execute(query).all()
    return render(request, "doctor_patients.html", rows=rows[:size], more=len(rows) > size, q=q.strip(), offset=offset, size=size,
                  shown=len(rows[:size]), query=f"q={quote(q.strip())}")


@router.get("/doctor/patient/{patient_id}")
def my_patient(request: Request, patient_id: int, user=Depends(require_permission("view_own_patients")),
               session: Session = Depends(get_session)):
    """One of this doctor's patients: appointments with this doctor and the notes this doctor wrote (nobody else's)."""
    patient = session.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(404, "Patient not found")
    rows = session.scalars(select(Appointment).options(*LOAD).where(
        Appointment.patient_id == patient.id, Appointment.doctor_id == user.doctor.id)
        .order_by(Appointment.start_at.desc())).unique().all()
    if not rows:  # a patient of another doctor: the permission is there, the ownership is not
        raise HTTPException(403, "This patient has no appointments with you")
    upcoming = sorted((a for a in rows if a.status in ("booked", "checked_in") and a.end_at > now()), key=lambda a: a.start_at)
    notes = [a for a in rows if a.note is not None]
    audit(session, user, "view_patient", "patient", patient.id, notes=len(notes))  # reading medical notes is recorded
    return render(request, "doctor_patient.html", patient=patient, notes=notes, upcoming=upcoming,
                  history=[a for a in rows if a not in upcoming])


@router.get("/doctor/schedule")
def doctor_schedule(request: Request, user=Depends(require_permission("edit_own_schedule")),
                    session: Session = Depends(get_session)):
    """The weekly editor, plus what the next 14 days really look like: working hours minus time off, and bookings."""
    doctor, today = user.doctor, now().date()
    first = datetime.combine(today, time.min, TZ)
    hours = session.scalars(select(WorkingHours).where(WorkingHours.doctor_id == doctor.id)).all()
    offs = session.scalars(select(TimeOff).where(TimeOff.doctor_id == doctor.id, TimeOff.start_at < first + timedelta(days=14),
                                                 TimeOff.end_at > first).order_by(TimeOff.start_at)).all()
    booked = session.scalars(select(Appointment.start_at).where(
        Appointment.doctor_id == doctor.id, Appointment.status.in_(("booked", "checked_in")),
        Appointment.start_at >= first, Appointment.start_at < first + timedelta(days=14))).all()
    days = []
    for i in range(14):
        day = today + timedelta(days=i)
        lo = datetime.combine(day, time.min, TZ)
        hi = datetime.combine(day + timedelta(days=1), time.min, TZ)
        blocks = sorted((h for h in hours if h.weekday == day.weekday()), key=lambda h: h.start_time)
        spans = [(datetime.combine(day, h.start_time, TZ), datetime.combine(day, h.end_time, TZ)) for h in blocks]
        todays = [o for o in offs if o.start_at < hi and o.end_at > lo]
        off_text = []
        for o in todays:
            start, end = max(o.start_at, lo).astimezone(TZ), min(o.end_at, hi).astimezone(TZ)
            span = "all day" if start <= lo and end >= hi else f"{start:%H:%M} - {'24:00' if end >= hi else format(end, '%H:%M')}"
            off_text.append(span + (f" ({o.reason})" if o.reason else ""))
        days.append({"date": day, "today": i == 0, "hours": [f"{h.start_time:%H:%M} - {h.end_time:%H:%M}" for h in blocks],
                     "off": off_text, "booked": sum(lo <= b < hi for b in booked),
                     "day_off": bool(spans) and all(any(o.start_at <= s and o.end_at >= e for o in todays) for s, e in spans)})
    return render(request, "doctor_schedule.html", days=days)


# ---------- admin ----------
ACCOUNT_ROLES = {"": "Staff (everyone but patients)", "patient": "Patients", "doctor": "Doctors",
                 "receptionist": "Receptionists", "admin": "Admins"}


@router.get("/admin")
def admin_accounts(request: Request, q: str = "", role: str = "", offset: int = 0,
                   user=Depends(require_permission("manage_accounts")), session: Session = Depends(get_session)):
    """Accounts one page at a time. Patients are many, so they are not listed unless asked for."""
    size, offset, role = 25, max(offset, 0), role if role in ACCOUNT_ROLES else ""
    query = select(User).order_by(User.role, User.full_name, User.id).limit(size + 1).offset(offset)
    query = query.where(User.role == role) if role else query.where(User.role != "patient")
    if q.strip():
        query = query.where(or_(User.full_name.icontains(q.strip(), autoescape=True), User.email.icontains(q.strip(), autoescape=True)))
    users = session.scalars(query).all()
    return render(request, "admin.html", users=users[:size], more=len(users) > size, q=q.strip(), role=role, roles=ACCOUNT_ROLES,
                  offset=offset, size=size, shown=len(users[:size]), specialties=specialty_list(session),
                  query=f"q={quote(q.strip())}&role={quote(role)}")


@router.get("/admin/doctors")
def admin_doctors(request: Request, q: str = "", offset: int = 0, user=Depends(require_permission("edit_doctor_profile")),
                  session: Session = Depends(get_session)):
    size, offset = 10, max(offset, 0)
    found = find_doctors(session, q=q, limit=size + 1, offset=offset)
    return render(request, "admin_doctors.html", doctors=found[:size], more=len(found) > size, q=q.strip(), offset=offset, size=size,
                  shown=len(found[:size]), specialties=specialty_list(session), query=f"q={quote(q.strip())}")


@router.get("/admin/audit")
def audit_page(request: Request, action: str = "", entity: str = "", date_from: str = "", date_to: str = "",
               offset: int = 0, user=Depends(require_permission("view_audit")), session: Session = Depends(get_session)):
    size, offset = 25, max(offset, 0)
    rows = audit_entries(session, action, entity, None, to_date(date_from), to_date(date_to), size + 1, offset)
    query = f"action={quote(action)}&entity={quote(entity)}&date_from={quote(date_from)}&date_to={quote(date_to)}"
    return render(request, "admin_audit.html", rows=rows[:size], more=len(rows) > size, action=action, entity=entity,
                  date_from=date_from, date_to=date_to, offset=offset, size=size, shown=len(rows[:size]), query=query)


@router.get("/admin/reports")
def reports(request: Request, date_from: str = "", date_to: str = "", user=Depends(require_permission("view_reports")),
            session: Session = Depends(get_session)):
    today = now().date()
    start, end = to_date(date_from, today - timedelta(days=30)), to_date(date_to, today + timedelta(days=30))
    error, rows = None, []
    try:
        rows = doctor_report(session, start, end)
    except HTTPException as exc:  # the range check
        error = exc.detail
    return render(request, "admin_reports.html", rows=rows, date_from=start, date_to=end, error=error)
