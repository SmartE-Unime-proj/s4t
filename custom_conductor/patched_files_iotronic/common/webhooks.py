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
Webhook / event-notification engine.

Exports the board "online"/"offline" signal that otherwise never leaves
IoTronic's database. Three pieces:

* ``StatusWatcher`` -- a conductor background thread that notices board
  status transitions and turns them into events.

  Why a watcher instead of a hook: the ``boards.status`` column is
  written by the *WAMP agent* process (iotronic.wamp.functions:
  ``connection`` / ``board_on_leave`` / ``update_sessions``), which runs
  in its own container from an unpatched image. The conductor never sees
  those writes as calls, but it does share the database, so it observes
  the transitions there. Cost: detection latency of up to
  ``[webhooks]/poll_interval`` seconds (default 2), and a flap that
  reverts within a single poll window is not reported.

* ``WebhookDispatcher`` -- finds the matching subscriptions and delivers
  the event on a small worker pool, so a slow or dead receiver never
  blocks the watcher or other receivers.

* ``deliver`` -- one outbound HTTP POST per event (with bounded retries),
  with SSRF guards and an optional HMAC signature.

Delivered request::

    POST <target_url>
    Content-Type: application/json
    X-IoTronic-Event:     board.offline
    X-IoTronic-Delivery:  <uuid, identical across retries of one event>
    X-IoTronic-Timestamp: <unix seconds>
    X-IoTronic-Signature: sha256=<hex>      (only if a secret is set)

    {"event": "...", "board_uuid": "...", "timestamp": "2026-09-10T12:00:00Z"}

The signature is HMAC-SHA256(secret, "<X-IoTronic-Timestamp>.<raw body>").
Receivers should recompute it over the raw bytes and reject stale
timestamps to prevent replays.

Delivery is at-least-once: a 2xx response is success; network errors,
timeouts, 408, 429 and 5xx are retried; other statuses (and redirects,
which are never followed) fail immediately. Events are not queued across
a conductor restart.
"""

import concurrent.futures
import hashlib
import hmac
import ipaddress
import json
import socket
import threading
import time
from urllib.parse import urlsplit

from oslo_config import cfg
from oslo_log import log as logging
from oslo_utils import timeutils
from oslo_utils import uuidutils
import requests

LOG = logging.getLogger(__name__)

# Event name -> the boards.status value that triggers it. (Literals match
# iotronic.common.states.ONLINE / OFFLINE.)
EVENT_ONLINE = 'board.online'
EVENT_OFFLINE = 'board.offline'
# Sent by automated actions (a rule's "notify" action); see
# iotronic.conductor.automation.
EVENT_AUTOMATION_FIRED = 'automation.fired'
EVENT_AUTOMATION_CLEARED = 'automation.cleared'
EVENTS = (EVENT_ONLINE, EVENT_OFFLINE, EVENT_AUTOMATION_FIRED,
          EVENT_AUTOMATION_CLEARED)
STATUS_TO_EVENT = {'online': EVENT_ONLINE, 'offline': EVENT_OFFLINE}

MAX_URL_LENGTH = 2048
_RETRYABLE_STATUS = frozenset([408, 429])

webhook_opts = [
    cfg.IntOpt('poll_interval', default=2, min=1,
               help='Seconds between board-status polls used to detect '
                    'online/offline transitions.'),
    cfg.IntOpt('delivery_timeout', default=5, min=1,
               help='Per-attempt timeout (seconds) for the outbound '
                    'HTTP request to a webhook target.'),
    cfg.IntOpt('max_attempts', default=3, min=1,
               help='Delivery attempts per event and subscription '
                    '(1 = no retries).'),
    cfg.IntOpt('retry_backoff', default=2, min=0,
               help='Base delay in seconds before a retry; doubles on '
                    'each further attempt.'),
    cfg.IntOpt('workers', default=4, min=1,
               help='Concurrent webhook deliveries.'),
    cfg.BoolOpt('allow_private_targets', default=False,
                help='Allow targets that resolve to private / loopback '
                     'addresses (e.g. a receiver container on the same '
                     'Docker network). Off by default so a webhook cannot '
                     'be used to probe the conductor\'s internal network '
                     '(keystone, rabbitmq, the database...). Link-local '
                     '(cloud metadata), multicast and unspecified '
                     'addresses are refused regardless.'),
]

CONF = cfg.CONF
CONF.register_opts(webhook_opts, 'webhooks')


# ---------------------------------------------------------------------
# Target URL validation (SSRF guard)
# ---------------------------------------------------------------------

def _blocked_ip(ip, allow_private):
    """Return a reason string if delivering to `ip` must be refused."""
    if getattr(ip, 'ipv4_mapped', None):
        ip = ip.ipv4_mapped
    if ip.is_unspecified or ip.is_multicast:
        return "address %s is not a valid unicast destination" % ip
    if ip.is_link_local:
        return "link-local address %s is never allowed" % ip
    if not allow_private and not ip.is_global:
        return ("address %s is private/loopback; set "
                "[webhooks]/allow_private_targets=true to allow in-cluster "
                "receivers" % ip)
    return None


def validate_target_url(url, allow_private=None):
    """Syntactic validation, plus a literal-IP check. Raises ValueError.

    Hostnames are deliberately *not* resolved here (a name can resolve
    differently later); ``deliver`` re-checks the resolved addresses at
    send time.
    """
    if allow_private is None:
        allow_private = CONF.webhooks.allow_private_targets
    if not url or len(url) > MAX_URL_LENGTH:
        raise ValueError("must be 1-%d characters" % MAX_URL_LENGTH)
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 -- raises ValueError on a bad port
    except ValueError as e:
        raise ValueError("malformed URL (%s)" % e)
    if parts.scheme not in ('http', 'https'):
        raise ValueError("scheme must be http or https")
    if not host:
        raise ValueError("missing host")
    if parts.username or parts.password:
        raise ValueError("credentials in the URL are not allowed "
                         "(use the 'secret' field to sign deliveries)")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return  # a hostname; checked again at delivery time
    reason = _blocked_ip(ip, allow_private)
    if reason:
        raise ValueError(reason)


def _check_resolved(host, port, allow_private):
    """Resolve `host` and refuse if ANY address is disallowed."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise ValueError("cannot resolve %s (%s)" % (host, e))
    for info in infos:
        reason = _blocked_ip(ipaddress.ip_address(info[4][0]),
                             allow_private)
        if reason:
            raise ValueError(reason)


