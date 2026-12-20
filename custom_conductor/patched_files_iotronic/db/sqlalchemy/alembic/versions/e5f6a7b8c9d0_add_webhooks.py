#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""add webhooks table

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-10-15 00:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = 'e5f6a7b8c9d0'
down_revision = 'd4e5f6a7b8c9'

from alembic import op
import sqlalchemy as sa


def upgrade():
    op.create_table(
        'webhooks',
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('uuid', sa.String(length=36), nullable=True),
        sa.Column('owner', sa.String(length=36), nullable=False),
        sa.Column('event', sa.String(length=45), nullable=False),
        sa.Column('board_uuid', sa.String(length=36), nullable=True),
        sa.Column('target_url', sa.String(length=2048), nullable=False),
        sa.Column('secret', sa.String(length=255), nullable=True),
        sa.Column('enabled', sa.Boolean(), nullable=True),
        sa.Column('last_delivery_at', sa.DateTime(), nullable=True),
        sa.Column('last_status', sa.String(length=10), nullable=True),
        sa.Column('last_status_code', sa.Integer(), nullable=True),
        sa.Column('last_error', sa.TEXT(), nullable=True),
        sa.Column('consecutive_failures', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['board_uuid'], ['boards.uuid'],
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('uuid', name='uniq_webhooks0uuid'),
    )
    op.create_index('idx_webhooks_event_board', 'webhooks',
                    ['event', 'board_uuid'])


def downgrade():
    op.drop_index('idx_webhooks_event_board', table_name='webhooks')
    op.drop_table('webhooks')
