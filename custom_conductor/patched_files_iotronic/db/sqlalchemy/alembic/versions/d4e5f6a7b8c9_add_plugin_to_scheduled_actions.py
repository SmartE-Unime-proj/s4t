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

"""add plugin_uuid to scheduled_actions

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-08-26 00:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = 'd4e5f6a7b8c9'
down_revision = 'c3d4e5f6a7b8'

from alembic import op
import sqlalchemy as sa


def upgrade():
    op.add_column(
        'scheduled_actions',
        sa.Column('plugin_uuid', sa.String(length=36), nullable=True))
    op.create_foreign_key(
        'fk_scheduled_actions_plugin_uuid', 'scheduled_actions', 'plugins',
        ['plugin_uuid'], ['uuid'], ondelete='CASCADE')


def downgrade():
    op.drop_constraint('fk_scheduled_actions_plugin_uuid',
                       'scheduled_actions', type_='foreignkey')
    op.drop_column('scheduled_actions', 'plugin_uuid')
