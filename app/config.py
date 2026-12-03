"""Settings and business rules in one place."""
import os
from zoneinfo import ZoneInfo

# 127.0.0.1 and not "localhost": on some Windows machines "localhost" tries IPv6 first and every connection waits 10+ seconds
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://clinic:clinic@127.0.0.1:5434/clinicflow")
SQLALCHEMY_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
TZ = ZoneInfo(os.getenv("CLINIC_TZ", "Europe/Kyiv"))  # every slot is computed in the clinic's time zone

COUNTRY_CODE = "380"  # a number typed as 050 111 22 33 is read as a number in this country
SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "1") == "1"
COOKIE = "session_token"
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"  # set to 1 when the site is served over HTTPS (the browser then sends the cookie only over HTTPS)
ENABLE_DOCS = os.getenv("ENABLE_DOCS", "1") == "1"      # 0 hides /docs and /openapi.json
SESSION_HOURS = 8
MIN_PASSWORD_LENGTH = 8
MAX_BODY_BYTES = 1_000_000  # larger requests are refused before they are read

LOGIN_WINDOW_MINUTES = 15        # failed tries are counted over this long ...
LOGIN_MAX_FAILURES = 5           # ... per address and email (log-in, or the code of a claim) ...
LOGIN_MAX_FAILURES_PER_IP = 20   # ... and per address in total; after that: 429 until the oldest one has expired

CLAIM_CODE_MINUTES = 15    # the emailed code that lets a patient set a password works this long
CLAIM_MAX_ATTEMPTS = 5     # wrong tries before that code is dead
CLAIM_RESEND_SECONDS = 60  # a new code cannot be asked for sooner than this

CANCEL_HOURS = 24     # patients may cancel or move an appointment only this long before it starts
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

MAIL_BACKEND = os.getenv("MAIL_BACKEND", "outbox")  # where email goes; see app/mail.py
