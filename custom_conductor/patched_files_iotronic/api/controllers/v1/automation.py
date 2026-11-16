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
Automated actions API. Design: docs/Automated_Actions.md, section 11.

  GET    /v1/automation-rules                    rules of your project
  POST   /v1/automation-rules                    create
  GET    /v1/automation-rules/{rule}             read
  PATCH  /v1/automation-rules/{rule}             edit (send changed fields)
  DELETE /v1/automation-rules/{rule}             delete
  POST   /v1/automation-rules/{rule}/test        evaluate now on live data,
                                                 change nothing
  GET    /v1/automation-rules/{rule}/runs        firing history

  GET    /v1/automation-runs?status=awaiting_approval   approval queue
  GET    /v1/automation-runs/{run}               one run with its results
  POST   /v1/automation-runs/{run}/approve
  POST   /v1/automation-runs/{run}/reject

The rule document is validated by iotronic.conductor.automation.engine,
the same code the conductor runs. This module adds what needs the caller:
project scope, and the policy of every board, plugin and action the rule
names, checked here at creation because the conductor later runs it with
its own credentials.
"""

import datetime

import pecan
from pecan import rest
import wsme
from wsme import types as wtypes

from oslo_utils import timeutils

from iotronic.api.controllers import base
from iotronic.api.controllers import link
from iotronic.api.controllers.v1 import collection
from iotronic.api.controllers.v1 import types
from iotronic.api.controllers.v1 import utils as api_utils
from iotronic.api import expose
from iotronic.common import exception
from iotronic.common import policy
from iotronic.conductor.automation import clients
from iotronic.conductor.automation import engine
from iotronic.db import api as db_api
from iotronic import objects

dbapi = db_api.get_instance()

RULE_FIELDS = engine.RULE_FIELDS
READONLY = ('uuid', 'project_id', 'owner', 'risk', 'created_at',
            'updated_at')


# ----------------------------------------------------------------- helpers

def _ctx():
    return pecan.request.context


def _cdict(owner=None):
    cdict = _ctx().to_policy_values()
    if owner is not None:
        cdict['owner'] = owner
    return cdict


def _is_admin():
    c = _cdict()
    return policy.check('is_admin', c, c)


def _user_label():
    ctx = _ctx()
    return getattr(ctx, 'user_name', None) or ctx.user_id


def _iso(dt):
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    return dt.replace(microsecond=0).isoformat() + 'Z'


def rule_doc(row):
    """DB row -> the rule document (API field names)."""
    d = row.as_dict()
    d['trigger'] = d.pop('trigger_spec', None)
    return d


def _load_rule(rule_uuid, rule_policy):
    """A rule of the caller's project (others look like they don't exist),
    after checking `rule_policy`."""
    c = _cdict()
    policy.authorize(rule_policy, c, c)
    row = dbapi.get_automation_rule_by_uuid(rule_uuid)
    if row.project_id != _ctx().project_id and not _is_admin():
        raise exception.AutomationRuleNotFound(rule=rule_uuid)
    return row


def _board(board_uuid):
    try:
        return objects.Board.get_by_uuid(_ctx(), board_uuid)
    except exception.NotFound:
        raise exception.InvalidAutomationRule(
            reason='board %s does not exist' % board_uuid)


def _project_boards(project_id):
    return objects.Board.list(_ctx(), filters={'project_id': project_id})


def _infos(project_id, need_profile=False):
    """Board descriptions for engine.select_boards. The profile is a twin
    attribute, read through s4t-twin-api with the operator's own token,
    only when a selector asks for it."""
    out = []
    token = getattr(_ctx(), 'auth_token', None)
    for b in _project_boards(project_id):
        info = {'uuid': b.uuid, 'name': b.name, 'fleet': b.fleet,
                'type': b.type, 'status': b.status, 'profile': None}
        if need_profile:
            try:
                info['profile'] = clients.read_twin(b.uuid, token=token)[1] \
                    .get('profile')
            except Exception:
                pass
        out.append(info)
    return out


def resolver_for(project_id):
    """Selector -> boards of `project_id` matching it now (for showing a
    plan; the conductor resolves again when the run executes)."""
    cache = {}

    def resolve(spec):
        need = 'profile' in spec
        if need not in cache:
            cache[need] = _infos(project_id, need_profile=need)
        return engine.select_boards(spec, cache[need])
    return resolve


def _resolve_fleet(spec, where):
    """A selector may name a fleet; it is stored by uuid, and must be a
    fleet of the caller's project."""
    if not isinstance(spec, dict) or 'fleet' not in spec:
        return
    try:
        fleet = api_utils.get_rpc_fleet(spec['fleet'])
    except Exception:
        raise exception.InvalidAutomationRule(
            reason='%s: fleet %s does not exist' % (where, spec['fleet']))
    if fleet.project != _ctx().project_id and not _is_admin():
        raise exception.InvalidAutomationRule(
            reason='%s: fleet %s is not in your project'
                   % (where, spec['fleet']))
    spec['fleet'] = fleet.uuid


