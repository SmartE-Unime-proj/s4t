#!/usr/bin/env python3
"""Unit tests for the automated-actions rule engine.

    python3 scripts/test_automation_engine.py

Runs without a conductor, a database or Docker: the engine is pure. It is
loaded straight from custom_conductor/patched_files_iotronic so the test
exercises exactly the file the image is built from.
"""
import importlib.util
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, '..', 'custom_conductor', 'patched_files_iotronic',
                      'conductor', 'automation', 'engine.py')
spec = importlib.util.spec_from_file_location('engine', ENGINE)
E = importlib.util.module_from_spec(spec)
spec.loader.exec_module(E)

B1 = '11111111-1111-4111-8111-111111111111'
B2 = '22222222-2222-4222-8222-222222222222'


def rule(**over):
    r = {
        'name': 'Avoid a power alarm',
        'source': {'boards': [B1]},
        'trigger': {'type': 'threshold', 'property': 'spindle_power_kw',
                    'op': '>', 'value': 8.5, 'for_seconds': 10,
                    'clear_value': 8.0},
        'actions': [{'type': 'twin_desired', 'target': 'source',
                     'properties': {'feed_override_pct': 80}}],
        'on_clear': [{'type': 'twin_desired',
                      'properties': {'feed_override_pct': 100}}],
        'cooldown_seconds': 300,
    }
    r.update(over)
    return E.validate_rule(r)


def kinds(effects):
    return [e[0] for e in effects]


