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

"""add ssn observed_property_uri and capability to metric_definitions

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-08-26 00:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = 'b2c3d4e5f6a7'
down_revision = 'a1b2c3d4e5f6'

from alembic import op
import iotronic.db.sqlalchemy.models
import sqlalchemy as sa


def upgrade():
    op.add_column(
        'metric_definitions',
        sa.Column('observed_property_uri', sa.String(length=255),
                  nullable=True))
    op.add_column(
        'metric_definitions',
        sa.Column('capability',
                  iotronic.db.sqlalchemy.models.JSONEncodedDict(),
                  nullable=True))


def downgrade():
    op.drop_column('metric_definitions', 'capability')
    op.drop_column('metric_definitions', 'observed_property_uri')