def _authorize_content(rule):
    """Check, as the caller, everything the rule will later do.

    Fills in uuids for plugins, services and fleets named by name.
    Raises InvalidAutomationRule or HTTPForbidden.

    A selector's boards are resolved when a run executes; here the
    policies are checked on every board of the project the selector could
    reach (fleet and board type applied, profile not), a superset of what
    the rule will touch today.
    """
    ctx = _ctx()
    admin = _is_admin()
    boards = {}
    for b in engine.referenced_boards(rule):
        board = _board(b)
        if board.project != ctx.project_id and not admin:
            raise exception.InvalidAutomationRule(
                reason='board %s is not in your project' % b)
        boards[b] = board
    _resolve_fleet(rule.get('source'), 'source')
    cache = {}

    def reachable(spec):
        if 'all' not in cache:
            cache['all'] = list(_project_boards(ctx.project_id))
        loose = dict((k, v) for k, v in spec.items() if k != 'profile')
        return [b for b in cache['all']
                if engine.matches(loose, {'uuid': b.uuid, 'fleet': b.fleet,
                                          'type': b.type})]

    src = rule.get('source')
    if engine.is_selector(src):
        sources = reachable(src)
    else:
        sources = [boards[b] for b in engine.source_boards(rule)]

    for field in ('actions', 'on_clear'):
        for i, a in enumerate(rule.get(field) or []):
            where = '%s[%d]' % (field, i)
            tgt = a.get('target')
            _resolve_fleet(tgt, where + '.target')
            if tgt in (None, 'source'):
                targets = sources
            elif engine.is_selector(tgt):
                targets = reachable(tgt)
            else:
                targets = [boards[b] for b in tgt.get('boards') or []]
            if a['type'] == 'board_action':
                for b in targets:
                    c = _cdict(b.owner)
                    policy.authorize('iot:board_action:post', c, c)
            elif a['type'] == 'plugin':
                try:
                    plugin = api_utils.get_rpc_plugin(a['plugin'])
                except exception.NotFound:
                    raise exception.InvalidAutomationRule(
                        reason='%s: plugin %s does not exist'
                               % (where, a['plugin']))
                a['plugin'] = plugin.uuid
                for b in targets:
                    c = _cdict(b.owner)
                    policy.authorize('iot:plugin_action:post', c, c)
                    if a.get('inject_if_missing'):
                        policy.authorize('iot:plugin_inject:put', c, c)
                if not plugin.public:
                    c = _cdict(plugin.owner)
                    policy.authorize('iot:plugin_action:post', c, c)
            elif a['type'] == 'service':
                try:
                    service = api_utils.get_rpc_service(a['service'])
                except Exception:
                    raise exception.InvalidAutomationRule(
                        reason='%s: service %s does not exist'
                               % (where, a['service']))
                a['service'] = service.uuid
                for b in targets:
                    c = _cdict(b.owner)
                    policy.authorize('iot:service_action:post', c, c)
            elif a['type'] == 'webservice':
                for b in targets:
                    c = _cdict(b.owner)
                    policy.authorize('iot:webservice:create', c, c)

    if rule['mode'] == 'auto' and engine.rule_risk(rule) == 'high':
        c = _cdict()
        if not policy.check('iot:automation_rule:auto_high_risk', c, c):
            raise exception.InvalidAutomationRule(
                reason="this rule has a high-risk action (plugin, reboot, "
                       "agent restart, opening a service or webservice): "
                       "only an admin can set mode 'auto'. Use mode "
                       "'confirm'.")
    return rule


def _validate(data):
    try:
        return engine.validate_rule(data)
    except engine.RuleError as e:
        raise exception.InvalidAutomationRule(reason='; '.join(e.errors))


def _rule_names(uuids):
    names = {}
    for u in set(uuids):
        try:
            names[u] = dbapi.get_automation_rule_by_uuid(u).name
        except exception.NotFound:
            names[u] = None
    return names