# ---------------------------------------------------------------------
# Payload, signature, delivery
# ---------------------------------------------------------------------

def build_payload(event, board_uuid, when=None):
    """The exact JSON document sent to subscribers."""
    when = when or timeutils.utcnow()
    return {
        'event': event,
        'board_uuid': board_uuid,
        'timestamp': when.strftime('%Y-%m-%dT%H:%M:%SZ'),
    }


def sign(secret, timestamp, body):
    """X-IoTronic-Signature value for `body` (bytes)."""
    mac = hmac.new(secret.encode('utf-8'),
                   str(timestamp).encode('ascii') + b'.' + body,
                   hashlib.sha256)
    return 'sha256=' + mac.hexdigest()


def _truncate(text, limit=500):
    text = str(text)
    return text if len(text) <= limit else text[:limit - 3] + '...'


def deliver(target_url, secret, payload, delivery_id=None, session=None):
    """POST `payload` to `target_url`, retrying transient failures.

    :returns: ``(ok, last_status_code, error)``.
    """
    conf = CONF.webhooks
    delivery_id = delivery_id or uuidutils.generate_uuid()
    body = json.dumps(payload, separators=(',', ':'),
                      sort_keys=True).encode('utf-8')
    parts = urlsplit(target_url)
    host_label = parts.hostname  # never log the full URL: may hold tokens
    session = session or requests

    status_code = None
    error = None
    for attempt in range(1, conf.max_attempts + 1):
        ts = int(time.time())
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'iotronic-webhooks/1.0',
            'X-IoTronic-Event': payload['event'],
            'X-IoTronic-Delivery': delivery_id,
            'X-IoTronic-Timestamp': str(ts),
        }
        if secret:
            headers['X-IoTronic-Signature'] = sign(secret, ts, body)

        retryable = True
        try:
            # Re-validate on every attempt: DNS may have changed.
            validate_target_url(target_url)
            port = parts.port or (443 if parts.scheme == 'https' else 80)
            _check_resolved(host_label, port, conf.allow_private_targets)
            resp = session.post(target_url, data=body, headers=headers,
                                timeout=conf.delivery_timeout,
                                allow_redirects=False)
            status_code = resp.status_code
            if 200 <= status_code < 300:
                LOG.info("Webhook delivery %s to %s: HTTP %s (attempt %d)",
                         delivery_id, host_label, status_code, attempt)
                return True, status_code, None
            error = "HTTP %d" % status_code
            retryable = status_code >= 500 or status_code in _RETRYABLE_STATUS
        except ValueError as e:
            # Refused target: retrying cannot help.
            status_code = None
            error = _truncate(e)
            retryable = False
        except requests.RequestException as e:
            status_code = None
            # requests' own message embeds the URL path + query string
            # (which may carry a token); keep it out of the DB and logs.
            if isinstance(e, requests.Timeout):
                reason = "timed out after %ss" % conf.delivery_timeout
            elif isinstance(e, requests.exceptions.SSLError):
                reason = "TLS handshake / certificate verification failed"
            else:
                reason = "could not connect"
            error = "%s: %s" % (type(e).__name__, reason)
            LOG.debug("Webhook delivery %s exception detail",
                      delivery_id, exc_info=True)

        LOG.warning("Webhook delivery %s to %s failed (attempt %d/%d): %s",
                    delivery_id, host_label, attempt, conf.max_attempts,
                    error)
        if not retryable or attempt == conf.max_attempts:
            break
        time.sleep(conf.retry_backoff * (2 ** (attempt - 1)))

    return False, status_code, error


