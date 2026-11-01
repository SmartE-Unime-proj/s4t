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
Customizable monitoring API.

Two resources, both nested under a board:

  /v1/boards/{board_ident}/metric-definitions
      Lets a client declare *what* should be monitored on a board: a
      name, unit, data type and a suggested collection interval. Nothing
      is hard-coded server-side -- any board can have any set of metric
      definitions.

  /v1/boards/{board_ident}/metrics
      Lets a client push (POST) individual time-series samples for one
      of the board's metric definitions, and query (GET) the resulting
      series back (optionally filtered by time range).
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

_DEFAULT_METRIC_DEFINITION_FIELDS = ('uuid', 'board_uuid', 'name', 'unit',
                                     'data_type', 'interval', 'enabled',
                                     'observed_property_uri', 'capability')
_DEFAULT_METRIC_FIELDS = ('metric_definition_uuid', 'value', 'timestamp')


# ---------------------------------------------------------------------
# Metric Definitions
# ---------------------------------------------------------------------

class MetricDefinition(base.APIBase):
    """API representation of a customizable metric definition."""

    uuid = types.uuid
    board_uuid = types.uuid
    name = wsme.wsattr(wtypes.text)
    unit = wsme.wsattr(wtypes.text)
    data_type = wsme.wsattr(wtypes.text, default='float')
    interval = wsme.wsattr(int)
    enabled = types.boolean
    extra = types.jsontype
    # SSN/SOSA (https://www.w3.org/TR/vocab-ssn/) alignment: optional link
    # of this metric's observed property to a formal ssn:Property /
    # sosa:ObservableProperty URI, and its ssn-system:Capability
    # characteristics (accuracy, precision, resolution, measurement range,
    # response time, frequency, ...) as free-form JSON. See the `ssn`
    # custom action below for a JSON-LD projection of these.
    observed_property_uri = wsme.wsattr(wtypes.text)
    capability = types.jsontype

    links = wsme.wsattr([link.Link], readonly=True)

    def __init__(self, **kwargs):
        self.fields = []
        fields = list(objects.MetricDefinition.fields)
        for k in fields:
            if not hasattr(self, k):
                continue
            self.fields.append(k)
            setattr(self, k, kwargs.get(k, wtypes.Unset))

    @staticmethod
    def _convert_with_links(metric_definition, url, fields=None):
        md_uuid = metric_definition.uuid
        if fields is not None:
            metric_definition.unset_fields_except(fields)

        metric_definition.links = [
            link.Link.make_link('self', url, 'metric-definitions', md_uuid),
            link.Link.make_link('bookmark', url, 'metric-definitions',
                                md_uuid, bookmark=True)]
        return metric_definition

    @classmethod
    def convert_with_links(cls, rpc_metric_definition, fields=None):
        metric_definition = MetricDefinition(
            **rpc_metric_definition.as_dict())
        if fields is not None:
            api_utils.check_for_invalid_fields(
                fields, metric_definition.as_dict())
        return cls._convert_with_links(metric_definition,
                                       pecan.request.public_url,
                                       fields=fields)


class MetricDefinitionCollection(collection.Collection):
    metric_definitions = [MetricDefinition]

    def __init__(self, **kwargs):
        self._type = 'metric_definitions'

    @staticmethod
    def convert_with_links(metric_definitions, limit, url=None, fields=None,
                           **kwargs):
        coll = MetricDefinitionCollection()
        coll.metric_definitions = [
            MetricDefinition.convert_with_links(n, fields=fields)
            for n in metric_definitions]
        coll.next = coll.get_next(limit, url=url, **kwargs)
        return coll


