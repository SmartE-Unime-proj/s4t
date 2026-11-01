#  Licensed under the Apache License, Version 2.0 (the "License"); you may
#  not use this file except in compliance with the License. You may obtain
#  a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#  WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#  License for the specific language governing permissions and limitations
#  under the License.

"""
Scheduled Actions API.

  /v1/boards/{board_ident}/scheduled-actions

Lets a client schedule an existing board action (see the ACTIONS list in
iotronic.objects.board, e.g. "DeviceReboot", "DevicePing") to run once at
a future time, or repeatedly on a fixed interval -- instead of only
synchronously via POST /v1/boards/{board_ident}/action.

Execution happens in the background, in the conductor process (see the
scheduler loop started in iotronic.conductor.manager.ConductorManager),
which polls for due actions and dispatches them the same way the
synchronous action endpoint does.
"""

import datetime

import pecan
from pecan import rest
import wsme
from wsme import types as wtypes

from iotronic.api.controllers import base
from iotronic.api.controllers import link
from iotronic.api.controllers.v1 import collection
from iotronic.api.controllers.v1 import types
from iotronic.api.controllers.v1 import utils as api_utils
from iotronic.api import expose
from iotronic.common import exception
from iotronic.common import policy
from iotronic import objects
from iotronic.objects import board as board_obj
from iotronic.objects import plugin as plugin_obj
from oslo_utils import timeutils

_DEFAULT_FIELDS = ('uuid', 'board_uuid', 'plugin_uuid', 'action',
                   'parameters', 'schedule_type', 'run_at',
                   'interval_seconds', 'enabled', 'next_run_at',
                   'last_run_at', 'last_status', 'last_error')

_VALID_SCHEDULE_TYPES = ('once', 'interval')


class ScheduledAction(base.APIBase):
    """API representation of a scheduled board action."""

    uuid = types.uuid
    board_uuid = types.uuid
    plugin_uuid = types.uuid
    action = wsme.wsattr(wtypes.text)
    parameters = types.jsontype
    schedule_type = wsme.wsattr(wtypes.text)
    run_at = wsme.wsattr(datetime.datetime)
    interval_seconds = wsme.wsattr(int)
    enabled = types.boolean
    next_run_at = wsme.wsattr(datetime.datetime, readonly=True)
    last_run_at = wsme.wsattr(datetime.datetime, readonly=True)
    last_status = wsme.wsattr(wtypes.text, readonly=True)
    last_error = wsme.wsattr(wtypes.text, readonly=True)

    links = wsme.wsattr([link.Link], readonly=True)

    def __init__(self, **kwargs):
        self.fields = []
        fields = list(objects.ScheduledAction.fields)
        for k in fields:
            if not hasattr(self, k):
                continue
            self.fields.append(k)
            setattr(self, k, kwargs.get(k, wtypes.Unset))

    @staticmethod
    def _convert_with_links(sa, url, fields=None):
        sa_uuid = sa.uuid
        if fields is not None:
            sa.unset_fields_except(fields)
        sa.links = [
            link.Link.make_link('self', url, 'scheduled-actions', sa_uuid),
            link.Link.make_link('bookmark', url, 'scheduled-actions',
                                sa_uuid, bookmark=True)]
        return sa

    @classmethod
    def convert_with_links(cls, rpc_sa, fields=None):
        sa = ScheduledAction(**rpc_sa.as_dict())
        if fields is not None:
            api_utils.check_for_invalid_fields(fields, sa.as_dict())
        return cls._convert_with_links(sa, pecan.request.public_url,
                                       fields=fields)


class ScheduledActionCollection(collection.Collection):
    scheduled_actions = [ScheduledAction]

    def __init__(self, **kwargs):
        self._type = 'scheduled_actions'

    @staticmethod
    def convert_with_links(scheduled_actions, limit, url=None, fields=None,
                           **kwargs):
        coll = ScheduledActionCollection()
        coll.scheduled_actions = [
            ScheduledAction.convert_with_links(sa, fields=fields)
            for sa in scheduled_actions]
        coll.next = coll.get_next(limit, url=url, **kwargs)
        return coll


def _validate_action(action, plugin_uuid):
    """Validate `action` against the right whitelist.

    Mirrors exactly what the existing synchronous endpoints already
    enforce: POST /v1/boards/{id}/action allows objects.board.ACTIONS,
    POST /v1/boards/{id}/plugins/{plugin_id} allows objects.plugin.ACTIONS.
    A scheduled action must pass the same check up front, since there's
    no user watching to see an error if it only failed at run time.
    """
    if plugin_uuid:
        plugin_obj.is_valid_action(action)
    else:
        board_obj.is_valid_action(action)


def _compute_next_run_at(schedule_type, run_at, interval_seconds):
    now = timeutils.utcnow()
    if schedule_type == 'once':
        if run_at is None:
            raise wsme.exc.ClientSideError(
                "schedule_type 'once' requires 'run_at'.")
        return run_at
    elif schedule_type == 'interval':
        if not interval_seconds or interval_seconds <= 0:
            raise wsme.exc.ClientSideError(
                "schedule_type 'interval' requires a positive "
                "'interval_seconds'.")
        return now + datetime.timedelta(seconds=interval_seconds)
    else:
        raise exception.InvalidScheduleType(schedule_type=schedule_type)