# ---------------------------------------------------------------------
# Dispatcher + watcher
# ---------------------------------------------------------------------

class WebhookDispatcher(object):
    """Fan an event out to every matching subscription."""

    def __init__(self, dbapi):
        self.dbapi = dbapi
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=CONF.webhooks.workers,
            thread_name_prefix='webhook-delivery')

    def notify(self, event, board_uuid, when=None):
        """Queue deliveries; returns the list of futures (for tests)."""
        hooks = self.dbapi.get_matching_webhooks(event, board_uuid)
        if not hooks:
            return []
        payload = build_payload(event, board_uuid, when)
        LOG.info("Event %s for board %s -> %d webhook(s)",
                 event, board_uuid, len(hooks))
        return [self._pool.submit(self._deliver_and_record, h, payload)
                for h in hooks]

    def _deliver_and_record(self, hook, payload):
        # Capture plain values up front: `hook` is an ORM row that may be
        # detached by the time we finish a slow delivery.
        hook_id, url, secret = hook.id, hook.target_url, hook.secret
        failures = hook.consecutive_failures or 0
        try:
            ok, code, error = deliver(url, secret, payload)
        except Exception as e:  # never let a worker die silently
            LOG.exception("Unexpected error delivering webhook %s", hook_id)
            ok, code, error = False, None, _truncate(e)
        updates = {
            'last_delivery_at': timeutils.utcnow(),
            'last_status': 'success' if ok else 'failed',
            'last_status_code': code,
            'last_error': None if ok else error,
            'consecutive_failures': 0 if ok else failures + 1,
        }
        try:
            self.dbapi.update_webhook(hook_id, updates)
        except Exception:
            # e.g. the subscription was deleted mid-delivery
            LOG.debug("Could not record delivery result for webhook %s",
                      hook_id, exc_info=True)
        return ok


class StatusWatcher(object):
    """Detect board status transitions and hand them to the dispatcher."""

    def __init__(self, dbapi, dispatcher=None):
        self.dbapi = dbapi
        self.dispatcher = dispatcher or WebhookDispatcher(dbapi)
        self._last = None  # {board_uuid: status}; None until first poll
        self._stop = threading.Event()

    def poll_once(self):
        """One comparison pass. Returns the events it emitted."""
        current = dict(self.dbapi.get_board_statuses())
        emitted = []
        if self._last is not None:  # first pass only takes the baseline
            for board_uuid, status in current.items():
                prev = self._last.get(board_uuid)
                if prev is None or prev == status:
                    continue  # new board or unchanged
                event = STATUS_TO_EVENT.get(status)
                if event:
                    emitted.append((event, board_uuid))
        self._last = current
        when = timeutils.utcnow()
        for event, board_uuid in emitted:
            self.dispatcher.notify(event, board_uuid, when)
        return emitted

    def run(self):
        LOG.info("Starting webhook status watcher (poll every %ss)",
                 CONF.webhooks.poll_interval)
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                LOG.exception("Webhook status watcher poll failed")
            self._stop.wait(CONF.webhooks.poll_interval)

    def stop(self):
        self._stop.set()
