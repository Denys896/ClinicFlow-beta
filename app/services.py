"""Business logic shared by the JSON API and the pages."""
import re
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException
from sqlalchemy import String, case, func, or_, select
from sqlalchemy.orm import Session, aliased, joinedload

from .config import ACTIVE, BOOKING_DAYS, COUNTRY_CODE, TRANSITIONS, TZ
from .models import Appointment, AuditLog, Doctor, Notification, Patient, TimeOff, User, WorkingHours


def now():
    return datetime.now(TZ)


def fmt(dt):
    return dt.astimezone(TZ).strftime("%d.%m.%Y %H:%M")


# ---------- audit log and notifications ----------
def audit(session: Session, actor, action, entity, entity_id, **details):
    session.add(AuditLog(actor_id=actor.id if actor else None, action=action, entity=entity, entity_id=entity_id,
                         details=details))


def notify(session: Session, user_id, message):
    if user_id:
        session.add(Notification(user_id=user_id, message=message))


# ---------- doctors ----------
def find_doctors(session: Session, specialty: str | None = None, q: str | None = None, limit: int | None = None, offset=0):
    """Doctors by name, optionally narrowed by specialty and by a search text (name or specialty), one page at a time."""
    query = select(Doctor).join(User, Doctor.user).options(joinedload(Doctor.user)).order_by(User.full_name, Doctor.id)
    if specialty:
        query = query.where(Doctor.specialty.icontains(specialty, autoescape=True))
    if q and q.strip():
        text = q.strip()
        query = query.where(or_(User.full_name.icontains(text, autoescape=True), Doctor.specialty.icontains(text, autoescape=True)))
    if limit:
        query = query.limit(limit).offset(offset)
    return session.scalars(query).all()


def specialty_list(session: Session):
    """The specialties that exist, for the filter lists."""
    return session.scalars(select(Doctor.specialty).distinct().order_by(Doctor.specialty)).all()


def canonical_specialty(session: Session, text: str) -> str:
    """One spelling per specialty: extra spaces are removed, and a specialty that exists with other capitals keeps its
    spelling, so 'dentist' does not become a second entry next to 'Dentist'."""
    text = " ".join(text.split())
    return session.scalar(select(Doctor.specialty).where(func.lower(Doctor.specialty) == text.lower()).limit(1)) or text


def doctor_out(d: Doctor):
    return {"id": d.id, "full_name": d.full_name, "specialty": d.specialty, "slot_minutes": d.slot_minutes,
            "bio": d.bio, "photo": d.photo}


def lock_doctor(session: Session, doctor_id) -> Doctor:
    """Serialise everything that changes one doctor's calendar (booking, moving, time off).

    The exclusion constraint stops two appointments overlapping, but it cannot compare an appointment with a time-off
    row in another table. So every writer takes this row lock first and re-checks inside the transaction."""
    doctor = session.scalar(select(Doctor).where(Doctor.id == doctor_id).with_for_update())
    if doctor is None:
        raise HTTPException(404, "Doctor not found")
    return doctor


# ---------- appointments ----------
LOAD = (joinedload(Appointment.doctor).joinedload(Doctor.user), joinedload(Appointment.patient),
        joinedload(Appointment.note))


def load_appointment(session: Session, appointment_id):
    return session.scalar(select(Appointment).where(Appointment.id == appointment_id).options(*LOAD)
                          .execution_options(populate_existing=True))


def appointment_out(a: Appointment):
    return {"id": a.id, "doctor_id": a.doctor_id, "doctor": a.doctor.full_name, "specialty": a.doctor.specialty,
            "patient_id": a.patient_id, "patient": a.patient.full_name, "start_at": a.start_at, "end_at": a.end_at,
            "status": a.status, "reason": a.reason}


def change_status(session: Session, appointment: Appointment, new: str, actor):
    """Only the transitions in TRANSITIONS are allowed. A database trigger repeats the rule."""
    if new not in TRANSITIONS.get(appointment.status, set()):
        raise HTTPException(409, f"An appointment that is {appointment.status} cannot become {new}")
    audit(session, actor, new, "appointment", appointment.id, **{"from": appointment.status, "to": new})
    appointment.status = new
    session.flush()


def appointments_on(session: Session, day: date, doctor_id=None, text=None):
    """One day's appointments, optionally of one doctor or matching a doctor's or patient's name."""
    lo = datetime.combine(day, time.min, TZ)
    q = select(Appointment).options(*LOAD).where(Appointment.start_at >= lo, Appointment.start_at < lo + timedelta(days=1))
    if doctor_id:
        q = q.where(Appointment.doctor_id == doctor_id)
    if text and text.strip():
        doctor_user = aliased(User)
        q = (q.join(Doctor, Appointment.doctor_id == Doctor.id).join(doctor_user, Doctor.user_id == doctor_user.id)
             .join(Patient, Appointment.patient_id == Patient.id)
             .where(or_(doctor_user.full_name.icontains(text.strip(), autoescape=True),
                        Patient.full_name.icontains(text.strip(), autoescape=True))))
    return session.scalars(q.order_by(Appointment.start_at, Appointment.id)).unique().all()


# ---------- free slots ----------
def check_day_in_window(day: date):
    today = now().date()
    if day < today or day > today + timedelta(days=BOOKING_DAYS):
        raise HTTPException(400, f"The date must be within the next {BOOKING_DAYS} days")


