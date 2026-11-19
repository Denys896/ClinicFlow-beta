from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import CANCEL_HOURS, NO_SHOW_DAYS, NO_SHOW_LIMIT, TZ
from ..db import get_session
from ..deps import require_permission
from ..models import Appointment, Patient, VisitNote
from ..permissions import can_access
from ..services import (LOAD, appointment_out, audit, change_status, check_day_in_window, fmt,
                        free_slots, load_appointment, lock_doctor, notify, now, past_date, reject_duplicate_patient, required_phone)

router = APIRouter(prefix="/api/appointments", tags=["appointments"])


def aware(v: datetime):
    return v.replace(tzinfo=TZ) if v.tzinfo is None else v


class WalkIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    date_of_birth: date
    phone: str = Field(max_length=30)

    @field_validator("date_of_birth")
    @classmethod
    def dob(cls, v):
        return past_date(v)

    _phone = field_validator("phone")(required_phone)


class BookIn(BaseModel):
    doctor_id: int
    start_at: datetime
    reason: str | None = Field(None, max_length=300)
    patient_id: int | None = None      # receptionist only
    walk_in: WalkIn | None = None      # receptionist only

    @field_validator("start_at")
    @classmethod
    def tz(cls, v):
        return aware(v)


class RescheduleIn(BaseModel):
    start_at: datetime
    doctor_id: int | None = None

    @field_validator("start_at")
    @classmethod
    def tz(cls, v):
        return aware(v)


class NoteIn(BaseModel):
    diagnosis: str = Field(min_length=2, max_length=4000)
    notes: str | None = Field(None, max_length=4000)
    follow_up: str | None = Field(None, max_length=2000)


def owned(session, appointment_id, user) -> Appointment:
    """404 if the appointment does not exist, 403 if the permission is there but it is not the caller's."""
    a = load_appointment(session, appointment_id)
    if a is None:
        raise HTTPException(404, "Appointment not found")
    if not can_access(user, a):
        raise HTTPException(403, "This is not your appointment")
    return a


def notify_both(session, a: Appointment, text):
    notify(session, a.patient.user_id, text)
    notify(session, a.doctor.user_id, text)


def check_slot(session, doctor, start, include_started):
    check_day_in_window(start.astimezone(TZ).date())
    if start not in free_slots(session, doctor, start.astimezone(TZ).date(), include_started):
        raise HTTPException(409, "That time is not available")


def conflict(e: IntegrityError):
    name = getattr(getattr(e.orig, "diag", None), "constraint_name", None)
    if name == "no_patient_overlap":
        return HTTPException(409, "The patient already has an appointment at that time")
    if name == "no_doctor_overlap":
        return HTTPException(409, "That time was just taken by someone else")
    raise e  # not one of ours: the global handler reports it


# ---------- create ----------
@router.post("", status_code=201)
def book(b: BookIn, user=Depends(require_permission("book_appointment")), session: Session = Depends(get_session)):
    """FR10, FR11, FR14, FR15. The patient comes from the session (patients) or from the body (reception)."""
    if user.role == "patient":
        if b.patient_id or b.walk_in:
            raise HTTPException(403, "Patients can only book for themselves")
        patient = user.patient
        misses = session.scalar(select(func.count()).where(
            Appointment.patient_id == patient.id, Appointment.status == "no_show",
            Appointment.start_at > now() - timedelta(days=NO_SHOW_DAYS)))
        if misses >= NO_SHOW_LIMIT:
            raise HTTPException(403, f"Online booking is blocked after {NO_SHOW_LIMIT} missed appointments. Please call the clinic.")
    elif b.patient_id:
        patient = session.get(Patient, b.patient_id)
        if patient is None:
            raise HTTPException(404, "Patient not found")
    elif b.walk_in:
        reject_duplicate_patient(session, b.walk_in.full_name, b.walk_in.date_of_birth)
        patient = Patient(**b.walk_in.model_dump())
        session.add(patient)
        session.flush()
    else:
        raise HTTPException(422, "Send patient_id or walk_in")
    doctor = lock_doctor(session, b.doctor_id)
    check_slot(session, doctor, b.start_at, include_started=user.role == "receptionist")
    a = Appointment(doctor_id=doctor.id, patient_id=patient.id, start_at=b.start_at,
                    end_at=b.start_at + timedelta(minutes=doctor.slot_minutes), reason=b.reason, created_by=user.id)
    session.add(a)
    try:
        session.flush()
    except IntegrityError as e:
        raise conflict(e)
    a = load_appointment(session, a.id)
    audit(session, user, "book", "appointment", a.id, doctor_id=doctor.id, start_at=b.start_at)
    notify_both(session, a, f"Appointment booked: {a.patient.full_name} with {a.doctor.full_name} on {fmt(a.start_at)}.")
    return appointment_out(a)


# ---------- read ----------
@router.get("")
def list_appointments(day: date | None = None, user=Depends(require_permission("view_appointments")),
                      session: Session = Depends(get_session)):
    """Patient: own appointments. Doctor: own agenda (upcoming). Receptionist: the day's schedule of all doctors."""
    q = select(Appointment).options(*LOAD).order_by(Appointment.start_at)
    if user.role == "patient":
        q = q.where(Appointment.patient_id == user.patient.id)
    elif user.role == "doctor":
        q = q.where(Appointment.doctor_id == user.doctor.id)
    if day or user.role == "receptionist":  # one day
        start = datetime.combine(day or now().date(), time.min, TZ)
        q = q.where(Appointment.start_at >= start, Appointment.start_at < start + timedelta(days=1))
    elif user.role == "doctor":
        q = q.where(Appointment.start_at >= datetime.combine(now().date(), time.min, TZ))
    return [appointment_out(a) for a in session.scalars(q).unique()]


