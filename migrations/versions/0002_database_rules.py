"""Rules that models cannot describe: a status guard and the account/profile check (triggers)."""
from alembic import op

revision = "0002"
down_revision = "0001"

UP = """
-- The state machine also lives in the database: illegal status changes are refused here too.
CREATE FUNCTION appointment_status_guard() RETURNS trigger AS $$
BEGIN
  IF NEW.status <> OLD.status AND NOT (
       (OLD.status = 'booked'     AND NEW.status IN ('checked_in','cancelled','no_show'))
    OR (OLD.status = 'checked_in' AND NEW.status = 'completed')) THEN
    RAISE EXCEPTION 'illegal status change % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  NEW.updated_at = now();
  RETURN NEW;
END $$ LANGUAGE plpgsql;

CREATE TRIGGER trg_appointment_status BEFORE UPDATE ON appointments
  FOR EACH ROW EXECUTE FUNCTION appointment_status_guard();

-- A patient or doctor account must have its profile row (checked at commit, so both can be created together).
CREATE FUNCTION users_need_profile() RETURNS trigger AS $$
BEGIN
  IF NEW.role = 'patient' AND NOT EXISTS (SELECT 1 FROM patients WHERE user_id = NEW.id) THEN
    RAISE EXCEPTION 'patient account % has no patient record', NEW.id USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.role = 'doctor' AND NOT EXISTS (SELECT 1 FROM doctors WHERE user_id = NEW.id) THEN
    RAISE EXCEPTION 'doctor account % has no doctor profile', NEW.id USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER trg_users_need_profile AFTER INSERT OR UPDATE OF role ON users
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION users_need_profile();
"""

DOWN = """
DROP TRIGGER trg_users_need_profile ON users;
DROP FUNCTION users_need_profile();
DROP TRIGGER trg_appointment_status ON appointments;
DROP FUNCTION appointment_status_guard();
"""


def run(sql):
    with op.get_bind().connection.driver_connection.cursor() as cur:
        cur.execute(sql)


def upgrade():
    run(UP)


def downgrade():
    run(DOWN)
