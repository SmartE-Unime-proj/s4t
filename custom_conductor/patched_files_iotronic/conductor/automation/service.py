"""The automated-actions runtime inside iotronic-conductor.

Threads (all daemons, started from ConductorManager):

    listener   consumes two RabbitMQ queues:
                 automation.twin.events   every twin change, from Ditto
                 automation.control       "rules changed" / "run decided",
                                          from the API
               and evaluates the rules of that machine the moment a change
               arrives. No polling.
    timers     wakes up exactly when a rule must: the end of for_seconds,
               the end of a cooldown, an approval timeout.
    sweep      every sweep_interval seconds: machines that went silent,
               expired approvals, approved runs whose message was lost,
               rule reload. A safety net, never the normal path.
    workers    a small pool executing runs, so a slow board never blocks
               the listener.

All rule decisions are made by engine.py (pure, unit tested). This module
only moves data between RabbitMQ, the database, the engine and the
executor. Python 3.6 compatible.
"""

import calendar
import concurrent.futures
import datetime
import heapq
import itertools
import json
import socket
import threading
import time

from oslo_log import log as logging
from oslo_utils import timeutils

from iotronic.common import context as iotronic_context
from iotronic.common import exception
from iotronic.common import webhooks as webhook_engine
from iotronic.conductor.automation import clients
from iotronic.conductor.automation import engine
from iotronic.conductor.automation import executor as executor_mod

LOG = logging.getLogger(__name__)
CONF = clients.CONF


def run_timing(fired_at, started_at, finished_at):
    """How long a run took, in milliseconds, measured in this process
    (the database keeps whole seconds only).

    wait_ms   fire -> start: queueing, plus the operator's decision for a
              rule that needs confirmation
    exec_ms   start -> every action answered
    total_ms  fire -> done
    The hold (`for_seconds`) is before the fire, in held_seconds.
    """
    def ms(a, b):
        return None if a is None or b is None else int(round((b - a) * 1000))
    return {'fired_at': fired_at, 'started_at': started_at,
            'finished_at': finished_at,
            'wait_ms': ms(fired_at, started_at),
            'exec_ms': ms(started_at, finished_at),
            'total_ms': ms(fired_at, finished_at)}


def to_epoch(dt):
    if dt is None:
        return None
    return calendar.timegm(dt.utctimetuple()) + dt.microsecond / 1e6


def to_dt(epoch):
    if epoch is None:
        return None
    return datetime.datetime.utcfromtimestamp(epoch)


def rule_doc(row):
    d = row.as_dict()
    d['trigger'] = d.pop('trigger_spec', None)
    return d


STATE_FIELDS = ('state', 'since', 'last_fired_at', 'fire_run')
EVENT_TTL_MS = 60000


