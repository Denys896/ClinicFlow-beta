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
from sqlalchemy.orm import Session, joinedload

from .config import CLINIC, COOKIE, MIN_PASSWORD_LENGTH, SESSION_HOURS
from .db import get_session
from .deps import get_current_user, require_permission
from .models import Appointment, LoginSession, Notification, Patient, TimeOff, User, WorkingHours
from .permissions import has_permission
from .routes.admin import audit_entries, doctor_report
from .security import DUMMY_HASH, hash_password, verify_password
from .services import LOAD, TZ, appointments_on, required_phone, audit, find_doctors, format_phone, notify_receptionists, now, past_date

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


def render(request: Request, name: str, status_code=200, **context):
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def to_date(value, default=None):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


def safe_next(target):
    """Only paths on this site: never an address that sends the user elsewhere."""
    return target if target and target.startswith("/") and not target.startswith("//") else None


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
                        samesite="lax")  # not sent on cross-site POSTs (stops CSRF)
    return response


@router.get("/login")
def login_page(request: Request, user=Depends(get_current_user)):
    if user:
        return RedirectResponse(HOME[user.role], status_code=303)
    return render(request, "login.html", next=safe_next(request.query_params.get("next")),
                  notice="Account created. You can log in now." if request.query_params.get("registered") else None)


@router.post("/login")
def login(request: Request, email: Annotated[str, Form(min_length=1)], password: Annotated[str, Form(min_length=1)],
          next: Annotated[str, Form()] = "", session: Session = Depends(get_session)):
    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    ok = verify_password(password, user.password_hash if user else DUMMY_HASH)
    if user is None or not ok or not user.is_active:  # unknown email, wrong password and deactivated: one answer
        return render(request, "login.html", status_code=401, error="Wrong email or password", email=email, next=next)
    return start_login(session, user, next)


@router.post("/logout")
def logout(request: Request, session: Session = Depends(get_session)):
    token = request.cookies.get(COOKIE)
    if token is not None:
        session.execute(delete(LoginSession).where(LoginSession.token == token))  # the row FIRST: kills every copy
        session.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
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
        return fail("This email is already registered", 409)
    session.add(Patient(user_id=user.id, full_name=full_name, date_of_birth=born, phone=phone))
    for walk_in in session.scalars(select(Patient).where(Patient.user_id.is_(None),
                                                         func.lower(func.trim(Patient.full_name)) == full_name.lower())):
        same_birth = "The date of birth is the same too." if walk_in.date_of_birth == born else "The date of birth is different."
        notify_receptionists(session, f"A new account ({email}) has the same name as the walk-in patient {walk_in.full_name}, "
                                      f"born {walk_in.date_of_birth:%d.%m.%Y}. {same_birth} If it is the same person, check their "
                                      "identity and link the records.", link=f"/reception/link/{walk_in.id}")
    return start_login(session, user)


# ---------- public pages ----------
@router.get("/")
def index(request: Request, session: Session = Depends(get_session)):
    return render(request, "index.html", team=find_doctors(session)[:4])


@router.get("/about")
def about(request: Request):
    return render(request, "about.html")


@router.get("/contact")
def contact(request: Request):
    return render(request, "contact.html")


@router.get("/doctors")
def doctors(request: Request, specialty: str = "", session: Session = Depends(get_session)):
    return render(request, "doctors.html", doctors=find_doctors(session, specialty), selected=specialty,
                  specialties=sorted({d.specialty for d in find_doctors(session)}))


# ---------- patient ----------
@router.get("/book")
def book(request: Request, doctor: int = 0, user=Depends(require_permission("book_online")),
         session: Session = Depends(get_session)):
    docs = find_doctors(session)
    return render(request, "book.html", doctors=docs, specialties=sorted({d.specialty for d in docs}), chosen=doctor)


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
def reception(request: Request, day: str = "", linked: str = "", user=Depends(require_permission("view_day_schedule")),
              session: Session = Depends(get_session)):
    chosen = to_date(day, now().date())
    unread = session.scalar(select(func.count()).where(Notification.user_id == user.id, Notification.is_read.is_(False)))
    return render(request, "reception.html", day=chosen, rows=appointments_on(session, chosen), unread=unread, linked=linked,
                  prev_day=chosen - timedelta(days=1), next_day=chosen + timedelta(days=1), doctors=find_doctors(session))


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


