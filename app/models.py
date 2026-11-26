"""The data model. Alembic compares these classes with the database (`alembic check`)."""
from datetime import date, datetime, time

from sqlalchemy import (Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, String,
                        Text, Time, UniqueConstraint, func, text)
from sqlalchemy.dialects.postgresql import ExcludeConstraint, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

ACTIVE_SQL = "status IN ('booked','checked_in','completed')"  # statuses that occupy the doctor's time


class Base(DeclarativeBase):
    pass


class User(Base):
    """A login account. Patients and doctors have a profile row that must match the account's role."""
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('patient','receptionist','doctor','admin')", name="users_role_check"),
        UniqueConstraint("id", "role", name="users_id_role_key"),  # lets profiles point at (id, role)
        CheckConstraint("password_hash IS NOT NULL OR role = 'patient'", name="users_password_check"),  # only a patient may wait for a password
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str | None] = mapped_column(Text)  # scrypt$salt$digest; empty until a patient registered at the desk sets one
    full_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), server_default="patient")  # the database gives the lowest role
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    sessions: Mapped[list["LoginSession"]] = relationship(back_populates="user", cascade="all, delete-orphan",
                                                          passive_deletes=True)
    patient: Mapped["Patient | None"] = relationship(back_populates="user", uselist=False)
    doctor: Mapped["Doctor | None"] = relationship(back_populates="user", uselist=False)


class LoginSession(Base):
    """One row = one logged-in browser. The cookie holds only the random token."""
    __tablename__ = "login_sessions"

    token: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="sessions")


class LoginAttempt(Base):
    """One failed log-in or claim try, kept for a few minutes so that guessing can be slowed down (app/throttle.py)."""
    __tablename__ = "login_attempts"
    __table_args__ = (
        CheckConstraint("kind IN ('login','claim')", name="login_attempts_kind_check"),
        Index("ix_login_attempts_lookup", "kind", "ip", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    ip: Mapped[str] = mapped_column(String(45))
    email: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AccountClaim(Base):
    """A one-time code, sent by email, with which a patient registered at the desk sets their own password."""
    __tablename__ = "account_claims"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(Text)  # hashed like a password, never the code itself
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default="0", default=0)  # wrong tries so far
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Patient(Base):
    """The person who is treated. user_id is empty for a walk-in who gave no email."""
    __tablename__ = "patients"
    __table_args__ = (
        CheckConstraint("user_role = 'patient'", name="patients_user_role_check"),
        ForeignKeyConstraint(["user_id", "user_role"], ["users.id", "users.role"], name="patients_user_fk"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(unique=True)
    user_role: Mapped[str] = mapped_column(String(20), server_default="patient")
    full_name: Mapped[str] = mapped_column(String(200))
    date_of_birth: Mapped[date] = mapped_column(Date)
    phone: Mapped[str | None] = mapped_column(String(30))

    user: Mapped[User | None] = relationship(back_populates="patient")
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="patient")


class Doctor(Base):
    __tablename__ = "doctors"
    __table_args__ = (
        CheckConstraint("slot_minutes IN (15,20,30,60)", name="doctors_slot_minutes_check"),
        CheckConstraint("user_role = 'doctor'", name="doctors_user_role_check"),
        ForeignKeyConstraint(["user_id", "user_role"], ["users.id", "users.role"], name="doctors_user_fk"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(unique=True)
    user_role: Mapped[str] = mapped_column(String(20), server_default="doctor")
    specialty: Mapped[str] = mapped_column(String(100), index=True)
    slot_minutes: Mapped[int] = mapped_column(server_default="30")
    bio: Mapped[str | None] = mapped_column(Text)
    photo: Mapped[str | None] = mapped_column(String(200))

    user: Mapped[User] = relationship(back_populates="doctor")
    working_hours: Mapped[list["WorkingHours"]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="doctor")

    @property
    def full_name(self):  # the name is stored once, on the user
        return self.user.full_name


class WorkingHours(Base):
    __tablename__ = "working_hours"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="working_hours_weekday_check"),
        CheckConstraint("start_time < end_time", name="working_hours_check"),
        ExcludeConstraint(("doctor_id", "="), ("weekday", "="),  # one doctor's intervals on one day cannot overlap
                          (text("numrange(EXTRACT(EPOCH FROM start_time)::numeric, EXTRACT(EPOCH FROM end_time)::numeric)"), "&&"),
                          using="gist", name="working_hours_overlap"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id", ondelete="CASCADE"))
    weekday: Mapped[int]  # 0 = Monday
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)


class TimeOff(Base):
    __tablename__ = "time_off"
    __table_args__ = (CheckConstraint("start_at < end_at", name="time_off_check"),
                      Index("ix_time_off_doctor", "doctor_id", "start_at"))

    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id", ondelete="CASCADE"))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(String(200))


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        CheckConstraint("status IN ('booked','checked_in','completed','cancelled','no_show')", name="appointments_status_check"),
        CheckConstraint("start_at < end_at", name="appointments_check"),
        # Two active appointments of one doctor, or of one patient, can never overlap (even for simultaneous requests).
        ExcludeConstraint(("doctor_id", "="), (text("tstzrange(start_at, end_at)"), "&&"), using="gist",
                          where=ACTIVE_SQL, name="no_doctor_overlap"),
        ExcludeConstraint(("patient_id", "="), (text("tstzrange(start_at, end_at)"), "&&"), using="gist",
                          where=ACTIVE_SQL, name="no_patient_overlap"),
        Index("ix_appt_doctor_start", "doctor_id", "start_at"),
        Index("ix_appt_patient_start", "patient_id", "start_at"),
        Index("ix_appt_start", "start_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), server_default="booked")
    reason: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    doctor: Mapped[Doctor] = relationship(back_populates="appointments")
    patient: Mapped[Patient] = relationship(back_populates="appointments")
    note: Mapped["VisitNote | None"] = relationship(back_populates="appointment", uselist=False)


class VisitNote(Base):
    __tablename__ = "visit_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    appointment_id: Mapped[int] = mapped_column(ForeignKey("appointments.id"), unique=True)
    diagnosis: Mapped[str] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    follow_up: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    appointment: Mapped[Appointment] = relationship(back_populates="note")


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notif_user", "user_id", "is_read"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    message: Mapped[str] = mapped_column(Text)
    is_read: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_entity", "entity", "entity_id"), Index("ix_audit_time", "created_at"))

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(50))
    entity: Mapped[str] = mapped_column(String(50))
    entity_id: Mapped[int]
    details: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
