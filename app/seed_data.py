"""The demo data, as plain values. Edit this file to change what a fresh database contains.
The code that inserts it is in seed.py. Every demo password is the one below."""
from datetime import date

PASSWORD = "password123"

STAFF = [  # email, role, name
    ("admin@riverside-clinic.com", "admin", "Olena Marchenko"),
    ("reception@riverside-clinic.com", "receptionist", "Nina Petrenko"),
]

DOCTORS = [
    {"key": "smith", "email": "dr.smith@riverside-clinic.com", "name": "Dr. Anna Smith", "specialty": "General practice",
     "slot_minutes": 30, "photo": "dr-smith.jpg", "weekdays": range(5), "hours": [("09:00", "13:00"), ("14:00", "17:00")],
     "bio": "General practitioner for the whole family: check-ups, chronic conditions, referrals and long-term follow-up."},
    {"key": "reed", "email": "dr.reed@riverside-clinic.com", "name": "Dr. Daniel Reed", "specialty": "General practice",
     "slot_minutes": 30, "photo": "dr-reed.jpg", "weekdays": range(5), "hours": [("10:00", "13:00"), ("14:00", "18:00")],
     "bio": "General practitioner focused on preventive care, vaccinations and occupational health certificates."},
    {"key": "lee", "email": "dr.lee@riverside-clinic.com", "name": "Dr. Paul Lee", "specialty": "Dentist",
     "slot_minutes": 20, "photo": "dr-lee.jpg", "weekdays": range(5), "hours": [("09:00", "13:00"), ("14:00", "17:00")],
     "bio": "Dentist offering examinations, fillings, hygiene and treatment planning for adults and teenagers."},
    {"key": "costa", "email": "dr.costa@riverside-clinic.com", "name": "Dr. Maria Costa", "specialty": "Physiotherapist",
     "slot_minutes": 60, "photo": "dr-costa.jpg", "weekdays": (0, 2, 4), "hours": [("09:00", "13:00"), ("14:00", "17:00")],
     "bio": "Physiotherapist for back and joint pain, sports injuries and recovery after surgery."},
    {"key": "okoye", "email": "dr.okoye@riverside-clinic.com", "name": "Dr. Samuel Okoye", "specialty": "Pediatrician",
     "slot_minutes": 20, "photo": "dr-okoye.jpg", "weekdays": (1, 2, 3), "hours": [("09:00", "15:00")],
     "bio": "Pediatrician caring for children from birth to 16: growth checks, infections, vaccination schedules."},
]

PATIENTS = [  # email None = a walk-in without an account
    {"key": "maria", "email": "maria@example.com", "name": "Maria Kovalenko", "born": date(1988, 3, 14), "phone": "+380501112233"},
    {"key": "john", "email": "john@example.com", "name": "John Carter", "born": date(1979, 11, 2), "phone": "+380674445566"},
    {"key": "peter", "email": None, "name": "Peter Hall", "born": date(1964, 7, 21), "phone": "+380637778899"},
]

# day = days from today (negative = in the past), moved to a weekday; hour = hour of the day in the clinic's time zone
APPOINTMENTS = [
    {"doctor": "smith", "patient": "maria", "day": -21, "hour": 10, "status": "completed", "reason": "Persistent cough",
     "note": {"diagnosis": "Acute bronchitis", "follow_up": "Return if symptoms last more than 10 days.",
              "notes": "Lungs clear on examination, mild wheeze. Temperature normal. Prescribed rest and fluids."}},
    {"doctor": "lee", "patient": "maria", "day": -35, "hour": 11, "status": "completed", "reason": "Dental check-up",
     "note": {"diagnosis": "Mild gingivitis", "follow_up": "Professional cleaning in six months.",
              "notes": "No cavities. Hygiene advice given and technique demonstrated."}},
    {"doctor": "reed", "patient": "john", "day": -10, "hour": 11, "status": "no_show"},
    {"doctor": "smith", "patient": "maria", "day": 4, "hour": 11, "status": "booked", "reason": "Follow-up after bronchitis"},
    {"doctor": "reed", "patient": "john", "day": 2, "hour": 15, "status": "booked", "reason": "Blood pressure check"},
    {"doctor": "smith", "patient": "john", "day": 0, "hour": 15, "status": "booked", "reason": "Annual check-up"},
    {"doctor": "reed", "patient": "peter", "day": 0, "hour": 11, "status": "booked", "reason": "Walk-in: sore throat"},
]