RUN_KINDS = ('fire', 'clear')
MAX_SINCE = 366 * 86400


def _run_filters(status=None, kind=None, board=None, since=None, q=None):
    """Run-log filters shared by both run lists. `since`: seconds back from
    now. `q`: text in the run's detail, who decided, or a run uuid prefix."""
    filters = {}
    if status:
        filters['status'] = [x for x in status.split(',') if x][:12]
    if kind:
        if kind not in RUN_KINDS:
            raise exception.InvalidParameterValue(
                'kind: one of %s' % ', '.join(RUN_KINDS))
        filters['kind'] = kind
    if board:
        filters['source_board_uuid'] = board
    if since is not None:
        if not 0 < since <= MAX_SINCE:
            raise exception.InvalidParameterValue(
                'since: seconds, 1 to %d' % MAX_SINCE)
        filters['created_after'] = timeutils.utcnow() - \
            datetime.timedelta(seconds=since)
    if q:
        filters['q'] = q.strip()[:100]
    return filters


def _next_marker(rows, limit):
    """The marker of the next (older) page, or None on the last page."""
    return rows[-1].uuid if rows and limit and len(rows) >= limit else None


def run_doc(row, rule_names=None, results=False, rule=None):
    d = {
        'uuid': row.uuid, 'rule_uuid': row.rule_uuid,
        'rule_name': (rule_names or {}).get(row.rule_uuid),
        'source_board_uuid': row.source_board_uuid, 'kind': row.kind,
        'status': row.status, 'trigger': row.trigger_snapshot or {},
        'fire_run_uuid': row.fire_run_uuid,
        'expires_at': _iso(row.expires_at),
        'decided_by': row.decided_by, 'decided_at': _iso(row.decided_at),
        'created_at': _iso(row.created_at),
        'started_at': _iso(row.started_at),
        'finished_at': _iso(row.finished_at), 'detail': row.detail,
    }
    if results:
        d['results'] = [{
            'action_index': r.action_index, 'action_type': r.action_type,
            'target_board_uuid': r.target_board_uuid, 'status': r.status,
            'detail': r.detail, 'at': _iso(r.created_at)}
            for r in dbapi.get_automation_run_results(row.uuid)]
    if rule is not None:
        # What will run, for an operator deciding on an approval.
        plan, every = engine.plan_run(rule, row.kind, row.source_board_uuid,
                                      resolver_for(rule['project_id']))
        d['plan'] = [{'action_index': i, 'type': a['type'],
                      'action': a.get('action'), 'targets': t,
                      'risk': engine.action_risk(a),
                      'summary': _summary(a)} for i, a, t in plan]
    return d


def _describe_trigger(t):
    if t.get('type') == 'event':
        text = 'board goes %s' % engine.EVENTS.get(t.get('event'), '?')
        if t.get('for_seconds'):
            text += ' for %ss' % t['for_seconds']
        return text
    joiner = ' AND ' if t.get('match', 'all') == 'all' else ' OR '
    text = joiner.join('%s %s %r' % (c['property'], c['op'], c['value'])
                       for c in engine.conditions(t))
    if t.get('for_seconds'):
        text += ' for %ss' % t['for_seconds']
    return text


def _summary(a):
    t = a['type']
    if t == 'twin_desired':
        return 'set ' + ', '.join('%s = %s' % (k, v) for k, v in
                                  sorted(a['properties'].items()))
    if t == 'plugin':
        return '%s%s' % (a['action'], ' (inject if missing)'
                         if a.get('inject_if_missing') else '')
    if t == 'board_action':
        return a['action']
    if t == 'notify':
        return 'notify %s' % a.get('event')
    if t == 'service':
        return '%s %s' % (a['action'], _service_name(a.get('service')))
    if t == 'webservice':
        if a['action'] == 'create':
            return 'publish port %s as webservice %s' % (a.get('port'),
                                                         a.get('name'))
        return 'webservice %s' % a['action']
    return t


def _service_name(uuid):
    try:
        return objects.Service.get_by_uuid(_ctx(), uuid).name
    except Exception:
        return uuid


# ------------------------------------------------------------------- types

