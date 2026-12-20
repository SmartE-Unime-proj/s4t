"""Pure rule logic for automated actions.

Nothing in this module touches the network, the database or a clock: time
is passed in as epoch seconds. That keeps every decision unit testable, and
lets the API import the same validation the conductor relies on.

Must stay compatible with Python 3.6 (the conductor image): no walrus, no
dataclasses, no f-string '=' specifier.

Vocabulary (see docs/Automated_Actions.md, section 5):

    rule       source + trigger + actions (+ on_clear) + policy
    trigger    one or more conditions on the watched machine's twin
               properties, combined with match 'all' (AND) or 'any' (OR),
               held for for_seconds; each condition may have a clear_value
    trigger    or an event: a board going offline or online
    action     notify | twin_desired | board_action | plugin | service |
               webservice
    selector   {"boards": [...]} | {"fleet": ...} | {"profile": ...} |
               {"board_type": ...}, keys combined with AND
    target     "source" | a selector
    state      armed -> pending -> fired -> (cooldown) -> armed
"""

import copy
import json
import re
import uuid as uuidlib

# ---------------------------------------------------------------- catalogue

OPS = ('>', '>=', '<', '<=', '==', '!=')
NUMERIC_ONLY_OPS = ('>', '>=', '<', '<=')

MODES = ('auto', 'confirm')

TRIGGER_TYPES = ('threshold', 'event')
PHASE2_TRIGGERS = ()
# Board status transitions, from the conductor's status watcher.
EVENTS = {'board.offline': 'offline', 'board.online': 'online'}
# The pseudo-property an event trigger is evaluated on. Not a twin property
# (those cannot start with '@'), so a threshold rule can never name it.
STATUS_PROPERTY = '@status'

ACTION_TYPES = ('notify', 'twin_desired', 'board_action', 'plugin',
                'service', 'webservice')
PHASE2_ACTIONS = ()
SERVICE_ACTIONS = ('ServiceEnable', 'ServiceDisable', 'ServiceRestore')
# Webservices need Designate (OpenStack DNS) configured for IoTronic.
WEBSERVICE_ACTIONS = ('enable', 'disable', 'create')
SELECTOR_KEYS = ('boards', 'fleet', 'profile', 'board_type')
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,254}$')

# Only the board actions an automated rule may run. DeviceNetConfig,
# DeviceUpgradeLR and DevicePkgOperation exist in IoTronic but change a
# board's software or network: not something to do automatically.
BOARD_ACTIONS = ('DevicePing', 'DeviceEcho', 'DeviceRestartLR',
                 'DeviceReboot')
PLUGIN_ACTIONS = ('PluginStart', 'PluginCall', 'PluginStop')
NOTIFY_EVENTS = ('automation.fired', 'automation.cleared')

RISK = {
    ('notify', None): 'low',
    ('twin_desired', None): 'low',
    ('board_action', 'DevicePing'): 'low',
    ('board_action', 'DeviceEcho'): 'low',
    ('board_action', 'DeviceRestartLR'): 'high',
    ('board_action', 'DeviceReboot'): 'high',
    ('plugin', 'PluginStart'): 'high',
    ('plugin', 'PluginCall'): 'high',
    ('plugin', 'PluginStop'): 'medium',
    # opening a port on a board is the risky direction; closing it is not
    ('service', 'ServiceEnable'): 'high',
    ('service', 'ServiceDisable'): 'low',
    ('service', 'ServiceRestore'): 'medium',
    ('webservice', 'enable'): 'high',
    ('webservice', 'create'): 'high',
    ('webservice', 'disable'): 'medium',
}
ACTION_FIELD_TYPES = ('board_action', 'plugin', 'service', 'webservice')

TEMPLATE_KEYS = ('rule.name', 'source.uuid', 'source.name', 'target.uuid',
                 'trigger.property', 'trigger.value', 'trigger.summary',
                 'fired_at')
TEMPLATE_RE = re.compile(r'\{\{\s*([a-z_.]+)\s*\}\}')

PROP_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')
UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-'
                     r'[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

MIN_COOLDOWN = 30
# Flap protection. A problem that was fixed (the trigger cleared) and comes
# back is a NEW problem: the rule reacts to it at once. Only a rule that
# already fired MAX_BURST times within cooldown_seconds on one machine
# pauses, until the oldest of those fires leaves the window. This stops a
# loop (an operator and a rule undoing each other, a flapping sensor)
# without delaying a real repeat of the problem.
MAX_BURST = 3
DEFAULTS = {
    'cooldown_seconds': 300,
    'approval_timeout': 600,
    'max_targets': 20,
    'priority': 0,
    'enabled': True,
}
MAX_ACTIONS = 10
MAX_CONDITIONS = 10
MATCHES = ('all', 'any')
MAX_FOR_SECONDS = 86400

