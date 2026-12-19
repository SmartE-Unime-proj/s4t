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

"""add board markers (short IDs)

Creates one NEW table and touches nothing that exists, so it is safe on a
database with production data.

Each board gets a short numeric ID, printed on the machine as an AprilTag of
family tag36h11 and read by a camera (the smart-glasses client), which then
asks the Twin API which board the tag belongs to.

  tag_id           AUTO_INCREMENT primary key: MariaDB hands out the number,
                   so two boards can never get the same one.
  board_uuid       UNIQUE: one tag per board.
  retired_at       set when the board is deleted. The row is KEPT, so its
                   number is never handed out again and an old printed tag
                   can never point at a different machine.
  binding_version  goes up if the binding of a tag ever changes.

There is deliberately no foreign key to boards: a key would either block
deleting a board or delete the row with it, and the row must outlive the
board for the never-reuse rule to hold.

Rows are written by s4t_ditto_provisioner.py, which copies each binding to
the board's twin as attributes/marker.

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-19 00:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = 'a7b8c9d0e1f2'
down_revision = 'f6a7b8c9d0e1'

from alembic import op
import sqlalchemy as sa


def upgrade():
    op.create_table(
        'board_markers',
        sa.Column('tag_id', sa.Integer(), nullable=False, autoincrement=True),
        sa.Column('family', sa.String(length=32), nullable=False,
                  server_default='tag36h11'),
        sa.Column('board_uuid', sa.String(length=36), nullable=False),
        sa.Column('binding_version', sa.Integer(), nullable=False,
                  server_default='0'),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.Column('retired_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('tag_id'),
        sa.UniqueConstraint('board_uuid', name='uniq_board_markers0board_uuid'),
        sa.UniqueConstraint('family', 'tag_id',
                            name='uniq_board_markers0family0tag_id'),
    )


def downgrade():
    op.drop_table('board_markers')
