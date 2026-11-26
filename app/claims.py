"""A patient registered at the desk sets their own password with a one-time code sent to their email.

The desk creates the account without a password. Nothing is merged and no second record exists: the person only
proves that they own the email address (the code) and that they are the patient (the date of birth)."""
import secrets
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .config import CLAIM_CODE_MINUTES, CLAIM_MAX_ATTEMPTS, CLAIM_RESEND_SECONDS, CLINIC
from .mail import send_email
from .models import AccountClaim, User
from .security import DUMMY_HASH, hash_password, verify_password
from .services import audit


def waiting_account(email: str):
    """An account the clinic created that has no password yet."""
    return select(User).where(User.email == email, User.role == "patient", User.password_hash.is_(None), User.is_active)


def request_code(session: Session, email: str) -> None:
    """Email a new code. The caller shows the same answer whether or not anything was sent, so the page does not
    reveal which emails are known."""
    user = session.scalar(waiting_account(email))
    now = datetime.now(timezone.utc)
    too_soon = user is not None and session.scalar(select(AccountClaim.id).where(
        AccountClaim.user_id == user.id, AccountClaim.created_at > now - timedelta(seconds=CLAIM_RESEND_SECONDS)))
    if user is None or too_soon:
        hash_password("000000")  # about as slow as the real path
        return
    session.execute(update(AccountClaim).where(AccountClaim.user_id == user.id, AccountClaim.used_at.is_(None))
                    .values(used_at=now))  # an older code stops working
    code = f"{secrets.randbelow(10**6):06d}"
    session.add(AccountClaim(user_id=user.id, code_hash=hash_password(code), expires_at=now + timedelta(minutes=CLAIM_CODE_MINUTES)))
    audit(session, None, "claim_code_sent", "user", user.id)
    send_email(user.email, f"Your code for {CLINIC['name']}",
               f"Hello {user.full_name},\n\nYour code for setting up your online account is {code}.\n"
               f"It works for {CLAIM_CODE_MINUTES} minutes. You will also need your date of birth.\n\n"
               "If you did not ask for this, ignore this message: nothing changes without the code.\n\n"
               f"{CLINIC['name']}")


def claim_account(session: Session, email: str, code: str, born: date, password: str) -> User | None:
    """Set the password if the code and the date of birth are right. None for every kind of failure.

    The caller returns a page instead of raising, so a failed try (the `attempts` counter) is still committed."""
    user = session.scalar(waiting_account(email))
    claim = None if user is None else session.scalar(select(AccountClaim).where(
        AccountClaim.user_id == user.id, AccountClaim.used_at.is_(None), AccountClaim.expires_at > datetime.now(timezone.utc))
        .order_by(AccountClaim.id.desc()).limit(1).with_for_update())  # parallel guesses queue up and are all counted
    if claim is None or claim.attempts >= CLAIM_MAX_ATTEMPTS:
        verify_password(code, DUMMY_HASH)  # about as slow as the real path
        return None
    claim.attempts += 1  # counted before the check, so a wrong guess always costs one try
    code_ok = verify_password(code, claim.code_hash)
    born_ok = user.patient is not None and user.patient.date_of_birth == born
    if not (code_ok and born_ok):
        return None
    user.password_hash = hash_password(password)
    session.execute(update(AccountClaim).where(AccountClaim.user_id == user.id, AccountClaim.used_at.is_(None))
                    .values(used_at=datetime.now(timezone.utc)))
    audit(session, user, "claim_account", "user", user.id)
    session.flush()
    return user
