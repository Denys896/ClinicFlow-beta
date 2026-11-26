from collections import defaultdict
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import ACTIVE, TZ
from ..db import get_session
from ..deps import require_permission
from ..models import Appointment, AuditLog, Doctor, TimeOff, User, WorkingHours
from ..security import hash_password
from ..services import audit, canonical_specialty, doctor_out, find_doctors

router = APIRouter(prefix="/api/admin", tags=["admin"])
accounts = require_permission("manage_accounts")


def tidy_specialty(value):
    """Extra spaces out; at least two characters are left."""
    if value is None:
        return value
    value = " ".join(value.split())
    if len(value) < 2:
        raise ValueError("The specialty needs at least 2 characters")
    return value


class DoctorProfile(BaseModel):
    specialty: str = Field(max_length=100)
    slot_minutes: int = 30
    bio: str | None = Field(None, max_length=1000)

    _specialty = field_validator("specialty")(tidy_specialty)

    @model_validator(mode="after")
    def valid_length(self):
        if self.slot_minutes not in (15, 20, 30, 60):
            raise ValueError("slot_minutes must be 15, 20, 30 or 60")
        return self


class StaffIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=200)
    role: str = Field(pattern="^(doctor|receptionist)$")
    doctor: DoctorProfile | None = None

    @model_validator(mode="after")
    def doctor_needs_profile(self):
        if self.role == "doctor" and not self.doctor:
            raise ValueError("A doctor account needs a doctor profile")
        return self


class ActiveIn(BaseModel):
    is_active: bool


class DoctorEdit(BaseModel):
    full_name: str | None = Field(None, min_length=2, max_length=200)
    specialty: str | None = Field(None, max_length=100)
    slot_minutes: int | None = None
    bio: str | None = Field(None, max_length=1000)

    _specialty = field_validator("specialty")(tidy_specialty)

    @model_validator(mode="after")
    def valid_length(self):
        if self.slot_minutes is not None and self.slot_minutes not in (15, 20, 30, 60):
            raise ValueError("slot_minutes must be 15, 20, 30 or 60")
        return self


# ---------- accounts (FR3) ----------
@router.post("/users", status_code=201)
def create_staff(s: StaffIn, user=Depends(accounts), session: Session = Depends(get_session)):
    account = User(email=s.email.lower(), password_hash=hash_password(s.password), full_name=s.full_name, role=s.role)
    session.add(account)
    try:
        session.flush()
        if s.role == "doctor":
            profile = {**s.doctor.model_dump(), "specialty": canonical_specialty(session, s.doctor.specialty)}
            session.add(Doctor(user_id=account.id, **profile))
            session.flush()
    except IntegrityError:
        raise HTTPException(409, "This email is already registered")
    audit(session, user, "create_user", "user", account.id, role=s.role)
    return {"id": account.id, "role": s.role}


@router.patch("/users/{user_id}")
def set_active(user_id: int, body: ActiveIn, user=Depends(accounts), session: Session = Depends(get_session)):
    """Deactivated users cannot log in, and their open sessions stop working at once."""
    if user_id == user.id:
        raise HTTPException(409, "You cannot deactivate your own account")
    account = session.get(User, user_id)
    if account is None:
        raise HTTPException(404, "User not found")
    account.is_active = body.is_active
    audit(session, user, "activate" if body.is_active else "deactivate", "user", user_id)
    return {"id": account.id, "email": account.email, "is_active": account.is_active}


# ---------- doctor profiles (FR5) ----------
@router.patch("/doctors/{doctor_id}")
def edit_doctor(doctor_id: int, e: DoctorEdit, user=Depends(require_permission("edit_doctor_profile")),
                session: Session = Depends(get_session)):
    fields = e.model_dump(exclude_none=True)
    if not fields:
        raise HTTPException(422, "Nothing to change")
    doctor = session.get(Doctor, doctor_id)
    if doctor is None:
        raise HTTPException(404, "Doctor not found")
    if "specialty" in fields:  # reuse the spelling of a specialty that exists
        fields["specialty"] = canonical_specialty(session, fields["specialty"])
    if "full_name" in fields:  # the name is stored once, on the user
        doctor.user.full_name = fields.pop("full_name")
    for field, value in fields.items():
        setattr(doctor, field, value)
    audit(session, user, "edit_doctor", "doctor", doctor_id, **e.model_dump(exclude_none=True))
    return doctor_out(doctor)