class BoardMetricDefinitionsController(rest.RestController):
    """Nested under /v1/boards/{board_ident}/metric-definitions."""

    _custom_actions = {
        'ssn': ['GET'],
    }

    def __init__(self, board_ident):
        self.board_ident = board_ident

    def _get_collection(self, board_uuid, marker=None, limit=None,
                        sort_key='id', sort_dir='asc', fields=None):
        limit = api_utils.validate_limit(limit)
        sort_dir = api_utils.validate_sort_dir(sort_dir)

        marker_obj = None
        if marker:
            marker_obj = objects.MetricDefinition.get_by_uuid(
                pecan.request.context, marker)

        filters = {'board_uuid': board_uuid}
        metric_definitions = objects.MetricDefinition.list(
            pecan.request.context, limit, marker_obj,
            sort_key=sort_key, sort_dir=sort_dir, filters=filters)

        parameters = {'sort_key': sort_key, 'sort_dir': sort_dir}
        return MetricDefinitionCollection.convert_with_links(
            metric_definitions, limit, fields=fields, **parameters)

    @expose.expose(MetricDefinitionCollection, types.uuid, int, wtypes.text,
                   wtypes.text, types.listtype)
    def get_all(self, marker=None, limit=None, sort_key='id',
                sort_dir='asc', fields=None):
        """List the metric definitions declared on this board."""
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric_definition:get', cdict, cdict)

        if fields is None:
            fields = _DEFAULT_METRIC_DEFINITION_FIELDS
        return self._get_collection(rpc_board.uuid, marker, limit,
                                    sort_key, sort_dir, fields=fields)

    @expose.expose(MetricDefinition, types.uuid_or_name, types.listtype)
    def get_one(self, metric_definition_ident, fields=None):
        """Retrieve a single metric definition."""
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric_definition:get_one', cdict, cdict)

        rpc_md = self._get_by_ident(rpc_board.uuid, metric_definition_ident)
        return MetricDefinition.convert_with_links(rpc_md, fields=fields)

    def _get_by_ident(self, board_uuid, ident):
        try:
            md = objects.MetricDefinition.get(pecan.request.context, ident)
        except exception.InvalidIdentity:
            md = objects.MetricDefinition.get_by_name(
                pecan.request.context, board_uuid, ident)
        if md.board_uuid != board_uuid:
            raise exception.MetricDefinitionNotFound(
                metric_definition=ident)
        return md

    @expose.expose(MetricDefinition, body=MetricDefinition,
                   status_code=201)
    def post(self, metric_definition):
        """Declare a new customizable metric on this board.

        Body example::

            {
                "name": "cpu_temperature",
                "unit": "celsius",
                "data_type": "float",
                "interval": 30
            }
        """
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric_definition:create', cdict, cdict)

        md_dict = metric_definition.as_dict()
        if not md_dict.get('name'):
            raise wsme.exc.ClientSideError("'name' is required.")
        md_dict['board_uuid'] = rpc_board.uuid

        new_md = objects.MetricDefinition(pecan.request.context, **md_dict)
        new_md.create()
        return MetricDefinition.convert_with_links(new_md)

    @expose.expose(MetricDefinition, types.uuid_or_name,
                   body=MetricDefinition, status_code=200)
    def patch(self, metric_definition_ident, metric_definition):
        """Update a metric definition (e.g. change interval or disable it)."""
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric_definition:update', cdict, cdict)

        rpc_md = self._get_by_ident(rpc_board.uuid, metric_definition_ident)
        updates = metric_definition.as_dict()
        for key, val in updates.items():
            setattr(rpc_md, key, val)
        rpc_md.save()
        return MetricDefinition.convert_with_links(rpc_md)

    @expose.expose(None, types.uuid_or_name, status_code=204)
    def delete(self, metric_definition_ident):
        """Delete a metric definition (and all of its samples)."""
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric_definition:delete', cdict, cdict)

        rpc_md = self._get_by_ident(rpc_board.uuid, metric_definition_ident)
        rpc_md.destroy()

    @pecan.expose('json')
    def ssn(self, metric_definition_ident):
        """Return this metric definition as SSN/SOSA JSON-LD.

        Maps our fields onto the W3C Semantic Sensor Network vocabulary
        (https://www.w3.org/TR/vocab-ssn/): the metric itself becomes a
        sosa:ObservableProperty (an ssn:Property), and any recorded
        `capability` characteristics (accuracy, precision, resolution,
        measurement range, response time, frequency, ...) become an
        ssn-system:MeasurementCapability with ssn-system:hasSystemProperty
        entries.

        GET /v1/boards/{board_ident}/metric-definitions/ssn/{ident}
        """
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric_definition:get_one', cdict, cdict)

        rpc_md = self._get_by_ident(rpc_board.uuid, metric_definition_ident)

        self_url = "%s/v1/boards/%s/metric-definitions/%s" % (
            pecan.request.public_url.rstrip('/'), rpc_board.uuid, rpc_md.uuid)

        doc = {
            "@context": {
                "sosa": "http://www.w3.org/ns/sosa/",
                "ssn": "http://www.w3.org/ns/ssn/",
                "ssn-system": "http://www.w3.org/ns/ssn/systems/",
                "qudt-unit": "http://qudt.org/vocab/unit/",
            },
            "@id": self_url,
            "@type": "sosa:ObservableProperty",
            "label": rpc_md.name,
            "sosa:isObservedBy": {
                "@id": "%s/v1/boards/%s" % (
                    pecan.request.public_url.rstrip('/'), rpc_board.uuid),
                "@type": "sosa:Sensor",
            },
        }
        if rpc_md.observed_property_uri:
            doc["sameAs"] = rpc_md.observed_property_uri
        if rpc_md.unit:
            doc["unit"] = rpc_md.unit

        cap = rpc_md.capability or {}
        if cap:
            system_properties = []
            # Each key in `capability` becomes an ssn-system:<Type>
            # characteristic, e.g. "accuracy" -> ssn-system:Accuracy.
            for key, val in cap.items():
                prop_type = "ssn-system:" + "".join(
                    part.capitalize() for part in key.split('_'))
                entry = {"@type": prop_type}
                if isinstance(val, dict):
                    entry.update(val)
                else:
                    entry["value"] = val
                system_properties.append(entry)

            doc["ssn-system:hasSystemCapability"] = {
                "@type": "ssn-system:MeasurementCapability",
                "ssn-system:hasSystemProperty": system_properties,
            }
            if 'frequency' in cap:
                doc["ssn-system:hasSystemCapability"][
                    "ssn-system:inCondition"] = {
                    "@type": "ssn-system:Frequency",
                    "value": cap['frequency'],
                }

        return doc