class Validation(unittest.TestCase):
    def test_valid_rule_gets_defaults(self):
        r = rule()
        self.assertEqual(r['mode'], 'auto')          # low risk only
        self.assertEqual(r['approval_timeout'], 600)
        self.assertEqual(r['max_targets'], 20)
        self.assertTrue(r['enabled'])
        self.assertEqual(r['actions'][0]['target'], 'source')

    def test_high_risk_defaults_to_confirm(self):
        r = rule(actions=[{'type': 'plugin', 'plugin': 'diag',
                           'action': 'PluginStart', 'inject_if_missing': True}])
        self.assertEqual(r['mode'], 'confirm')
        self.assertEqual(E.rule_risk(r), 'high')

    def test_every_error_reported_at_once(self):
        with self.assertRaises(E.RuleError) as ctx:
            E.validate_rule({'name': '', 'source': 'source',
                             'trigger': {'property': '1bad', 'op': '~'},
                             'actions': [{'type': 'nope'}],
                             'cooldown_seconds': 5})
        errs = ' | '.join(ctx.exception.errors)
        for needle in ('name:', 'source:', 'trigger.property', 'trigger.op',
                       'trigger.value', 'actions[0].type', 'cooldown_seconds'):
            self.assertIn(needle, errs)

    def test_selectors_accepted_and_checked(self):
        r = rule(source={'fleet': 'line-a', 'profile': 'cnc_mill'},
                 actions=[{'type': 'notify', 'target': {'board_type': 'gateway'}}])
        self.assertEqual(r['source'], {'fleet': 'line-a', 'profile': 'cnc_mill'})
        self.assertTrue(E.is_selector(r['actions'][0]['target']))
        for bad in ({'source': {}}, {'source': {'fleet': ''}},
                    {'source': {'line': 'a'}}, {'source': {'profile': 'a b'}}):
            with self.assertRaises(E.RuleError):
                rule(**bad)

    def test_service_and_webservice_actions(self):
        r = rule(actions=[{'type': 'service', 'service': 'ssh', 'action': 'ServiceEnable'}],
                 on_clear=[{'type': 'service', 'service': 'ssh', 'action': 'ServiceDisable'}])
        self.assertEqual(r['mode'], 'confirm')          # opening a port is high risk
        self.assertEqual(E.action_risk(r['on_clear'][0]), 'low')
        w = rule(actions=[{'type': 'webservice', 'action': 'create', 'name': 'hmi', 'port': 8080}])
        self.assertTrue(w['actions'][0]['secure'])
        for bad in ([{'type': 'service', 'service': 'ssh', 'action': 'Expose'}],
                    [{'type': 'webservice', 'action': 'enable', 'dns': 'b1'}],
                    [{'type': 'webservice', 'action': 'create', 'name': 'x', 'port': 70000}]):
            with self.assertRaises(E.RuleError):
                rule(actions=bad)

    def test_event_trigger(self):
        r = rule(trigger={'type': 'event', 'event': 'board.offline', 'for_seconds': 60})
        t = r['trigger']
        self.assertEqual(t['conditions'], [{'property': '@status', 'op': '==',
                                            'value': 'offline', 'clear_value': None}])
        self.assertTrue(E.is_event_rule(r))
        with self.assertRaises(E.RuleError):
            rule(trigger={'type': 'event', 'event': 'board.exploded'})
        with self.assertRaises(E.RuleError):   # '@status' is not a twin property
            rule(trigger={'property': '@status', 'op': '==', 'value': 'offline'})

    def test_unknown_fields_refused(self):
        with self.assertRaises(E.RuleError):
            rule(colour='red')
        with self.assertRaises(E.RuleError):
            rule(actions=[{'type': 'notify', 'url': 'http://x'}])

    def test_numeric_op_needs_number(self):
        with self.assertRaises(E.RuleError):
            rule(trigger={'property': 'mode', 'op': '>', 'value': 'auto'})

    def test_string_and_bool_only_equality(self):
        r = rule(trigger={'property': 'alarm_code', 'op': '!=', 'value': ''})
        self.assertEqual(r['trigger']['conditions'][0]['op'], '!=')
        with self.assertRaises(E.RuleError):
            rule(trigger={'property': 'x', 'op': '==', 'value': 1,
                          'clear_value': 0})

    def test_clear_value_side(self):
        with self.assertRaises(E.RuleError):
            rule(trigger={'property': 'p', 'op': '>', 'value': 8,
                          'clear_value': 9})
        with self.assertRaises(E.RuleError):
            rule(trigger={'property': 'p', 'op': '<', 'value': 10,
                          'clear_value': 5})

    def test_board_uuids_checked(self):
        with self.assertRaises(E.RuleError):
            rule(source={'boards': ['not-a-uuid']})
        r = rule(source={'boards': [B1, B1, B2]})
        self.assertEqual(r['source']['boards'], [B1, B2])

    def test_source_cannot_be_source(self):
        with self.assertRaises(E.RuleError):
            rule(source='source')

    def test_only_safe_board_actions(self):
        with self.assertRaises(E.RuleError):
            rule(actions=[{'type': 'board_action', 'action': 'DeviceUpgradeLR'}])

    def test_unknown_placeholder_refused(self):
        with self.assertRaises(E.RuleError) as ctx:
            rule(actions=[{'type': 'notify', 'message': 'hi {{user.password}}'}])
        self.assertIn('placeholder', str(ctx.exception))

    def test_bool_is_not_a_number(self):
        with self.assertRaises(E.RuleError):
            rule(cooldown_seconds=True)
        with self.assertRaises(E.RuleError):
            rule(trigger={'property': 'p', 'op': '>', 'value': True})


