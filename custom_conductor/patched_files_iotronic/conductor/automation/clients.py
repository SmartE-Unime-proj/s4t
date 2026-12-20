"""Configuration and the outside services automated actions talk to.

Shared by the API process and the conductor process (same image, same
iotronic.conf). Python 3.6 compatible.

    [automation] options     registered here
    RabbitMQ                 control messages (API -> conductor) and audit
                             records (conductor -> audit logger), via kombu,
                             which oslo.messaging already ships
    s4t-twin-api             every twin write, so its allow list, value
                             ranges and audit apply to automatic changes;
                             and twin reads for "Test on live data", made
                             with the operator's own token
"""

import json
import threading
import time

from oslo_config import cfg
from oslo_log import log as logging

LOG = logging.getLogger(__name__)

automation_opts = [
    cfg.BoolOpt('enabled', default=True,
                help='Kill switch. False stops every automation rule '
                     'without deleting it.'),
    cfg.StrOpt('events_exchange', default='ditto.events',
               help='RabbitMQ exchange where Ditto publishes twin changes.'),
    cfg.StrOpt('events_routing_key', default='twin.events',
               help='Routing key of the twin change events.'),
    cfg.StrOpt('events_queue', default='automation.twin.events',
               help="The conductor's OWN queue on the events exchange. Never "
                    "share the audit logger's queue: two readers on one "
                    "queue split the messages."),
    cfg.StrOpt('control_queue', default='automation.control',
               help='Queue the API uses to tell the conductor that rules '
                    'changed or a run was approved or rejected.'),
    cfg.StrOpt('audit_queue', default='s4t.audit.ingest',
               help='Queue of the audit logger for records from components '
                    '(AUDIT_OPERATOR_QUEUE of s4t-audit-logger).'),
    cfg.IntOpt('stale_after_seconds', default=60,
               help='A machine silent for longer than this never holds a '
                    'condition.'),
    cfg.IntOpt('sweep_interval', default=60,
               help='Seconds between safety sweeps (stale machines, expired '
                    'approvals, lost control messages, rule reload).'),
    cfg.IntOpt('workers', default=4,
               help='Runs executed in parallel. A slow board never blocks '
                    'the event listener.'),
    cfg.StrOpt('twin_api_url', default='http://s4t-twin-api:8892',
               help='s4t-twin-api: every twin write, and twin reads.'),
    cfg.IntOpt('http_timeout', default=10),
]

CONF = cfg.CONF
CONF.register_opts(automation_opts, 'automation')


# ------------------------------------------------------------------ AMQP

def _amqp_url():
    """The RabbitMQ URL oslo.messaging already uses (transport_url), in
    the form kombu expects."""
    import oslo_messaging
    try:
        url = CONF.transport_url
    except cfg.NoSuchOptError:
        oslo_messaging.get_transport(CONF)   # registers transport_url
        url = CONF.transport_url
    if not url:
        raise RuntimeError('transport_url is not set in iotronic.conf')
    first = url.split(',')[0]
    if first.startswith('rabbit://'):
        first = 'amqp://' + first[len('rabbit://'):]
    return first


_pub_lock = threading.Lock()


def publish(queue, message, retries=2):
    """Publish one JSON message to a durable queue on the default
    exchange. Returns True on success. Never raises: callers have a
    fallback (the conductor's sweep, or a logged audit gap)."""
    import kombu
    body = json.dumps(message, separators=(',', ':'), sort_keys=True,
                      default=str)
    for attempt in range(retries + 1):
        try:
            with _pub_lock:
                with kombu.Connection(_amqp_url(), connect_timeout=5) as conn:
                    q = kombu.Queue(queue, durable=True)
                    producer = conn.Producer()
                    producer.publish(
                        body, routing_key=queue, declare=[q],
                        content_type='application/json',
                        delivery_mode=2, retry=True,
                        retry_policy={'max_retries': 2})
            return True
        except Exception as exc:
            if attempt == retries:
                LOG.warning('automation: could not publish to %s: %s',
                            queue, exc)
                return False
            time.sleep(0.5 * (attempt + 1))
    return False


def notify_conductor(op, **fields):
    """API -> conductor: 'rules_changed' or 'run_decided'. Best effort:
    the conductor's sweep catches anything lost."""
    msg = {'op': op}
    msg.update(fields)
    return publish(CONF.automation.control_queue, msg)


# --------------------------------------------------------- s4t-twin-api

class ServiceToken(object):
    """A Keystone token for the conductor's own service user, from the
    [keystone_authtoken] section already in iotronic.conf. keystoneauth1
    caches it and renews it before it expires."""

    def __init__(self):
        self._session = None
        self._lock = threading.Lock()

    def get(self):
        with self._lock:
            if self._session is None:
                from keystoneauth1 import loading as ks_loading
                from keystoneauth1 import session as ks_session
                ks_loading.register_auth_conf_options(CONF,
                                                      'keystone_authtoken')
                auth = ks_loading.load_auth_from_conf_options(
                    CONF, 'keystone_authtoken')
                self._session = ks_session.Session(auth=auth)
            return self._session.get_token()


_token = ServiceToken()


def twin_set_desired(board_uuid, properties, rule_name, run_uuid):
    """Ask s4t-twin-api to set desired properties. Returns (ok, detail).

    The X-S4T-Automation-* headers make the audit record say the change
    was automatic and which rule and run made it.
    """
    import requests
    o = CONF.automation
    try:
        token = _token.get()
    except Exception as exc:
        return False, 'no service token from Keystone: %s' % exc
    try:
        r = requests.post(
            '%s/twin/%s/desired' % (o.twin_api_url.rstrip('/'), board_uuid),
            json={'properties': properties},
            headers={'X-Auth-Token': token,
                     'X-S4T-Automation-Rule': (rule_name or '')[:200],
                     'X-S4T-Automation-Run': run_uuid},
            timeout=o.http_timeout)
    except Exception as exc:
        return False, 's4t-twin-api unreachable: %s' % exc
    try:
        body = r.json()
    except ValueError:
        body = {'raw': r.text[:200]}
    if 200 <= r.status_code < 300:
        return True, 'set %s' % json.dumps(body.get('properties', properties),
                                           sort_keys=True)
    detail = body.get('error') or body.get('raw') or ''
    if body.get('details'):
        detail += ': %s' % json.dumps(body['details'], sort_keys=True)
    return False, 's4t-twin-api answered %s %s' % (r.status_code, detail)


def read_twin(board_uuid, token=None):
    """(reported properties, attributes, revision) of a board's twin,
    through s4t-twin-api. `token` is the operator's own Keystone token when
    the API calls this, so twin-api applies the operator's permissions; the
    service token otherwise. Raises on failure."""
    import requests
    o = CONF.automation
    r = requests.get(
        '%s/twin/%s/status' % (o.twin_api_url.rstrip('/'), board_uuid),
        headers={'X-Auth-Token': token or _token.get()},
        timeout=o.http_timeout)
    if r.status_code == 404:
        return None, {}, None
    if r.status_code >= 400:
        try:
            msg = r.json().get('error')
        except ValueError:
            msg = r.text[:200]
        raise RuntimeError('s4t-twin-api answered %s: %s'
                           % (r.status_code, msg))
    body = r.json()
    attrs = {'boardName': body.get('name'),
             'boardType': body.get('board_type'),
             'profile': body.get('profile')}
    return body.get('reported'), attrs, body.get('revision')