class AutomationRule(base.APIBase):
    """API representation of an automation rule."""

    uuid = types.uuid
    name = wsme.wsattr(wtypes.text)
    description = wsme.wsattr(wtypes.text)
    project_id = wsme.wsattr(wtypes.text, readonly=True)
    owner = wsme.wsattr(wtypes.text, readonly=True)
    source = types.jsontype
    trigger = types.jsontype
    actions = types.jsontype
    on_clear = types.jsontype
    mode = wsme.wsattr(wtypes.text)
    cooldown_seconds = wsme.wsattr(int)
    approval_timeout = wsme.wsattr(int)
    max_targets = wsme.wsattr(int)
    priority = wsme.wsattr(int)
    enabled = types.boolean
    risk = wsme.wsattr(wtypes.text, readonly=True)
    created_at = wsme.wsattr(datetime.datetime, readonly=True)
    updated_at = wsme.wsattr(datetime.datetime, readonly=True)
    links = wsme.wsattr([link.Link], readonly=True)

    _FIELDS = RULE_FIELDS + READONLY

    def __init__(self, **kwargs):
        self.fields = []
        for k in self._FIELDS:
            if not hasattr(self, k):
                continue
            self.fields.append(k)
            setattr(self, k, kwargs.get(k, wtypes.Unset))

    @classmethod
    def from_row(cls, row):
        d = rule_doc(row)
        d['risk'] = engine.rule_risk(d)
        r = cls(**dict((k, v) for k, v in d.items() if k in cls._FIELDS))
        url = pecan.request.public_url
        r.links = [
            link.Link.make_link('self', url, 'automation-rules', row.uuid),
            link.Link.make_link('bookmark', url, 'automation-rules',
                                row.uuid, bookmark=True)]
        return r

    def writable(self):
        """The fields the client sent, minus read-only ones."""
        d = self.as_dict()
        return dict((k, v) for k, v in d.items()
                    if k in RULE_FIELDS and v is not None)


class AutomationRuleCollection(collection.Collection):
    rules = [AutomationRule]

    def __init__(self, **kwargs):
        self._type = 'rules'


# ------------------------------------------------------------- controllers