# trigger states
ARMED, PENDING, FIRED, COOLDOWN = 'armed', 'pending', 'fired', 'cooldown'
STATES = (ARMED, PENDING, FIRED, COOLDOWN)

# run statuses
AWAITING, APPROVED, RUNNING = 'awaiting_approval', 'approved', 'running'
SUCCEEDED, PARTIAL, FAILED = 'succeeded', 'partial', 'failed'
REJECTED, EXPIRED, CANCELLED = 'rejected', 'expired', 'cancelled'
RUN_STATUSES = (AWAITING, APPROVED, RUNNING, SUCCEEDED, PARTIAL, FAILED,
                REJECTED, EXPIRED, CANCELLED)
OPEN_STATUSES = (AWAITING, APPROVED, RUNNING)
EXECUTED_STATUSES = (SUCCEEDED, PARTIAL)


class RuleError(ValueError):
    """A rule failed validation. `errors` lists every problem found."""

    def __init__(self, errors):
        self.errors = list(errors)
        super(RuleError, self).__init__('; '.join(self.errors))


def is_number(v):
    # bool is a subclass of int in Python: True must never compare as 1.
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_uuid(v):
    return isinstance(v, str) and bool(UUID_RE.match(v))


# --------------------------------------------------------------- validation

def _check_keys(obj, allowed, where, errors):
    for k in obj:
        if k not in allowed:
            errors.append("%s: unknown field '%s'" % (where, k))


def _validate_condition(c, where, errors):
    if not isinstance(c, dict):
        errors.append('%s: must be an object' % where)
        return None
    _check_keys(c, ('property', 'op', 'value', 'clear_value'), where, errors)
    out = {}
    prop = c.get('property')
    if not isinstance(prop, str) or not PROP_RE.match(prop):
        errors.append('%s.property: required, a twin property name' % where)
    out['property'] = prop
    op = c.get('op')
    if op not in OPS:
        errors.append('%s.op: one of %s' % (where, ', '.join(OPS)))
    out['op'] = op
    if 'value' not in c:
        errors.append('%s.value: required' % where)
    value = c.get('value')
    if not (is_number(value) or isinstance(value, (bool, str))):
        errors.append('%s.value: a number, a boolean or text' % where)
    elif op in NUMERIC_ONLY_OPS and not is_number(value):
        errors.append("%s.value: '%s' needs a number" % (where, op))
    out['value'] = value
    if c.get('clear_value') is not None:
        cv = c['clear_value']
        if op not in NUMERIC_ONLY_OPS:
            errors.append("%s.clear_value: only with >, >=, <, <=" % where)
        elif not is_number(cv):
            errors.append('%s.clear_value: a number' % where)
        elif is_number(value):
            if op in ('>', '>=') and cv > value:
                errors.append('%s.clear_value: must not be above value '
                              'for %s' % (where, op))
            if op in ('<', '<=') and cv < value:
                errors.append('%s.clear_value: must not be below value '
                              'for %s' % (where, op))
        out['clear_value'] = cv
    else:
        out['clear_value'] = None
    return out