class MultiCondition(unittest.TestCase):
    """Several conditions on the watched machine, AND / OR."""
    STALE = 60
    HOT_AND_SHAKING = {'type': 'threshold', 'match': 'all', 'for_seconds': 10,
                       'conditions': [
                           {'property': 'spindle_power_kw', 'op': '>',
                            'value': 8.5, 'clear_value': 8.0},
                           {'property': 'vibration_mm_s', 'op': '>',
                            'value': 4.5, 'clear_value': 3.5}]}
    ALARM_OR_WORN = {'type': 'threshold', 'match': 'any', 'for_seconds': 0,
                     'conditions': [
                         {'property': 'alarm_code', 'op': '!=', 'value': ''},
                         {'property': 'tool_life_remaining_min', 'op': '<',
                          'value': 10, 'clear_value': 15}]}

    def test_single_form_is_normalised(self):
        r = rule()
        self.assertEqual(r['trigger']['match'], 'all')
        self.assertEqual(len(r['trigger']['conditions']), 1)
        self.assertEqual(r['trigger']['conditions'][0]['clear_value'], 8.0)

    def test_old_stored_single_form_still_evaluates(self):
        # a rule saved by the first version, read straight from the database
        old = {'property': 'p', 'op': '>', 'value': 1, 'clear_value': None,
               'for_seconds': 0}
        self.assertEqual(E.evaluate(old, {'p': 2}), True)
        self.assertEqual(E.watched_properties(old), ['p'])

    def test_validation_of_conditions(self):
        with self.assertRaises(E.RuleError) as ctx:
            rule(trigger={'match': 'some', 'conditions': [
                {'property': 'a', 'op': '>', 'value': 'x'}, 'nope']})
        errs = str(ctx.exception)
        self.assertIn("trigger.match", errs)
        self.assertIn("trigger.conditions[0].value", errs)
        self.assertIn("trigger.conditions[1]", errs)
        with self.assertRaises(E.RuleError):
            rule(trigger={'conditions': []})
        with self.assertRaises(E.RuleError):
            rule(trigger={'conditions': [{'property': 'a', 'op': '>',
                                          'value': 1}] * 11})

    def test_all_needs_every_condition(self):
        t = self.HOT_AND_SHAKING
        self.assertTrue(E.evaluate(t, {'spindle_power_kw': 9, 'vibration_mm_s': 5}))
        self.assertFalse(E.evaluate(t, {'spindle_power_kw': 9, 'vibration_mm_s': 2}))
        # one false decides, even if the other is unreadable
        self.assertFalse(E.evaluate(t, {'spindle_power_kw': 7}))
        self.assertIsNone(E.evaluate(t, {'spindle_power_kw': 9}))

    def test_any_needs_one(self):
        t = self.ALARM_OR_WORN
        self.assertTrue(E.evaluate(t, {'alarm_code': 'PWF'}))
        self.assertTrue(E.evaluate(t, {'alarm_code': '', 'tool_life_remaining_min': 5}))
        self.assertFalse(E.evaluate(t, {'alarm_code': '', 'tool_life_remaining_min': 50}))
        self.assertIsNone(E.evaluate(t, {'alarm_code': ''}))

    def test_all_fires_when_held_and_clears_when_one_comes_back(self):
        r = rule(trigger=self.HOT_AND_SHAKING)
        st = E.new_state()
        E.on_value(r, st, {'spindle_power_kw': 9, 'vibration_mm_s': 5}, 100)
        self.assertEqual(st['state'], 'pending')
        E.on_value(r, st, {'spindle_power_kw': 9, 'vibration_mm_s': 2}, 105)
        self.assertEqual(st['state'], 'armed', 'one condition false: wait abandoned')
        E.on_value(r, st, {'spindle_power_kw': 9, 'vibration_mm_s': 5}, 110)
        e = E.on_deadline(r, st, 120, self.STALE)
        self.assertEqual(kinds(e), ['fire'])
        snap = e[0][1]
        self.assertEqual([c['value'] for c in snap['conditions']], [9, 5])
        self.assertEqual(snap['match'], 'all')
        # vibration in its band, power still high: not over
        self.assertEqual(E.on_value(r, st, {'spindle_power_kw': 9, 'vibration_mm_s': 4.0}, 130), [])
        # vibration clearly back below 3.5: the situation is over
        e = E.on_value(r, st, {'spindle_power_kw': 9, 'vibration_mm_s': 3.0}, 140)
        self.assertEqual(kinds(e)[0], 'clear')

    def test_any_clears_only_when_every_condition_is_back(self):
        r = rule(trigger=self.ALARM_OR_WORN)
        st = E.new_state()
        e = E.on_value(r, st, {'alarm_code': '', 'tool_life_remaining_min': 8}, 100)
        self.assertEqual(kinds(e), ['fire'])
        # tool life still low (no new tool), alarm clear: not over
        self.assertEqual(E.on_value(r, st, {'alarm_code': '', 'tool_life_remaining_min': 12}, 110), [])
        # new tool: life 240 > 15, alarm clear: over
        e = E.on_value(r, st, {'alarm_code': '', 'tool_life_remaining_min': 240}, 120)
        self.assertEqual(kinds(e)[0], 'clear')

    def test_deadline_uses_the_last_readings_of_all_conditions(self):
        r = rule(trigger=self.HOT_AND_SHAKING)
        st = E.new_state()
        E.on_value(r, st, {'spindle_power_kw': 9, 'vibration_mm_s': 5, 'other': 1}, 100)
        self.assertEqual(st['last_value'], {'spindle_power_kw': 9, 'vibration_mm_s': 5})
        self.assertEqual(kinds(E.on_deadline(r, st, 110, self.STALE)), ['fire'])

    def test_summary_placeholder_is_allowed(self):
        r = rule(actions=[{'type': 'notify', 'message': 'hot: {{trigger.summary}}'}])
        self.assertEqual(r['actions'][0]['message'], 'hot: {{trigger.summary}}')


