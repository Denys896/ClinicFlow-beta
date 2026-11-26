"""patients registered at the desk can claim their account

A patient the clinic registered with an email gets a user row without a password. The patient sets the password
later with a code sent to that email. The `link` column of notifications was only used by the old "link walk-in
to account" feature, which this replaces.

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op


revision = '0004'
down_revision = '0003'


def upgrade():
    op.alter_column('users', 'password_hash', existing_type=sa.Text(), nullable=True)
    op.create_check_constraint('users_password_check', 'users', "password_hash IS NOT NULL OR role = 'patient'")
    op.create_table(
        'account_claims',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('code_hash', sa.Text(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_account_claims_user_id'), 'account_claims', ['user_id'], unique=False)
    op.drop_column('notifications', 'link')


def downgrade():
    op.add_column('notifications', sa.Column('link', sa.String(length=300), nullable=True))
    op.drop_index(op.f('ix_account_claims_user_id'), table_name='account_claims')
    op.drop_table('account_claims')
    op.drop_constraint('users_password_check', 'users', type_='check')
    op.execute("UPDATE users SET password_hash = 'unclaimed' WHERE password_hash IS NULL")  # not a valid hash: nobody can log in
    op.alter_column('users', 'password_hash', existing_type=sa.Text(), nullable=False)
