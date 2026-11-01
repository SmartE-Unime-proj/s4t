# coding=utf-8
#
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

from oslo_utils import strutils
from oslo_utils import uuidutils

from iotronic.common import exception
from iotronic.db import api as db_api
from iotronic.objects import base
from iotronic.objects import utils as obj_utils


class Webhook(base.IotronicObject):
    # Version 1.0: Initial version
    VERSION = '1.0'

    dbapi = db_api.get_instance()

    fields = {
        'id': int,
        'uuid': obj_utils.str_or_none,
        'owner': obj_utils.str_or_none,
        'event': obj_utils.str_or_none,
        'board_uuid': obj_utils.str_or_none,
        'target_url': obj_utils.str_or_none,
        'secret': obj_utils.str_or_none,
        'enabled': bool,
        'last_delivery_at': obj_utils.datetime_or_str_or_none,
        'last_status': obj_utils.str_or_none,
        'last_status_code': obj_utils.int_or_none,
        'last_error': obj_utils.str_or_none,
        'consecutive_failures': obj_utils.int_or_none,
    }

    @staticmethod
    def _from_db_object(webhook, db_webhook):
        """Converts a database entity to a formal object."""
        for field in webhook.fields:
            webhook[field] = db_webhook[field]
        webhook.obj_reset_changes()
        return webhook

    @base.remotable_classmethod
    def get(cls, context, webhook_id):
        """Find a webhook based on its id or uuid."""
        if strutils.is_int_like(webhook_id):
            return cls.get_by_id(context, webhook_id)
        elif uuidutils.is_uuid_like(webhook_id):
            return cls.get_by_uuid(context, webhook_id)
        else:
            raise exception.InvalidIdentity(identity=webhook_id)

    @base.remotable_classmethod
    def get_by_id(cls, context, webhook_id):
        db_obj = cls.dbapi.get_webhook_by_id(webhook_id)
        return Webhook._from_db_object(cls(context), db_obj)

    @base.remotable_classmethod
    def get_by_uuid(cls, context, uuid):
        db_obj = cls.dbapi.get_webhook_by_uuid(uuid)
        return Webhook._from_db_object(cls(context), db_obj)

    @base.remotable_classmethod
    def list(cls, context, limit=None, marker=None, sort_key=None,
             sort_dir=None, filters=None):
        db_objs = cls.dbapi.get_webhook_list(
            filters=filters, limit=limit, marker=marker,
            sort_key=sort_key, sort_dir=sort_dir)
        return [Webhook._from_db_object(cls(context), obj)
                for obj in db_objs]

    @base.remotable
    def create(self, context=None):
        values = self.obj_get_changes()
        db_obj = self.dbapi.create_webhook(values)
        self._from_db_object(self, db_obj)

    @base.remotable
    def save(self, context=None):
        updates = self.obj_get_changes()
        self.dbapi.update_webhook(self.uuid, updates)
        self.obj_reset_changes()

    @base.remotable
    def destroy(self, context=None):
        self.dbapi.destroy_webhook(self.uuid)
        self.obj_reset_changes()