def _validate_trigger(t, errors):
    """Accepts the multi-condition form

        {"type": "threshold", "match": "all", "for_seconds": 10,
         "conditions": [{"property": ..., "op": ..., "value": ...,
                         "clear_value": ...}, ...]}

    and the single-condition shorthand (property/op/value/clear_value at
    the top level, as in the first version). Always returns the
    multi-condition form."""
    if not isinstance(t, dict):
        errors.append('trigger: must be an object')
        return None
    ttype = t.get('type', 'threshold')
    if ttype in PHASE2_TRIGGERS:
        errors.append("trigger: type '%s' is planned for phase 2 and not "
                      "available yet" % ttype)
        return None
    if ttype not in TRIGGER_TYPES:
        errors.append("trigger: unknown type '%s'" % ttype)
        return None
    if ttype == 'event':
        _check_keys(t, ('type', 'event', 'for_seconds'), 'trigger', errors)
        ev = t.get('event')
        if ev not in EVENTS:
            errors.append('trigger.event: one of %s' % ', '.join(sorted(EVENTS)))
        fs = t.get('for_seconds', 0)
        if not is_number(fs) or fs < 0 or fs > MAX_FOR_SECONDS:
            errors.append('trigger.for_seconds: a number from 0 to %d'
                          % MAX_FOR_SECONDS)
        # Stored with its equivalent condition, so the engine evaluates an
        # event exactly like a threshold: "status == offline", held for
        # for_seconds, over when the board is back.
        return {'type': 'event', 'event': ev, 'match': 'all',
                'for_seconds': fs,
                'conditions': [{'property': STATUS_PROPERTY, 'op': '==',
                                'value': EVENTS.get(ev), 'clear_value': None}]}
    out = {'type': ttype}
    if 'conditions' in t:
        _check_keys(t, ('type', 'match', 'conditions', 'for_seconds'),
                    'trigger', errors)
        conds = t.get('conditions')
        if not isinstance(conds, list) or not conds:
            errors.append('trigger.conditions: a non-empty list')
            conds = []
        if len(conds) > MAX_CONDITIONS:
            errors.append('trigger.conditions: at most %d' % MAX_CONDITIONS)
        out['conditions'] = [
            c for c in (_validate_condition(c, 'trigger.conditions[%d]' % i,
                                            errors)
                        for i, c in enumerate(conds)) if c is not None]
    else:
        _check_keys(t, ('type', 'match', 'property', 'op', 'value',
                        'for_seconds', 'clear_value'), 'trigger', errors)
        single = dict((k, t[k]) for k in ('property', 'op', 'value',
                                          'clear_value') if k in t)
        c = _validate_condition(single, 'trigger', errors)
        out['conditions'] = [c] if c is not None else []
    match = t.get('match', 'all')
    if match not in MATCHES:
        errors.append("trigger.match: 'all' (every condition) or 'any' "
                      "(at least one)")
    out['match'] = match
    fs = t.get('for_seconds', 0)
    if not is_number(fs) or fs < 0 or fs > MAX_FOR_SECONDS:
        errors.append('trigger.for_seconds: a number from 0 to %d'
                      % MAX_FOR_SECONDS)
    out['for_seconds'] = fs
    return out


def _validate_boards(spec, where, errors):
    boards = spec.get('boards')
    if not isinstance(boards, list) or not boards:
        errors.append('%s.boards: a non-empty list of board uuids' % where)
        return []
    bad = [b for b in boards if not is_uuid(b)]
    if bad:
        errors.append('%s.boards: not board uuids: %s'
                      % (where, ', '.join(str(b) for b in bad[:5])))
    # keep order, drop duplicates
    seen, out = set(), []
    for b in boards:
        if b not in seen:
            seen.add(b)
            out.append(b)
    return out


def _validate_selector(spec, where, errors, allow_source):
    """"source" (targets only), or an object with any of
    boards / fleet / profile / board_type, all of which must match."""
    if spec == 'source':
        if not allow_source:
            errors.append('%s: "source" is only valid as an action target'
                          % where)
        return 'source'
    if not isinstance(spec, dict):
        errors.append('%s: "source" or an object with boards, fleet, '
                      'profile or board_type' % where)
        return None
    _check_keys(spec, SELECTOR_KEYS, where, errors)
    if not any(k in spec for k in SELECTOR_KEYS):
        errors.append('%s: give at least one of %s'
                      % (where, ', '.join(SELECTOR_KEYS)))
        return None
    out = {}
    if 'boards' in spec:
        out['boards'] = _validate_boards(spec, where, errors)
    for k in ('fleet', 'profile', 'board_type'):
        if k in spec:
            v = spec[k]
            if not isinstance(v, str) or not NAME_RE.match(v):
                errors.append('%s.%s: a name or uuid' % (where, k))
            out[k] = v
    return out


def is_selector(spec):
    """True for a selector resolved at run time (fleet, profile or
    board_type), False for "source" or a plain list of boards."""
    return isinstance(spec, dict) and any(
        k in spec for k in ('fleet', 'profile', 'board_type'))


def matches(spec, info):
    """Does a board match a selector? `info` describes the board:
    uuid, fleet, profile, type. Every key of the selector must match."""
    if not isinstance(spec, dict) or not info:
        return False
    if 'boards' in spec and info.get('uuid') not in spec['boards']:
        return False
    if 'fleet' in spec and info.get('fleet') != spec['fleet']:
        return False
    if 'profile' in spec and info.get('profile') != spec['profile']:
        return False
    if 'board_type' in spec and info.get('type') != spec['board_type']:
        return False
    return True


