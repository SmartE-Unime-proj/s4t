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
Webhooks / Event Notifications API.

  /v1/webhooks

Lets an external system subscribe to board events and be called back over
HTTP instead of polling GET /v1/boards/{id}. Supported events are
``board.online`` and ``board.offline`` (see iotronic.common.webhooks, which
also documents the delivered request, headers and signature).

Subscribe::

    POST /v1/webhooks
    {
      "event": "board.offline",
      "board_uuid": "b08b449a-a2a6-440e-90bb-f3ee3ea548da",
      "target_url": "https://your-app.com/notify",
      "secret": "optional shared secret used to sign deliveries"
    }

``board_uuid`` is optional and means "any board" when omitted, which is
restricted to administrators; everyone else subscribes per board, and
needs to own that board. The ``secret`` is write-only: it is never
returned by the API.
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
from iotronic.common import webhooks as webhook_engine
from iotronic import objects

_DEFAULT_FIELDS = ('uuid', 'owner', 'event', 'board_uuid', 'target_url',
                   'enabled', 'last_delivery_at', 'last_status',
                   'last_status_code', 'last_error',
                   'consecutive_failures')


def _validate_event(event):
    if event not in webhook_engine.EVENTS:
        raise exception.InvalidWebhookEvent(
            event=event, allowed=', '.join(webhook_engine.EVENTS))


def _validate_target(url):
    try:
        webhook_engine.validate_target_url(url)
    except ValueError as e:
        raise exception.InvalidWebhookTarget(reason=str(e))


class Webhook(base.APIBase):
    """API representation of a webhook subscription."""

    uuid = types.uuid
    owner = wsme.wsattr(types.uuid, readonly=True)
    event = wsme.wsattr(wtypes.text)
    board_uuid = types.uuid
    target_url = wsme.wsattr(wtypes.text)
    secret = wsme.wsattr(wtypes.text)  # write-only
    enabled = types.boolean
    last_delivery_at = wsme.wsattr(datetime.datetime, readonly=True)
    last_status = wsme.wsattr(wtypes.text, readonly=True)
    last_status_code = wsme.wsattr(int, readonly=True)
    last_error = wsme.wsattr(wtypes.text, readonly=True)
    consecutive_failures = wsme.wsattr(int, readonly=True)

    links = wsme.wsattr([link.Link], readonly=True)

    def __init__(self, **kwargs):
        self.fields = []
        fields = list(objects.Webhook.fields)
        for k in fields:
            if not hasattr(self, k):
                continue
            self.fields.append(k)
            setattr(self, k, kwargs.get(k, wtypes.Unset))

    @staticmethod
    def _convert_with_links(wh, url, fields=None):
        wh_uuid = wh.uuid
        if fields is not None:
            wh.unset_fields_except(fields)
        wh.links = [
            link.Link.make_link('self', url, 'webhooks', wh_uuid),
            link.Link.make_link('bookmark', url, 'webhooks', wh_uuid,
                                bookmark=True)]
        return wh

    @classmethod
    def convert_with_links(cls, rpc_wh, fields=None):
        wh = Webhook(**rpc_wh.as_dict())
        # The secret is write-only.
        wh.secret = wtypes.Unset
        if fields is not None:
            api_utils.check_for_invalid_fields(fields, wh.as_dict())
        return cls._convert_with_links(wh, pecan.request.public_url,
                                       fields=fields)


class WebhookCollection(collection.Collection):
    webhooks = [Webhook]

    def __init__(self, **kwargs):
        self._type = 'webhooks'

    @staticmethod
    def convert_with_links(webhooks, limit, url=None, fields=None, **kwargs):
        coll = WebhookCollection()
        coll.webhooks = [Webhook.convert_with_links(wh, fields=fields)
                         for wh in webhooks]
        coll.next = coll.get_next(limit, url=url, **kwargs)
        return coll


