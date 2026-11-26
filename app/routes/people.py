from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, contains_eager

from ..db import get_session
from ..deps import require_permission
from ..models import Notification, Patient
from ..services import audit, invite, new_walk_in, past_date, patient_filter, patient_rank, required_phone

router = APIRouter(prefix="/api", tags=["patients and notifications"])


class PatientIn(BaseModel):
    """A patient registered at the desk. With an email the patient can set up an online account later."""
    full_name: str = Field(min_length=2, max_length=200)
    date_of_birth: date
    phone: str = Field(max_length=30)
    email: EmailStr | None = None

    @field_validator("date_of_birth")
    @classmethod
    def dob(cls, v):
        return past_date(v)

    _phone = field_validator("phone")(required_phone)


def patient_out(p: Patient):
    return {"id": p.id, "full_name": p.full_name, "date_of_birth": p.date_of_birth, "phone": p.phone,
            "email": p.user.email if p.user else None, "has_account": p.user_id is not None,
            "invited": p.user is not None and p.user.password_hash is None}  # account made at the desk, password not set yet


@router.get("/patients")
def search_patients(q: str = "", limit: int = Query(10, ge=1, le=50), offset: int = Query(0, ge=0),
                    user=Depends(require_permission("manage_patients")), session: Session = Depends(get_session)):
    """Reception's one search box: a name, an email, a phone number or a date of birth. Names that start with the
    text come first. One page at a time."""
    query = select(Patient).outerjoin(Patient.user).options(contains_eager(Patient.user))
    if q.strip():
        query = query.where(patient_filter(q)).order_by(patient_rank(q), Patient.full_name, Patient.id)
    else:
        query = query.order_by(Patient.full_name, Patient.id)
    return [patient_out(p) for p in session.scalars(query.limit(limit).offset(offset))]


@router.post("/patients", status_code=201)
def create_walk_in(p: PatientIn, user=Depends(require_permission("manage_patients")),
                   session: Session = Depends(get_session)):
    """FR15: register a patient at the desk."""
    patient = new_walk_in(session, **p.model_dump())
    audit(session, user, "create_walk_in", "patient", patient.id, with_email=bool(p.email))
    return patient_out(patient)


class EmailIn(BaseModel):
    email: EmailStr


@router.post("/patients/{patient_id}/email")
def add_email(patient_id: int, body: EmailIn, user=Depends(require_permission("manage_patients")),
              session: Session = Depends(get_session)):
    """A patient registered without an email gives one later: the account is created, the person claims it."""
    patient = session.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(404, "Patient not found")
    if patient.user_id is not None:
        raise HTTPException(409, "This patient already has an account")
    invite(session, patient, body.email)
    audit(session, user, "add_patient_email", "patient", patient.id)
    return patient_out(patient)


@router.get("/notifications")
def my_notifications(user=Depends(require_permission("use_notifications")), session: Session = Depends(get_session)):
    """FR22: every user reads only their own notifications."""
    rows = session.scalars(select(Notification).where(Notification.user_id == user.id)
                           .order_by(Notification.created_at.desc()).limit(50)).all()
    return [{"id": n.id, "message": n.message, "is_read": n.is_read, "created_at": n.created_at} for n in rows]


@router.post("/notifications/{notification_id}/read", status_code=204)
def mark_read(notification_id: int, user=Depends(require_permission("use_notifications")),
              session: Session = Depends(get_session)):
    n = session.get(Notification, notification_id)
    if n is None or n.user_id != user.id:
        raise HTTPException(404, "Notification not found")
    n.is_read = True
