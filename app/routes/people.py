from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_session
from ..deps import require_permission
from ..models import Appointment, Notification, Patient, User
from ..services import audit, past_date, reject_duplicate_patient, required_phone

router = APIRouter(prefix="/api", tags=["patients and notifications"])


class PatientIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    date_of_birth: date
    phone: str = Field(max_length=30)

    @field_validator("date_of_birth")
    @classmethod
    def dob(cls, v):
        return past_date(v)

    _phone = field_validator("phone")(required_phone)


def patient_out(p: Patient):
    return {"id": p.id, "full_name": p.full_name, "date_of_birth": p.date_of_birth, "phone": p.phone,
            "has_account": p.user_id is not None}


@router.get("/patients")
def search_patients(q: str = "", user=Depends(require_permission("manage_patients")),
                    session: Session = Depends(get_session)):
    """Reception looks a patient up by name before booking for them."""
    rows = session.scalars(select(Patient).where(Patient.full_name.icontains(q, autoescape=True))
                           .order_by(Patient.full_name).limit(20)).all()
    return [patient_out(p) for p in rows]


@router.post("/patients", status_code=201)
def create_walk_in(p: PatientIn, user=Depends(require_permission("manage_patients")),
                   session: Session = Depends(get_session)):
    """FR15: register a walk-in patient who has no account."""
    reject_duplicate_patient(session, p.full_name, p.date_of_birth)
    patient = Patient(**p.model_dump())
    session.add(patient)
    session.flush()
    audit(session, user, "create_walk_in", "patient", patient.id)
    return patient_out(patient)


class LinkIn(BaseModel):
    email: EmailStr
    identity_checked: bool = False  # reception looked at the person's ID: name and date of birth
    email_confirmed: bool = False   # the person told reception that this is their email address


def link_candidates(session: Session, patient_id: int, email: str):
    """The walk-in record and the account's patient record, or the reason they cannot be joined."""
    walk_in = session.get(Patient, patient_id)
    if walk_in is None:
        raise HTTPException(404, "Patient not found")
    if walk_in.user_id is not None:
        raise HTTPException(409, "This patient already has an account")
    account = session.scalar(select(User).where(User.email == email.lower(), User.role == "patient"))
    if account is None or account.patient is None:
        raise HTTPException(404, "There is no patient account with that email")
    if account.patient.date_of_birth != walk_in.date_of_birth:  # a wrong click must not merge two different people
        raise HTTPException(409, "The date of birth of the account does not match this patient")
    return walk_in, account


def same_name(a: Patient, b: Patient):
    return a.full_name.strip().lower() == b.full_name.strip().lower()


@router.post("/patients/{patient_id}/link-account")
def link_account(patient_id: int, body: LinkIn, user=Depends(require_permission("manage_patients")),
                 session: Session = Depends(get_session)):
    """A walk-in later registers online. Reception, after checking who the person is, joins the two records:
    the walk-in's appointments move to the account's patient record and the walk-in record is removed."""
    if not (body.identity_checked and body.email_confirmed):
        raise HTTPException(422, "Confirm that you checked the person's identity and that they confirmed this email address")
    walk_in, account = link_candidates(session, patient_id, body.email)
    target = account.patient
    try:
        session.execute(update(Appointment).where(Appointment.patient_id == walk_in.id).values(patient_id=target.id))
        session.flush()
    except IntegrityError:
        raise HTTPException(409, "The account already has an appointment that overlaps one of this patient's visits")
    target.phone = target.phone or walk_in.phone
    names_match = same_name(walk_in, target)
    session.delete(walk_in)
    session.flush()
    audit(session, user, "link_patient", "patient", target.id, merged_walk_in_id=patient_id, account=account.email,
          identity_checked=True, email_confirmed=True, same_name=names_match)
    return patient_out(target)


@router.get("/notifications")
def my_notifications(user=Depends(require_permission("use_notifications")), session: Session = Depends(get_session)):
    """FR22: every user reads only their own notifications."""
    rows = session.scalars(select(Notification).where(Notification.user_id == user.id)
                           .order_by(Notification.created_at.desc()).limit(50)).all()
    return [{"id": n.id, "message": n.message, "link": n.link, "is_read": n.is_read, "created_at": n.created_at} for n in rows]


@router.post("/notifications/{notification_id}/read", status_code=204)
def mark_read(notification_id: int, user=Depends(require_permission("use_notifications")),
              session: Session = Depends(get_session)):
    n = session.get(Notification, notification_id)
    if n is None or n.user_id != user.id:
        raise HTTPException(404, "Notification not found")
    n.is_read = True
