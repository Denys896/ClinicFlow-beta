"""login attempts, for rate limiting

Failed log-in and claim tries are counted per address and email, so that guessing is slowed down (app/throttle.py).

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op


revision = '0005'
down_revision = '0004'


def upgrade():
    op.create_table(
        'login_attempts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=10), nullable=False),
        sa.Column('ip', sa.String(length=45), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("kind IN ('login','claim')", name='login_attempts_kind_check'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_login_attempts_lookup', 'login_attempts', ['kind', 'ip', 'created_at'], unique=False)


def downgrade():
    op.drop_index('ix_login_attempts_lookup', table_name='login_attempts')
    op.drop_table('login_attempts')
