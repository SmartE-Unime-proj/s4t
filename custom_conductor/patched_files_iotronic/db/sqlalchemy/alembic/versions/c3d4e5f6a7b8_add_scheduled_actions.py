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

"""add scheduled_actions table

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-08-26 00:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = 'c3d4e5f6a7b8'
down_revision = 'b2c3d4e5f6a7'

from alembic import op
import iotronic.db.sqlalchemy.models
import sqlalchemy as sa


def upgrade():
    op.create_table(
        'scheduled_actions',
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('uuid', sa.String(length=36), nullable=True),
        sa.Column('board_uuid', sa.String(length=36), nullable=False),
        sa.Column('action', sa.String(length=45), nullable=False),
        sa.Column('parameters',
                  iotronic.db.sqlalchemy.models.JSONEncodedDict(),
                  nullable=True),
        sa.Column('schedule_type', sa.String(length=20), nullable=False),
        sa.Column('run_at', sa.DateTime(), nullable=True),
        sa.Column('interval_seconds', sa.Integer(), nullable=True),
        sa.Column('enabled', sa.Boolean(), nullable=True),
        sa.Column('next_run_at', sa.DateTime(), nullable=True),
        sa.Column('last_run_at', sa.DateTime(), nullable=True),
        sa.Column('last_status', sa.String(length=10), nullable=True),
        sa.Column('last_error', sa.TEXT(), nullable=True),
        sa.ForeignKeyConstraint(['board_uuid'], ['boards.uuid'],
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('uuid', name='uniq_scheduled_actions0uuid'),
        )
    op.create_index(
        'idx_scheduled_actions_due', 'scheduled_actions',
        ['enabled', 'next_run_at'])


def downgrade():
    op.drop_index('idx_scheduled_actions_due', table_name='scheduled_actions')
    op.drop_table('scheduled_actions')