class AutomationRulesController(rest.RestController):
    """/v1/automation-rules"""

    _custom_actions = {
        'test': ['POST'],
        'runs': ['GET'],
    }

    @expose.expose(AutomationRuleCollection, types.uuid, int, wtypes.text,
                   wtypes.text)
    def get_all(self, marker=None, limit=None, sort_key='id',
                sort_dir='asc'):
        """Rules of your project."""
        c = _cdict()
        policy.authorize('iot:automation_rule:get', c, c)
        limit = api_utils.validate_limit(limit)
        sort_dir = api_utils.validate_sort_dir(sort_dir)
        marker_row = dbapi.get_automation_rule_by_uuid(marker) \
            if marker else None
        rows = dbapi.get_automation_rule_list(
            filters={'project_id': _ctx().project_id}, limit=limit,
            marker=marker_row, sort_key=sort_key, sort_dir=sort_dir)
        coll = AutomationRuleCollection()
        coll.rules = [AutomationRule.from_row(r) for r in rows]
        coll.next = coll.get_next(limit, url='automation-rules',
                                  sort_key=sort_key, sort_dir=sort_dir)
        return coll

    @expose.expose(AutomationRule, types.uuid)
    def get_one(self, rule_uuid):
        return AutomationRule.from_row(
            _load_rule(rule_uuid, 'iot:automation_rule:get'))

    @expose.expose(AutomationRule, body=AutomationRule, status_code=201)
    def post(self, rule):
        """Create a rule. See docs/Automated_Actions.md for the document."""
        c = _cdict()
        policy.authorize('iot:automation_rule:create', c, c)
        doc = _authorize_content(_validate(rule.writable()))
        doc['project_id'] = _ctx().project_id
        doc['owner'] = _ctx().user_id
        row = dbapi.create_automation_rule(doc)
        clients.notify_conductor('rules_changed', rule=row.uuid)
        return AutomationRule.from_row(row)

    @expose.expose(AutomationRule, types.uuid, body=AutomationRule,
                   status_code=200)
    def patch(self, rule_uuid, rule):
        """Change some fields. The whole result is validated again."""
        row = _load_rule(rule_uuid, 'iot:automation_rule:update')
        current = rule_doc(row)
        merged = dict((k, current.get(k)) for k in RULE_FIELDS)
        merged.update(rule.writable())
        doc = _authorize_content(_validate(merged))
        dbapi.update_automation_rule(rule_uuid, doc)
        if doc['trigger'] != current.get('trigger'):
            # A different condition: start every machine from scratch.
            dbapi.delete_automation_states(rule_uuid)
        else:
            dbapi.delete_automation_states(
                rule_uuid, keep_boards=engine.source_boards(doc))
        clients.notify_conductor('rules_changed', rule=rule_uuid)
        return AutomationRule.from_row(
            dbapi.get_automation_rule_by_uuid(rule_uuid))

    @expose.expose(None, types.uuid, status_code=204)
    def delete(self, rule_uuid):
        _load_rule(rule_uuid, 'iot:automation_rule:delete')
        dbapi.destroy_automation_rule(rule_uuid)
        clients.notify_conductor('rules_changed', rule=rule_uuid)

    @expose.expose(types.jsontype, types.uuid)
    def test(self, rule_uuid):
        """Evaluate the rule now, on live twin values. Runs nothing."""
        row = _load_rule(rule_uuid, 'iot:automation_rule:get')
        rule = rule_doc(row)
        t = rule['trigger']
        states = dict((s.board_uuid, s.state)
                      for s in dbapi.get_automation_states(rule_uuid))
        boards = []
        src = rule.get('source')
        if engine.is_selector(src):
            watched = resolver_for(row.project_id)(src)
        else:
            watched = engine.source_boards(rule)
        if engine.is_event_rule(rule):
            want = engine.EVENTS.get(t.get('event'))
            infos = dict((i['uuid'], i) for i in _infos(row.project_id))
            for b in watched:
                st = (infos.get(b) or {}).get('status')
                boards.append({'uuid': b, 'name': (infos.get(b) or {})
                               .get('name'), 'value': st,
                               'state': states.get(b, engine.ARMED),
                               'condition': st == want,
                               'conditions': [{'property': 'status',
                                               'op': '==', 'threshold': want,
                                               'value': st,
                                               'result': st == want}]})
            watched = []
        for b in watched:
            entry = {'uuid': b, 'state': states.get(b, engine.ARMED)}
            try:
                props, attrs, modified = clients.read_twin(
                    b, token=getattr(_ctx(), 'auth_token', None))
            except Exception as exc:
                entry['error'] = 'twin unreadable: %s' % exc
                boards.append(entry)
                continue
            entry['name'] = attrs.get('boardName')
            entry['twin_revision'] = modified
            if props is None:
                entry['error'] = 'no telemetry reported yet'
            else:
                # Each condition with its value now, then the combined result
                # the engine would see (engine.evaluate: all / any).
                entry['conditions'] = []
                for c in engine.conditions(t):
                    value = props.get(c['property'])
                    res = engine.compare(c['op'], value, c['value'])
                    item = {'property': c['property'], 'op': c['op'],
                            'threshold': c['value'], 'value': value,
                            'result': res}
                    if res is None:
                        item['error'] = (
                            'property not reported' if value is None else
                            'value %r cannot be compared with %r'
                            % (value, c['value']))
                    entry['conditions'].append(item)
                entry['value'] = entry['conditions'][0]['value']
                entry['condition'] = engine.evaluate(t, props)
                if entry['condition'] is None:
                    entry['error'] = '; '.join(
                        '%s: %s' % (i['property'], i['error'])
                        for i in entry['conditions'] if i.get('error')) or \
                        'cannot be decided'
            boards.append(entry)
        plan, _ = engine.plan_run(rule, 'fire', '<the machine that fires>',
                                  resolver_for(row.project_id))
        return {
            'rule_uuid': rule_uuid, 'enabled': rule['enabled'],
            'mode': rule['mode'], 'risk': engine.rule_risk(rule),
            'condition': _describe_trigger(t),
            'boards': boards,
            'watches_selector': engine.is_selector(src),
            'actions': [{'action_index': i, 'type': a['type'],
                         'summary': _summary(a), 'targets': tg,
                         'risk': engine.action_risk(a)}
                        for i, a, tg in plan],
            'automation_enabled': clients.CONF.automation.enabled,
        }

    @expose.expose(types.jsontype, types.uuid, wtypes.text, int,
                   wtypes.text, types.uuid, int, wtypes.text, types.uuid)
    def runs(self, rule_uuid, status=None, limit=None, kind=None,
             board=None, since=None, q=None, marker=None):
        """Run log of one rule, newest first, with the filters of
        _run_filters. `next_marker` is set when older runs exist."""
        row = _load_rule(rule_uuid, 'iot:automation_rule:get')
        filters = _run_filters(status, kind, board, since, q)
        filters['rule_uuid'] = rule_uuid
        limit = api_utils.validate_limit(limit)
        rows = dbapi.get_automation_run_list(filters=filters, limit=limit,
                                             marker=marker)
        names = {rule_uuid: row.name}
        return {'runs': [run_doc(r, names, results=True) for r in rows],
                'next_marker': _next_marker(rows, limit)}


