"""Carry out the actions of one run on the target boards.

Runs in a worker thread of the conductor. Every (action, target) pair gets
its own result row; a failure on one board never stops the others.

Board actions and plugins go through the conductor's own endpoint, the
same code path as POST /v1/boards/{id}/action and .../plugins, and as
Hedi's scheduled actions. Twin writes go through s4t-twin-api.

Note on the endpoint: some of its methods RETURN an exception (or the
exception module) instead of raising one, so a returned value is checked,
not only caught.
"""

import json
import types

from oslo_log import log as logging

from iotronic.common import exception
from iotronic.conductor.automation import clients
from iotronic.conductor.automation import engine
from iotronic import objects

LOG = logging.getLogger(__name__)

MAX_DETAIL = 1000


def _short(v):
    try:
        s = v if isinstance(v, str) else json.dumps(v, default=str)
    except (TypeError, ValueError):
        s = repr(v)
    return s if len(s) <= MAX_DETAIL else s[:MAX_DETAIL - 1] + '…'


def _check(result):
    """Raise if an endpoint call reported a failure by returning it."""
    if isinstance(result, BaseException):
        raise result
    if isinstance(result, type) and issubclass(result, BaseException):
        raise result()
    if isinstance(result, types.ModuleType):
        raise RuntimeError('the call failed on the conductor')
    return result


class Executor(object):

    def __init__(self, dbapi, endpoint, admin_ctx, webhook_dispatcher):
        self.dbapi = dbapi
        self.endpoint = endpoint
        self.ctx = admin_ctx
        self.webhooks = webhook_dispatcher

    # ------------------------------------------------------------ one run

    def run(self, rule, run_row, board_names, resolver=None):
        """Execute `run_row` (already in status 'running'). Returns
        (final status, summary text). `resolver` turns a selector target
        (fleet, profile, board_type) into the boards of the rule's
        project, at the moment the run executes."""
        plan, every = engine.plan_run(rule, run_row.kind,
                                      run_row.source_board_uuid, resolver)
        if not plan:
            return engine.SUCCEEDED, 'nothing to do'
        if not every:
            return engine.FAILED, ('no board matched the targets (a fleet, '
                                   'profile or type with no board in the '
                                   'rule\'s project?)')
        if len(every) > rule['max_targets']:
            return engine.FAILED, (
                'refused: %d target boards, more than max_targets %d'
                % (len(every), rule['max_targets']))

        allowed = self._boards_in_project(every, rule['project_id'])
        snap = run_row.trigger_snapshot or {}
        oks, fails = 0, 0
        for index, action, targets in plan:
            for target in targets:
                ctx = {
                    'rule.name': rule['name'],
                    'source.uuid': run_row.source_board_uuid,
                    'source.name': board_names.get(run_row.source_board_uuid),
                    'target.uuid': target,
                    'trigger.property': snap.get('property'),
                    'trigger.value': snap.get('value'),
                    'trigger.summary': ', '.join(
                        '%s=%s' % (c.get('property'), c.get('value'))
                        for c in snap.get('conditions') or [snap]),
                    'fired_at': run_row.created_at.replace(
                        microsecond=0).isoformat() + 'Z'
                    if run_row.created_at else None,
                }
                if target not in allowed:
                    ok, detail = False, ('skipped: the board no longer '
                                         'exists or is not in the rule\'s '
                                         'project')
                else:
                    try:
                        ok, detail = self._do(rule, run_row,
                                              engine.render(action, ctx),
                                              target)
                    except Exception as exc:   # never let one board stop the run
                        ok, detail = False, '%s: %s' % (
                            exc.__class__.__name__, exc)
                if ok:
                    oks += 1
                else:
                    fails += 1
                LOG.info('automation run %s: %s on %s -> %s %s',
                         run_row.uuid, action['type'], target,
                         'ok' if ok else 'failed', _short(detail)[:200])
                self.dbapi.add_automation_run_result({
                    'run_uuid': run_row.uuid, 'action_index': index,
                    'action_type': action['type'],
                    'target_board_uuid': target,
                    'status': 'ok' if ok else 'failed',
                    'detail': _short(detail)})
        if fails == 0:
            return engine.SUCCEEDED, '%d action(s) ok' % oks
        if oks == 0:
            return engine.FAILED, '%d action(s) failed' % fails
        return engine.PARTIAL, '%d ok, %d failed' % (oks, fails)

    def _boards_in_project(self, uuids, project_id):
        """{uuid: True} for boards that exist and are in the project. The
        API checked this when the rule was saved; boards can move since."""
        out = {}
        for b in uuids:
            try:
                board = objects.Board.get_by_uuid(self.ctx, b)
            except exception.NotFound:
                continue
            if board.project == project_id:
                out[b] = True
        return out

    # -------------------------------------------------------- one action

    def _do(self, rule, run_row, action, target):
        t = action['type']
        if t == 'twin_desired':
            return clients.twin_set_desired(target, action['properties'],
                                            rule['name'], run_row.uuid)
        if t == 'notify':
            futures = self.webhooks.notify(action.get('event') or
                                           'automation.fired', target)
            return True, 'queued for %d webhook subscriber(s)' % len(futures)
        if t == 'board_action':
            res = _check(self.endpoint.action_board(
                self.ctx, target, action['action'],
                action.get('parameters') or {}))
            return True, res
        if t == 'plugin':
            return self._plugin(action, target)
        if t == 'service':
            res = _check(self.endpoint.action_service(
                self.ctx, action['service'], target, action['action']))
            return True, '%s: %s' % (action['action'], _short(res))
        if t == 'webservice':
            return self._webservice(action, target)
        return False, 'unknown action type %s' % t

    def _webservice(self, action, target):
        """Needs Designate (OpenStack DNS) configured for IoTronic: the
        conductor creates a DNS record for the board."""
        act = action['action']
        if act == 'enable':
            res = _check(self.endpoint.enable_webservice(
                self.ctx, action['dns'], action['zone'], action['email'],
                target))
        elif act == 'disable':
            res = _check(self.endpoint.disable_webservice(self.ctx, target))
        else:
            from iotronic.conductor import endpoints as endp
            wbs = objects.Webservice(self.ctx, name=action['name'],
                                     port=action['port'],
                                     secure=action.get('secure', True),
                                     board_uuid=target)
            # The endpoint expects what RPC delivers: a serialised object.
            res = _check(self.endpoint.create_webservice(
                self.ctx, endp.serializer.serialize_entity(self.ctx, wbs)))
        return True, 'webservice %s: %s' % (act, _short(res))

    def _plugin(self, action, target):
        plugin = action['plugin']
        notes = []
        if action.get('inject_if_missing'):
            try:
                objects.InjectionPlugin.get(self.ctx, target, plugin)
            except Exception:
                _check(self.endpoint.inject_plugin(
                    self.ctx, plugin, target, bool(action.get('onboot'))))
                notes.append('injected')
        res = _check(self.endpoint.action_plugin(
            self.ctx, plugin, target, action['action'],
            action.get('parameters') or {}))
        notes.append('%s: %s' % (action['action'], _short(res)))
        return True, '; '.join(notes)