def _templates_in(obj):
    if isinstance(obj, str):
        return TEMPLATE_RE.findall(obj)
    if isinstance(obj, dict):
        out = []
        for k, v in obj.items():
            out.extend(_templates_in(k))
            out.extend(_templates_in(v))
        return out
    if isinstance(obj, list):
        out = []
        for v in obj:
            out.extend(_templates_in(v))
        return out
    return []


def _json_ok(obj):
    try:
        json.dumps(obj)
        return True
    except (TypeError, ValueError):
        return False


def _validate_action(a, where, errors):
    if not isinstance(a, dict):
        errors.append('%s: must be an object' % where)
        return None
    atype = a.get('type')
    if atype in PHASE2_ACTIONS:
        errors.append("%s: type '%s' is planned for phase 2 and not "
                      "available yet" % (where, atype))
        return None
    if atype not in ACTION_TYPES:
        errors.append("%s.type: one of %s" % (where, ', '.join(ACTION_TYPES)))
        return None
    out = {'type': atype,
           'target': _validate_selector(a.get('target', 'source'),
                                        where + '.target', errors, True)}
    if atype == 'notify':
        _check_keys(a, ('type', 'target', 'event', 'message'), where, errors)
        ev = a.get('event', 'automation.fired')
        if ev not in NOTIFY_EVENTS:
            errors.append('%s.event: one of %s' % (where,
                                                   ', '.join(NOTIFY_EVENTS)))
        out['event'] = ev
        msg = a.get('message')
        if msg is not None and not isinstance(msg, str):
            errors.append('%s.message: text' % where)
        out['message'] = msg
    elif atype == 'twin_desired':
        _check_keys(a, ('type', 'target', 'properties'), where, errors)
        props = a.get('properties')
        if not isinstance(props, dict) or not props:
            errors.append('%s.properties: a non-empty object of '
                          'property: value' % where)
            props = {}
        for k, v in props.items():
            if not PROP_RE.match(str(k)):
                errors.append("%s.properties: '%s' is not a property name"
                              % (where, k))
            if not (is_number(v) or isinstance(v, (bool, str))):
                errors.append("%s.properties.%s: a number, a boolean or "
                              "text" % (where, k))
        out['properties'] = props
    elif atype == 'board_action':
        _check_keys(a, ('type', 'target', 'action', 'parameters'), where,
                    errors)
        act = a.get('action')
        if act not in BOARD_ACTIONS:
            errors.append('%s.action: one of %s'
                          % (where, ', '.join(BOARD_ACTIONS)))
        out['action'] = act
        params = a.get('parameters', {})
        if not isinstance(params, dict) or not _json_ok(params):
            errors.append('%s.parameters: an object' % where)
            params = {}
        out['parameters'] = params
    elif atype == 'plugin':
        _check_keys(a, ('type', 'target', 'plugin', 'action', 'parameters',
                        'inject_if_missing', 'onboot'), where, errors)
        plugin = a.get('plugin')
        if not isinstance(plugin, str) or not plugin:
            errors.append('%s.plugin: required, a plugin uuid or name'
                          % where)
        out['plugin'] = plugin
        act = a.get('action')
        if act not in PLUGIN_ACTIONS:
            errors.append('%s.action: one of %s'
                          % (where, ', '.join(PLUGIN_ACTIONS)))
        out['action'] = act
        params = a.get('parameters', {})
        if not isinstance(params, dict) or not _json_ok(params):
            errors.append('%s.parameters: an object' % where)
            params = {}
        out['parameters'] = params
        for flag in ('inject_if_missing', 'onboot'):
            v = a.get(flag, False)
            if not isinstance(v, bool):
                errors.append('%s.%s: true or false' % (where, flag))
            out[flag] = bool(v)
    elif atype == 'service':
        _check_keys(a, ('type', 'target', 'service', 'action'), where,
                    errors)
        svc = a.get('service')
        if not isinstance(svc, str) or not svc:
            errors.append('%s.service: required, a service uuid or name'
                          % where)
        out['service'] = svc
        act = a.get('action')
        if act not in SERVICE_ACTIONS:
            errors.append('%s.action: one of %s'
                          % (where, ', '.join(SERVICE_ACTIONS)))
        out['action'] = act
    elif atype == 'webservice':
        act = a.get('action')
        if act not in WEBSERVICE_ACTIONS:
            errors.append('%s.action: one of %s'
                          % (where, ', '.join(WEBSERVICE_ACTIONS)))
        out['action'] = act
        if act == 'enable':
            _check_keys(a, ('type', 'target', 'action', 'dns', 'zone',
                            'email'), where, errors)
            for k in ('dns', 'zone', 'email'):
                v = a.get(k)
                if not isinstance(v, str) or not v or len(v) > 255:
                    errors.append('%s.%s: required' % (where, k))
                out[k] = v
        elif act == 'create':
            _check_keys(a, ('type', 'target', 'action', 'name', 'port',
                            'secure'), where, errors)
            name = a.get('name')
            if not isinstance(name, str) or not NAME_RE.match(name or ''):
                errors.append('%s.name: required, a webservice name' % where)
            out['name'] = name
            port = a.get('port')
            if not is_number(port) or int(port) != port or \
                    not 1 <= port <= 65535:
                errors.append('%s.port: a port number 1-65535' % where)
            out['port'] = port
            sec = a.get('secure', True)
            if not isinstance(sec, bool):
                errors.append('%s.secure: true or false' % where)
            out['secure'] = bool(sec)
        else:
            _check_keys(a, ('type', 'target', 'action'), where, errors)
    for key in _templates_in(out):
        if key not in TEMPLATE_KEYS:
            errors.append("%s: unknown placeholder {{%s}}; allowed: %s"
                          % (where, key, ', '.join(TEMPLATE_KEYS)))
    return out