class Phase2Runtime(unittest.TestCase):
    STALE = 60

    def test_matches(self):
        info = {'uuid': B1, 'fleet': 'F1', 'profile': 'cnc_mill', 'type': 'gateway'}
        self.assertTrue(E.matches({'fleet': 'F1'}, info))
        self.assertTrue(E.matches({'fleet': 'F1', 'profile': 'cnc_mill'}, info))
        self.assertFalse(E.matches({'fleet': 'F1', 'profile': 'lathe'}, info))
        self.assertTrue(E.matches({'board_type': 'gateway'}, info))
        self.assertFalse(E.matches({'boards': [B2], 'fleet': 'F1'}, info))
        self.assertFalse(E.matches({'profile': 'cnc_mill'}, {'uuid': B1}))   # unknown profile

    def test_plan_with_resolver(self):
        r = rule(actions=[{'type': 'notify', 'target': {'fleet': 'F1'}},
                          {'type': 'notify'}])
        plan, every = E.plan_run(r, 'fire', B1, resolver=lambda spec: [B1, B2])
        self.assertEqual([p[2] for p in plan], [[B1, B2], [B1]])
        self.assertEqual(every, [B1, B2])
        plan, every = E.plan_run(r, 'fire', B1)          # no resolver: no fleet targets
        self.assertEqual(plan[0][2], [])

    def test_offline_for_a_while_then_back(self):
        r = rule(trigger={'type': 'event', 'event': 'board.offline', 'for_seconds': 30})
        st = E.new_state()
        self.assertEqual(E.on_value(r, st, {'@status': 'offline'}, 100), [('timer', 130)])
        e = E.on_deadline(r, st, 130, self.STALE)
        self.assertEqual(kinds(e), ['fire'])
        self.assertEqual(e[0][1]['value'], 'offline')
        e = E.on_value(r, st, {'@status': 'online'}, 200)
        self.assertEqual(kinds(e)[0], 'clear')

    def test_long_offline_is_not_stale(self):
        # offline for 5 minutes, far beyond stale_after: still fires
        r = rule(trigger={'type': 'event', 'event': 'board.offline', 'for_seconds': 300})
        st = E.new_state()
        E.on_value(r, st, {'@status': 'offline'}, 100)
        E.on_sweep(r, st, 250, self.STALE)
        self.assertEqual(st['state'], 'pending')
        self.assertEqual(kinds(E.on_deadline(r, st, 400, self.STALE)), ['fire'])

    def test_brief_offline_is_ignored(self):
        r = rule(trigger={'type': 'event', 'event': 'board.offline', 'for_seconds': 30})
        st = E.new_state()
        E.on_value(r, st, {'@status': 'offline'}, 100)
        E.on_value(r, st, {'@status': 'online'}, 110)
        self.assertEqual(E.on_deadline(r, st, 130, self.STALE), [])
        self.assertEqual(st['state'], 'armed')


