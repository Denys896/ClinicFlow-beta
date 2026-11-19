"""Business logic shared by the JSON API and the pages."""
import re
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from .config import ACTIVE, BOOKING_DAYS, COUNTRY_CODE, TRANSITIONS, TZ
from .models import Appointment, AuditLog, Doctor, Notification, Patient, TimeOff, User, WorkingHours


def now():
    return datetime.now(TZ)


def notify_receptionists(session: Session, message, link=None):
    for receptionist in session.scalars(select(User).where(User.role == "receptionist", User.is_active)):
        notify(session, receptionist.id, message, link)


def fmt(dt):
    return dt.astimezone(TZ).strftime("%d.%m.%Y %H:%M")


# ---------- audit log and notifications ----------
def audit(session: Session, actor, action, entity, entity_id, **details):
    session.add(AuditLog(actor_id=actor.id if actor else None, action=action, entity=entity, entity_id=entity_id,
                         details=details))


def notify(session: Session, user_id, message, link=None):
    if user_id:
        session.add(Notification(user_id=user_id, message=message, link=link))


# ---------- doctors ----------
def find_doctors(session: Session, specialty: str | None = None):
    q = select(Doctor).join(User, Doctor.user).options(joinedload(Doctor.user)).order_by(User.full_name)
    if specialty:
        q = q.where(Doctor.specialty.icontains(specialty, autoescape=True))
    return session.scalars(q).all()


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


def appointments_on(session: Session, day: date, doctor_id=None, patient_id=None):
    lo = datetime.combine(day, time.min, TZ)
    q = select(Appointment).options(*LOAD).where(Appointment.start_at >= lo, Appointment.start_at < lo + timedelta(days=1))
    if doctor_id:
        q = q.where(Appointment.doctor_id == doctor_id)
    return session.scalars(q.order_by(Appointment.start_at)).unique().all()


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


def reject_duplicate_patient(session: Session, full_name: str, born: date):
    """Same name and date of birth as an existing patient (with or without an account): use that record instead."""
    exists = session.scalar(select(Patient.id).where(func.lower(func.trim(Patient.full_name)) == full_name.strip().lower(),
                                                     Patient.date_of_birth == born))
    if exists:
        raise HTTPException(409, "A patient with this name and date of birth already exists. Search for them by name.")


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