def free_slots(session: Session, doctor: Doctor, day: date, include_started=False):
    """Working hours - time off - active appointments, cut into the doctor's slot length."""
    hours = session.scalars(select(WorkingHours).where(WorkingHours.doctor_id == doctor.id,
                                                       WorkingHours.weekday == day.weekday())
                            .order_by(WorkingHours.start_time)).all()
    lo = datetime.combine(day, time.min, TZ)
    hi = datetime.combine(day + timedelta(days=1), time.min, TZ)
    busy = session.execute(select(Appointment.start_at, Appointment.end_at).where(
        Appointment.doctor_id == doctor.id, Appointment.status.in_(ACTIVE),
        Appointment.start_at < hi, Appointment.end_at > lo)).all()
    busy += session.execute(select(TimeOff.start_at, TimeOff.end_at).where(
        TimeOff.doctor_id == doctor.id, TimeOff.start_at < hi, TimeOff.end_at > lo)).all()
    step, current, out = timedelta(minutes=doctor.slot_minutes), now(), []
    for h in hours:
        s = datetime.combine(day, h.start_time, TZ)
        end = datetime.combine(day, h.end_time, TZ)
        while s + step <= end:
            not_past = (s + step > current) if include_started else (s > current)
            if not_past and not any(b0 < s + step and b1 > s for b0, b1 in busy):
                out.append(s)
            s += step
    return out


# ---------- finding patients ----------
def parse_born(text: str):
    """A date of birth typed as 2001-05-17, 17.05.2001 or 17/05/2001, or None."""
    for form in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text.strip(), form).date()
        except ValueError:
            pass
    return None


def patient_filter(text: str):
    """One search box for reception and doctors: a name, an email, a phone number (digits, in any form) or a date of
    birth. The query must also join the patient's user (outer join, a patient may have no account)."""
    text = text.strip()
    conditions = [Patient.full_name.icontains(text, autoescape=True), User.email.icontains(text, autoescape=True)]
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 3 and re.fullmatch(r"[\d\s()+-]+", text):  # looks like a phone number
        conditions.append(func.regexp_replace(Patient.phone, r"\D", "", "g", type_=String).contains(digits))
    born = parse_born(text)
    if born:
        conditions.append(Patient.date_of_birth == born)
    return or_(*conditions)


def patient_rank(text: str):
    """Names that start with the text come first."""
    return case((Patient.full_name.istartswith(text.strip(), autoescape=True), 0), else_=1)


def reject_duplicate_patient(session: Session, full_name: str, born: date):
    """Same name and date of birth as an existing patient (with or without an account): use that record instead."""
    exists = session.scalar(select(Patient.id).where(func.lower(func.trim(Patient.full_name)) == full_name.strip().lower(),
                                                     Patient.date_of_birth == born))
    if exists:
        raise HTTPException(409, "A patient with this name and date of birth already exists. Search for them by name.")


def invite(session: Session, patient: Patient, email: str):
    """Give a patient registered at the desk an account without a password. The person sets the password later
    with a code sent to this email (app/claims.py)."""
    email = email.strip().lower()
    if session.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(409, "This email already belongs to an account. Search for that patient by name.")
    user = User(email=email, password_hash=None, full_name=patient.full_name)
    session.add(user)
    session.flush()
    patient.user_id = user.id
    session.flush()


def new_walk_in(session: Session, actor, full_name, date_of_birth, phone, email=None) -> Patient:
    """A patient registered at the desk by `actor`. With an email the patient also gets an account to claim later.
    The audit entry is written here, so every way of registering a patient leaves one."""
    reject_duplicate_patient(session, full_name, date_of_birth)
    patient = Patient(full_name=full_name, date_of_birth=date_of_birth, phone=phone)
    session.add(patient)
    session.flush()
    if email:
        invite(session, patient, email)
    audit(session, actor, "create_walk_in", "patient", patient.id, with_email=bool(email))
    return patient


def clean_phone(value):
    """One stored form for every phone number: '+' and digits only, e.g. +380501112233 (empty means no phone)."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    if re.search(r"[^\d\s()+-]", text):
        raise ValueError("A phone number may only contain digits, spaces, + ( ) and -")
    digits = re.sub(r"\D", "", text)
    if text.startswith("00"):
        digits = digits[2:]
    elif not text.startswith("+") and digits.startswith("0"):
        digits = COUNTRY_CODE + digits[1:]  # 050 111 22 33 -> +380 50 111 22 33
    if not 7 <= len(digits) <= 15:
        raise ValueError("Enter a phone number with 7 to 15 digits, for example +380 50 111 22 33")
    return "+" + digits


def required_phone(value):
    phone = clean_phone(value)
    if phone is None:
        raise ValueError("A phone number is required")
    return phone


def format_phone(value):
    """How a stored number is shown: +380 50 111 22 33, or +34 552 345 433 for other countries."""
    digits = re.sub(r"\D", "", value or "")
    if not digits:
        return ""
    if digits.startswith("380") and len(digits) == 12:
        return f"+380 {digits[3:5]} {digits[5:8]} {digits[8:10]} {digits[10:]}"
    code, number = (digits[:-9], digits[-9:]) if len(digits) > 9 else ("", digits)
    return "+" + (code + " " if code else "") + " ".join(number[i:i + 3] for i in range(0, len(number), 3))


def past_date(v: date):
    """Dates of birth must be real: in the past and not before 1900 (the database also checks this)."""
    if v >= now().date() or v.year < 1900:
        raise ValueError("Date of birth must be in the past")
    return v