# ---------------------------------------------------------------------
# Metrics (samples)
# ---------------------------------------------------------------------

class Metric(base.APIBase):
    """API representation of a single metric sample."""

    metric_definition_uuid = types.uuid
    value = wsme.wsattr(wtypes.text, mandatory=True)
    timestamp = wsme.wsattr(datetime.datetime)

    def __init__(self, **kwargs):
        self.fields = []
        fields = list(objects.Metric.fields)
        for k in fields:
            if not hasattr(self, k):
                continue
            self.fields.append(k)
            setattr(self, k, kwargs.get(k, wtypes.Unset))


class MetricCollection(collection.Collection):
    metrics = [Metric]

    def __init__(self, **kwargs):
        self._type = 'metrics'

    @staticmethod
    def convert(metrics, fields=None):
        coll = MetricCollection()
        result = []
        for m in metrics:
            item = Metric(**m.as_dict())
            if fields is not None:
                item.unset_fields_except(fields)
            result.append(item)
        coll.metrics = result
        # NOTE: cursor-based pagination is intentionally not implemented
        # for raw samples (Metric has no uuid to use as a marker); use
        # start_time/end_time/limit to page through large series instead.
        coll.next = wtypes.Unset
        return coll


class BoardMetricsController(rest.RestController):
    """Nested under /v1/boards/{board_ident}/metrics."""

    _custom_actions = {
        'latest': ['GET'],
    }

    def __init__(self, board_ident):
        self.board_ident = board_ident

    def _resolve_metric_definition(self, rpc_board, metric_definition_ident):
        try:
            md = objects.MetricDefinition.get(
                pecan.request.context, metric_definition_ident)
        except exception.InvalidIdentity:
            md = objects.MetricDefinition.get_by_name(
                pecan.request.context, rpc_board.uuid,
                metric_definition_ident)
        if md.board_uuid != rpc_board.uuid:
            raise exception.MetricDefinitionNotFound(
                metric_definition=metric_definition_ident)
        return md

    @expose.expose(Metric, body=Metric, status_code=201)
    def post(self, metric):
        """Ingest a single metric sample.

        Body example::

            {
                "metric_definition_uuid": "<uuid-of-the-metric-definition>",
                "value": "42.7",
                "timestamp": "2026-07-28T10:00:00"
            }

        ``timestamp`` is optional; if omitted, the server records "now".
        """
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric:create', cdict, cdict)

        m_dict = metric.as_dict()
        md_ident = m_dict.pop('metric_definition_uuid')
        rpc_md = self._resolve_metric_definition(rpc_board, md_ident)
        if not rpc_md.enabled:
            raise wsme.exc.ClientSideError(
                "Metric definition %s is disabled." % rpc_md.uuid)
        m_dict['metric_definition_uuid'] = rpc_md.uuid

        new_metric = objects.Metric(pecan.request.context, **m_dict)
        new_metric.create()
        return Metric(**new_metric.as_dict())

    @expose.expose(MetricCollection, wtypes.text, datetime.datetime,
                   datetime.datetime, int, wtypes.text, types.listtype)
    def get_all(self, metric_definition=None, start_time=None, end_time=None,
                limit=None, sort_dir='desc', fields=None):
        """Query time-series samples for this board.

        :param metric_definition: uuid or name of the metric definition to
            filter by (recommended -- otherwise samples of every metric
            definition on the board are returned).
        :param start_time: ISO8601 lower time bound (inclusive).
        :param end_time: ISO8601 upper time bound (inclusive).
        :param limit: maximum number of samples to return.
        :param sort_dir: "asc" or "desc" by timestamp. Default: desc
            (most recent first).
        """
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric:get', cdict, cdict)

        limit = api_utils.validate_limit(limit)
        sort_dir = api_utils.validate_sort_dir(sort_dir)

        filters = {'start_time': start_time, 'end_time': end_time}
        if metric_definition:
            rpc_md = self._resolve_metric_definition(
                rpc_board, metric_definition)
            filters['metric_definition_uuid'] = rpc_md.uuid
        else:
            # NOTE: without a metric_definition filter we still must scope
            # results to this board -- restrict client-side to the board's
            # own metric definitions.
            board_mds = objects.MetricDefinition.list(
                pecan.request.context,
                filters={'board_uuid': rpc_board.uuid})
            board_md_uuids = {md.uuid for md in board_mds}

        metrics = objects.Metric.list(pecan.request.context, limit=limit,
                                      sort_key='timestamp', sort_dir=sort_dir,
                                      filters=filters)
        if not metric_definition:
            metrics = [m for m in metrics
                      if m.metric_definition_uuid in board_md_uuids]

        if fields is None:
            fields = _DEFAULT_METRIC_FIELDS
        return MetricCollection.convert(metrics, fields=fields)

    @expose.expose(MetricCollection, wtypes.text)
    def latest(self, metric_definition=None):
        """Return only the most recent sample per metric definition."""
        rpc_board = api_utils.get_rpc_board(self.board_ident)
        cdict = pecan.request.context.to_policy_values()
        cdict['owner'] = rpc_board.owner
        policy.authorize('iot:metric:get', cdict, cdict)

        board_mds = objects.MetricDefinition.list(
            pecan.request.context, filters={'board_uuid': rpc_board.uuid})
        if metric_definition:
            rpc_md = self._resolve_metric_definition(
                rpc_board, metric_definition)
            board_mds = [md for md in board_mds if md.uuid == rpc_md.uuid]

        latest_samples = []
        for md in board_mds:
            samples = objects.Metric.list(
                pecan.request.context, limit=1, sort_key='timestamp',
                sort_dir='desc',
                filters={'metric_definition_uuid': md.uuid})
            if samples:
                latest_samples.append(samples[0])

        return MetricCollection.convert(latest_samples,
                                        fields=_DEFAULT_METRIC_FIELDS)


