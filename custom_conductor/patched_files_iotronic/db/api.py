# -*- encoding: utf-8 -*-
#
# Copyright 2013 Hewlett-Packard Development Company, L.P.
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.
"""
Base classes for storage engines
"""

import abc

from oslo_config import cfg
from oslo_db import api as db_api
import six

_BACKEND_MAPPING = {'sqlalchemy': 'iotronic.db.sqlalchemy.api'}
IMPL = db_api.DBAPI.from_config(cfg.CONF,
                                backend_mapping=_BACKEND_MAPPING,
                                lazy=True)


def get_instance():
    """Return a DB API instance."""
    return IMPL


@six.add_metaclass(abc.ABCMeta)
class Connection(object):
    """Base class for storage system connections."""

    @abc.abstractmethod
    def __init__(self):
        """Constructor."""

    @abc.abstractmethod
    def get_boardinfo_list(self, columns=None, filters=None, limit=None,
                           marker=None, sort_key=None, sort_dir=None):
        """Get specific columns for matching boards.

        Return a list of the specified columns for all boards that match the
        specified filters.

        :param columns: List of column names to return.
                        Defaults to 'id' column when columns == None.
        :param filters: Filters to apply. Defaults to None.

                        :associated: True | False
                        :reserved: True | False
                        :maintenance: True | False
                        :provision_state: provision state of board
                        :provisioned_before:
                            boards with provision_updated_at field before this
                            interval in seconds
        :param limit: Maximum number of boards to return.
        :param marker: the last item of the previous page; we return the next
                       result set.
        :param sort_key: Attribute by which results should be sorted.
        :param sort_dir: direction in which results should be sorted.
                         (asc, desc)
        :returns: A list of tuples of the specified columns.
        """

    @abc.abstractmethod
    def get_board_list(self, filters=None, limit=None, marker=None,
                       sort_key=None, sort_dir=None):
        """Return a list of boards.

        :param filters: Filters to apply. Defaults to None.

                        :associated: True | False
                        :reserved: True | False
                        :maintenance: True | False
                        :provision_state: provision state of board
                        :provisioned_before:
                            boards with provision_updated_at field before this
                            interval in seconds
        :param limit: Maximum number of boards to return.
        :param marker: the last item of the previous page; we return the next
                       result set.
        :param sort_key: Attribute by which results should be sorted.
        :param sort_dir: direction in which results should be sorted.
                         (asc, desc)
        """

    @abc.abstractmethod
    def create_board(self, values):
        """Create a new board.

        :param values: A dict containing several items used to identify
                       and track the board, and several dicts which are passed
                       into the Drivers when managing this board. For example:

                       ::

                        {
                         'uuid': uuidutils.generate_uuid(),
                         'instance_uuid': None,
                         'power_state': states.POWER_OFF,
                         'provision_state': states.AVAILABLE,
                         'properties': { ... },
                         'extra': { ... },
                        }
        :returns: A board.
        """

    @abc.abstractmethod
    def get_board_by_id(self, board_id):
        """Return a board.

        :param board_id: The id of a board.
        :returns: A board.
        """

    @abc.abstractmethod
    def get_board_by_uuid(self, board_uuid):
        """Return a board.

        :param board_uuid: The uuid of a board.
        :returns: A board.
        """

    @abc.abstractmethod
    def get_board_id_by_uuid(self, board_uuid):
        """Return a board id.

        :param board_uuid: The uuid of a board.
        # :returns: A board.id.
        """

    @abc.abstractmethod
    def get_board_by_name(self, board_name):
        """Return a board.

        :param board_name: The logical name of a board.
        :returns: A board.
        """

    @abc.abstractmethod
    def get_board_by_code(self, instance):
        """Return a board.

        :param instance: The instance code or uuid to search for.
        :returns: A board.
        """

    @abc.abstractmethod
    def destroy_board(self, board_id):
        """Destroy a board and all associated interfaces.

        :param board_id: The id or uuid of a board.
        """

    @abc.abstractmethod
    def update_board(self, board_id, values):
        """Update properties of a board.

        :param board_id: The id or uuid of a board.
        :param values: Dict of values to update.
        :returns: A board.
        :raises: BoardAssociated
        :raises: BoardNotFound
        """

    @abc.abstractmethod
    def get_conductor(self, hostname):
        """Retrieve a conductor's service record from the database.

        :param hostname: The hostname of the conductor service.
        :returns: A conductor.
        :raises: ConductorNotFound
        """

    @abc.abstractmethod
    def unregister_conductor(self, hostname):
        """Remove this conductor from the service registry immediately.

        :param hostname: The hostname of this conductor service.
        :raises: ConductorNotFound
        """

    @abc.abstractmethod
    def touch_conductor(self, hostname):
        """Mark a conductor as active by updating its 'updated_at' property.

        :param hostname: The hostname of this conductor service.
        :raises: ConductorNotFound
        """

    @abc.abstractmethod
    def create_session(self, values):
        """Create a new location.

        :param values: session_id.
        """

    @abc.abstractmethod
    def update_session(self, session_id, values):
        """Update properties of an session.

        :param session_id: The id of a session.
        :param values: Dict of values to update.
        :returns: A session.
        """

    @abc.abstractmethod
    def get_session_by_board_uuid(self, board_uuid, valid):
        """Return a Wamp session of a Board

        :param board_uuid: Filters to apply. Defaults to None.
        :param valid: is valid
        :returns: A session.
        """

    @abc.abstractmethod
    def get_session_by_id(self, session_id):
        """Return a Wamp session

        :param session_id: The id of a session.
         :returns: A session.
        """

    @abc.abstractmethod
    def create_location(self, values):
        """Create a new location.

        :param values: Dict of values.
        """

    @abc.abstractmethod
    def update_location(self, location_id, values):
        """Update properties of an location.

        :param location_id: The id of a location.
        :param values: Dict of values to update.
        :returns: A location.
        """

    @abc.abstractmethod
    def destroy_location(self, location_id):
        """Destroy an location.

        :param location_id: The id or MAC of a location.
        """

    @abc.abstractmethod
    def get_locations_by_board_id(self, board_id, limit=None, marker=None,
                                  sort_key=None, sort_dir=None):
        """List all the locations for a given board.

        :param board_id: The integer board ID.
        :param limit: Maximum number of locations to return.
        :param marker: the last item of the previous page; we return the next
                       result set.
        :param sort_key: Attribute by which results should be sorted
        :param sort_dir: direction in which results should be sorted
                         (asc, desc)
        :returns: A list of locations.
        """

    @abc.abstractmethod
    def get_valid_wpsessions_list(self, agent):
        """Return a list of wpsession."""

    @abc.abstractmethod
    def get_wampagent(self, hostname):
        """Retrieve a wampagent's service record from the database.

        :param hostname: The hostname of the wampagent service.
        :returns: A wampagent.
        :raises: WampAgentNotFound
        """

    @abc.abstractmethod
    def get_registration_wampagent(self):
        """Retrieve the registration wampagent record from the database.

        :returns: A wampagent.
        :raises: WampAgentNotFound
        """

    @abc.abstractmethod
    def unregister_wampagent(self, hostname):
        """Remove this wampagent from the service registry immediately.

        :param hostname: The hostname of this wampagent service.
        :raises: WampAgentNotFound
        """

    @abc.abstractmethod
    def touch_wampagent(self, hostname):
        """Mark a wampagent as active by updating its 'updated_at' property.

        :param hostname: The hostname of this wampagent service.
        :raises: WampAgentNotFound
        """

    @abc.abstractmethod
    def get_wampagent_list(self, filters=None, limit=None, marker=None,
                           sort_key=None, sort_dir=None):
        """Return a list of wampagents.

        :param filters: Filters to apply. Defaults to None.
        :param limit: Maximum number of wampagents to return.
        :param marker: the last item of the previous page; we return the next
                       result set.
        :param sort_key: Attribute by which results should be sorted.
        :param sort_dir: direction in which results should be sorted.
                         (asc, desc)
        """

    @abc.abstractmethod
    def get_plugin_by_id(self, plugin_id):
        """Return a plugin.

        :param plugin_id: The id of a plugin.
        :returns: A plugin.
        """

    @abc.abstractmethod
    def get_plugin_by_uuid(self, plugin_uuid):
        """Return a plugin.

        :param plugin_uuid: The uuid of a plugin.
        :returns: A plugin.
        """

    @abc.abstractmethod
    def get_plugin_by_name(self, plugin_name):
        """Return a plugin.

        :param plugin_name: The logical name of a plugin.
        :returns: A plugin.
        """

    @abc.abstractmethod
    def create_plugin(self, values):
        """Create a new plugin.

        :param values: A dict containing several items used to identify
                       and track the plugin
        :returns: A plugin.
        """

    @abc.abstractmethod
    def destroy_plugin(self, plugin_id):
        """Destroy a plugin and all associated interfaces.

        :param plugin_id: The id or uuid of a plugin.
        """

    @abc.abstractmethod
    def update_plugin(self, plugin_id, values):
        """Update properties of a plugin.

        :param plugin_id: The id or uuid of a plugin.
        :param values: Dict of values to update.
        :returns: A plugin.
        :raises: PluginAssociated
        :raises: PluginNotFound
        """

    @abc.abstractmethod
    def get_injection_plugin_by_board_uuid(self, board_uuid):
        """get an injection of a plugin using a board_uuid

        :param board_uuid: The id or uuid of a board.
        :returns: An injection_plugin.

        """

    @abc.abstractmethod
    def get_injection_plugin_by_uuids(self, board_uuid, plugin_uuid):
        """get an injection of a plugin using a board_uuid and plugin_uuid

        :param board_uuid: The id or uuid of a board.
        :param plugin_uuid: The id or uuid of a plugin.
        :returns: An injection_plugin.

        """

    @abc.abstractmethod
    def create_injection_plugin(self, values):
        """Create a new injection_plugin.

        :param values: A dict containing several items used to identify
                       and track the plugin
        :returns: An injection plugin.
        """

    @abc.abstractmethod
    def destroy_injection_plugin(self, injection_plugin_id):
        """Destroy an injection plugin and all associated interfaces.

        :param injection_plugin_id: The id or uuid of a plugin.
        """

    @abc.abstractmethod
    def update_injection_plugin(self, plugin_injection_id, values):
        """Update properties of a plugin.

        :param plugin_id: The id or uuid of a plugin.
        :param values: Dict of values to update.
        :returns: A plugin.
        :raises: PluginAssociated
        :raises: PluginNotFound
        """

    @abc.abstractmethod
    def get_injection_plugin_list(self, board_uuid):
        """Return a list of injection_plugins.

        :param board_uuid: The id or uuid of a plugin.
        :returns: A list of InjectionPlugins on the board.
        """

    @abc.abstractmethod
    def get_service_by_id(self, service_id):
        """Return a service.

        :param service_id: The id of a service.
        :returns: A service.
        """

    @abc.abstractmethod
    def get_service_by_uuid(self, service_uuid):
        """Return a service.

        :param service_uuid: The uuid of a service.
        :returns: A service.
        """

    @abc.abstractmethod
    def get_service_by_name(self, service_name):
        """Return a service.

        :param service_name: The logical name of a service.
        :returns: A service.
        """

    @abc.abstractmethod
    def create_service(self, values):
        """Create a new service.

        :param values: A dict containing several items used to identify
                       and track the service
        :returns: A service.
        """

    @abc.abstractmethod
    def destroy_service(self, service_id):
        """Destroy a service and all associated interfaces.

        :param service_id: The id or uuid of a service.
        """

    @abc.abstractmethod
    def update_service(self, service_id, values):
        """Update properties of a service.

        :param service_id: The id or uuid of a service.
        :param values: Dict of values to update.
        :returns: A service.
        :raises: ServiceAssociated
        :raises: ServiceNotFound
        """

    @abc.abstractmethod
    def get_exposed_services_by_board_uuid(self, board_uuid):
        """get an exposed of a service using a board_uuid

        :param board_uuid: The id or uuid of a board.
        :returns: An exposed_service.

        """

    @abc.abstractmethod
    def get_exposed_service_by_uuids(self, board_uuid, service_uuid):
        """get an exposed of a service using a board_uuid and service_uuid

        :param board_uuid: The id or uuid of a board.
        :param service_uuid: The id or uuid of a service.
        :returns: An exposed_service.

        """

    @abc.abstractmethod
    def create_exposed_service(self, values):
        """Create a new exposed_service.

        :param values: A dict containing several items used to identify
                       and track the service
        :returns: An exposed service.
        """

    @abc.abstractmethod
    def destroy_exposed_service(self, exposed_service_id):
        """Destroy an exposed service and all associated interfaces.

        :param exposed_service_id: The id or uuid of a service.
        """

    @abc.abstractmethod
    def update_exposed_service(self, service_exposed_id, values):
        """Update properties of a service.

        :param service_id: The id or uuid of a service.
        :param values: Dict of values to update.
        :returns: A service.
        :raises: ServiceAssociated
        :raises: ServiceNotFound
        """

    @abc.abstractmethod
    def get_exposed_service_list(self, board_uuid):
        """Return a list of exposed_services.

        :param board_uuid: The id or uuid of a service.
        :returns: A list of ExposedServices on the board.
        """

    @abc.abstractmethod
    def get_port_by_id(self, port_id):
        """Return a port using the id

        :param port_uuid: The id of a port.
        :returns: A port
        """

    @abc.abstractmethod
    def get_port_by_uuid(self, port_uuid):
        """Return a port using the uuid

        :param port_uuid: The uuid of a port.
        :returns: A port
        """

    @abc.abstractmethod
    def get_port_by_name(self, port_name):
        """Return a port using the name of the port

        :param port_name: The name of a port.
        :returns: A port
        """

    @abc.abstractmethod
    def get_ports_by_board_uuid(self, board_uuid):
        """Return a list of port on a board

        :param board_uuid: The uuid of a board.
        :returns: A list of ports on a board
        """

    @abc.abstractmethod
    def create_port(self, values):
        """Create a new port.

        :param values: A dict containing several items used to identify
                       and track the service
        :returns: A port.
        """

    @abc.abstractmethod
    def destroy_port(self, port_uuid):
        """Destroy a port.

        :param port_uuid: The uuid of a port.
        """

    @abc.abstractmethod
    def get_fleet_by_id(self, fleet_id):
        """Return a fleet.

        :param fleet_id: The id of a fleet.
        :returns: A fleet.
        """

    @abc.abstractmethod
    def get_fleet_by_uuid(self, fleet_uuid):
        """Return a fleet.

        :param fleet_uuid: The uuid of a fleet.
        :returns: A fleet.
        """

    @abc.abstractmethod
    def get_fleet_by_name(self, fleet_name):
        """Return a fleet.

        :param fleet_name: The logical name of a fleet.
        :returns: A fleet.
        """

    @abc.abstractmethod
    def create_fleet(self, values):
        """Create a new fleet.

        :param values: A dict containing several items used to identify
                       and track the fleet
        :returns: A fleet.
        """

    @abc.abstractmethod
    def destroy_fleet(self, fleet_id):
        """Destroy a fleet and all associated interfaces.

        :param fleet_id: The id or uuid of a fleet.
        """

    @abc.abstractmethod
    def update_fleet(self, fleet_id, values):
        """Update properties of a fleet.

        :param fleet_id: The id or uuid of a fleet.
        :param values: Dict of values to update.
        :returns: A fleet.
        :raises: FleetAssociated
        :raises: FleetNotFound
        """

    @abc.abstractmethod
    def get_webservice_by_id(self, webservice_id):
        """Return a webservice.

        :param webservice_id: The id of a webservice.
        :returns: A webservice.
        """

    @abc.abstractmethod
    def get_webservice_by_uuid(self, webservice_uuid):
        """Return a webservice.

        :param webservice_uuid: The uuid of a webservice.
        :returns: A webservice.
        """

    @abc.abstractmethod
    def get_webservice_by_name(self, webservice_name):
        """Return a webservice.

        :param webservice_name: The logical name of a webservice.
        :returns: A webservice.
        """

    @abc.abstractmethod
    def create_webservice(self, values):
        """Create a new webservice.

        :param values: A dict containing several items used to identify
                       and track the webservice
        :returns: A webservice.
        """

    @abc.abstractmethod
    def destroy_webservice(self, webservice_id):
        """Destroy a webservice and all associated interfaces.

        :param webservice_id: The id or uuid of a webservice.
        """

    @abc.abstractmethod
    def update_webservice(self, webservice_id, values):
        """Update properties of a webservice.

        :param webservice_id: The id or uuid of a webservice.
        :param values: Dict of values to update.
        :returns: A webservice.
        :raises: WebserviceAssociated
        :raises: WebserviceNotFound
        """

    @abc.abstractmethod
    def get_enabled_webservice_by_id(self, enabled_webservice_id):
        """Return a enabled_webservice.

        :param enabled_webservice_id: The id of a enabled_webservice.
        :returns: A enabled_webservice.
        """

    @abc.abstractmethod
    def get_enabled_webservice_by_board_uuid(self, board_uuid):
        """Return a enabled_webservice.

        :param board_uuid: The uuid of a board enabled_webservice.
        :returns: A enabled_webservice.
        """

    @abc.abstractmethod
    def create_enabled_webservice(self, values):
        """Create a new enabled_webservice.

        :param values: A dict containing several items used to identify
                       and track the enabled_webservice
        :returns: A enabled_webservice.
        """

    @abc.abstractmethod
    def destroy_enabled_webservice(self, enabled_webservice_id):
        """Destroy a enabled_webservice and all associated interfaces.

        :param enabled_webservice_id: The id or uuid of a enabled_webservice.
        """

    @abc.abstractmethod
    def get_metric_definition_by_id(self, metric_definition_id):
        """Return a metric definition.

        :param metric_definition_id: The id of a metric definition.
        :returns: A metric definition.
        """

    @abc.abstractmethod
    def get_metric_definition_by_uuid(self, metric_definition_uuid):
        """Return a metric definition.

        :param metric_definition_uuid: The uuid of a metric definition.
        :returns: A metric definition.
        """

    @abc.abstractmethod
    def get_metric_definition_by_name(self, board_uuid, name):
        """Return a metric definition by board + logical name.

        :param board_uuid: The uuid of the board it belongs to.
        :param name: The logical name of the metric definition.
        :returns: A metric definition.
        """

    @abc.abstractmethod
    def get_metric_definition_list(self, filters=None, limit=None,
                                   marker=None, sort_key=None, sort_dir=None):
        """Return a list of metric definitions.

        :param filters: dict of filters, supports 'board_uuid'.
        """

    @abc.abstractmethod
    def create_metric_definition(self, values):
        """Create a new metric definition.

        :param values: A dict containing several items used to identify
                       and track the metric definition.
        :returns: A metric definition.
        """

    @abc.abstractmethod
    def update_metric_definition(self, metric_definition_id, values):
        """Update properties of a metric definition.

        :param metric_definition_id: The id or uuid of a metric definition.
        :param values: Dict of values to update.
        :returns: A metric definition.
        """

    @abc.abstractmethod
    def destroy_metric_definition(self, metric_definition_id):
        """Destroy a metric definition and all associated metrics.

        :param metric_definition_id: The id or uuid of a metric definition.
        """

    @abc.abstractmethod
    def create_metric(self, values):
        """Create (ingest) a new metric sample.

        :param values: A dict containing 'metric_definition_uuid', 'value'
                       and optionally 'timestamp'.
        :returns: A metric.
        """

    @abc.abstractmethod
    def get_metric_list(self, filters=None, limit=None, marker=None,
                        sort_key='timestamp', sort_dir='desc'):
        """Return a list of metric samples.

        :param filters: dict of filters, supports 'metric_definition_uuid',
                        'start_time', 'end_time'.
        """

    @abc.abstractmethod
    def create_request(self, values):
        """Create a new webservice.

        :param values: A dict containing several items used to identify
                       and track the request
        :returns: A request.
        """

    @abc.abstractmethod
    def create_result(self, values):
        """Create a new webservice.

        :param values: A dict containing several items used to identify
                       and track the result
        :returns: A result.
        """

    @abc.abstractmethod
    def get_result(self, board_uuid, request_uuid):
        """get a result.

        :param board_uuid: the board uuid result.
        :param request_uuid: the request_uuid.
        :returns: A result.
        """

    @abc.abstractmethod
    def get_result_list(self, filters=None, limit=None, marker=None,
                        sort_key=None, sort_dir=None):
        """Return a list of boards.

        :param filters: Filters to apply. Defaults to None.

                        :associated: True | False
                        :reserved: True | False
                        :maintenance: True | False
                        :provision_state: provision state of board
                        :provisioned_before:
                            boards with provision_updated_at field before this
                            interval in seconds
        :param limit: Maximum number of boards to return.
        :param marker: the last item of the previous page; we return the next
                       result set.
        :param sort_key: Attribute by which results should be sorted.
        :param sort_dir: direction in which results should be sorted.
                         (asc, desc)
        """

    @abc.abstractmethod
    def update_result(self, result_id, values):
        """Update properties of a result.

        :param result_id: The id or uuid of a fleet.
        :param values: Dict of values to update.
        :returns: A result.
        """

    @abc.abstractmethod
    def update_request(self, request_id, values):
        """Update properties of a result.

        :param request_id: The id or uuid of a fleet.
        :param values: Dict of values to update.
        :returns: A request.
        """

    # @abc.abstractmethod
    # def get_results(self, request_uuid):
    #     """get results of a request.
    #
    #     :param request_uuid: the request_uuid.
    #     :returns: a list of results
    #     """

    @abc.abstractmethod
    def create_scheduled_action(self, values):
        """Create a new scheduled action.

        :param values: A dict containing several items used to identify
                       and track the scheduled action.
        :returns: A scheduled action.
        """

    @abc.abstractmethod
    def get_scheduled_action_by_id(self, scheduled_action_id):
        """Return a scheduled action.

        :param scheduled_action_id: The id of a scheduled action.
        :returns: A scheduled action.
        """

    @abc.abstractmethod
    def get_scheduled_action_by_uuid(self, scheduled_action_uuid):
        """Return a scheduled action.

        :param scheduled_action_uuid: The uuid of a scheduled action.
        :returns: A scheduled action.
        """

    @abc.abstractmethod
    def get_scheduled_action_list(self, filters=None, limit=None,
                                  marker=None, sort_key=None, sort_dir=None):
        """Return a list of scheduled actions.

        :param filters: dict of filters, supports 'board_uuid'.
        """

    @abc.abstractmethod
    def get_due_scheduled_actions(self):
        """Return all enabled scheduled actions whose next_run_at has
        passed. Used by the conductor's background scheduler loop.
        """

    @abc.abstractmethod
    def update_scheduled_action(self, scheduled_action_id, values):
        """Update properties of a scheduled action.

        :param scheduled_action_id: The id or uuid of a scheduled action.
        :param values: Dict of values to update.
        :returns: A scheduled action.
        """

    @abc.abstractmethod
    def destroy_scheduled_action(self, scheduled_action_id):
        """Destroy a scheduled action.

        :param scheduled_action_id: The id or uuid of a scheduled action.
        """

    @abc.abstractmethod
    def create_webhook(self, values):
        """Create a new webhook subscription.

        :param values: dict with owner, event, target_url and optionally
                       board_uuid / secret / enabled.
        :returns: A webhook.
        """

    @abc.abstractmethod
    def get_webhook_by_id(self, webhook_id):
        """Return a webhook by integer id."""

    @abc.abstractmethod
    def get_webhook_by_uuid(self, webhook_uuid):
        """Return a webhook by uuid."""

    @abc.abstractmethod
    def get_webhook_list(self, filters=None, limit=None, marker=None,
                         sort_key=None, sort_dir=None):
        """Return a list of webhooks.

        :param filters: dict of filters, supports 'owner', 'board_uuid'
                        and 'event'.
        """

    @abc.abstractmethod
    def get_matching_webhooks(self, event, board_uuid):
        """Return enabled webhooks subscribed to `event` for this board
        (board-scoped to it, or scoped to any board).
        """

    @abc.abstractmethod
    def get_board_statuses(self):
        """Return a list of (uuid, status) tuples for every board.

        Cheap projection used by the conductor's webhook status watcher.
        """

    @abc.abstractmethod
    def update_webhook(self, webhook_id, values):
        """Update properties of a webhook (by id or uuid)."""

    @abc.abstractmethod
    def destroy_webhook(self, webhook_id):
        """Destroy a webhook (by id or uuid)."""

    # ------------------------------------------------------------------
    # Automated actions (docs/Automated_Actions.md)
    # ------------------------------------------------------------------

    @abc.abstractmethod
    def create_automation_rule(self, values):
        """Create a rule. `values['trigger']` is stored as trigger_spec."""

    @abc.abstractmethod
    def get_automation_rule_by_uuid(self, rule_uuid):
        """Return a rule, or raise AutomationRuleNotFound."""

    @abc.abstractmethod
    def get_automation_rule_list(self, filters=None, limit=None, marker=None,
                                 sort_key=None, sort_dir=None):
        """Filters: project_id, owner, enabled."""

    @abc.abstractmethod
    def update_automation_rule(self, rule_uuid, values):
        """Update a rule."""

    @abc.abstractmethod
    def destroy_automation_rule(self, rule_uuid):
        """Delete a rule with its states, runs and results."""

    @abc.abstractmethod
    def get_automation_states(self, rule_uuid=None):
        """Trigger states, of one rule or of all."""

    @abc.abstractmethod
    def save_automation_state(self, rule_uuid, board_uuid, values):
        """Insert or update the state of one (rule, board) pair."""

    @abc.abstractmethod
    def delete_automation_states(self, rule_uuid, keep_boards=None):
        """Forget a rule's states, except those of keep_boards."""

    @abc.abstractmethod
    def create_automation_run(self, values):
        """Create a run."""

    @abc.abstractmethod
    def get_automation_run_by_uuid(self, run_uuid):
        """Return a run, or raise AutomationRunNotFound."""

    @abc.abstractmethod
    def get_automation_run_list(self, filters=None, limit=None, marker=None,
                                sort_key=None, sort_dir=None):
        """Filters: rule_uuid, status (value or list), project_id."""

    @abc.abstractmethod
    def transition_automation_run(self, run_uuid, from_statuses, values):
        """Change a run only if still in from_statuses; True if changed."""

    @abc.abstractmethod
    def add_automation_run_result(self, values):
        """Record the outcome of one action on one target."""

    @abc.abstractmethod
    def get_automation_run_results(self, run_uuid):
        """Results of a run, in action order."""