@router.get("/reception/link/{patient_id}")
def link_page(request: Request, patient_id: int, email: str = "", user=Depends(require_permission("manage_patients")),
              session: Session = Depends(get_session)):
    """Compare a walk-in record with the accounts that may be the same person, then link them."""
    walk_in = session.get(Patient, patient_id)
    if walk_in is None:
        raise HTTPException(404, "Patient not found")
    visits = session.scalars(select(Appointment).options(*LOAD).where(Appointment.patient_id == walk_in.id)
                             .order_by(Appointment.start_at.desc())).unique().all()
    candidates = []
    if walk_in.user_id is None:
        same_person = (or_(func.lower(func.trim(Patient.full_name)) == walk_in.full_name.strip().lower(),
                           Patient.date_of_birth == walk_in.date_of_birth) if not email else User.email == email.strip().lower())
        accounts = session.scalars(select(User).join(Patient, Patient.user_id == User.id).options(joinedload(User.patient))
                                   .where(User.role == "patient", same_person).order_by(User.created_at.desc()).limit(10)).unique()
        phone = re.sub(r"\D", "", walk_in.phone or "")
        for account in accounts:
            p = account.patient
            theirs = re.sub(r"\D", "", p.phone or "")
            candidates.append({"user": account, "patient": p, "visits": session.scalar(select(func.count()).where(Appointment.patient_id == p.id)),
                               "same_name": p.full_name.strip().lower() == walk_in.full_name.strip().lower(),
                               "same_dob": p.date_of_birth == walk_in.date_of_birth,
                               "same_phone": (phone == theirs) if phone and theirs else None})
    return render(request, "reception_link.html", walk_in=walk_in, visits=visits, candidates=candidates, email=email.strip())


# ---------- doctor ----------
@router.get("/doctor")
def agenda(request: Request, user=Depends(require_permission("view_agenda")), session: Session = Depends(get_session)):
    start = datetime.combine(now().date(), datetime.min.time(), TZ)
    rows = session.scalars(select(Appointment).options(*LOAD).where(
        Appointment.doctor_id == user.doctor.id, Appointment.start_at >= start).order_by(Appointment.start_at)).unique().all()
    return render(request, "doctor.html", rows=rows)


@router.get("/doctor/patients")
def my_patients(request: Request, q: str = "", user=Depends(require_permission("view_own_patients")),
                session: Session = Depends(get_session)):
    """Only patients who have an appointment with this doctor."""
    query = (select(Patient, func.count(Appointment.id), func.max(Appointment.start_at))
             .join(Appointment, Appointment.patient_id == Patient.id).where(Appointment.doctor_id == user.doctor.id)
             .group_by(Patient.id).order_by(Patient.full_name).limit(50))
    if q.strip():
        query = query.where(Patient.full_name.icontains(q.strip(), autoescape=True))
    return render(request, "doctor_patients.html", rows=session.execute(query).all(), q=q.strip())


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
@router.get("/admin")
def admin_accounts(request: Request, user=Depends(require_permission("manage_accounts")),
                   session: Session = Depends(get_session)):
    users = session.scalars(select(User).order_by(User.role, User.full_name)).all()
    return render(request, "admin.html", users=users, doctors=find_doctors(session))


@router.get("/admin/audit")
def audit_page(request: Request, action: str = "", entity: str = "", date_from: str = "", date_to: str = "",
               offset: int = 0, user=Depends(require_permission("view_audit")), session: Session = Depends(get_session)):
    size, offset = 25, max(offset, 0)
    rows = audit_entries(session, action, entity, None, to_date(date_from), to_date(date_to), size, offset)
    query = f"action={quote(action)}&entity={quote(entity)}&date_from={quote(date_from)}&date_to={quote(date_to)}"
    return render(request, "admin_audit.html", rows=rows, action=action, entity=entity, date_from=date_from,
                  date_to=date_to, offset=offset, size=size, query=query)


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
