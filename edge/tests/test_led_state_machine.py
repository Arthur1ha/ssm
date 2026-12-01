"""CPython simulation of the MicroPython LED driver and MQTT bridge."""
import importlib
import pathlib
import sys
import types
import unittest

EDGE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EDGE))
sys.modules.setdefault("neopixel", types.ModuleType("neopixel"))
machine = types.ModuleType("machine")
machine.ADC = type("ADC", (), {})
machine.Pin = type("Pin", (), {})
sys.modules.setdefault("machine", machine)
probe = types.ModuleType("probe")
probe.PRESENCE = {}
sys.modules.setdefault("probe", probe)

from config import UNIT_LED
from ism import ISM, LED_TABLE, State, Trigger
from trigger_map import TriggerMap
from lamp_contract import ACTION_SCHEMAS, FSM_VERSION, capabilities, valid_params
bsm_module = importlib.import_module("bsm")


class Clock:
    now = 0

    def ticks_ms(self):
        return self.now

    def ticks_diff(self, later, earlier):
        return later - earlier


class Pixels:
    def __init__(self):
        self.values = [(0, 0, 0)] * 2
        self.writes = 0

    def __setitem__(self, index, value):
        self.values[index] = value

    def write(self):
        self.writes += 1


class Mqtt:
    def __init__(self):
        self.messages = []

    def publish(self, topic, payload, retain=False, qos=0):
        self.messages.append((topic, payload.copy(), retain))
        return True

    def states(self):
        return [p for t, p, retained in self.messages
                if t == 'ssm/agents/{}/state'.format(UNIT_LED) and retained]

    def results(self):
        return [p for t, p, _ in self.messages if t.startswith('ssm/result/')]


class LedTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        bsm_module.time = self.clock
        self.pixels = Pixels()
        self.bsm = bsm_module.BSM.__new__(bsm_module.BSM)
        self.bsm._np = self.pixels
        self.bsm._num_pixels = 2
        self.bsm._blink_id = 0
        self.bsm._blinking = False
        self.bsm._led_r = self.bsm._led_g = self.bsm._led_b = 0
        self.bsm._led_brightness = 0
        self.mqtt = Mqtt()
        self.ism = ISM(State.OFF, UNIT_LED, LED_TABLE)
        self.bridge = TriggerMap(self.bsm, self.ism, None, None, self.mqtt)
        self.bsm._event_cb = self.bridge.on_bsm_event

    def command(self, task_id, action, **params):
        self.bridge._handle_led_task({'action': action, 'params': params,
                                      'session_id': 's'}, task_id)

    def finish_blink(self, count=1):
        for _ in range(count * 2):
            self.clock.now += 300
            self.bsm._tick_blink(self.clock.now)

    def test_transition_table_and_dynamic_completion(self):
        self.assertTrue(self.ism.transition(Trigger.CMD_OFF))
        self.assertTrue(self.ism.transition(Trigger.CMD_STEADY))
        self.assertTrue(self.ism.transition(Trigger.CMD_STEADY))
        self.assertTrue(self.ism.transition(Trigger.CMD_STEADY))
        self.assertTrue(self.ism.transition(Trigger.CMD_BLINK))
        self.assertTrue(self.ism.transition(Trigger.CMD_BLINK))
        self.assertFalse(self.ism.transition(Trigger.BLINK_DONE))
        self.assertTrue(self.ism.transition(Trigger.BLINK_DONE, State.ON))
        self.assertEqual(self.ism.state, State.ON)

    def test_steady_optional_parameters_and_off_memory(self):
        self.bridge._publish_led_state(force=True)
        self.command('on', 'SET_STEADY')
        self.assertEqual(self.ism.state, State.ON)
        self.assertEqual(self.mqtt.states()[-1]['brightness'], 30)
        writes = self.pixels.writes
        self.command('red', 'SET_STEADY', r=255, g=0, b=0, brightness=180)
        self.assertEqual(self.pixels.writes, writes + 1, 'Color and activation use one hardware write')
        self.assertEqual(self.pixels.values[0], (30, 0, 0))
        self.command('dim', 'SET_STEADY', brightness=90)
        self.assertEqual(self.mqtt.states()[-1]['last_on'],
                         {'r': 255, 'g': 0, 'b': 0, 'brightness': 90})
        self.command('off', 'TURN_OFF')
        off = self.mqtt.states()[-1]
        self.assertEqual((off['r'], off['g'], off['b'], off['brightness']), (0, 0, 0, 0))
        self.assertEqual(off['last_on'], {'r': 255, 'g': 0, 'b': 0, 'brightness': 90})
        self.command('blue', 'SET_STEADY', r=0, g=0, b=255)
        self.assertEqual(self.mqtt.states()[-1]['brightness'], 90)
        self.command('off2', 'TURN_OFF')
        self.command('again', 'SET_STEADY')
        self.assertEqual(self.mqtt.states()[-1]['last_on'],
                         {'r': 0, 'g': 0, 'b': 255, 'brightness': 90})
        self.assertTrue(all(state['unit_id'] == UNIT_LED and 'ts' in state
                            for state in self.mqtt.states()))

    def test_three_action_wire_contract(self):
        self.assertEqual(FSM_VERSION, 4)
        self.assertEqual(set(ACTION_SCHEMAS), {'SET_STEADY', 'TURN_OFF', 'BLINK'})
        self.assertEqual([item['action'] for item in capabilities()],
                         ['SET_STEADY', 'TURN_OFF', 'BLINK'])
        for action in ACTION_SCHEMAS:
            self.assertTrue(valid_params(action, {}))
        for action, params in [('SET_STATE', {'state': 'ON'}), ('SET_COLOR', {'r': 1, 'g': 2, 'b': 3}),
                               ('TURN_OFF', {'state': 'ON'}), ('SET_STEADY', {'r': 100}),
                               ('SET_STEADY', {'r': 1, 'g': 2}), ('SET_STEADY', {'brightness': True}),
                               ('SET_STEADY', {'brightness': 256}), ('BLINK', {'count': -1})]:
            with self.subTest(action=action, params=params):
                self.assertFalse(valid_params(action, params))
                writes = self.pixels.writes
                self.command('bad_' + str(len(self.mqtt.results())), action, **params)
                self.assertEqual(self.mqtt.results()[-1]['result'], 'blocked')
                self.assertEqual(self.ism.state, State.OFF)
                self.assertEqual(self.pixels.writes, writes)

    def test_dark_steady_is_rejected_without_hardware_or_memory_change(self):
        self.command('red', 'SET_STEADY', r=255, g=0, b=0, brightness=180)
        for params in [{'r': 0, 'g': 0, 'b': 0}, {'brightness': 0}]:
            with self.subTest(params=params):
                writes = self.pixels.writes
                self.command('invalid_' + str(len(self.mqtt.results())), 'SET_STEADY', **params)
                self.assertEqual(self.mqtt.results()[-1]['result'], 'blocked')
                self.assertEqual(self.ism.state, State.ON)
                self.assertEqual(self.bridge._last_on, (255, 0, 0, 180))
                self.assertEqual(self.pixels.writes, writes)

    def test_blink_restore_and_restart_cancels_old_task(self):
        self.command('color', 'SET_STEADY', r=0, g=255, b=0, brightness=100)
        self.command('first', 'BLINK', r=255, g=0, b=0, count=2)
        old_id = self.bridge._blink_id
        self.assertEqual(self.mqtt.states()[-1]['count'], 2)
        self.assertEqual(self.mqtt.results()[-1]['result'], 'executing')
        self.command('second', 'BLINK', r=0, g=0, b=255, count=1)
        self.assertEqual(self.mqtt.states()[-1]['task_id'], 'second')
        self.assertNotEqual(old_id, self.bridge._blink_id)
        self.assertEqual(self.mqtt.results()[-2]['result'], 'cancelled')
        self.bridge.on_bsm_event('BLINK_DONE', {'blink_id': old_id})
        self.assertEqual(self.ism.state, State.BLINKING)
        self.finish_blink()
        self.assertEqual(self.ism.state, State.ON)
        self.assertEqual(self.pixels.values[0], (0, 30, 0))
        self.assertEqual(self.mqtt.results()[-1]['result'], 'ok')
        self.assertEqual(self.mqtt.states()[-1]['brightness'], 100)
        self.assertEqual(self.mqtt.states()[-1]['task_id'], 'second',
                         'Automatic restore retains the exact blink task, not the earlier steady task')

    def test_off_blink_and_command_cancellation(self):
        self.command('blink', 'BLINK', count=1)
        self.finish_blink()
        self.assertEqual(self.ism.state, State.OFF)
        self.assertEqual(self.pixels.values[0], (0, 0, 0))
        self.command('blink2', 'BLINK', count=2)
        old_id = self.bridge._blink_id
        self.command('off', 'TURN_OFF')
        self.assertEqual(self.mqtt.results()[-2]['result'], 'cancelled')
        self.bridge.on_bsm_event('BLINK_DONE', {'blink_id': old_id})
        self.assertEqual(self.ism.state, State.OFF)
        self.assertEqual(self.mqtt.results()[-1]['result'], 'ok')

    def test_color_interrupts_blink_without_late_completion(self):
        self.command('blink', 'BLINK', count=2)
        old_id = self.bridge._blink_id
        self.command('color', 'SET_STEADY', r=0, g=0, b=255, brightness=255)
        self.assertEqual(self.ism.state, State.ON)
        self.assertEqual(self.mqtt.results()[-2]['result'], 'cancelled')
        result_count = len(self.mqtt.results())
        self.clock.now += 1000
        self.bsm._tick_blink(self.clock.now)
        self.bridge.on_bsm_event('BLINK_DONE', {'blink_id': old_id})
        self.assertEqual(len(self.mqtt.results()), result_count)
        self.assertEqual(self.pixels.values[0], (0, 0, 30))

    def test_unchanged_state_and_reconnect_snapshot(self):
        self.command('on', 'SET_STEADY')
        self.assertEqual(self.ism.state, State.ON)
        self.assertEqual(self.mqtt.states()[-1]['brightness'], 30)
        count = len(self.mqtt.states())
        writes = self.pixels.writes
        self.command('on2', 'SET_STEADY')
        self.assertEqual(len(self.mqtt.states()), count)
        self.assertEqual(self.pixels.writes, writes)
        self.command('off', 'TURN_OFF')
        writes = self.pixels.writes
        self.command('off2', 'TURN_OFF')
        self.assertEqual(self.pixels.writes, writes)
        count = len(self.mqtt.states())
        self.bridge._publish_led_state(force=True)
        self.assertEqual(len(self.mqtt.states()), count + 1)

    def test_failed_blink_restore_can_recover_with_next_command(self):
        self.command('blink', 'BLINK', count=1)
        original = self.bsm.led_set_state

        def fail_once(state):
            self.bsm.led_set_state = original
            raise OSError('pixel write failed')

        self.bsm.led_set_state = fail_once
        self.finish_blink()
        self.assertEqual(self.ism.state, State.BLINKING)
        self.assertEqual(self.mqtt.results()[-1]['result'], 'error')
        self.assertEqual(self.mqtt.states()[-1]['ism'], State.BLINKING)
        self.command('recover', 'SET_STEADY')
        self.assertEqual(self.ism.state, State.ON)
        self.assertEqual(self.mqtt.results()[-1]['result'], 'ok')

    def test_replay_terminal_result_after_reconnect(self):
        self.command('on', 'SET_STEADY')
        original = self.mqtt.results()[-1]
        self.mqtt.messages.clear()
        self.bridge.republish_recent_results()
        self.assertEqual(self.mqtt.results(), [original])

    def test_steady_interrupts_blink_using_last_steady_values(self):
        self.command('steady', 'SET_STEADY', r=1, g=80, b=3, brightness=70)
        self.command('blink', 'BLINK', r=255, g=0, b=0, count=2)
        self.assertEqual(self.mqtt.states()[-1]['brightness'], 255)
        self.assertEqual(self.mqtt.states()[-1]['last_on'],
                         {'r': 1, 'g': 80, 'b': 3, 'brightness': 70})
        self.command('restore', 'SET_STEADY')
        state = self.mqtt.states()[-1]
        self.assertEqual((state['r'], state['g'], state['b'], state['brightness']), (1, 80, 3, 70))
        self.assertEqual(self.mqtt.results()[-2]['result'], 'cancelled')

    def test_blink_omitted_count_is_continuous(self):
        self.command('blink', 'BLINK')
        self.assertEqual(self.ism.state, State.BLINKING)
        self.assertEqual(self.mqtt.states()[-1]['count'], 0)
        self.assertEqual(self.mqtt.results()[-1]['result'], 'ok')
        self.assertIsNone(self.bridge._pending_blink)
        self.finish_blink(count=25)
        self.assertEqual(self.ism.state, State.BLINKING)

    def test_same_task_id_reuses_original_result_without_execution(self):
        self.command('request', 'SET_STEADY', r=100, g=20, b=30)
        original = self.mqtt.results()[-1]
        writes = self.pixels.writes
        self.command('request', 'TURN_OFF')
        self.assertEqual(self.mqtt.results()[-1], original)
        self.assertEqual(self.ism.state, State.ON)
        self.assertEqual(self.pixels.writes, writes)
        self.command('blink', 'BLINK', count=2)
        writes = self.pixels.writes
        blink_id = self.bridge._blink_id
        self.command('blink', 'BLINK', count=1)
        self.assertEqual(self.mqtt.results()[-1]['result'], 'executing')
        self.assertEqual(self.bridge._blink_id, blink_id)
        self.assertEqual(self.pixels.writes, writes)

    def test_failed_steady_write_does_not_commit_state_or_last_values(self):
        last = self.bridge._last_on
        def fail(*args):
            raise OSError('pixel write failed')
        self.bsm.led_set_color = fail
        self.command('failed', 'SET_STEADY', r=5, g=6, b=7, brightness=80)
        self.assertEqual(self.mqtt.results()[-1]['result'], 'error')
        self.assertEqual(self.ism.state, State.OFF)
        self.assertEqual(self.bridge._last_on, last)


if __name__ == '__main__':
    unittest.main()
