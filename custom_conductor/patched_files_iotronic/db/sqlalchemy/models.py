# -*- encoding: utf-8 -*-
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

"""
SQLAlchemy models for iot data.
"""
from iotronic.common import paths
import json

from oslo_config import cfg
from oslo_db.sqlalchemy import models
from oslo_utils import timeutils
from sqlalchemy import Boolean
from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy import ForeignKey, Integer
from sqlalchemy import schema
from sqlalchemy import String
from sqlalchemy.types import TypeDecorator, TEXT
import six.moves.urllib.parse as urlparse


sql_opts = [
    cfg.StrOpt('mysql_engine',
               default='InnoDB',
               help='MySQL engine to use.')
]

_DEFAULT_SQL_CONNECTION = 'sqlite:///' + \
                          paths.state_path_def('iotronic.sqlite')

cfg.CONF.register_opts(sql_opts, 'database')


def table_args():
    engine_name = urlparse.urlparse(cfg.CONF.database.connection).scheme
    if engine_name == 'mysql':
        return {'mysql_engine': cfg.CONF.database.mysql_engine,
                'mysql_charset': "utf8"}
    return None


class JsonEncodedType(TypeDecorator):
    """Abstract base type serialized as json-encoded string in db."""
    type = None
    impl = TEXT

    def process_bind_param(self, value, dialect):
        if value is None:
            # Save default value according to current type to keep the
            # interface the consistent.
            value = self.type()
        elif not isinstance(value, self.type):
            raise TypeError("%s supposes to store %s objects, but %s given"
                            % (self.__class__.__name__,
                               self.type.__name__,
                               type(value).__name__))
        serialized_value = json.dumps(value)
        return serialized_value

    def process_result_value(self, value, dialect):
        if value is not None:
            value = json.loads(value)
        return value


class JSONEncodedDict(JsonEncodedType):
    """Represents dict serialized as json-encoded string in db."""
    type = dict


class JSONEncodedList(JsonEncodedType):
    """Represents list serialized as json-encoded string in db."""
    type = list


class IotronicBase(models.TimestampMixin,
                   models.ModelBase):
    metadata = None

    def as_dict(self):
        d = {}
        for c in self.__table__.columns:
            d[c.name] = self[c.name]
        return d

    def save(self, session=None):
        import iotronic.db.sqlalchemy.api as db_api

        if session is None:
            session = db_api.get_session()

        super(IotronicBase, self).save(session)


Base = declarative_base(cls=IotronicBase)


class Conductor(Base):
    """Represents a conductor service entry."""

    __tablename__ = 'conductors'
    __table_args__ = (
        schema.UniqueConstraint('hostname', name='uniq_conductors0hostname'),
        table_args()
    )
    id = Column(Integer, primary_key=True)
    hostname = Column(String(255), nullable=False)
    online = Column(Boolean, default=True)


class WampAgent(Base):
    """Represents a wampagent service entry."""

    __tablename__ = 'wampagents'
    __table_args__ = (
        schema.UniqueConstraint('hostname', name='uniq_wampagentss0hostname'),
        table_args()
    )
    id = Column(Integer, primary_key=True)
    hostname = Column(String(255), nullable=False)
    wsurl = Column(String(255), nullable=False)
    online = Column(Boolean, default=True)
    ragent = Column(Boolean, default=False)


