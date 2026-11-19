"""Settings and business rules in one place."""
import os
from zoneinfo import ZoneInfo

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://clinic:clinic@localhost:5434/clinicflow")
SQLALCHEMY_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
TZ = ZoneInfo(os.getenv("CLINIC_TZ", "Europe/Kyiv"))  # every slot is computed in the clinic's time zone

COUNTRY_CODE = "380"  # a number typed as 050 111 22 33 is read as a number in this country
SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "1") == "1"
COOKIE = "session_token"
SESSION_HOURS = 8
MIN_PASSWORD_LENGTH = 8

CANCEL_HOURS = 24      # patients may cancel or move an appointment only this long before it starts
BOOKING_DAYS = 30      # how far ahead slots are offered
NO_SHOW_LIMIT = 3      # this many no-shows ...
NO_SHOW_DAYS = 90      # ... within this many days block online booking

ACTIVE = ("booked", "checked_in", "completed")  # statuses that occupy the doctor's time
TRANSITIONS = {"booked": {"checked_in", "cancelled", "no_show"}, "checked_in": {"completed"}}

CLINIC = {  # the only place with clinic details; templates read it as `clinic`
    "name": "Riverside Family Clinic",
    "tagline": "Primary care, dental care and physiotherapy under one roof",
    "address": "14 Riverside Avenue, Ground floor",
    "phone": "+380 44 555 01 42",
    "email": "reception@riverside-clinic.com",
    "hours": [("Monday to Friday", "08:30 - 18:00"), ("Saturday", "Closed"), ("Sunday", "Closed")],
    "timezone": str(TZ),
}