class WebhooksController(rest.RestController):
    """REST controller for Webhooks (mounted at /v1/webhooks)."""

    def _get_authorized(self, ident, rule):
        """Load a webhook and apply `rule` with the webhook's owner."""
        wh = objects.Webhook.get(pecan.request.context, ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = wh.owner
        policy.authorize(rule, cdict, cdict)
        return wh

    @expose.expose(WebhookCollection, types.uuid, int, wtypes.text,
                   wtypes.text, types.listtype)
    def get_all(self, marker=None, limit=None, sort_key='id',
                sort_dir='asc', fields=None):
        """List your webhook subscriptions (all of them, for admins)."""
        context = pecan.request.context
        cdict = context.to_policy_values()
        policy.authorize('iot:webhook:get', cdict, cdict)

        limit = api_utils.validate_limit(limit)
        sort_dir = api_utils.validate_sort_dir(sort_dir)
        marker_obj = None
        if marker:
            marker_obj = objects.Webhook.get_by_uuid(context, marker)

        filters = {}
        if not policy.check('is_admin', cdict, cdict):
            filters['owner'] = context.user_id

        whs = objects.Webhook.list(
            context, limit, marker_obj, sort_key=sort_key,
            sort_dir=sort_dir, filters=filters)
        if fields is None:
            fields = _DEFAULT_FIELDS
        return WebhookCollection.convert_with_links(
            whs, limit, fields=fields, sort_key=sort_key, sort_dir=sort_dir)

    @expose.expose(Webhook, types.uuid, types.listtype)
    def get_one(self, webhook_ident, fields=None):
        """Retrieve a single webhook subscription."""
        wh = self._get_authorized(webhook_ident, 'iot:webhook:get_one')
        return Webhook.convert_with_links(wh, fields=fields)

    @expose.expose(Webhook, body=Webhook, status_code=201)
    def post(self, webhook):
        """Subscribe to a board event."""
        context = pecan.request.context
        wh_dict = webhook.as_dict()

        if not wh_dict.get('event'):
            raise wsme.exc.ClientSideError("'event' is required.")
        if not wh_dict.get('target_url'):
            raise wsme.exc.ClientSideError("'target_url' is required.")
        _validate_event(wh_dict['event'])
        _validate_target(wh_dict['target_url'])

        cdict = context.to_policy_values()
        board_uuid = wh_dict.get('board_uuid')
        if board_uuid:
            rpc_board = api_utils.get_rpc_board(board_uuid)
            cdict['owner'] = rpc_board.owner
            policy.authorize('iot:webhook:create', cdict, cdict)
            wh_dict['board_uuid'] = rpc_board.uuid
        else:
            # "any board" -- administrators only.
            policy.authorize('iot:webhook:create_any_board', cdict, cdict)
            wh_dict['board_uuid'] = None

        wh_dict['owner'] = context.user_id
        wh_dict.setdefault('enabled', True)

        new_wh = objects.Webhook(context, **wh_dict)
        new_wh.create()
        return Webhook.convert_with_links(new_wh)

    @expose.expose(Webhook, types.uuid, body=Webhook, status_code=200)
    def patch(self, webhook_ident, webhook):
        """Update event, target_url, secret or enabled.

        The board scope cannot be changed -- delete and re-create instead.
        Re-enabling resets the failure counter.
        """
        wh = self._get_authorized(webhook_ident, 'iot:webhook:update')
        updates = webhook.as_dict()

        if 'board_uuid' in updates and updates['board_uuid'] != wh.board_uuid:
            raise wsme.exc.ClientSideError(
                "'board_uuid' cannot be changed; delete and re-create "
                "the webhook instead.")
        updates.pop('board_uuid', None)
        if 'event' in updates:
            _validate_event(updates['event'])
        if 'target_url' in updates:
            _validate_target(updates['target_url'])
        if updates.get('enabled') is True and not wh.enabled:
            updates['consecutive_failures'] = 0

        for key, val in updates.items():
            setattr(wh, key, val)
        wh.save()
        return Webhook.convert_with_links(wh)

    @expose.expose(None, types.uuid, status_code=204)
    def delete(self, webhook_ident):
        """Delete a webhook subscription."""
        wh = self._get_authorized(webhook_ident, 'iot:webhook:delete')
        wh.destroy()