class Board(Base):
    """Represents a Board."""

    __tablename__ = 'boards'

    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_boards0uuid'),
        schema.UniqueConstraint('code', name='uniq_boards0code'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    code = Column(String(36))
    status = Column(String(15), nullable=True)
    name = Column(String(255), nullable=True)
    type = Column(String(255))
    agent = Column(String(255), nullable=True)
    owner = Column(String(36))
    project = Column(String(36))
    fleet = Column(String(36), ForeignKey('fleets.uuid'), nullable=True)
    lr_version = Column(String(20), nullable=True)
    connectivity = Column(JSONEncodedDict)
    mobile = Column(Boolean, default=False)
    config = Column(JSONEncodedDict)
    extra = Column(JSONEncodedDict)


class Location(Base):
    """Represents a location of a board."""

    __tablename__ = 'locations'
    __table_args__ = (
        table_args())
    id = Column(Integer, primary_key=True)
    longitude = Column(String(18), nullable=True)
    latitude = Column(String(18), nullable=True)
    altitude = Column(String(18), nullable=True)
    board_id = Column(Integer, ForeignKey('boards.id', ondelete="CASCADE"))


class SessionWP(Base):
    """Represents a session of a board."""

    __tablename__ = 'sessions'
    __table_args__ = (
        schema.UniqueConstraint(
            'session_id', 'board_uuid',
            name='uniq_board_session_id0session_id'),
        table_args())
    id = Column(Integer, primary_key=True)
    valid = Column(Boolean, default=True)
    session_id = Column(String(20))
    board_uuid = Column(String(36))
    board_id = Column(Integer, ForeignKey('boards.id', ondelete="CASCADE"))


class Plugin(Base):
    """Represents a plugin."""

    __tablename__ = 'plugins'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_plugins0uuid'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    name = Column(String(36))
    owner = Column(String(36))
    public = Column(Boolean, default=False)
    code = Column(TEXT)
    callable = Column(Boolean)
    parameters = Column(JSONEncodedDict)
    extra = Column(JSONEncodedDict)


class InjectionPlugin(Base):
    """Represents an plugin injection on board."""

    __tablename__ = 'injection_plugins'
    __table_args__ = (
        table_args())
    id = Column(Integer, primary_key=True)
    board_uuid = Column(String(36), ForeignKey('boards.uuid', ondelete="CASCADE"))
    plugin_uuid = Column(String(36), ForeignKey('plugins.uuid'))
    onboot = Column(Boolean, default=False)
    status = Column(String(15))


class Service(Base):
    """Represents a service."""

    __tablename__ = 'services'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_services0uuid'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    name = Column(String(36))
    project = Column(String(36))
    port = Column(Integer)
    protocol = Column(String(3))
    extra = Column(JSONEncodedDict)


class ExposedService(Base):
    """Represents an exposed service on board."""

    __tablename__ = 'exposed_services'
    __table_args__ = (
        table_args())
    id = Column(Integer, primary_key=True)
    board_uuid = Column(String(36), ForeignKey('boards.uuid', ondelete="CASCADE"))
    service_uuid = Column(String(36), ForeignKey('services.uuid'))
    public_port = Column(Integer)


class Port(Base):
    """Represents a port on board."""

    __tablename__ = 'ports_on_boards'
    #    __table_args__ = (
    #        schema.UniqueConstraint('port_uuid', name='uniq_ports0uuid'),
    #        table_args()
    #    )
    id = Column(Integer, primary_key=True)
    board_uuid = Column(String(40), ForeignKey('boards.uuid', ondelete="CASCADE"))
    uuid = Column(String(40))
    VIF_name = Column(String(30))
    #    project = Column(String(36))
    MAC_add = Column(String(32))
    ip = Column(String(36))
    #    status = Column(String(36))
    network = Column(String(36))


#    security_groups = Column(String(40))

class Fleet(Base):
    """Represents a fleet."""

    __tablename__ = 'fleets'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_fleets0uuid'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    name = Column(String(36))
    project = Column(String(36))
    description = Column(String(300))
    extra = Column(JSONEncodedDict)


class Webservice(Base):
    """Represents a webservices."""

    __tablename__ = 'webservices'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_webservices0uuid'),
        schema.UniqueConstraint('board_uuid', 'port', 'name',
                                name='uniq_webservices_on_board'),
        schema.UniqueConstraint('port', 'board_uuid',
                                name='uniq_webservices_port_and_board'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    port = Column(Integer)
    name = Column(String(45))
    board_uuid = Column(String(36), ForeignKey('boards.uuid', ondelete="CASCADE"), nullable=True)
    secure = Column(Boolean, default=True)
    extra = Column(JSONEncodedDict)


class EnabledWebservice(Base):
    """The boards in which webservices are enabled."""

    __tablename__ = 'enabled_webservices'
    id = Column(Integer, primary_key=True)
    board_uuid = Column(String(36), ForeignKey('boards.uuid', ondelete="CASCADE"), nullable=True)
    http_port = Column(Integer)
    https_port = Column(Integer)
    dns = Column(String(100))
    zone = Column(String(100))
    extra = Column(JSONEncodedDict)


class MetricDefinition(Base):
    """A user-defined, customizable metric that can be collected on a board.

    This is what makes monitoring "customizable": nothing about the metric
    (its name, unit, data type or collection interval) is hard-coded server
    side -- the client declares it via the API, and samples pushed
    afterwards are validated against it.
    """

    __tablename__ = 'metric_definitions'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_metric_definitions0uuid'),
        schema.UniqueConstraint('board_uuid', 'name',
                                name='uniq_metric_definitions_on_board'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    board_uuid = Column(String(36),
                        ForeignKey('boards.uuid', ondelete="CASCADE"),
                        nullable=False)
    name = Column(String(100), nullable=False)
    unit = Column(String(45), nullable=True)
    data_type = Column(String(20), default='float')  # float|int|string|bool
    interval = Column(Integer, default=60)  # suggested seconds between samples
    enabled = Column(Boolean, default=True)
    extra = Column(JSONEncodedDict)
    # --- SSN/SOSA (https://www.w3.org/TR/vocab-ssn/) alignment ---
    # `name`/`unit` above double as the observed property's human label and
    # unit of measure. This field optionally links that property to a
    # formal ssn:Property / sosa:ObservableProperty URI (e.g. a QUDT or
    # SOSA term) so the metric can be related to standard vocabularies.
    observed_property_uri = Column(String(255), nullable=True)
    # ssn-system:Capability characteristics for this metric's measurement
    # process, stored as JSON, e.g.:
    # {"accuracy": {"value": 0.5, "unit": "celsius"},
    #  "precision": {"value": 0.1, "unit": "celsius"},
    #  "resolution": {"value": 0.1, "unit": "celsius"},
    #  "measurement_range": {"min": -40, "max": 125, "unit": "celsius"},
    #  "response_time": {"value": 2, "unit": "s"},
    #  "frequency": {"value": 1, "unit": "Hz"}}
    capability = Column(JSONEncodedDict)


class Metric(Base):
    """A single time-series sample for a MetricDefinition."""

    __tablename__ = 'metrics'
    __table_args__ = (
        schema.Index('idx_metrics_definition_timestamp',
                     'metric_definition_uuid', 'timestamp'),
        table_args())
    id = Column(Integer, primary_key=True)
    metric_definition_uuid = Column(
        String(36),
        ForeignKey('metric_definitions.uuid', ondelete="CASCADE"),
        nullable=False)
    value = Column(String(255), nullable=False)
    timestamp = Column(DateTime, default=lambda: timeutils.utcnow())


class Request(Base):
    """Represents a request."""

    __tablename__ = 'requests'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_requests0uuid'),

        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    main_request_uuid = Column(String(36),
                               ForeignKey('requests.uuid'),
                               nullable=True)
    destination_uuid = Column(String(36))
    pending_requests = Column(Integer, default=0)
    project = Column(String(36))
    status = Column(String(10))
    type = Column(Integer)
    action = Column(String(20))


class Result(Base):
    """Represents a result."""

    __tablename__ = 'results'
    __table_args__ = (
        schema.UniqueConstraint('board_uuid', 'request_uuid',
                                name='uniq_request_on_board'),
        table_args())
    id = Column(Integer, primary_key=True)
    board_uuid = Column(String(36))
    request_uuid = Column(String(36))
    result = Column(String(10))
    message = Column(TEXT)


class ScheduledAction(Base):
    """A board action scheduled to run once or on a repeating interval.

    Complements the existing synchronous "run this action now" endpoint
    (POST /v1/boards/{id}/action) with deferred/recurring execution,
    handled by a background loop in the conductor process.
    """

    __tablename__ = 'scheduled_actions'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_scheduled_actions0uuid'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    board_uuid = Column(String(36),
                        ForeignKey('boards.uuid', ondelete="CASCADE"),
                        nullable=False)
    # If plugin_uuid is set, `action` must be one of objects.plugin.ACTIONS
    # (e.g. "PluginCall" to run your injected script) and it is dispatched
    # via action_plugin(). If plugin_uuid is NULL, `action` must be one of
    # objects.board.ACTIONS (e.g. "DeviceReboot") and it is dispatched via
    # action_board() -- same as before.
    plugin_uuid = Column(String(36),
                         ForeignKey('plugins.uuid', ondelete="CASCADE"),
                         nullable=True)
    action = Column(String(45), nullable=False)  # e.g. "DeviceReboot"
    parameters = Column(JSONEncodedDict)
    # 'once': fires a single time at `run_at`.
    # 'interval': fires every `interval_seconds`, starting `interval_seconds`
    # from creation/update time.
    schedule_type = Column(String(20), nullable=False)
    run_at = Column(DateTime, nullable=True)
    interval_seconds = Column(Integer, nullable=True)
    enabled = Column(Boolean, default=True)
    next_run_at = Column(DateTime, nullable=True)
    last_run_at = Column(DateTime, nullable=True)
    last_status = Column(String(10), nullable=True)  # 'success' | 'failed'
    last_error = Column(TEXT, nullable=True)



class Webhook(Base):
    """An outbound HTTP notification subscription.

    When a board changes status and the new status maps to `event`
    (e.g. 'board.offline'), the conductor POSTs a small JSON document to
    `target_url`. `board_uuid` scopes the subscription to a single board;
    NULL means "any board" (admin only).
    """

    __tablename__ = 'webhooks'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_webhooks0uuid'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    owner = Column(String(36), nullable=False)
    event = Column(String(45), nullable=False)
    board_uuid = Column(String(36),
                        ForeignKey('boards.uuid', ondelete="CASCADE"),
                        nullable=True)
    target_url = Column(String(2048), nullable=False)
    # Optional shared secret: when set, every delivery carries an
    # X-IoTronic-Signature HMAC-SHA256 header. Never returned by the API.
    secret = Column(String(255), nullable=True)
    enabled = Column(Boolean, default=True)
    last_delivery_at = Column(DateTime, nullable=True)
    last_status = Column(String(10), nullable=True)  # 'success' | 'failed'
    last_status_code = Column(Integer, nullable=True)
    last_error = Column(TEXT, nullable=True)
    consecutive_failures = Column(Integer, default=0)


# ---------------------------------------------------------------------
# Automated actions (docs/Automated_Actions.md)
# ---------------------------------------------------------------------

class AutomationRule(Base):
    """A rule: watch boards, fire on a condition, run actions.

    `source`, `trigger`, `actions` and `on_clear` hold the JSON documented
    in iotronic.conductor.automation.engine; they are validated there
    before they are stored. A rule belongs to a project: every board it
    names must be in that project.
    """

    __tablename__ = 'automation_rules'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_automation_rules0uuid'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    name = Column(String(255), nullable=False)
    description = Column(TEXT, nullable=True)
    project_id = Column(String(36), nullable=False)
    owner = Column(String(36), nullable=False)
    source = Column(JSONEncodedDict)
    trigger_spec = Column(JSONEncodedDict)   # API field 'trigger'
    actions = Column(JSONEncodedList)
    on_clear = Column(JSONEncodedList)
    mode = Column(String(10), nullable=False)        # 'auto' | 'confirm'
    cooldown_seconds = Column(Integer, nullable=False)
    approval_timeout = Column(Integer, nullable=False)
    max_targets = Column(Integer, nullable=False)
    priority = Column(Integer, default=0)
    enabled = Column(Boolean, default=True)


class AutomationState(Base):
    """Trigger state of one rule on one watched board, so a conductor
    restart neither forgets a pending wait nor fires twice."""

    __tablename__ = 'automation_states'
    __table_args__ = (
        schema.UniqueConstraint('rule_uuid', 'board_uuid',
                                name='uniq_automation_states0rule0board'),
        table_args())
    id = Column(Integer, primary_key=True)
    rule_uuid = Column(String(36),
                       ForeignKey('automation_rules.uuid',
                                  ondelete="CASCADE"),
                       nullable=False)
    board_uuid = Column(String(36),
                        ForeignKey('boards.uuid', ondelete="CASCADE"),
                        nullable=False)
    state = Column(String(12), nullable=False)
    since = Column(DateTime, nullable=True)
    last_value = Column(String(255), nullable=True)
    last_seen = Column(DateTime, nullable=True)
    last_fired_at = Column(DateTime, nullable=True)
    fire_run_uuid = Column(String(36), nullable=True)


class AutomationRun(Base):
    """One firing (kind 'fire') or one undo (kind 'clear') of a rule."""

    __tablename__ = 'automation_runs'
    __table_args__ = (
        schema.UniqueConstraint('uuid', name='uniq_automation_runs0uuid'),
        schema.Index('idx_automation_runs_status', 'status'),
        schema.Index('idx_automation_runs_rule', 'rule_uuid', 'id'),
        table_args())
    id = Column(Integer, primary_key=True)
    uuid = Column(String(36))
    rule_uuid = Column(String(36),
                       ForeignKey('automation_rules.uuid',
                                  ondelete="CASCADE"),
                       nullable=False)
    # No foreign key: the history of a run outlives a deleted board.
    source_board_uuid = Column(String(36), nullable=False)
    kind = Column(String(8), nullable=False)          # 'fire' | 'clear'
    status = Column(String(20), nullable=False)
    trigger_snapshot = Column(JSONEncodedDict)
    fire_run_uuid = Column(String(36), nullable=True)  # for kind 'clear'
    expires_at = Column(DateTime, nullable=True)
    decided_by = Column(String(255), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    detail = Column(TEXT, nullable=True)


class AutomationRunResult(Base):
    """The outcome of one action on one target board within a run."""

    __tablename__ = 'automation_run_results'
    __table_args__ = (
        schema.Index('idx_automation_run_results_run', 'run_uuid'),
        table_args())
    id = Column(Integer, primary_key=True)
    run_uuid = Column(String(36),
                      ForeignKey('automation_runs.uuid', ondelete="CASCADE"),
                      nullable=False)
    action_index = Column(Integer, nullable=False)
    action_type = Column(String(20), nullable=False)
    target_board_uuid = Column(String(36), nullable=False)
    status = Column(String(10), nullable=False)       # 'ok' | 'failed'
    detail = Column(TEXT, nullable=True)