class Compare(unittest.TestCase):
    def test_numbers(self):
        self.assertTrue(E.compare('>', 9, 8.5))
        self.assertFalse(E.compare('>', 8.5, 8.5))
        self.assertTrue(E.compare('>=', 8.5, 8.5))
        self.assertTrue(E.compare('<', 3, 3.5))

    def test_type_mismatch_is_none(self):
        self.assertIsNone(E.compare('>', '9', 8.5))
        self.assertIsNone(E.compare('>', True, 0))      # bool is not 1
        self.assertIsNone(E.compare('>', None, 1))
        self.assertIsNone(E.compare('==', 1, True))

    def test_strings_bools(self):
        self.assertTrue(E.compare('!=', 'PWF', ''))
        self.assertFalse(E.compare('!=', '', ''))
        self.assertTrue(E.compare('==', False, False))
        self.assertIsNone(E.compare('>', 'b', 'a'))

    def test_cleared_with_hysteresis(self):
        t = {'op': '>', 'value': 8.5, 'clear_value': 8.0}
        self.assertFalse(E.is_cleared(t, 8.9))
        self.assertFalse(E.is_cleared(t, 8.2))   # in the band: not yet
        self.assertFalse(E.is_cleared(t, 8.0))   # strictly past
        self.assertTrue(E.is_cleared(t, 7.9))
        t2 = {'op': '<', 'value': 10, 'clear_value': 12}
        self.assertTrue(E.is_cleared(t2, 12.5))
        self.assertFalse(E.is_cleared(t2, 11))

    def test_cleared_without_hysteresis(self):
        t = {'op': '!=', 'value': '', 'clear_value': None}
        self.assertFalse(E.is_cleared(t, 'PWF'))
        self.assertTrue(E.is_cleared(t, ''))