@router.get("/{appointment_id}")
def get_appointment(appointment_id: int, user=Depends(require_permission("view_appointments")),
                    session: Session = Depends(get_session)):
    return appointment_out(owned(session, appointment_id, user))


@router.get("/{appointment_id}/note")
def get_note(appointment_id: int, user=Depends(require_permission("read_visit_note")),
             session: Session = Depends(get_session)):
    """FR19: only the patient the note is about and the doctor who wrote it. Reception and admin get 403."""
    a = owned(session, appointment_id, user)
    if a.note is None:
        raise HTTPException(404, "No visit note for this appointment")
    audit(session, user, "read_note", "appointment", a.id)
    return {"diagnosis": a.note.diagnosis, "notes": a.note.notes, "follow_up": a.note.follow_up,
            "created_at": a.note.created_at}


@router.get("/{appointment_id}/history")
def patient_history(appointment_id: int, user=Depends(require_permission("complete_visit")),
                    session: Session = Depends(get_session)):
    """FR17: earlier visits of this patient with this doctor, with the notes this doctor wrote."""
    a = owned(session, appointment_id, user)
    rows = session.execute(select(Appointment.start_at, VisitNote).join(VisitNote).where(
        Appointment.patient_id == a.patient_id, Appointment.doctor_id == a.doctor_id, Appointment.id != a.id)
        .order_by(Appointment.start_at.desc())).all()
    return [{"id": n.appointment_id, "start_at": start, "diagnosis": n.diagnosis, "notes": n.notes,
             "follow_up": n.follow_up} for start, n in rows]


# ---------- state changes ----------
def patient_deadline(a: Appointment, user):
    """FR12: patients may cancel or reschedule only until 24 hours before the start."""
    if user.role == "patient" and a.start_at - now() < timedelta(hours=CANCEL_HOURS):
        raise HTTPException(409, f"Changes are only possible more than {CANCEL_HOURS} hours before the appointment")


@router.post("/{appointment_id}/cancel")
def cancel(appointment_id: int, user=Depends(require_permission("change_appointment")),
           session: Session = Depends(get_session)):
    a = owned(session, appointment_id, user)
    if a.status == "booked":
        patient_deadline(a, user)
    change_status(session, a, "cancelled", user)
    notify_both(session, a, f"Appointment cancelled: {a.patient.full_name} with {a.doctor.full_name} on {fmt(a.start_at)}.")
    return {"id": a.id, "status": "cancelled"}


@router.post("/{appointment_id}/reschedule")
def reschedule(appointment_id: int, r: RescheduleIn, user=Depends(require_permission("change_appointment")),
               session: Session = Depends(get_session)):
    """FR13: one UPDATE in one transaction. If the new time fails, the old appointment is untouched."""
    a = owned(session, appointment_id, user)
    if a.status != "booked":
        raise HTTPException(409, f"A {a.status} appointment cannot be rescheduled")
    patient_deadline(a, user)
    doctor = lock_doctor(session, r.doctor_id or a.doctor_id)
    if doctor.id == a.doctor_id and r.start_at == a.start_at:
        raise HTTPException(409, "Choose a different time")
    check_slot(session, doctor, r.start_at, include_started=user.role == "receptionist")
    old_start = a.start_at
    a.doctor_id, a.start_at, a.end_at = doctor.id, r.start_at, r.start_at + timedelta(minutes=doctor.slot_minutes)
    try:
        session.flush()
    except IntegrityError as e:
        raise conflict(e)
    audit(session, user, "reschedule", "appointment", a.id, old_start=old_start, new_start=r.start_at, doctor_id=doctor.id)
    a = load_appointment(session, a.id)
    notify_both(session, a, f"Appointment moved: {a.patient.full_name} with {a.doctor.full_name} to {fmt(a.start_at)}.")
    return appointment_out(a)


@router.post("/{appointment_id}/check-in")
def check_in(appointment_id: int, user=Depends(require_permission("handle_arrivals")),
             session: Session = Depends(get_session)):
    a = owned(session, appointment_id, user)
    if a.status == "booked" and a.start_at.astimezone(TZ).date() != now().date():
        raise HTTPException(409, "A patient can only be checked in on the day of the appointment")
    change_status(session, a, "checked_in", user)
    return {"id": a.id, "status": "checked_in"}


@router.post("/{appointment_id}/no-show")
def no_show(appointment_id: int, user=Depends(require_permission("handle_arrivals")),
            session: Session = Depends(get_session)):
    a = owned(session, appointment_id, user)
    if a.status == "booked" and a.start_at > now():
        raise HTTPException(409, "An appointment can only be marked as a no-show after it has started")
    change_status(session, a, "no_show", user)
    return {"id": a.id, "status": "no_show"}


@router.post("/{appointment_id}/complete", status_code=201)
def complete(appointment_id: int, n: NoteIn, user=Depends(require_permission("complete_visit")),
             session: Session = Depends(get_session)):
    """FR18: only the appointment's own doctor, only when the patient is checked in."""
    a = owned(session, appointment_id, user)
    change_status(session, a, "completed", user)
    session.add(VisitNote(appointment_id=a.id, **n.model_dump()))
    notify(session, a.patient.user_id, f"Your visit on {fmt(a.start_at)} is complete. The visit note is available.")
    return {"id": a.id, "status": "completed"}
