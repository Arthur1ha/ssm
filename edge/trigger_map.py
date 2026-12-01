# trigger_map.py — ISM ↔ BSM bridge
# All topics follow: ssm/agents/{unit_id}/{state|event}

from clock import unix_time
from ism import State, Trigger
from config import DEVICE_ID, UNIT_LIGHT, UNIT_IR, UNIT_SOUND, UNIT_LED
from lamp_contract import BLINK_DEFAULT, DEFAULT_ON_BRIGHTNESS, valid_params


class TriggerMap:
    def __init__(self, bsm, ism_led, ism_light, ism_ir, mqtt):
        self._bsm        = bsm
        self._ism_led    = ism_led
        self._ism_light  = ism_light
        self._ism_ir     = ism_ir
        self._mqtt       = mqtt
        self._pending_blink = None
        self._last_on = (255, 255, 255, DEFAULT_ON_BRIGHTNESS)
        self._blink_restore = None
        self._blink_id = None
        self._blink_config = None
        self._last_led_snapshot = None
        self._recent_results = []  # bounded QoS-1 duplicate suppression
        self._task_correlation = {}  # only active task IDs; terminal payload caches IDs
        self._state_task_id = None

        self._led_query_pfx = "ssm/task_query/{}/".format(UNIT_LED)
        self._led_task_pfx = "ssm/task/{}/".format(UNIT_LED)

    # ─────────────────────────────────────────────────────────
    #  Called by MqttClient for every incoming message
    # ─────────────────────────────────────────────────────────
    def on_mqtt(self, topic, payload):
        if topic.startswith(self._led_query_pfx):
            task_id = topic[len(self._led_query_pfx):]
            self._query_result(task_id, payload)
        elif topic.startswith(self._led_task_pfx):
            task_id = topic[len(self._led_task_pfx):]
            self._handle_led_task(payload, task_id)

    # ─────────────────────────────────────────────────────────
    #  LED execution — ISM validates first, then BSM acts
    # ─────────────────────────────────────────────────────────
    def _exec_led(self, action, params):
        if not valid_params(action, params):
            raise ValueError("invalid lamp action parameters")
        trigger = {"SET_STEADY": Trigger.CMD_STEADY, "TURN_OFF": Trigger.CMD_OFF,
                   "BLINK": Trigger.CMD_BLINK}.get(action)
        if not trigger or not self._ism_led.allows(trigger):
            return False
        # Hardware runs before committing the public state; failures never announce a target state.
        if action == "SET_STEADY":
            color = tuple(params.get(key, self._last_on[index])
                          for index, key in enumerate(("r", "g", "b", "brightness")))
            if self._ism_led.state == State.ON and color == self._last_on:
                self._publish_led_state()
                return True
            self._bsm.led_set_color(*color)
            self._last_on = color
        elif action == "TURN_OFF":
            if self._ism_led.state == State.OFF:
                self._publish_led_state()
                return True
            self._bsm.led_set_state("OFF")
        elif action == "BLINK":
            blink = (params.get("r", 255), params.get("g", 255),
                     params.get("b", 255), params.get("count", BLINK_DEFAULT))
            blink_id = self._bsm.led_blink(*blink)

        was_blinking = self._ism_led.state == State.BLINKING
        if action == "BLINK":
            if not was_blinking:
                self._blink_restore = (State.ON if self._ism_led.state == State.ON
                                       else State.OFF)
            self._blink_id = blink_id
            self._blink_config = blink
        elif was_blinking:
            self._blink_restore = None
            self._blink_id = None
            self._blink_config = None
        ok = self._ism_led.transition(trigger)
        if self._pending_blink:
            tid, sid = self._pending_blink
            self._pending_blink = None
            self._publish_result(tid, sid, "cancelled", "superseded")
        self._publish_led_state()
        return ok

    # ─────────────────────────────────────────────────────────
    #  Called by BSM event_cb for hardware-originated events
    # ─────────────────────────────────────────────────────────
    def on_bsm_event(self, event, data):
        ts = unix_time()

        if event in ("LIGHT_CHANGED", "LIGHT_HEARTBEAT"):
            payload = {"unit_id": UNIT_LIGHT, "value": data["value"],
                       "level": data["level"], "ts": ts}
            self._mqtt.publish("ssm/agents/{}/state".format(UNIT_LIGHT),
                               payload, retain=True)
            if event == "LIGHT_CHANGED":
                self._mqtt.publish("ssm/agents/{}/event".format(UNIT_LIGHT), payload)
            if self._ism_light.state == "ERROR":
                self._ism_light.transition(Trigger.SENSOR_RECOVERED)

        elif event in ("IR_CHANGED", "IR_HEARTBEAT"):
            payload = {"unit_id": UNIT_IR, "presence": data["presence"],
                       "raw": data["raw"], "ts": ts}
            self._mqtt.publish("ssm/agents/{}/state".format(UNIT_IR),
                               payload, retain=True)
            if event == "IR_CHANGED":
                self._mqtt.publish("ssm/agents/{}/event".format(UNIT_IR), payload)

        elif event == "SOUND_DETECTED":
            payload = {"unit_id": UNIT_SOUND, "detected": True, "ts": ts}
            self._mqtt.publish("ssm/agents/{}/event".format(UNIT_SOUND), payload)

        elif event == "BLINK_DONE":
            if (self._ism_led.state != State.BLINKING or
                    self._blink_config[3] == 0 or
                    data.get("blink_id") != self._blink_id):
                return
            target = self._blink_restore
            # Restore pixels before announcing the stable state or task success.
            try:
                if target == State.ON:
                    self._bsm.led_set_color(*self._last_on)
                else:
                    self._bsm.led_set_state("OFF")
            except Exception as exc:
                # Keep the last confirmed state and restore target for retries.
                # Execution errors belong in task results, not a fourth LED state.
                self._blink_id = None
                self._publish_led_state(force=True)
                if self._pending_blink:
                    tid, sid = self._pending_blink
                    self._pending_blink = None
                    self._publish_result(tid, sid, "error", str(exc))
                return
            self._blink_restore = None
            self._blink_id = None
            self._blink_config = None
            restored = self._ism_led.transition(Trigger.BLINK_DONE, target)
            self._publish_led_state()
            if self._pending_blink:
                tid, sid = self._pending_blink
                self._pending_blink = None
                self._publish_result(tid, sid, "ok" if restored else "error",
                                     "" if restored else "restore_state_unconfirmed")

    # ─────────────────────────────────────────────────────────
    #  Orchestrator task handler
    #  Topic: ssm/task/{unit_id}/{task_id}
    # ─────────────────────────────────────────────────────────
    def _query_result(self, task_id, payload):
        if not isinstance(payload, dict) or payload.get("task_id") != task_id:
            return
        for result in self._recent_results:
            if result["task_id"] == task_id:
                self._mqtt.publish("ssm/result/{}/{}".format(UNIT_LED, task_id), result, qos=1)
                return
        if self._pending_blink and self._pending_blink[0] == task_id:
            self._publish_result(task_id, self._pending_blink[1], "executing")
            return
        # No execution is owned by this ID. Preserve uncertainty, and cache a
        # tombstone so a delayed duplicate cannot execute it after the query.
        self._publish_result(task_id, payload.get("session_id", ""), "unknown",
                             "receipt_unavailable")

    def _handle_led_task(self, p, task_id):
        for result in self._recent_results:
            if result["task_id"] == task_id:
                self._mqtt.publish("ssm/result/{}/{}".format(UNIT_LED, task_id), result, qos=1)
                return
        if self._pending_blink and self._pending_blink[0] == task_id:
            self._publish_result(task_id, self._pending_blink[1], "executing")
            return
        session_id = p.get("session_id", "") if isinstance(p, dict) else ""
        correlation = {}
        if isinstance(p, dict):
            for field in ("trace_id", "run_id", "request_id"):
                value = p.get(field)
                if isinstance(value, str) and 0 < len(value) <= 160:
                    correlation[field] = value
        if correlation:
            self._task_correlation[task_id] = correlation
        action     = p.get("action") if isinstance(p, dict) else None
        params     = p.get("params", {}) if isinstance(p, dict) else {}
        previous_state_task = self._state_task_id
        self._state_task_id = task_id
        try:
            ok = self._exec_led(action, params) if action else False
        except (ValueError, TypeError) as exc:
            self._state_task_id = previous_state_task
            self._publish_result(task_id, session_id, "blocked", str(exc))
            return
        except Exception as exc:
            self._state_task_id = previous_state_task
            self._publish_result(task_id, session_id, "error", str(exc))
            return
        if not ok:
            self._state_task_id = previous_state_task
        if ok and action == "BLINK" and self._blink_config[3] > 0:
            self._pending_blink = (task_id, session_id)
            self._publish_result(task_id, session_id, "executing")
        else:
            self._publish_result(task_id, session_id, "ok" if ok else "blocked",
                                 "" if ok else "invalid_action_or_state")

    def _publish_result(self, task_id, session_id, result, error=""):
        payload = {
            "unit_id": UNIT_LED,
            "task_id": task_id, "session_id": session_id,
            "result": result, "error": error,
            "ism_state": self._ism_led.state, "ts": unix_time(),
        }
        if result == "unknown" and error == "receipt_unavailable":
            payload["execution_active"] = False
        payload.update(self._task_correlation.get(task_id, {}))
        if result != "executing":
            self._task_correlation.pop(task_id, None)
            self._recent_results.append(payload)
            if len(self._recent_results) > 16:
                self._recent_results.pop(0)
        self._mqtt.publish("ssm/result/{}/{}".format(UNIT_LED, task_id), payload, qos=1)

    def republish_recent_results(self):
        """Restore terminal acknowledgements lost during a broker outage."""
        for payload in self._recent_results:
            if not self._mqtt.publish(
                    "ssm/result/{}/{}".format(UNIT_LED, payload["task_id"]), payload, qos=1):
                break

    def _publish_led_state(self, force=False):
        state = self._ism_led.state
        if state == State.ON:
            values = self._last_on
        elif state == State.BLINKING:
            values = self._blink_config[:3] + (255, self._blink_config[3])
        else:
            values = (0, 0, 0, 0)
        snapshot = (state,) + values + self._last_on
        if not force and snapshot == self._last_led_snapshot:
            return
        payload = {"unit_id": UNIT_LED,
                   "ism": state, "r": values[0], "g": values[1],
                   "b": values[2], "brightness": values[3], "ts": unix_time(),
                   "last_on": {"r": self._last_on[0], "g": self._last_on[1],
                               "b": self._last_on[2], "brightness": self._last_on[3]}}
        if self._state_task_id:
            payload["task_id"] = self._state_task_id
        if state == State.BLINKING:
            payload["count"] = values[4]
        self._mqtt.publish("ssm/agents/{}/state".format(UNIT_LED), payload, retain=True)
        self._last_led_snapshot = snapshot
