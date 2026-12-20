# coding=utf-8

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

from iotronic.common import context as iotronic_context
from iotronic.common import exception
from iotronic.common import webhooks as webhook_engine
from iotronic.common.i18n import _LI
from iotronic.common.i18n import _LW
from iotronic.conductor import endpoints as endp
from iotronic.db import api as dbapi
import datetime
import os
from oslo_config import cfg
from oslo_log import log as logging
import oslo_messaging
from oslo_messaging.rpc import dispatcher
from oslo_utils import timeutils
import signal
import threading
import time

LOG = logging.getLogger(__name__)

MANAGER_TOPIC = 'iotronic.conductor_manager'
RAGENT = None

conductor_opts = [
    cfg.StrOpt('api_url',
               help='URL of Iotronic API service. If not set iotronic can '
                    'get the current value from the keystone service '
                    'catalog.'),
    cfg.IntOpt('heartbeat_timeout',
               default=60,
               help='Maximum time (in seconds) since the last check-in '
                    'of a conductor. A conductor is considered inactive '
                    'when this time has been exceeded.'),
    cfg.IntOpt('service_port_min',
               default=50000,
               help='Min value for genereting random ports for services'),
    cfg.IntOpt('service_port_max',
               default=60000,
               help='Max value for genereting random ports for services'),

]

CONF = cfg.CONF
CONF.register_opts(conductor_opts, 'conductor')