class AutomationRunsController(rest.RestController):
    """/v1/automation-runs"""

    _custom_actions = {
        'approve': ['POST'],
        'reject': ['POST'],
    }

    def _load(self, run_uuid, run_policy):
        c = _cdict()
        policy.authorize(run_policy, c, c)
        run = dbapi.get_automation_run_by_uuid(run_uuid)
        try:
            rule_row = dbapi.get_automation_rule_by_uuid(run.rule_uuid)
        except exception.NotFound:
            raise exception.AutomationRunNotFound(run=run_uuid)
        if rule_row.project_id != _ctx().project_id and not _is_admin():
            raise exception.AutomationRunNotFound(run=run_uuid)
        return run, rule_row

    @expose.expose(types.jsontype, wtypes.text, types.uuid, int,
                   wtypes.text, types.uuid, int, wtypes.text, types.uuid,
                   types.boolean)
    def get_all(self, status=None, rule=None, limit=None, kind=None,
                board=None, since=None, q=None, marker=None, decided=None):
        """Runs of your project, newest first. ?status=awaiting_approval
        is the approval queue; it includes what each run will do.
        ?decided=true lists runs an operator answered (or that expired or
        were withdrawn)."""
        c = _cdict()
        policy.authorize('iot:automation_run:get', c, c)
        filters = _run_filters(status, kind, board, since, q)
        filters['project_id'] = _ctx().project_id
        if decided:
            filters['decided'] = True
        if rule:
            filters['rule_uuid'] = rule
        limit = api_utils.validate_limit(limit)
        rows = dbapi.get_automation_run_list(filters=filters, limit=limit,
                                             marker=marker)
        rules = {}
        for r in rows:
            if r.rule_uuid not in rules:
                try:
                    rules[r.rule_uuid] = rule_doc(
                        dbapi.get_automation_rule_by_uuid(r.rule_uuid))
                except exception.NotFound:
                    rules[r.rule_uuid] = None
        names = dict((u, d and d['name']) for u, d in rules.items())
        out = []
        for r in rows:
            show_plan = r.status == engine.AWAITING and rules.get(r.rule_uuid)
            out.append(run_doc(r, names,
                               results=r.status not in (engine.AWAITING,),
                               rule=rules[r.rule_uuid] if show_plan
                               else None))
        return {'runs': out, 'next_marker': _next_marker(rows, limit)}

    @expose.expose(types.jsontype, types.uuid)
    def get_one(self, run_uuid):
        run, rule_row = self._load(run_uuid, 'iot:automation_run:get')
        return run_doc(run, {rule_row.uuid: rule_row.name}, results=True,
                       rule=rule_doc(rule_row))

    def _decide(self, run_uuid, approve):
        run, rule_row = self._load(run_uuid, 'iot:automation_run:approve')
        now = timeutils.utcnow()
        if run.status == engine.AWAITING and run.expires_at is not None \
                and run.expires_at <= now:
            dbapi.transition_automation_run(
                run_uuid, [engine.AWAITING],
                {'status': engine.EXPIRED, 'finished_at': now,
                 'detail': 'nobody answered in time'})
            run = dbapi.get_automation_run_by_uuid(run_uuid)
        ok = dbapi.transition_automation_run(
            run_uuid, [engine.AWAITING],
            {'status': engine.APPROVED if approve else engine.REJECTED,
             'decided_by': _user_label(), 'decided_at': now,
             'finished_at': None if approve else now})
        if not ok:
            run = dbapi.get_automation_run_by_uuid(run_uuid)
            raise exception.AutomationRunNotAwaiting(run=run_uuid,
                                                     status=run.status)
        clients.notify_conductor('run_decided', run=run_uuid)
        return run_doc(dbapi.get_automation_run_by_uuid(run_uuid),
                       {rule_row.uuid: rule_row.name})

    @expose.expose(types.jsontype, types.uuid)
    def approve(self, run_uuid):
        """Approve a run waiting for confirmation: it runs right away."""
        return self._decide(run_uuid, True)

    @expose.expose(types.jsontype, types.uuid)
    def reject(self, run_uuid):
        """Reject a run waiting for confirmation: nothing runs."""
        return self._decide(run_uuid, False)
