# coding=utf-8
#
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


class MetricDefinition(base.IotronicObject):
    # Version 1.0: Initial version
    VERSION = '1.0'

    dbapi = db_api.get_instance()

    fields = {
        'id': int,
        'uuid': obj_utils.str_or_none,
        'board_uuid': obj_utils.str_or_none,
        'name': obj_utils.str_or_none,
        'unit': obj_utils.str_or_none,
        'data_type': obj_utils.str_or_none,
        'interval': obj_utils.int_or_none,
        'enabled': bool,
        'extra': obj_utils.dict_or_none,
        'observed_property_uri': obj_utils.str_or_none,
        'capability': obj_utils.dict_or_none,
    }

    @staticmethod
    def _from_db_object(metric_definition, db_metric_definition):
        """Converts a database entity to a formal object."""
        for field in metric_definition.fields:
            metric_definition[field] = db_metric_definition[field]
        metric_definition.obj_reset_changes()
        return metric_definition

    @base.remotable_classmethod
    def get(cls, context, metric_definition_id):
        """Find a metric definition based on its id or uuid.

        :param metric_definition_id: the id *or* uuid.
        :returns: a :class:`MetricDefinition` object.
        """
        if strutils.is_int_like(metric_definition_id):
            return cls.get_by_id(context, metric_definition_id)
        elif uuidutils.is_uuid_like(metric_definition_id):
            return cls.get_by_uuid(context, metric_definition_id)
        else:
            raise exception.InvalidIdentity(identity=metric_definition_id)

    @base.remotable_classmethod
    def get_by_id(cls, context, metric_definition_id):
        db_metric_definition = cls.dbapi.get_metric_definition_by_id(
            metric_definition_id)
        return MetricDefinition._from_db_object(cls(context),
                                                db_metric_definition)

    @base.remotable_classmethod
    def get_by_uuid(cls, context, uuid):
        db_metric_definition = cls.dbapi.get_metric_definition_by_uuid(uuid)
        return MetricDefinition._from_db_object(cls(context),
                                                db_metric_definition)

    @base.remotable_classmethod
    def get_by_name(cls, context, board_uuid, name):
        db_metric_definition = cls.dbapi.get_metric_definition_by_name(
            board_uuid, name)
        return MetricDefinition._from_db_object(cls(context),
                                                db_metric_definition)

    @base.remotable_classmethod
    def list(cls, context, limit=None, marker=None, sort_key=None,
             sort_dir=None, filters=None):
        db_metric_definitions = cls.dbapi.get_metric_definition_list(
            filters=filters, limit=limit, marker=marker,
            sort_key=sort_key, sort_dir=sort_dir)
        return [MetricDefinition._from_db_object(cls(context), obj)
                for obj in db_metric_definitions]

    @base.remotable
    def create(self, context=None):
        values = self.obj_get_changes()
        db_metric_definition = self.dbapi.create_metric_definition(values)
        self._from_db_object(self, db_metric_definition)

    @base.remotable
    def save(self, context=None):
        updates = self.obj_get_changes()
        self.dbapi.update_metric_definition(self.uuid, updates)
        self.obj_reset_changes()

    @base.remotable
    def destroy(self, context=None):
        self.dbapi.destroy_metric_definition(self.uuid)
        self.obj_reset_changes()


class Metric(base.IotronicObject):
    # Version 1.0: Initial version
    VERSION = '1.0'

    dbapi = db_api.get_instance()

    fields = {
        'id': int,
        'metric_definition_uuid': obj_utils.str_or_none,
        'value': obj_utils.str_or_none,
        'timestamp': obj_utils.datetime_or_str_or_none,
    }

    @staticmethod
    def _from_db_object(metric, db_metric):
        """Converts a database entity to a formal object."""
        for field in metric.fields:
            metric[field] = db_metric[field]
        metric.obj_reset_changes()
        return metric

    @base.remotable_classmethod
    def list(cls, context, limit=None, marker=None, sort_key='timestamp',
             sort_dir='desc', filters=None):
        db_metrics = cls.dbapi.get_metric_list(
            filters=filters, limit=limit, marker=marker,
            sort_key=sort_key, sort_dir=sort_dir)
        return [Metric._from_db_object(cls(context), obj)
                for obj in db_metrics]

    @base.remotable
    def create(self, context=None):
        values = self.obj_get_changes()
        db_metric = self.dbapi.create_metric(values)
        self._from_db_object(self, db_metric)