class ConductorManager(object):
    RPC_API_VERSION = '1.0'

    def __init__(self, host):
        logging.register_options(CONF)
        CONF(project='iotronic')
        logging.setup(CONF, "iotronic-conductor")

        signal.signal(signal.SIGINT, self.stop_handler)

        if not host:
            host = CONF.host
        self.host = host
        self.topic = MANAGER_TOPIC
        self.dbapi = dbapi.get_instance()

        try:
            cdr = self.dbapi.register_conductor(
                {'hostname': self.host})
        except exception.ConductorAlreadyRegistered:
            LOG.warn(_LW("A conductor with hostname %(hostname)s "
                         "was previously registered. Updating registration"),
                     {'hostname': self.host})

            cdr = self.dbapi.register_conductor({'hostname': self.host},
                                                update_existing=True)
        self.conductor = cdr

        transport = oslo_messaging.get_transport(cfg.CONF)
        target = oslo_messaging.Target(topic=self.topic, server=self.host,
                                       version=self.RPC_API_VERSION)

        ragent = self.dbapi.get_registration_wampagent()

        while not ragent:
            LOG.warn("Cannot find a registration agent. Waiting for it...")
            time.sleep(5)
            ragent = self.dbapi.get_registration_wampagent()

        LOG.info("Found registration agent: %s on %s",
                 ragent.hostname, ragent.wsurl)

        self.endpoint = endp.ConductorEndpoint(ragent)
        endpoints = [
            self.endpoint,
        ]
        access_policy = dispatcher.DefaultRPCAccessPolicy
        self.server = oslo_messaging.get_rpc_server(
            transport, target,
            endpoints, executor='threading',
            access_policy=access_policy)

        self.server.start()

        # Background loop for /v1/boards/{id}/scheduled-actions: polls the
        # DB for due scheduled actions and dispatches them through the
        # same code path as the synchronous POST .../action endpoint.
        # Runs as a daemon thread so it never blocks process shutdown.
        self._scheduler_stop = threading.Event()
        self._scheduler_thread = threading.Thread(
            target=self._scheduled_actions_loop, daemon=True)
        self._scheduler_thread.start()

        # Webhooks (/v1/webhooks): watches boards.status for online/offline
        # transitions -- written by the WAMP agent process, which is why
        # this polls the shared DB rather than hooking a call -- and POSTs
        # the matching subscriptions. See iotronic.common.webhooks.
        self._webhook_watcher = webhook_engine.StatusWatcher(self.dbapi)
        self._webhook_thread = threading.Thread(
            target=self._webhook_watcher.run, daemon=True)
        self._webhook_thread.start()

        # Automated actions (/v1/automation-rules): rules that react to
        # digital-twin changes the moment they happen. Event driven, see
        # iotronic.conductor.automation.service. A failure here must never
        # stop the conductor itself.
        self._automation = None
        try:
            from iotronic.conductor.automation import service as automation
            self._automation = automation.AutomationService(
                self.dbapi, self.endpoint)
            self._automation.start()
            # Board online/offline triggers: listen to the transitions the
            # webhook watcher already detects (no second poll).
            self._automation.attach_status_watcher(self._webhook_watcher)
        except Exception:
            LOG.exception("Automated actions failed to start; the conductor "
                          "continues without them")
            print("[automation] FAILED TO START -- see "
                  "iotronic-conductor.log", flush=True)

        while True:
            time.sleep(1)

    def _scheduled_actions_loop(self, poll_interval=5):
        LOG.info("Starting scheduled-actions loop (poll every %ss)",
                 poll_interval)
        try:
            # NOTE: iotronic_context.get_admin_context() is broken against
            # the oslo.context version installed in this image -- it passes
            # a 'tenant' kwarg that oslo.context no longer accepts, raising
            # TypeError. Nothing else in the codebase calls that helper
            # (contexts are normally built per-HTTP-request by Pecan/
            # Keystone middleware instead), so this bug had never
            # surfaced before. Build the context directly instead.
            admin_ctx = iotronic_context.RequestContext(
                is_admin=True, overwrite=False)
        except Exception:
            LOG.exception(
                "Scheduled-actions loop failed to start: could not build "
                "admin context")
            print("[scheduled-actions] FAILED TO START -- see "
                 "iotronic-conductor.log", flush=True)
            return

        while not self._scheduler_stop.is_set():
            try:
                due = self.dbapi.get_due_scheduled_actions()
                for sa in due:
                    self._run_scheduled_action(admin_ctx, sa)
            except Exception:
                # Logged to BOTH the usual log file and container stdout,
                # so a bug here can never again disappear without a trace.
                LOG.exception("Error while polling scheduled actions")
                print("[scheduled-actions] error while polling -- see "
                     "iotronic-conductor.log", flush=True)
            time.sleep(poll_interval)

    def _run_scheduled_action(self, ctx, sa):
        LOG.info("Running scheduled action %s (%s) on board %s"
                 " (plugin %s)", sa.uuid, sa.action, sa.board_uuid,
                 sa.plugin_uuid or '-')
        status = 'success'
        error = None
        try:
            if sa.plugin_uuid:
                self.endpoint.action_plugin(
                    ctx, sa.plugin_uuid, sa.board_uuid, sa.action,
                    sa.parameters or {})
            else:
                self.endpoint.action_board(
                    ctx, sa.board_uuid, sa.action, sa.parameters or {})
        except Exception as e:
            status = 'failed'
            error = str(e)
            LOG.warning(
                "Scheduled action %s on board %s failed: %s",
                sa.uuid, sa.board_uuid, error)

        now = timeutils.utcnow()
        updates = {
            'last_run_at': now,
            'last_status': status,
            'last_error': error,
        }
        if sa.schedule_type == 'interval' and sa.enabled:
            updates['next_run_at'] = now + datetime.timedelta(
                seconds=sa.interval_seconds)
        else:
            # 'once' actions (or a disabled interval action) don't get
            # rescheduled -- clear next_run_at so the poller stops
            # picking it up.
            updates['enabled'] = False
            updates['next_run_at'] = None

        try:
            self.dbapi.update_scheduled_action(sa.id, updates)
        except Exception:
            LOG.exception(
                "Failed to record result of scheduled action %s", sa.uuid)

    def stop_handler(self, signum, frame):
        LOG.info("Stopping server")
        if getattr(self, '_scheduler_stop', None) is not None:
            self._scheduler_stop.set()
        if getattr(self, '_webhook_watcher', None) is not None:
            self._webhook_watcher.stop()
        if getattr(self, '_automation', None) is not None:
            self._automation.stop()
        self.server.stop()
        self.server.wait()
        self.del_host()
        os._exit(0)

    def del_host(self, deregister=True):
        if deregister:
            try:
                self.dbapi.unregister_conductor(self.host)
                LOG.info(_LI('Successfully stopped conductor with hostname '
                             '%(hostname)s.'),
                         {'hostname': self.host})
            except exception.ConductorNotFound:
                pass
        else:
            LOG.info(_LI('Not deregistering conductor with hostname '
                         '%(hostname)s.'),
                     {'hostname': self.host})