class AutomationService(object):

    def __init__(self, dbapi, endpoint):
        self.dbapi = dbapi
        # Same admin context as Hedi's scheduled-actions loop (see the note
        # there about get_admin_context being broken in this image).
        self.ctx = iotronic_context.RequestContext(is_admin=True,
                                                   overwrite=False)
        self.executor = executor_mod.Executor(
            dbapi, endpoint, self.ctx, webhook_engine.WebhookDispatcher(dbapi))
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._rules = {}          # rule uuid -> rule document (enabled only)
        self._by_board = {}       # board uuid -> [rule uuid]
        self._states = {}         # (rule, board) -> engine state dict
        self._names = {}          # board uuid -> name, from twin events
        # board uuid -> {uuid, name, project, fleet, type, status}, from the
        # database (refreshed at every reload and sweep), plus 'profile'
        # from the twin (events carry attributes/machine/profile).
        self._boards = {}
        self._profiles = {}       # board uuid -> machine profile
        self._profile_miss = {}   # board uuid -> time a twin read found none
        self._selector_rules = [] # rule uuids whose source is a selector
        self._clear_after = {}    # fire run uuid -> (rule, board, snapshot)
        self._heap = []
        self._seq = itertools.count()
        self._wake = threading.Condition()
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, CONF.automation.workers))
        # Audit records leave on their own thread: publishing opens a
        # RabbitMQ connection, which must never stall event processing.
        self._audit_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=1)
        self.stats = {'events': 0, 'fired': 0, 'cleared': 0, 'runs': 0}

    # ----------------------------------------------------------- lifecycle

    def start(self):
        if not CONF.automation.enabled:
            LOG.warning('automation: disabled ([automation] enabled = '
                        'false); no rule will run')
            return
        self._recover_interrupted_runs()
        self.reload_rules()
        for name, target in (('automation-listener', self._listen_loop),
                             ('automation-timers', self._timer_loop),
                             ('automation-sweep', self._sweep_loop)):
            threading.Thread(target=target, name=name, daemon=True).start()
        LOG.info('automation: started with %d enabled rule(s)',
                 len(self._rules))

    def stop(self):
        self._stop.set()
        with self._wake:
            self._wake.notify_all()
        self._pool.shutdown(wait=False)
        self._audit_pool.shutdown(wait=False)

    # --------------------------------------------------------------- rules

    def refresh_boards(self):
        """Project, fleet, type and status of every board, for selectors
        and event rules. Cheap: one query."""
        from iotronic import objects
        boards = {}
        for b in objects.Board.list(self.ctx):
            boards[b.uuid] = {'uuid': b.uuid, 'name': b.name,
                              'project': b.project, 'fleet': b.fleet,
                              'type': b.type, 'status': b.status}
            if b.name:
                self._names.setdefault(b.uuid, b.name)
        with self._lock:
            self._boards = boards

    def board_info(self, board_uuid):
        info = dict(self._boards.get(board_uuid) or {'uuid': board_uuid})
        info['profile'] = self._profiles.get(board_uuid)
        return info

    def _ensure_profile(self, board_uuid):
        """Learn a board's machine profile from its twin when no event has
        told us yet (a board that has not reported since start-up)."""
        if board_uuid in self._profiles:
            return
        miss = self._profile_miss.get(board_uuid)
        if miss and time.time() - miss < 300:
            return
        try:
            _, attrs, _ = clients.read_twin(board_uuid)
            if attrs.get('profile'):
                self._profiles[board_uuid] = attrs['profile']
                return
        except Exception as exc:
            LOG.debug('automation: no profile for %s: %s', board_uuid, exc)
        self._profile_miss[board_uuid] = time.time()

    def resolver_for(self, rule):
        """Selector -> boards of the RULE'S PROJECT matching it, by name.
        Used for action targets; never reaches another project."""
        def resolve(spec):
            infos = [self.board_info(u) for u, b in list(self._boards.items())
                     if b.get('project') == rule['project_id']]
            if 'profile' in spec:
                for i in infos:
                    if i['profile'] is None:
                        self._ensure_profile(i['uuid'])
                        i['profile'] = self._profiles.get(i['uuid'])
            return engine.select_boards(spec, infos)
        return resolve

    def _rules_for_board(self, board, events):
        """Enabled rules watching `board`: explicitly listed, or matched by
        a selector within the rule's project. `events` picks event rules
        (board status) or threshold rules (telemetry)."""
        out = []
        info = None
        for ruuid in self._by_board.get(board, ()):
            out.append(ruuid)
        for ruuid in self._selector_rules:
            rule = self._rules.get(ruuid)
            if rule is None or ruuid in out:
                continue
            if info is None:
                info = self.board_info(board)
            if info.get('project') == rule['project_id'] and \
                    engine.matches(rule['source'], info):
                out.append(ruuid)
        return [r for r in out if r in self._rules and
                engine.is_event_rule(self._rules[r]) == events]

    def _state(self, key):
        st = self._states.get(key)
        if st is None:
            st = self._states[key] = engine.new_state()
        return st

    def reload_rules(self):
        """Load enabled rules and their saved states. Keeps the last reading
        of each machine across reloads, so an edit does not make a machine
        look silent."""
        try:
            self.refresh_boards()
        except Exception:
            LOG.exception('automation: could not read the board list')
        with self._lock:
            # Read under the lock: every transition is saved under it too,
            # so the database is never older than the memory it replaces.
            rows = self.dbapi.get_automation_rule_list(
                filters={'enabled': True})
            rules = dict((r.uuid, rule_doc(r)) for r in rows)
            saved = {}
            for srow in self.dbapi.get_automation_states():
                if srow.rule_uuid in rules:
                    saved[(srow.rule_uuid, srow.board_uuid)] = srow
            old_states, old_rules = self._states, self._rules
            states = {}
            for ruuid, rule in rules.items():
                # explicit boards, plus boards a selector matched before
                # (their saved state is what stops a repeat firing)
                boards = list(engine.source_boards(rule))
                for (sr, sb) in saved:
                    if sr == ruuid and sb not in boards:
                        boards.append(sb)
                for b in boards:
                    key = (ruuid, b)
                    st = engine.new_state()
                    row = saved.get(key)
                    if row is not None:
                        st.update({
                            'state': row.state,
                            'since': to_epoch(row.since),
                            'last_fired_at': to_epoch(row.last_fired_at),
                            'fire_run': row.fire_run_uuid})
                    prev = old_states.get(key)
                    same_trigger = (old_rules.get(ruuid) or {}).get(
                        'trigger') == rule['trigger']
                    if prev is not None and same_trigger:
                        st['last_seen'] = prev.get('last_seen')
                        st['last_value'] = prev.get('last_value')
                    if prev is not None and 'recent_fires' in prev:
                        # flap protection survives a rule edit
                        st['recent_fires'] = prev['recent_fires']
                    states[key] = st
                    self._schedule_state_timer(rule, key, st)
            by_board = {}
            selector_rules = []
            for ruuid, rule in rules.items():
                if engine.is_selector(rule.get('source')):
                    selector_rules.append(ruuid)
                for b in engine.source_boards(rule):
                    by_board.setdefault(b, []).append(ruuid)
            self._rules, self._states, self._by_board = rules, states, by_board
            self._selector_rules = selector_rules
        self._feed_statuses()

    def _schedule_state_timer(self, rule, key, st):
        if st['state'] == engine.PENDING and st['since'] is not None:
            self._add_timer(st['since'] + rule['trigger']['for_seconds'],
                            ('state', key))
        elif st['state'] == engine.COOLDOWN:
            end = engine.cool_end(rule, st, time.time())
            self._add_timer(end if end is not None else time.time(),
                            ('state', key))

    # -------------------------------------------------------------- events

    def handle_twin_event(self, body, now=None):
        parsed = engine.parse_twin_event(body)
        if parsed is None:
            return
        board, props, attrs = parsed
        if attrs.get('boardName'):
            self._names[board] = attrs['boardName']
        machine = attrs.get('machine')
        if isinstance(machine, dict) and isinstance(machine.get('profile'),
                                                    str):
            self._profiles[board] = machine['profile']
        if props is None:
            return
        now = time.time() if now is None else now
        with self._lock:
            self.stats['events'] += 1
            for ruuid in self._rules_for_board(board, events=False):
                rule = self._rules[ruuid]
                key = (ruuid, board)
                st = self._state(key)
                before = dict((k, st.get(k)) for k in STATE_FIELDS)
                effects = engine.on_value(rule, st, props, now)
                self._apply(rule, key, st, before, effects, now)

    def handle_board_status(self, board, status, now=None):
        """A board went online or offline (from the conductor's status
        watcher, within its 2 s poll)."""
        now = time.time() if now is None else now
        with self._lock:
            if board in self._boards:
                self._boards[board]['status'] = status
            for ruuid in self._rules_for_board(board, events=True):
                rule = self._rules[ruuid]
                key = (ruuid, board)
                st = self._state(key)
                before = dict((k, st.get(k)) for k in STATE_FIELDS)
                effects = engine.on_value(
                    rule, st, {engine.STATUS_PROPERTY: status}, now)
                self._apply(rule, key, st, before, effects, now)

    def _feed_statuses(self):
        """Give event rules every board's CURRENT status, so a board that
        was already offline at start-up (or whose transition was missed)
        is judged too. Repeating a status changes nothing."""
        with self._lock:
            if not any(engine.is_event_rule(r) for r in self._rules.values()):
                return
            statuses = [(u, b.get('status')) for u, b in self._boards.items()]
        for board, status in statuses:
            if status in ('online', 'offline'):
                self.handle_board_status(board, status)

    def attach_status_watcher(self, watcher):
        """Hear the board online/offline transitions Hedi's webhook status
        watcher already detects, without a second poll of our own: its
        dispatcher is wrapped so webhooks are still sent exactly as before."""
        svc = self

        class _Tee(object):
            def __init__(self, inner):
                self.inner = inner

            def notify(self, event, board_uuid, when=None):
                try:
                    status = {'board.online': 'online',
                              'board.offline': 'offline'}.get(event)
                    if status:
                        svc.handle_board_status(board_uuid, status)
                except Exception:
                    LOG.exception('automation: status event not processed')
                return self.inner.notify(event, board_uuid, when)

            def __getattr__(self, name):
                return getattr(self.inner, name)

        watcher.dispatcher = _Tee(watcher.dispatcher)

    def handle_control(self, body):
        try:
            msg = json.loads(body.decode('utf-8') if isinstance(body, bytes)
                             else body)
        except (ValueError, UnicodeDecodeError):
            return
        op = (msg or {}).get('op')
        if op == 'rules_changed':
            self.reload_rules()
        elif op == 'run_decided' and msg.get('run'):
            self._on_run_decided(msg['run'])

    # ------------------------------------------------------------- effects

    def _apply(self, rule, key, st, before, effects, now):
        """Persist a state change and carry out the engine's effects.
        Called with self._lock held."""
        for kind, arg in effects:
            if kind == 'timer':
                self._add_timer(arg, ('state', key))
            elif kind == 'fire':
                self.stats['fired'] += 1
                st['fire_run'] = self._start_run(rule, key[1], 'fire', arg)
            elif kind == 'clear':
                self.stats['cleared'] += 1
                self._on_clear(rule, key[1], st.get('fire_run'), arg)
                st['fire_run'] = None
        after = dict((k, st.get(k)) for k in STATE_FIELDS)
        if after != before:
            try:
                self.dbapi.save_automation_state(key[0], key[1], {
                    'state': st['state'], 'since': to_dt(st['since']),
                    'last_value': json.dumps(st.get('last_value'),
                                             default=str)[:255],
                    'last_seen': to_dt(st.get('last_seen')),
                    'last_fired_at': to_dt(st.get('last_fired_at')),
                    'fire_run_uuid': st.get('fire_run')})
            except Exception:
                LOG.exception('automation: could not save state of rule %s '
                              'on board %s', key[0], key[1])

    def _start_run(self, rule, board, kind, snapshot, fire_run=None):
        """Create a run; execute it now (auto) or queue it for an operator
        (confirm). Returns the run uuid."""
        now = timeutils.utcnow()
        values = {
            'rule_uuid': rule['uuid'], 'source_board_uuid': board,
            'kind': kind, 'trigger_snapshot': snapshot,
            'fire_run_uuid': fire_run,
        }
        if rule['mode'] == 'confirm':
            values['status'] = engine.AWAITING
            values['expires_at'] = now + datetime.timedelta(
                seconds=rule['approval_timeout'])
        else:
            values['status'] = engine.APPROVED   # auto: approved by the rule
        run = self.dbapi.create_automation_run(values)
        LOG.info('automation: rule "%s" %s on board %s -> run %s (%s)',
                 rule['name'], 'fired' if kind == 'fire' else 'cleared',
                 board, run.uuid, values['status'])
        if run.status == engine.AWAITING:
            self._add_timer(to_epoch(run.expires_at), ('expire', run.uuid))
            self._audit(rule, run, 'automation.requested', None,
                        'waiting for an operator')
        else:
            self._submit(run.uuid)
        return run.uuid

    def _on_clear(self, rule, board, fire_run, snapshot):
        if not fire_run:
            return
        try:
            run = self.dbapi.get_automation_run_by_uuid(fire_run)
        except exception.NotFound:
            return
        if run.status == engine.AWAITING:
            if self.dbapi.transition_automation_run(
                    fire_run, [engine.AWAITING],
                    {'status': engine.CANCELLED,
                     'finished_at': timeutils.utcnow(),
                     'detail': 'withdrawn: the condition cleared before '
                               'anyone answered'}):
                self._audit(rule, self.dbapi.get_automation_run_by_uuid(
                    fire_run), 'automation.cancelled', None,
                    'condition cleared before approval')
            return
        if run.status in (engine.APPROVED, engine.RUNNING):
            # Undo once the actions have finished, not in parallel.
            self._clear_after[fire_run] = (rule['uuid'], board, snapshot)
            return
        if run.status in engine.EXECUTED_STATUSES and rule.get('on_clear'):
            self._start_run(rule, board, 'clear', snapshot,
                            fire_run=fire_run)

    # --------------------------------------------------------------- runs

    def _submit(self, run_uuid):
        self._pool.submit(self._execute, run_uuid)

    def _execute(self, run_uuid):
        try:
            self._execute_inner(run_uuid)
        except Exception:
            LOG.exception('automation: run %s crashed', run_uuid)
            self.dbapi.transition_automation_run(
                run_uuid, [engine.RUNNING],
                {'status': engine.FAILED, 'finished_at': timeutils.utcnow(),
                 'detail': 'internal error, see iotronic-conductor.log'})

    def _execute_inner(self, run_uuid):
        # Only one caller wins this transition: a run is never executed
        # twice, even if the control message and the sweep both submit it.
        if not self.dbapi.transition_automation_run(
                run_uuid, [engine.APPROVED],
                {'status': engine.RUNNING,
                 'started_at': timeutils.utcnow()}):
            return
        t_start = time.time()
        run = self.dbapi.get_automation_run_by_uuid(run_uuid)
        try:
            rule = rule_doc(self.dbapi.get_automation_rule_by_uuid(
                run.rule_uuid))
        except exception.NotFound:
            self.dbapi.transition_automation_run(
                run_uuid, [engine.RUNNING],
                {'status': engine.FAILED, 'finished_at': timeutils.utcnow(),
                 'detail': 'the rule was deleted'})
            return
        if not CONF.automation.enabled:
            status, detail = engine.FAILED, 'automation is disabled'
        else:
            status, detail = self.executor.run(rule, run, self._names,
                                               self.resolver_for(rule))
        snap = dict(run.trigger_snapshot or {})
        snap['timing'] = run_timing(snap.get('at'), t_start, time.time())
        self.dbapi.transition_automation_run(
            run_uuid, [engine.RUNNING],
            {'status': status, 'finished_at': timeutils.utcnow(),
             'detail': detail, 'trigger_snapshot': snap})
        with self._lock:
            self.stats['runs'] += 1
        run = self.dbapi.get_automation_run_by_uuid(run_uuid)
        self._audit(rule, run, 'automation.run', run.decided_by, detail)
        pending = self._clear_after.pop(run_uuid, None)
        if pending is not None and status in engine.EXECUTED_STATUSES \
                and rule.get('on_clear'):
            with self._lock:
                self._start_run(rule, pending[1], 'clear', pending[2],
                                fire_run=run_uuid)

    def _on_run_decided(self, run_uuid):
        try:
            run = self.dbapi.get_automation_run_by_uuid(run_uuid)
        except exception.NotFound:
            return
        if run.status == engine.APPROVED:
            self._submit(run_uuid)
        elif run.status == engine.REJECTED:
            try:
                rule = rule_doc(self.dbapi.get_automation_rule_by_uuid(
                    run.rule_uuid))
            except exception.NotFound:
                return
            self._audit(rule, run, 'automation.rejected', run.decided_by,
                        'rejected by an operator')

    def _expire(self, run_uuid):
        if self.dbapi.transition_automation_run(
                run_uuid, [engine.AWAITING],
                {'status': engine.EXPIRED, 'finished_at': timeutils.utcnow(),
                 'detail': 'nobody answered in time'}):
            run = self.dbapi.get_automation_run_by_uuid(run_uuid)
            try:
                rule = rule_doc(self.dbapi.get_automation_rule_by_uuid(
                    run.rule_uuid))
            except exception.NotFound:
                return
            self._audit(rule, run, 'automation.expired', None,
                        'nobody answered within %ss'
                        % rule['approval_timeout'])

    def _recover_interrupted_runs(self):
        """A run left 'running' by a conductor that stopped mid-way is
        marked failed: some of its actions may have happened, so it is not
        repeated blindly."""
        for run in self.dbapi.get_automation_run_list(
                filters={'status': [engine.RUNNING]}):
            self.dbapi.transition_automation_run(
                run.uuid, [engine.RUNNING],
                {'status': engine.FAILED, 'finished_at': timeutils.utcnow(),
                 'detail': 'interrupted by a conductor restart; check the '
                           'results of each action'})

    # -------------------------------------------------------------- timers

    def _add_timer(self, when, item):
        with self._wake:
            heapq.heappush(self._heap, (when, next(self._seq), item))
            self._wake.notify()

    def _timer_loop(self):
        while not self._stop.is_set():
            with self._wake:
                while not self._stop.is_set():
                    now = time.time()
                    if self._heap and self._heap[0][0] <= now:
                        _, _, item = heapq.heappop(self._heap)
                        break
                    wait = (self._heap[0][0] - now) if self._heap else 60
                    self._wake.wait(timeout=max(0.05, min(wait, 60)))
                else:
                    return
            try:
                self._on_timer(item)
            except Exception:
                LOG.exception('automation: timer %s failed', item)

    def _on_timer(self, item):
        kind, arg = item
        if kind == 'expire':
            self._expire(arg)
            return
        with self._lock:
            rule = self._rules.get(arg[0])
            st = self._states.get(arg)
            if rule is None or st is None:
                return
            now = time.time()
            before = dict((k, st.get(k)) for k in STATE_FIELDS)
            effects = engine.on_deadline(rule, st, now,
                                         CONF.automation.stale_after_seconds)
            self._apply(rule, arg, st, before, effects, now)

    # --------------------------------------------------------------- sweep

    def _sweep_loop(self):
        while not self._stop.wait(max(5, CONF.automation.sweep_interval)):
            try:
                self.sweep()
            except Exception:
                LOG.exception('automation: sweep failed')

    def sweep(self, now=None):
        now = time.time() if now is None else now
        self.reload_rules()
        stale = CONF.automation.stale_after_seconds
        with self._lock:
            for key, st in list(self._states.items()):
                rule = self._rules.get(key[0])
                if rule is None:
                    continue
                before = dict((k, st.get(k)) for k in STATE_FIELDS)
                effects = engine.on_sweep(rule, st, now, stale)
                self._apply(rule, key, st, before, effects, now)
        utcnow = timeutils.utcnow()
        for run in self.dbapi.get_automation_run_list(
                filters={'status': [engine.AWAITING, engine.APPROVED]}):
            if run.status == engine.AWAITING and run.expires_at and \
                    run.expires_at <= utcnow:
                self._expire(run.uuid)
            elif run.status == engine.APPROVED and run.updated_at and \
                    (utcnow - run.updated_at).total_seconds() > 10:
                self._submit(run.uuid)   # its control message was lost

    # ------------------------------------------------------------ RabbitMQ

    def _listen_loop(self):
        import kombu
        o = CONF.automation
        backoff = 1
        while not self._stop.is_set():
            try:
                with kombu.Connection(clients._amqp_url(),
                                      heartbeat=30) as conn:
                    events_ex = kombu.Exchange(o.events_exchange,
                                               type='direct', durable=True)
                    # Old telemetry is worthless for a decision: events
                    # that waited more than a minute (conductor down) are
                    # dropped by RabbitMQ. Fixed on purpose: changing a
                    # queue argument later makes RabbitMQ refuse the queue.
                    q_events = kombu.Queue(
                        o.events_queue, exchange=events_ex,
                        routing_key=o.events_routing_key, durable=True,
                        queue_arguments={'x-message-ttl': EVENT_TTL_MS})
                    q_ctrl = kombu.Queue(o.control_queue, durable=True)
                    with conn.Consumer([q_events],
                                       on_message=self._on_event_message,
                                       prefetch_count=100), \
                            conn.Consumer([q_ctrl],
                                          on_message=self._on_control_message,
                                          prefetch_count=10):
                        LOG.info('automation: listening on %s and %s',
                                 o.events_queue, o.control_queue)
                        backoff = 1
                        # After a reconnect, the next report of each machine
                        # carries its full telemetry again: nothing to
                        # re-read, the state heals on its own.
                        while not self._stop.is_set():
                            try:
                                conn.drain_events(timeout=1)
                            except socket.timeout:
                                conn.heartbeat_check()
            except Exception as exc:
                if self._stop.is_set():
                    return
                LOG.warning('automation: RabbitMQ connection lost (%s); '
                            'retrying in %ss', exc, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 30)

    def _on_event_message(self, message):
        try:
            self.handle_twin_event(message.body)
        except Exception:
            LOG.exception('automation: twin event not processed')
        finally:
            message.ack()

    def _on_control_message(self, message):
        try:
            self.handle_control(message.body)
        except Exception:
            LOG.exception('automation: control message not processed')
        finally:
            message.ack()

    # --------------------------------------------------------------- audit

    def _audit(self, rule, run, action, operator, detail):
        """One record in the audit log (Activity page) per decision and
        per finished run."""
        status = run.status
        outcome = 'failure' if status in (engine.FAILED,) else 'success'
        record = {
            'schema_version': '1.0',
            # milliseconds: a run is fired, written and recorded within
            # one second, and the log must show that order
            'timestamp': timeutils.utcnow().isoformat(
                timespec='milliseconds') + 'Z',
            'operator_name': operator,
            'machine_name': self._names.get(run.source_board_uuid) or
            run.source_board_uuid,
            'machine_action': action,
            'actor': {'type': 'automation', 'id': rule['uuid'],
                      'name': rule['name'], 'project': rule['project_id']},
            'machine': {'id': run.source_board_uuid,
                        'name': self._names.get(run.source_board_uuid) or
                        run.source_board_uuid, 'namespace': None},
            'action': {'verb': run.kind,
                       'target': '/automation/rules/%s' % rule['uuid'],
                       'detail': {'run': run.uuid, 'status': status,
                                  'mode': rule['mode'],
                                  'trigger': run.trigger_snapshot,
                                  'summary': detail},
                       'outcome': outcome, 'status_code': None},
            'source': 'automation',
            'twin_revision': None,
            'correlation_id': run.uuid,
        }
        self._audit_pool.submit(self._publish_audit, record)

    @staticmethod
    def _publish_audit(record):
        if not clients.publish(CONF.automation.audit_queue, record):
            LOG.error('automation: audit record NOT delivered: %s run %s',
                      record['machine_action'], record['correlation_id'])
