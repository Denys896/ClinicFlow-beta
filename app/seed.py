"""Inserts the demo data from seed_data.py once, when the users table is empty.
Run it by hand with:  python -m app.seed"""
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import TZ
from .models import Appointment, AuditLog, Doctor, Patient, User, VisitNote, WorkingHours
from .security import hash_password
from .seed_data import APPOINTMENTS, DOCTORS, PASSWORD, PATIENTS, STAFF


def at(day_offset, hour):
    """A time in the clinic zone, moved to a weekday so it falls inside working hours."""
    d = (datetime.now(TZ) + timedelta(days=day_offset)).date()
    while d.weekday() > 4:
        d += timedelta(days=-1 if day_offset < 0 else 1)
    return datetime.combine(d, time(hour), TZ)


def seed(session: Session):
    if session.scalar(select(User.id).limit(1)):
        return
    password = hash_password(PASSWORD)

    def user(email, role, name):
        u = User(email=email, password_hash=password, role=role, full_name=name)
        session.add(u)
        session.flush()
        return u

    staff = {role: user(email, role, name) for email, role, name in STAFF}

    doctors = {}
    for d in DOCTORS:
        doctor = Doctor(user_id=user(d["email"], "doctor", d["name"]).id, specialty=d["specialty"],
                        slot_minutes=d["slot_minutes"], bio=d["bio"], photo=f"/static/img/{d['photo']}")
        session.add(doctor)
        session.flush()
        doctors[d["key"]] = doctor
        session.add_all(WorkingHours(doctor_id=doctor.id, weekday=weekday, start_time=time.fromisoformat(start),
                                     end_time=time.fromisoformat(end)) for weekday in d["weekdays"] for start, end in d["hours"])

    patients = {}
    for p in PATIENTS:
        account = user(p["email"], "patient", p["name"]) if p["email"] else None  # a walk-in has no account
        patients[p["key"]] = Patient(user_id=account.id if account else None, full_name=p["name"],
                                     date_of_birth=p["born"], phone=p["phone"])
        session.add(patients[p["key"]])
        session.flush()

    for a in APPOINTMENTS:
        doctor, start = doctors[a["doctor"]], at(a["day"], a["hour"])
        appointment = Appointment(doctor_id=doctor.id, patient_id=patients[a["patient"]].id, start_at=start,
                                  end_at=start + timedelta(minutes=doctor.slot_minutes), status=a["status"],
                                  reason=a.get("reason"), created_by=staff["receptionist"].id)
        session.add(appointment)
        session.flush()
        if "note" in a:
            session.add(VisitNote(appointment_id=appointment.id, **a["note"]))

    session.add(AuditLog(actor_id=staff["admin"].id, action="seed", entity="system", entity_id=0, details={}))


if __name__ == "__main__":
    from .db import SessionLocal
    with SessionLocal() as session:
        seed(session)
        session.commit()
    print("Demo data is in the database (nothing is added if users already exist).")