# ---------------------------------------------------------------------
# Cross-board metric definition lookup
# ---------------------------------------------------------------------

class MetricDefinitionsIndexController(rest.RestController):
    """Top-level, cross-board index over metric definitions.

    Mounted at /v1/metric-definitions. Answers questions like "which
    boards have declared a cpu_temperature metric?" without needing to
    already know which board(s) to look under -- the nested
    /v1/boards/{board_ident}/metric-definitions endpoints only let you
    search *within* one board you already know.
    """

    _custom_actions = {
        'boards': ['GET'],
    }

    @staticmethod
    def _scope_to_caller(context, metric_definitions):
        """Restrict results to boards the caller owns, unless admin."""
        cdict = context.to_policy_values()
        if policy.check('is_admin', cdict, cdict):
            return metric_definitions
        owned_board_uuids = {
            b.uuid for b in objects.Board.list(
                context, filters={'project_id': context.project_id})
        }
        return [md for md in metric_definitions
                if md.board_uuid in owned_board_uuids]

    @expose.expose(MetricDefinitionCollection, wtypes.text, types.listtype)
    def get_all(self, name=None, fields=None):
        """List metric definitions across ALL boards.

        :param name: filter to metric definitions with this exact name
            (e.g. "cpu_temperature"). Strongly recommended -- without it
            you get every metric definition on every board you can see.
        :param fields: optional list of fields to return.
        """
        context = pecan.request.context
        cdict = context.to_policy_values()
        policy.authorize('iot:metric_definition:get', cdict, cdict)

        filters = {}
        if name:
            filters['name'] = name
        mds = objects.MetricDefinition.list(context, filters=filters)
        mds = self._scope_to_caller(context, mds)

        if fields is None:
            fields = _DEFAULT_METRIC_DEFINITION_FIELDS
        return MetricDefinitionCollection.convert_with_links(
            mds, len(mds), fields=fields)

    @pecan.expose('json')
    def boards(self, name=None):
        """Return every board that has declared a metric with this name.

        GET /v1/metric-definitions/boards?name=cpu_temperature

        This is the direct answer to "give me all boards implementing
        metric X" -- it returns board summaries (uuid, name, status,
        type, fleet, project, connectivity), not just their uuids.
        """
        if not name:
            pecan.abort(400, "The 'name' query parameter is required.")

        context = pecan.request.context
        cdict = context.to_policy_values()
        policy.authorize('iot:metric_definition:get', cdict, cdict)

        mds = objects.MetricDefinition.list(context, filters={'name': name})
        mds = self._scope_to_caller(context, mds)
        board_uuids = sorted({md.board_uuid for md in mds})

        _BOARD_SUMMARY_FIELDS = ('uuid', 'name', 'code', 'status', 'type',
                                 'fleet', 'project', 'connectivity')
        boards = []
        for b_uuid in board_uuids:
            rpc_board = objects.Board.get_by_uuid(context, b_uuid)
            boards.append({f: getattr(rpc_board, f)
                           for f in _BOARD_SUMMARY_FIELDS})

        return {"boards": boards, "metric_name": name}