def _validate_actions(lst, field, errors, required):
    if lst is None:
        lst = []
    if not isinstance(lst, list):
        errors.append('%s: a list of actions' % field)
        return []
    if required and not lst:
        errors.append('%s: at least one action' % field)
    if len(lst) > MAX_ACTIONS:
        errors.append('%s: at most %d actions' % (field, MAX_ACTIONS))
    out = []
    for i, a in enumerate(lst):
        v = _validate_action(a, '%s[%d]' % (field, i), errors)
        if v is not None:
            out.append(v)
    return out


RULE_FIELDS = ('name', 'description', 'source', 'trigger', 'actions',
               'on_clear', 'mode', 'cooldown_seconds', 'approval_timeout',
               'max_targets', 'priority', 'enabled')


def validate_rule(data):
    """Validate a complete rule and return it normalised (defaults filled).

    Raises RuleError listing every problem, so a form can show them all at
    once. Ownership, project scope and permissions are checked by the API,
    which knows the caller.
    """
    errors = []
    if not isinstance(data, dict):
        raise RuleError(['rule: must be an object'])
    _check_keys(data, RULE_FIELDS, 'rule', errors)
    out = {}
    name = data.get('name')
    if not isinstance(name, str) or not name.strip() or len(name) > 255:
        errors.append('name: required, at most 255 characters')
    out['name'] = (name or '').strip()
    desc = data.get('description')
    if desc is not None and (not isinstance(desc, str) or len(desc) > 1000):
        errors.append('description: text, at most 1000 characters')
    out['description'] = desc
    src = data.get('source')
    if src is None:
        errors.append('source: required')
        out['source'] = None
    else:
        out['source'] = _validate_selector(src, 'source', errors, False)
    out['trigger'] = _validate_trigger(data.get('trigger'), errors) \
        if 'trigger' in data else None
    if 'trigger' not in data:
        errors.append('trigger: required')
    out['actions'] = _validate_actions(data.get('actions'), 'actions',
                                       errors, True)
    out['on_clear'] = _validate_actions(data.get('on_clear'), 'on_clear',
                                        errors, False)
    for key, low in (('cooldown_seconds', MIN_COOLDOWN),
                     ('approval_timeout', 30), ('max_targets', 1),
                     ('priority', -1000)):
        v = data.get(key, DEFAULTS[key])
        if not is_number(v) or int(v) != v or v < low:
            errors.append('%s: a whole number of at least %d' % (key, low))
        out[key] = v
    en = data.get('enabled', True)
    if not isinstance(en, bool):
        errors.append('enabled: true or false')
    out['enabled'] = bool(en)
    mode = data.get('mode')
    if mode is None:
        mode = default_mode(out)
    if mode not in MODES:
        errors.append("mode: 'auto' or 'confirm'")
    out['mode'] = mode
    if errors:
        raise RuleError(errors)
    return out


# --------------------------------------------------------------------- risk

def action_risk(action):
    key = (action['type'], action.get('action')
           if action['type'] in ACTION_FIELD_TYPES else None)
    return RISK.get(key, 'high')


def is_event_rule(rule):
    return (rule.get('trigger') or {}).get('type') == 'event'


def rule_risk(rule):
    order = {'low': 0, 'medium': 1, 'high': 2}
    risks = [action_risk(a) for a in (rule.get('actions') or []) +
             (rule.get('on_clear') or [])]
    return max(risks, key=lambda r: order[r]) if risks else 'low'