class BoardScheduledActionsController(rest.RestController):
    """Nested under /v1/boards/{board_ident}/scheduled-actions."""

    def __init__(self, board_ident):
        self.board_ident = board_ident

    def _get_by_ident(self, board_uuid, ident):
        sa = objects.ScheduledAction.get(pecan.request.context, ident)
        if sa.board_uuid != board_uuid:
            raise exception.ScheduledActionNotFound(scheduled_action=ident)
        return sa

    @expose.expose(ScheduledActionCollection, types.uuid, int, wtypes.text,
                   wtypes.text, types.listtype)
    def get_all(self, marker=None, limit=None, sort_key='id',
                sort_dir='asc', fields=None):
        """List the scheduled actions declared on this board."""
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:scheduled_action:get', cdict, cdict)

        limit = api_utils.validate_limit(limit)
        sort_dir = api_utils.validate_sort_dir(sort_dir)
        marker_obj = None
        if marker:
            marker_obj = objects.ScheduledAction.get_by_uuid(
                pecan.request.context, marker)

        sas = objects.ScheduledAction.list(
            pecan.request.context, limit, marker_obj,
            sort_key=sort_key, sort_dir=sort_dir,
            filters={'board_uuid': rpc_board.uuid})

        if fields is None:
            fields = _DEFAULT_FIELDS
        return ScheduledActionCollection.convert_with_links(
            sas, limit, fields=fields, sort_key=sort_key, sort_dir=sort_dir)

    @expose.expose(ScheduledAction, types.uuid_or_name, types.listtype)
    def get_one(self, scheduled_action_ident, fields=None):
        """Retrieve a single scheduled action."""
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:scheduled_action:get_one', cdict, cdict)

        sa = self._get_by_ident(rpc_board.uuid, scheduled_action_ident)
        return ScheduledAction.convert_with_links(sa, fields=fields)

    @expose.expose(ScheduledAction, body=ScheduledAction, status_code=201)
    def post(self, scheduled_action):
        """Schedule a new board action, or a new plugin (custom script)
        action.

        Body examples::

            # built-in board action, run once at a specific future time
            {
              "action": "DeviceReboot",
              "schedule_type": "once",
              "run_at": "2026-09-01T03:00:00"
            }

            # built-in board action, run every 300 seconds
            {
              "action": "DevicePing",
              "schedule_type": "interval",
              "interval_seconds": 300,
              "parameters": {}
            }

            # run your injected plugin/script every 60 seconds -- set
            # plugin_uuid to the plugin already injected on this board
            # (see PUT /v1/boards/{id}/plugins), and use "PluginCall",
            # the plugin-action that takes custom parameters.
            {
              "plugin_uuid": "<uuid of an injected plugin>",
              "action": "PluginCall",
              "schedule_type": "interval",
              "interval_seconds": 60,
              "parameters": {"any": "thing your script expects"}
            }
        """
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:scheduled_action:create', cdict, cdict)

        sa_dict = scheduled_action.as_dict()
        if not sa_dict.get('action'):
            raise wsme.exc.ClientSideError("'action' is required.")
        if not sa_dict.get('schedule_type'):
            raise wsme.exc.ClientSideError("'schedule_type' is required.")
        plugin_uuid = sa_dict.get('plugin_uuid')
        if plugin_uuid:
            # Confirm the plugin is actually injected on this board --
            # same relationship POST /v1/boards/{id}/plugins/{plugin_id}
            # relies on (the InjectionPlugin join row).
            objects.InjectionPlugin.get(
                pecan.request.context, rpc_board.uuid, plugin_uuid)

        # Validate the action name against the same whitelist the
        # corresponding synchronous endpoint uses (board action vs.
        # plugin action).
        _validate_action(sa_dict['action'], plugin_uuid)

        schedule_type = sa_dict.get('schedule_type')
        if schedule_type not in _VALID_SCHEDULE_TYPES:
            raise exception.InvalidScheduleType(schedule_type=schedule_type)

        sa_dict['board_uuid'] = rpc_board.uuid
        sa_dict.setdefault('enabled', True)
        sa_dict['next_run_at'] = _compute_next_run_at(
            schedule_type, sa_dict.get('run_at'),
            sa_dict.get('interval_seconds'))

        new_sa = objects.ScheduledAction(pecan.request.context, **sa_dict)
        new_sa.create()
        return ScheduledAction.convert_with_links(new_sa)

    @expose.expose(ScheduledAction, types.uuid_or_name,
                   body=ScheduledAction, status_code=200)
    def patch(self, scheduled_action_ident, scheduled_action):
        """Update a scheduled action (e.g. change interval, re-enable it).

        If schedule_type/run_at/interval_seconds change, next_run_at is
        recomputed automatically.
        """
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:scheduled_action:update', cdict, cdict)

        sa = self._get_by_ident(rpc_board.uuid, scheduled_action_ident)
        updates = scheduled_action.as_dict()

        if 'action' in updates:
            effective_plugin_uuid = updates.get('plugin_uuid', sa.plugin_uuid)
            _validate_action(updates['action'], effective_plugin_uuid)

        recompute = any(k in updates for k in
                        ('schedule_type', 'run_at', 'interval_seconds'))
        for key, val in updates.items():
            setattr(sa, key, val)

        if recompute or updates.get('enabled') is True:
            sa.next_run_at = _compute_next_run_at(
                sa.schedule_type, sa.run_at, sa.interval_seconds)

        sa.save()
        return ScheduledAction.convert_with_links(sa)

    @expose.expose(None, types.uuid_or_name, status_code=204)
    def delete(self, scheduled_action_ident):
        """Cancel/delete a scheduled action."""
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:scheduled_action:delete', cdict, cdict)

        sa = self._get_by_ident(rpc_board.uuid, scheduled_action_ident)
        sa.destroy()
