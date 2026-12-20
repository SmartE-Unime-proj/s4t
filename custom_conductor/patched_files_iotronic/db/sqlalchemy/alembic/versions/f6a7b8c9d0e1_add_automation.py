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

"""add automated actions tables

Creates four NEW tables and touches nothing that exists, so it is safe on
a database with production data. See docs/Automated_Actions.md, section 10.

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-11-15 00:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = 'f6a7b8c9d0e1'
down_revision = 'e5f6a7b8c9d0'

from alembic import op
import iotronic.db.sqlalchemy.models
import sqlalchemy as sa


def _timestamps():
    return [sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True)]


def upgrade():
    json_dict = iotronic.db.sqlalchemy.models.JSONEncodedDict
    json_list = iotronic.db.sqlalchemy.models.JSONEncodedList

    op.create_table(
        'automation_rules',
        *(_timestamps() + [
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('uuid', sa.String(length=36), nullable=True),
            sa.Column('name', sa.String(length=255), nullable=False),
            sa.Column('description', sa.TEXT(), nullable=True),
            sa.Column('project_id', sa.String(length=36), nullable=False),
            sa.Column('owner', sa.String(length=36), nullable=False),
            sa.Column('source', json_dict(), nullable=True),
            sa.Column('trigger_spec', json_dict(), nullable=True),
            sa.Column('actions', json_list(), nullable=True),
            sa.Column('on_clear', json_list(), nullable=True),
            sa.Column('mode', sa.String(length=10), nullable=False),
            sa.Column('cooldown_seconds', sa.Integer(), nullable=False),
            sa.Column('approval_timeout', sa.Integer(), nullable=False),
            sa.Column('max_targets', sa.Integer(), nullable=False),
            sa.Column('priority', sa.Integer(), nullable=True),
            sa.Column('enabled', sa.Boolean(), nullable=True),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('uuid', name='uniq_automation_rules0uuid'),
        ]))

    op.create_table(
        'automation_states',
        *(_timestamps() + [
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('rule_uuid', sa.String(length=36), nullable=False),
            sa.Column('board_uuid', sa.String(length=36), nullable=False),
            sa.Column('state', sa.String(length=12), nullable=False),
            sa.Column('since', sa.DateTime(), nullable=True),
            sa.Column('last_value', sa.String(length=255), nullable=True),
            sa.Column('last_seen', sa.DateTime(), nullable=True),
            sa.Column('last_fired_at', sa.DateTime(), nullable=True),
            sa.Column('fire_run_uuid', sa.String(length=36), nullable=True),
            sa.ForeignKeyConstraint(['rule_uuid'],
                                    ['automation_rules.uuid'],
                                    ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['board_uuid'], ['boards.uuid'],
                                    ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('rule_uuid', 'board_uuid',
                                name='uniq_automation_states0rule0board'),
        ]))

    op.create_table(
        'automation_runs',
        *(_timestamps() + [
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('uuid', sa.String(length=36), nullable=True),
            sa.Column('rule_uuid', sa.String(length=36), nullable=False),
            sa.Column('source_board_uuid', sa.String(length=36),
                      nullable=False),
            sa.Column('kind', sa.String(length=8), nullable=False),
            sa.Column('status', sa.String(length=20), nullable=False),
            sa.Column('trigger_snapshot', json_dict(), nullable=True),
            sa.Column('fire_run_uuid', sa.String(length=36), nullable=True),
            sa.Column('expires_at', sa.DateTime(), nullable=True),
            sa.Column('decided_by', sa.String(length=255), nullable=True),
            sa.Column('decided_at', sa.DateTime(), nullable=True),
            sa.Column('started_at', sa.DateTime(), nullable=True),
            sa.Column('finished_at', sa.DateTime(), nullable=True),
            sa.Column('detail', sa.TEXT(), nullable=True),
            sa.ForeignKeyConstraint(['rule_uuid'],
                                    ['automation_rules.uuid'],
                                    ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('uuid', name='uniq_automation_runs0uuid'),
        ]))
    op.create_index('idx_automation_runs_status', 'automation_runs',
                    ['status'])
    op.create_index('idx_automation_runs_rule', 'automation_runs',
                    ['rule_uuid', 'id'])

    op.create_table(
        'automation_run_results',
        *(_timestamps() + [
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('run_uuid', sa.String(length=36), nullable=False),
            sa.Column('action_index', sa.Integer(), nullable=False),
            sa.Column('action_type', sa.String(length=20), nullable=False),
            sa.Column('target_board_uuid', sa.String(length=36),
                      nullable=False),
            sa.Column('status', sa.String(length=10), nullable=False),
            sa.Column('detail', sa.TEXT(), nullable=True),
            sa.ForeignKeyConstraint(['run_uuid'], ['automation_runs.uuid'],
                                    ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
        ]))
    op.create_index('idx_automation_run_results_run',
                    'automation_run_results', ['run_uuid'])


def downgrade():
    op.drop_index('idx_automation_run_results_run',
                  table_name='automation_run_results')
    op.drop_table('automation_run_results')
    op.drop_index('idx_automation_runs_rule', table_name='automation_runs')
    op.drop_index('idx_automation_runs_status', table_name='automation_runs')
    op.drop_table('automation_runs')
    op.drop_table('automation_states')
    op.drop_table('automation_rules')