def default_mode(rule):
    return 'confirm' if rule_risk(rule) == 'high' else 'auto'


# --------------------------------------------------------------- conditions

def compare(op, actual, expected):
    """True/False, or None when the reported value cannot be compared
    (missing, or of another type than the rule expects)."""
    if is_number(expected):
        if not is_number(actual):
            return None
    elif isinstance(expected, bool):
        if not isinstance(actual, bool) or op not in ('==', '!='):
            return None
    elif isinstance(expected, str):
        if not isinstance(actual, str) or op not in ('==', '!='):
            return None
    else:
        return None
    if op == '>':
        return actual > expected
    if op == '>=':
        return actual >= expected
    if op == '<':
        return actual < expected
    if op == '<=':
        return actual <= expected
    if op == '==':
        return actual == expected
    if op == '!=':
        return actual != expected
    return None


def is_cleared(trigger, actual):
    """Has the value come back far enough to re-arm the rule?

    With clear_value: it must cross back past it (strictly). Without: as
    soon as the condition is false. None when the value is unusable.
    """
    cond = compare(trigger['op'], actual, trigger['value'])
    if cond is None:
        return None
    cv = trigger.get('clear_value')
    if cv is None:
        return not cond
    if trigger['op'] in ('>', '>='):
        return actual < cv
    return actual > cv


def conditions(trigger):
    """The trigger's conditions. Rules saved by the first version store a
    single condition at the top level; they are read the same way."""
    if trigger.get('conditions'):
        return trigger['conditions']
    return [{'property': trigger.get('property'), 'op': trigger.get('op'),
             'value': trigger.get('value'),
             'clear_value': trigger.get('clear_value')}]


def watched_properties(trigger):
    out = []
    for c in conditions(trigger):
        if c['property'] not in out:
            out.append(c['property'])
    return out


def evaluate(trigger, props):
    """Is the trigger's combined condition true for these properties?
    True/False, or None when it cannot be decided from readable data."""
    results = [compare(c['op'], props.get(c['property']), c['value'])
               for c in conditions(trigger)]
    if trigger.get('match', 'all') == 'any':
        if True in results:
            return True
        return None if None in results else False
    if False in results:
        return False
    return None if None in results else True


def trigger_cleared(trigger, props):
    """Has the situation the rule reacted to ended?

    match 'all': it needed every condition, so it is over as soon as ONE
    condition has clearly come back. match 'any': it is over only when
    EVERY condition has come back. None when undecidable."""
    results = [is_cleared(c, props.get(c['property']))
               for c in conditions(trigger)]
    if trigger.get('match', 'all') == 'any':
        if False in results:
            return False
        return None if None in results else True
    if True in results:
        return True
    return None if None in results else False


# ------------------------------------------------------------ trigger state

def new_state():
    return {'state': ARMED, 'since': None, 'last_value': None,
            'last_fired_at': None, 'last_seen': None, 'fire_run': None}


def _snapshot(rule, props, st, now):
    """What the trigger saw: every condition with its value. The first
    condition is repeated at the top level (property/op/threshold/value)
    for single-condition readers and templates."""
    t = rule['trigger']
    held = 0 if st.get('since') is None else max(0, now - st['since'])
    props = props if isinstance(props, dict) else {}
    conds = [{'property': c['property'], 'op': c['op'],
              'threshold': c['value'], 'value': props.get(c['property'])}
             for c in conditions(t)]
    snap = dict(conds[0])
    snap.update({'match': t.get('match', 'all'), 'conditions': conds,
                 'held_seconds': round(held, 1), 'at': now})
    return snap


def _as_props(rule, props):
    """on_value takes the machine's telemetry dict. A bare value is
    accepted for a single-condition rule (first version, and tests)."""
    if isinstance(props, dict):
        return props
    return {conditions(rule['trigger'])[0]['property']: props}


def _recent_fires(rule, st, now):
    """Fire times on this machine still inside the window. Kept in memory
    only: after a conductor restart the window starts empty."""
    w = rule['cooldown_seconds']
    return [t for t in (st.get('recent_fires') or []) if now - t < w]


def cool_end(rule, st, now):
    """When a paused rule may fire again; None when it is not paused."""
    if 'recent_fires' not in st:
        # A cooldown restored from the database (before this process saw
        # any fire): keep it, from the last fire, to be safe.
        last = st.get('last_fired_at')
        end = None if last is None else last + rule['cooldown_seconds']
        return end if end is not None and now < end else None
    recent = _recent_fires(rule, st, now)
    if len(recent) >= MAX_BURST:
        return recent[0] + rule['cooldown_seconds']
    return None


