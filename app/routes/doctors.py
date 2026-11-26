from datetime import date, datetime, time

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from ..config import TZ
from ..db import get_session
from ..deps import login_required, require_permission
from ..models import Appointment, Doctor, TimeOff, WorkingHours
from ..services import (audit, check_day_in_window, doctor_out, find_doctors, fmt, free_slots, lock_doctor, notify)

router = APIRouter(prefix="/api/doctors", tags=["doctors"])
manage_schedule = require_permission("edit_own_schedule")


# ---------- public ----------
@router.get("")
def list_doctors(specialty: str | None = None, q: str | None = None, limit: int = Query(50, ge=1, le=100),
                 offset: int = Query(0, ge=0), session: Session = Depends(get_session)):
    """FR9: search by specialty and by name, one page at a time. Public, because the clinic website shows the team."""
    return [doctor_out(d) for d in find_doctors(session, specialty, q, limit, offset)]


# ---------- the doctor's own schedule (FR6, FR7) ----------
class Interval(BaseModel):
    weekday: int = Field(ge=0, le=6)
    start_time: time
    end_time: time

    @model_validator(mode="after")
    def ordered(self):
        if self.start_time >= self.end_time:
            raise ValueError("start_time must be before end_time")
        return self


class TimeOffIn(BaseModel):
    start_at: datetime
    end_at: datetime
    reason: str | None = Field(None, max_length=200)
    confirm: bool = False

    @model_validator(mode="after")
    def ordered(self):
        if self.start_at.tzinfo is None:
            self.start_at = self.start_at.replace(tzinfo=TZ)
        if self.end_at.tzinfo is None:
            self.end_at = self.end_at.replace(tzinfo=TZ)
        if self.start_at >= self.end_at:
            raise ValueError("start_at must be before end_at")
        return self


def hours_out(doctor: Doctor):
    return [{"id": h.id, "weekday": h.weekday, "start_time": h.start_time, "end_time": h.end_time}
            for h in sorted(doctor.working_hours, key=lambda h: (h.weekday, h.start_time))]


@router.get("/me/working-hours")
def my_hours(user=Depends(manage_schedule)):
    return hours_out(user.doctor)


@router.put("/me/working-hours")
def set_hours(items: list[Interval], user=Depends(manage_schedule), session: Session = Depends(get_session)):
    """Replace the whole weekly schedule in one transaction. Overlapping intervals are refused by the database."""
    session.execute(delete(WorkingHours).where(WorkingHours.doctor_id == user.doctor.id))
    session.expire(user.doctor, ["working_hours"])
    session.add_all(WorkingHours(doctor_id=user.doctor.id, **i.model_dump()) for i in items)
    try:
        session.flush()
    except IntegrityError:
        raise HTTPException(422, "Working-hour intervals on the same day must not overlap")
    audit(session, user, "set_working_hours", "doctor", user.doctor.id, intervals=len(items))
    session.expire(user.doctor, ["working_hours"])
    return hours_out(user.doctor)


@router.get("/me/time-off")
def my_time_off(user=Depends(manage_schedule), session: Session = Depends(get_session)):
    rows = session.scalars(select(TimeOff).where(TimeOff.doctor_id == user.doctor.id, TimeOff.end_at > datetime.now(TZ))
                           .order_by(TimeOff.start_at)).all()
    return [{"id": t.id, "start_at": t.start_at, "end_at": t.end_at, "reason": t.reason} for t in rows]


@router.post("/me/time-off", status_code=201)
def add_time_off(t: TimeOffIn, user=Depends(manage_schedule), session: Session = Depends(get_session)):
    """FR7: booked appointments in the range are listed first and cancelled only after the doctor confirms."""
    doctor = lock_doctor(session, user.doctor.id)  # a booking running right now finishes first, so the check sees it
    hit = session.scalars(select(Appointment).options(joinedload(Appointment.patient)).where(
        Appointment.doctor_id == doctor.id, Appointment.status == "booked",  # a checked-in patient is already here, so only booked ones are cancelled
        Appointment.start_at < t.end_at, Appointment.end_at > t.start_at).order_by(Appointment.start_at)).unique().all()
    if hit and not t.confirm:
        return JSONResponse(status_code=409, content={
            "detail": f"{len(hit)} appointment(s) fall into this period. Send confirm=true to cancel them.",
            "appointments": [{"id": a.id, "start_at": a.start_at.isoformat(), "patient": a.patient.full_name} for a in hit]})
    for a in hit:
        a.status = "cancelled"
        audit(session, user, "cancelled", "appointment", a.id, reason="doctor time off")
        notify(session, a.patient.user_id, f"Your appointment on {fmt(a.start_at)} was cancelled because the doctor is away.")
    off = TimeOff(doctor_id=doctor.id, start_at=t.start_at, end_at=t.end_at, reason=t.reason)
    session.add(off)
    session.flush()
    audit(session, user, "add_time_off", "doctor", doctor.id, cancelled=len(hit))
    return {"id": off.id, "cancelled_appointments": len(hit)}


@router.delete("/me/time-off/{time_off_id}", status_code=204)
def delete_time_off(time_off_id: int, user=Depends(manage_schedule), session: Session = Depends(get_session)):
    off = session.get(TimeOff, time_off_id)
    if off is None or off.doctor_id != user.doctor.id:
        raise HTTPException(404, "Time off not found")
    session.delete(off)


# ---------- slots ----------
@router.get("/{doctor_id}/slots")
def slots(doctor_id: int, day: date, user=Depends(login_required), session: Session = Depends(get_session)):
    """FR8/FR9: free slots for one day, up to 30 days ahead. Receptionists also see the slot that has just started."""
    check_day_in_window(day)
    doctor = session.get(Doctor, doctor_id)
    if doctor is None:
        raise HTTPException(404, "Doctor not found")
    return [s.isoformat() for s in free_slots(session, doctor, day, include_started=user.role == "receptionist")]