class StateMachine(unittest.TestCase):
    STALE = 60

    def setUp(self):
        self.r = rule()
        self.st = E.new_state()

    def test_spike_shorter_than_for_seconds_is_ignored(self):
        e = E.on_value(self.r, self.st, 9.0, 100)
        self.assertEqual(self.st['state'], 'pending')
        self.assertEqual(e, [('timer', 110)])
        E.on_value(self.r, self.st, 8.4, 105)
        self.assertEqual(self.st['state'], 'armed')
        # the old timer fires later and must do nothing
        self.assertEqual(E.on_deadline(self.r, self.st, 110, self.STALE), [])
        self.assertEqual(self.st['state'], 'armed')

    def test_fires_once_when_held(self):
        E.on_value(self.r, self.st, 9.0, 100)
        E.on_value(self.r, self.st, 9.1, 105)
        e = E.on_deadline(self.r, self.st, 110, self.STALE)
        self.assertEqual(kinds(e), ['fire'])
        self.assertEqual(e[0][1]['value'], 9.1)
        self.assertEqual(e[0][1]['held_seconds'], 10)
        self.assertEqual(self.st['state'], 'fired')
        # still above: no repeat, however many readings
        for t in range(115, 200, 5):
            self.assertEqual(E.on_value(self.r, self.st, 9.3, t), [])

    def test_reading_after_deadline_also_fires(self):
        # the timer thread may be late; the next reading must not wait
        E.on_value(self.r, self.st, 9.0, 100)
        e = E.on_value(self.r, self.st, 9.0, 111)
        self.assertEqual(kinds(e), ['fire'])

    def test_for_seconds_zero_fires_immediately(self):
        r = rule(trigger={'property': 'alarm_code', 'op': '!=', 'value': ''})
        e = E.on_value(r, self.st, 'PWF', 100)
        self.assertEqual(kinds(e), ['fire'])

    def test_band_does_not_clear(self):
        self._fire()
        self.assertEqual(E.on_value(self.r, self.st, 8.3, 130), [])
        self.assertEqual(self.st['state'], 'fired')

    def test_problem_back_after_clear_reacts_at_once(self):
        # The field case: fan fixed by the rule, switched off again 40 s
        # later. That is a new problem: it must not wait for the cooldown.
        self._fire()                                    # fired at 110
        e = E.on_value(self.r, self.st, 7.5, 150)
        self.assertEqual(kinds(e), ['clear'])
        self.assertEqual(self.st['state'], 'armed')
        e = E.on_value(self.r, self.st, 9.5, 190)
        self.assertEqual(e, [('timer', 200)])           # only the 10 s hold
        self.assertEqual(kinds(E.on_deadline(self.r, self.st, 200, self.STALE)), ['fire'])

    def _cycle(self, t):
        """Problem for 10 s, fire, fixed: one loop of a flapping machine."""
        E.on_value(self.r, self.st, 9.0, t)
        e = E.on_deadline(self.r, self.st, t + 10, self.STALE)
        e += E.on_value(self.r, self.st, 7.0, t + 11)
        return e

    def test_flap_protection_pauses_after_three_fires(self):
        self.assertEqual(kinds(self._cycle(100)), ['fire', 'clear'])
        self.assertEqual(kinds(self._cycle(120)), ['fire', 'clear'])
        e = self._cycle(140)                            # third fire at 150
        self.assertEqual(kinds(e), ['fire', 'clear', 'timer'])
        self.assertEqual(e[-1][1], 410)                 # first fire 110 + 300
        self.assertEqual(self.st['state'], 'cooldown')
        # a fourth problem inside the window: nothing
        self.assertEqual(E.on_value(self.r, self.st, 9.5, 200), [])
        self.assertEqual(self.st['state'], 'cooldown')

    def test_flap_pause_ends_and_value_still_high_starts_waiting(self):
        for t in (100, 120, 140):
            self._cycle(t)
        E.on_value(self.r, self.st, 9.5, 400)
        e = E.on_deadline(self.r, self.st, 410, self.STALE)
        self.assertEqual(e, [('timer', 420)])
        self.assertEqual(self.st['state'], 'pending')

    def test_reading_after_flap_pause_rearms_without_the_timer(self):
        for t in (100, 120, 140):
            self._cycle(t)
        e = E.on_value(self.r, self.st, 9.5, 420)       # timer never ran
        self.assertEqual(e, [('timer', 430)])
        self.assertEqual(self.st['state'], 'pending')

    def test_fires_spread_out_never_pause(self):
        # one fire every 4 minutes with a 5 minute window: never 3 inside it
        for t in (100, 340, 580, 820):
            self.assertEqual(kinds(self._cycle(t)), ['fire', 'clear'])

    def test_cooldown_restored_from_database_is_kept(self):
        # after a restart there is no fire history in memory: a saved
        # cooldown keeps its end (last fire + cooldown), to be safe
        st = E.new_state()
        st.update({'state': 'cooldown', 'since': 150, 'last_fired_at': 110})
        self.assertEqual(E.cool_end(self.r, st, 200), 410)
        self.assertEqual(E.on_value(self.r, st, 9.5, 200), [])
        self.assertEqual(E.on_deadline(self.r, st, 410, self.STALE), [])
        self.assertEqual(st['state'], 'armed')

    def test_clear_goes_straight_to_armed(self):
        self._fire()
        e = E.on_value(self.r, self.st, 7.0, 500)
        self.assertEqual(kinds(e), ['clear'])
        self.assertEqual(self.st['state'], 'armed')

    def test_stale_data_never_fires(self):
        E.on_value(self.r, self.st, 9.0, 100)
        # no reading for longer than stale_after, then the timer
        e = E.on_deadline(self.r, self.st, 110, stale_after=5)
        self.assertEqual(e, [])
        self.assertEqual(self.st['state'], 'armed')

    def test_sweep_abandons_stale_wait_but_keeps_fired(self):
        r = rule(trigger={'property': 'spindle_power_kw', 'op': '>',
                          'value': 8.5, 'for_seconds': 600})
        E.on_value(r, self.st, 9.0, 100)
        E.on_sweep(r, self.st, 200, self.STALE)
        self.assertEqual(self.st['state'], 'armed')
        st2 = E.new_state()
        self._fire(st2)
        E.on_sweep(self.r, st2, 10000, self.STALE)
        self.assertEqual(st2['state'], 'fired')

    def test_unusable_value_changes_nothing(self):
        self._fire()
        self.assertEqual(E.on_value(self.r, self.st, None, 130), [])
        self.assertEqual(E.on_value(self.r, self.st, 'n/a', 135), [])
        self.assertEqual(self.st['state'], 'fired')
        st2 = E.new_state()
        E.on_value(self.r, st2, 9.0, 100)
        E.on_value(self.r, st2, None, 105)
        self.assertEqual(st2['state'], 'armed')

    def test_duplicate_reading_is_idempotent(self):
        self._fire()
        a = E.on_value(self.r, self.st, 7.0, 500)
        b = E.on_value(self.r, self.st, 7.0, 500)
        self.assertEqual(kinds(a), ['clear'])
        self.assertEqual(b, [])

    def _fire(self, st=None):
        st = st or self.st
        E.on_value(self.r, st, 9.0, 100)
        e = E.on_deadline(self.r, st, 110, self.STALE)
        self.assertEqual(kinds(e), ['fire'])