# ---------- audit log (FR23) ----------
def audit_entries(session: Session, action=None, entity=None, actor_id=None, date_from=None, date_to=None,
                  limit=50, offset=0):
    q = select(AuditLog, User.email).join(User, AuditLog.actor_id == User.id, isouter=True)
    for column, value in ((AuditLog.action, action), (AuditLog.entity, entity), (AuditLog.actor_id, actor_id)):
        if value not in (None, ""):
            q = q.where(column == value)
    if date_from:
        q = q.where(AuditLog.created_at >= datetime.combine(date_from, datetime.min.time(), TZ))
    if date_to:
        q = q.where(AuditLog.created_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time(), TZ))
    rows = session.execute(q.order_by(AuditLog.id.desc()).limit(limit).offset(offset)).all()
    return [{"id": a.id, "created_at": a.created_at, "action": a.action, "entity": a.entity, "entity_id": a.entity_id,
             "details": a.details or {}, "actor": email} for a, email in rows]


@router.get("/audit")
def audit_log(action: str | None = None, entity: str | None = None, actor_id: int | None = None,
              date_from: date | None = Query(None, alias="from"), date_to: date | None = Query(None, alias="to"),
              limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
              user=Depends(require_permission("view_audit")), session: Session = Depends(get_session)):
    return audit_entries(session, action, entity, actor_id, date_from, date_to, limit, offset)


# ---------- report (FR24) ----------
def doctor_report(session: Session, date_from: date, date_to: date):
    """Per doctor: appointments, cancellations, no-show rate and booked time as a share of available time."""
    if date_to < date_from or (date_to - date_from).days > 92:
        raise HTTPException(422, "Choose a range of at most 93 days, ending after it starts")
    lo = datetime.combine(date_from, datetime.min.time(), TZ)
    hi = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), TZ)
    a = Appointment
    counts = {row[0]: row[1:] for row in session.execute(select(  # one query for every doctor
        a.doctor_id, func.count().filter(a.status != "cancelled"), func.count().filter(a.status == "cancelled"),
        func.count().filter(a.status == "no_show"),
        func.coalesce(func.sum(func.extract("epoch", a.end_at - a.start_at) / 60).filter(a.status.in_(ACTIVE)), 0),
    ).where(a.start_at >= lo, a.start_at < hi).group_by(a.doctor_id))}
    hours_of, off_of = defaultdict(list), defaultdict(list)
    for h in session.scalars(select(WorkingHours)):
        hours_of[h.doctor_id].append(h)
    for o in session.scalars(select(TimeOff).where(TimeOff.start_at < hi, TimeOff.end_at > lo)):
        off_of[o.doctor_id].append(o)
    out = []
    for d in find_doctors(session):
        held, cancelled, missed, minutes = counts.get(d.id, (0, 0, 0, 0))
        available, day = 0.0, date_from
        while day <= date_to:
            for h in (h for h in hours_of[d.id] if h.weekday == day.weekday()):
                s, e = datetime.combine(day, h.start_time, TZ), datetime.combine(day, h.end_time, TZ)
                free = (e - s).total_seconds() / 60
                for o in off_of[d.id]:  # subtract the part of each interval that time off covers
                    free -= max((min(e, o.end_at) - max(s, o.start_at)).total_seconds() / 60, 0)
                available += max(free, 0)
            day += timedelta(days=1)
        out.append({"id": d.id, "full_name": d.full_name, "specialty": d.specialty, "appointments": held,
                    "cancellations": cancelled, "no_show_rate": round(missed / held, 3) if held else 0,
                    "booked_minutes": float(minutes), "available_minutes": round(available),
                    "booked_share": round(float(minutes) / available, 3) if available else 0})
    return out


@router.get("/reports/doctors")
def report(date_from: date = Query(alias="from"), date_to: date = Query(alias="to"),
           user=Depends(require_permission("view_reports")), session: Session = Depends(get_session)):
    return doctor_report(session, date_from, date_to)
