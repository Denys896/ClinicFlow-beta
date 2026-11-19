"""Who may do what. Handlers ask about an ACTION, never about a role name."""

PERMISSIONS = {  # the ONLY place that says which role may do which action
    "patient": {"book_online", "view_own_history", "book_appointment", "view_appointments", "change_appointment",
                "read_visit_note", "use_notifications"},
    "receptionist": {"view_day_schedule", "book_appointment", "view_appointments", "change_appointment",
                     "handle_arrivals", "manage_patients", "use_notifications"},
    "doctor": {"view_agenda", "view_own_patients", "edit_own_schedule", "view_appointments", "complete_visit", "read_visit_note",
               "use_notifications"},
    "admin": {"manage_accounts", "edit_doctor_profile", "view_audit", "view_reports"},
}


def has_permission(user, action: str) -> bool:
    if not user:  # None means nobody is logged in
        return False
    return action in PERMISSIONS.get(user.role, set())  # an unknown role has no permissions


def can_access(user, appointment) -> bool:
    """Ownership: may this user work with THIS appointment? A permission alone is not enough."""
    if not user:
        return False
    if user.role == "patient":
        return user.patient is not None and appointment.patient_id == user.patient.id
    if user.role == "doctor":
        return user.doctor is not None and appointment.doctor_id == user.doctor.id
    return user.role == "receptionist"  # reception works with every appointment, but never reads notes