class Templates(unittest.TestCase):
    CTX = {'rule.name': 'Hot', 'source.uuid': B1, 'trigger.value': 8.9,
           'trigger.property': 'spindle_power_kw'}

    def test_whole_placeholder_keeps_type(self):
        out = E.render({'v': '{{trigger.value}}'}, self.CTX)
        self.assertEqual(out, {'v': 8.9})

    def test_inline_placeholder_is_text(self):
        out = E.render('{{rule.name}}: {{trigger.property}}={{trigger.value}}',
                       self.CTX)
        self.assertEqual(out, 'Hot: spindle_power_kw=8.9')

    def test_missing_value_renders_empty(self):
        self.assertEqual(E.render('by {{source.name}}', self.CTX), 'by ')

    def test_render_copies(self):
        src = {'a': [1, {'b': 2}]}
        out = E.render(src, self.CTX)
        out['a'][1]['b'] = 3
        self.assertEqual(src['a'][1]['b'], 2)


class Targets(unittest.TestCase):
    def test_plan(self):
        r = rule(actions=[
            {'type': 'twin_desired', 'properties': {'feed_override_pct': 80}},
            {'type': 'notify', 'target': {'boards': [B1, B2]}}])
        plan, every = E.plan_run(r, 'fire', B1)
        self.assertEqual([p[2] for p in plan], [[B1], [B1, B2]])
        self.assertEqual(every, [B1, B2])
        plan, every = E.plan_run(r, 'clear', B1)
        self.assertEqual(every, [B1])
        self.assertEqual(E.referenced_boards(r), [B1, B2])


class Events(unittest.TestCase):
    def evt(self, **over):
        e = {'topic': 's4t/%s/things/twin/events/merged' % B1,
             'path': '/features/telemetry/properties',
             'value': {'spindle_power_kw': 9.1},
             'extra': {'attributes': {'boardName': 'mill-1'},
                       'features': {'telemetry': {'properties': {
                           'spindle_power_kw': 9.1, 'mode': 'auto'}}}}}
        e.update(over)
        return json.dumps(e).encode()

    def test_full_properties_from_extra(self):
        board, props, attrs = E.parse_twin_event(self.evt())
        self.assertEqual(board, B1)
        self.assertEqual(props, {'spindle_power_kw': 9.1, 'mode': 'auto'})
        self.assertEqual(attrs['boardName'], 'mill-1')

    def test_rejects_garbage(self):
        self.assertIsNone(E.parse_twin_event(b'not json'))
        self.assertIsNone(E.parse_twin_event(b'[]'))
        self.assertIsNone(E.parse_twin_event(self.evt(topic='s4t/x/things/twin/events/merged')))
        self.assertIsNone(E.parse_twin_event(self.evt(topic='a/b/c')))

    def test_attribute_event_without_telemetry(self):
        board, props, _ = E.parse_twin_event(self.evt(extra={}, path='/attributes'))
        self.assertEqual(board, B1)
        self.assertIsNone(props)


if __name__ == '__main__':
    unittest.main(verbosity=1)
