"""Machine API tokens: scopes column and lifecycle/usage audit journal."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = '0026'
down_revision = '0025'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('integration_tokens',
        sa.Column('scopes', JSONB(), nullable=False, server_default='["leads:create"]'))
    # Legacy rows only ever created incoming leads; the check keeps future scopes explicit.
    # Exactly one scope per token: read and lead quotas must never share a counter.
    op.create_check_constraint('ck_integration_tokens_scopes', 'integration_tokens',
        "scopes IN ('[\"leads:create\"]'::jsonb, '[\"crm:read\"]'::jsonb)")
    op.create_table('integration_token_audit',
        sa.Column('id', UUID(as_uuid=True), primary_key=True),
        sa.Column('workspace_id', UUID(as_uuid=True), sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('token_id', UUID(as_uuid=True), nullable=False),
        sa.Column('actor_kind', sa.String(12), nullable=False),
        sa.Column('actor_id', UUID(as_uuid=True)),
        sa.Column('actor_name', sa.String(255), nullable=False),
        sa.Column('action', sa.String(12), nullable=False),
        sa.Column('detail', JSONB(), nullable=False, server_default='{}'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("action IN ('CREATED', 'REVOKED', 'AUTH_FAILED', 'USED')", name='ck_integration_token_audit_action'),
        sa.CheckConstraint("actor_kind IN ('USER', 'INTEGRATION')", name='ck_integration_token_audit_actor'))
    op.create_index('ix_integration_token_audit_token_time', 'integration_token_audit', ['token_id', 'created_at', 'id'])
    op.create_index('ix_integration_token_audit_workspace_time', 'integration_token_audit', ['workspace_id', 'created_at', 'id'])


def downgrade():
    # Tokens that relied on the dropped scopes column would silently regain 'leads:create'
    # privileges after the next upgrade. Revoke them while the scope is still known.
    op.execute("UPDATE integration_tokens SET revoked_at = now() "
               "WHERE revoked_at IS NULL AND scopes::text LIKE '%crm:read%'")
    op.drop_index('ix_integration_token_audit_workspace_time', table_name='integration_token_audit')
    op.drop_index('ix_integration_token_audit_token_time', table_name='integration_token_audit')
    op.drop_table('integration_token_audit')
    op.drop_constraint('ck_integration_tokens_scopes', 'integration_tokens')
    op.drop_column('integration_tokens', 'scopes')