def _arm_or_cool(rule, st, now, effects):
    end = cool_end(rule, st, now)
    if end is not None:
        st['state'] = COOLDOWN
        st['since'] = now
        effects.append(('timer', end))
    else:
        st['state'] = ARMED
        st['since'] = None


def _enter_true(rule, st, props, now, effects):
    """The condition just became (or still is) true from armed."""
    fs = rule['trigger']['for_seconds']
    if fs <= 0:
        st['since'] = now
        _fire(rule, st, props, now, effects)
    else:
        st['state'] = PENDING
        st['since'] = now
        effects.append(('timer', now + fs))


def _fire(rule, st, props, now, effects):
    snap = _snapshot(rule, props, st, now)
    st['state'] = FIRED
    st['since'] = now
    st['last_fired_at'] = now
    # pruned here, the only place that adds to it, so it stays short
    st['recent_fires'] = _recent_fires(rule, st, now) + [now]
    effects.append(('fire', snap))


def on_value(rule, st, props, now):
    """A fresh reading of the watched machine (its telemetry properties).
    Mutates `st`, returns the
    effects the runtime must carry out, in order:

        ('timer', deadline)   call on_deadline at that time
        ('fire', snapshot)    start a run of `actions`
        ('clear', snapshot)   the excursion is over: run `on_clear`
                              (the runtime decides, from the fire run's
                              status, whether there is anything to undo)

    Delivering the same reading twice is harmless: no effect repeats.
    """
    effects = []
    props = _as_props(rule, props)
    t = rule['trigger']
    st['last_seen'] = now
    # Only what the rule reads, so states stay small.
    st['last_value'] = dict((p, props.get(p)) for p in watched_properties(t))
    cond = evaluate(t, props)
    if cond is None:
        # Unusable value: no transition. A pending wait does not continue
        # on data we cannot read.
        if st['state'] == PENDING:
            st['state'] = ARMED
            st['since'] = None
        return effects
    state = st['state']
    if state == ARMED:
        if cond:
            _enter_true(rule, st, props, now, effects)
    elif state == PENDING:
        if not cond:
            st['state'] = ARMED
            st['since'] = None
        elif now >= st['since'] + t['for_seconds']:
            _fire(rule, st, props, now, effects)
    elif state == FIRED:
        if trigger_cleared(t, props):
            effects.append(('clear', _snapshot(rule, props, st, now)))
            _arm_or_cool(rule, st, now, effects)
    elif state == COOLDOWN:
        # Normally the cooldown timer ends this state. A reading that
        # arrives after the cooldown is over must not depend on that timer
        # having fired on time: re-arm and judge the reading as armed.
        if cool_end(rule, st, now) is None:
            st['state'] = ARMED
            st['since'] = None
            if cond:
                _enter_true(rule, st, props, now, effects)
    return effects


def on_deadline(rule, st, now, stale_after):
    """A timer set by on_value is due."""
    effects = []
    state = st['state']
    # A board's status is a stored state, not a sampled reading: it stays
    # true until the next transition, however long that takes. Only
    # telemetry goes stale.
    fresh = is_event_rule(rule) or (st.get('last_seen') is not None and
                                    now - st['last_seen'] <= stale_after)
    t = rule['trigger']
    if state == PENDING:
        if now + 1e-6 < st['since'] + t['for_seconds']:
            return effects  # an older timer; the current one is later
        last = _last_props(rule, st)
        if fresh and evaluate(t, last):
            _fire(rule, st, last, now, effects)
        else:
            st['state'] = ARMED
            st['since'] = None
    elif state == COOLDOWN:
        end = cool_end(rule, st, now + 1e-6)
        if end is not None:
            return effects
        st['state'] = ARMED
        st['since'] = None
        last = _last_props(rule, st)
        if fresh and evaluate(t, last):
            _enter_true(rule, st, last, now, effects)
    return effects


def _last_props(rule, st):
    last = st.get('last_value')
    if isinstance(last, dict):
        return last
    return _as_props(rule, last)


def on_sweep(rule, st, now, stale_after):
    """Periodic check for what events cannot signal: a machine that
    stopped reporting. A pending wait is abandoned; a fired rule stays
    fired (it only clears on a real reading)."""
    if st['state'] == PENDING and not is_event_rule(rule) and (
            st.get('last_seen') is None or
            now - st['last_seen'] > stale_after):
        st['state'] = ARMED
        st['since'] = None
    effects = []
    if st['state'] in (PENDING, COOLDOWN):
        effects.extend(on_deadline(rule, st, now, stale_after))
    return effects


# ---------------------------------------------------------------- templates

def render(obj, ctx):
    """Replace {{placeholders}} in every string of `obj` (a copy).

    A string that is exactly one placeholder takes the value's own type, so
    "{{trigger.value}}" passes 8.9 as a number, not "8.9".
    """
    if isinstance(obj, str):
        m = TEMPLATE_RE.match(obj.strip())
        if m and m.group(0) == obj.strip() and m.group(1) in ctx:
            return ctx[m.group(1)]

        def sub(match):
            v = ctx.get(match.group(1))
            return '' if v is None else str(v)
        return TEMPLATE_RE.sub(sub, obj)
    if isinstance(obj, dict):
        return dict((render(k, ctx), render(v, ctx)) for k, v in obj.items())
    if isinstance(obj, list):
        return [render(v, ctx) for v in obj]
    return copy.deepcopy(obj)


# ------------------------------------------------------------------ targets

def source_boards(rule):
    src = rule.get('source') or {}
    return list(src.get('boards') or []) if isinstance(src, dict) else []


def referenced_boards(rule):
    """Every board a rule names: its source and explicit targets."""
    seen, out = set(), []
    for b in source_boards(rule):
        if b not in seen:
            seen.add(b)
            out.append(b)
    for a in (rule.get('actions') or []) + (rule.get('on_clear') or []):
        tgt = a.get('target')
        if isinstance(tgt, dict):
            for b in tgt.get('boards') or []:
                if b not in seen:
                    seen.add(b)
                    out.append(b)
    return out


def select_boards(spec, infos):
    """The boards of `infos` (dicts: uuid, name, fleet, profile, type)
    matching a selector, by name. Shared by the conductor and the API so
    both resolve a selector the same way."""
    chosen = [i for i in infos if matches(spec, i)]
    chosen.sort(key=lambda i: (i.get('name') or '', i['uuid']))
    return [i['uuid'] for i in chosen]


def resolve_target(spec, source_uuid, resolver=None):
    """Board uuids an action runs on. A selector (fleet, profile,
    board_type) needs `resolver(spec)`, which the runtime provides: it
    knows the boards of the rule's project."""
    if spec == 'source' or spec is None:
        return [source_uuid]
    if is_selector(spec):
        return list(resolver(spec)) if resolver else []
    if isinstance(spec, dict):
        return list(spec.get('boards') or [])
    return []


def plan_run(rule, kind, source_uuid, resolver=None):
    """[(action_index, action, [target uuids])] for one run, and the set of
    all targets, which the runtime checks against max_targets."""
    actions = rule['actions'] if kind == 'fire' else rule.get('on_clear') or []
    plan, every = [], []
    for i, a in enumerate(actions):
        targets = resolve_target(a.get('target'), source_uuid, resolver)
        plan.append((i, a, targets))
        for t in targets:
            if t not in every:
                every.append(t)
    return plan, every


# ------------------------------------------------------------- twin events

def parse_twin_event(body):
    """A Ditto twin event from the ditto.events exchange ->
    (board_uuid, telemetry properties, attributes), or None.

    The events connection asks Ditto for
    extraFields=attributes/boardName,...,features/telemetry/properties, so
    each event carries the machine's FULL current telemetry, not only what
    changed.
    """
    try:
        if isinstance(body, bytes):
            body = body.decode('utf-8')
        evt = json.loads(body) if isinstance(body, str) else body
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(evt, dict):
        return None
    parts = (evt.get('topic') or '').split('/')
    if len(parts) != 6 or parts[2:5] != ['things', 'twin', 'events']:
        return None
    board = parts[1]
    if not is_uuid(board):
        return None
    if parts[5] == 'deleted' and (evt.get('path') or '/') == '/':
        return board, None, {}
    extra = evt.get('extra') or {}
    props = ((extra.get('features') or {}).get('telemetry') or {}) \
        .get('properties')
    if props is None and (evt.get('path') or '') == \
            '/features/telemetry/properties' and \
            isinstance(evt.get('value'), dict) and \
            parts[5] in ('created', 'modified'):
        props = evt['value']   # a full replace carries everything
    attrs = extra.get('attributes') or {}
    if not isinstance(props, dict):
        return board, None, attrs
    return board, props, attrs


def new_uuid():
    return str(uuidlib.uuid4())
