# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import ctypes
import dataclasses
import datetime as dt
import sys
import unittest
from typing import Final, override
from unittest import mock

from crossbench.action_runner.action.enums import ButtonClick
from crossbench.action_runner.input_events import (
  KeyEvent,
  MouseButtonEvent,
  MouseMoveEvent,
  TouchEvent,
  WaitEvent,
)
from crossbench.action_runner.keyboard_layout import (
  US_KEYBOARD_LAYOUT,
  W3C_TO_ANDROID_KEYCODE,
)
from crossbench.action_runner.virtual_device.keyboard import (
  KeyboardVirtualDeviceConfig,
)
from crossbench.action_runner.virtual_device.mouse import (
  MouseVirtualDeviceConfig,
)
from crossbench.action_runner.virtual_device.touchscreen import (
  TouchscreenVirtualDeviceConfig,
)
from crossbench.benchmarks.loading.point import Point
from crossbench.plt.base import INPUT_DRAIN_BUFFER
from crossbench.plt.macos import MacOSPlatform
from crossbench.plt.macos_input import (
  APPLICATION_SERVICES_PATH,
  CG_EVENT_FLAG_COMMAND,
  CG_EVENT_FLAG_SHIFT,
  CG_EVENT_FLAGS_CHANGED,
  CG_EVENT_LEFT_MOUSE_DOWN,
  CG_EVENT_LEFT_MOUSE_DRAGGED,
  CG_EVENT_LEFT_MOUSE_UP,
  CG_EVENT_MOUSE_MOVED,
  CG_EVENT_OTHER_MOUSE_DOWN,
  CG_EVENT_OTHER_MOUSE_DRAGGED,
  CG_EVENT_OTHER_MOUSE_UP,
  CG_EVENT_RIGHT_MOUSE_DOWN,
  CG_EVENT_RIGHT_MOUSE_DRAGGED,
  CG_EVENT_RIGHT_MOUSE_UP,
  CG_EVENT_SOURCE_STATE_PRIVATE,
  CG_HID_EVENT_TAP,
  CG_MOUSE_BUTTON_CENTER,
  CG_MOUSE_BUTTON_LEFT,
  CG_MOUSE_BUTTON_RIGHT,
  CG_SCROLL_EVENT_UNIT_PIXEL,
  CG_SCROLL_PHASE_BEGAN,
  CG_SCROLL_PHASE_CANCELLED,
  CG_SCROLL_PHASE_CHANGED,
  CG_SCROLL_PHASE_ENDED,
  CG_SCROLL_WHEEL_EVENT_SCROLL_PHASE,
  CORE_FOUNDATION_PATH,
  CORE_GRAPHICS_PATH,
  SCROLL_WHEEL_COUNT,
  TOUCH_EMULATION_WARNING,
  W3C_TO_MAC_VK,
  CGPoint,
  CtypesMacOSInputApi,
  MacOSInputApi,
  MacOSInputInjector,
)
from tests import test_helper
from tests.crossbench.mock_helper import MacOsMockPlatform


@dataclasses.dataclass(frozen=True)
class RecordedKey:
  virtual_key: int
  is_down: bool
  flags: int


@dataclasses.dataclass(frozen=True)
class RecordedMouse:
  event_type: int
  x: float
  y: float
  button: int
  flags: int


@dataclasses.dataclass(frozen=True)
class RecordedScroll:
  dx: int
  dy: int
  phase: int
  flags: int


type RecordedEvent = RecordedKey | RecordedMouse | RecordedScroll


class FakeMacOSInputApi(MacOSInputApi):
  """Records the native macOS CoreGraphics events that would be injected."""

  def __init__(self, scale: float = 2.0, trusted: bool = True) -> None:
    self.scale: float = scale
    self.trusted: bool = trusted
    self.cursor: CGPoint = CGPoint(5.0, 6.0)
    self.events: Final[list[RecordedEvent]] = []

  @override
  def post_keyboard_event(
    self, virtual_key: int, is_down: bool, flags: int
  ) -> None:
    self.events.append(RecordedKey(virtual_key, is_down, flags))

  @override
  def post_mouse_event(
    self, event_type: int, position: CGPoint, button: int, flags: int
  ) -> None:
    self.events.append(
      RecordedMouse(event_type, position.x, position.y, button, flags)
    )

  @override
  def backing_scale_factor(self) -> float:
    return self.scale

  @override
  def is_accessibility_trusted(self) -> bool:
    return self.trusted

  @override
  def cursor_position(self) -> CGPoint:
    return self.cursor

  @override
  def post_scroll_wheel_event(
    self, dx_points: int, dy_points: int, phase: int, flags: int
  ) -> None:
    self.events.append(RecordedScroll(dx_points, dy_points, phase, flags))


class FakeClock:
  def __init__(self) -> None:
    self.now: float = 10.0
    self.sleeps: Final[list[float]] = []

  def monotonic(self) -> float:
    return self.now

  def sleep(self, seconds: float) -> None:
    self.sleeps.append(seconds)
    self.now += seconds


class MacOSInputInjectorTestCase(unittest.TestCase):
  @override
  def setUp(self) -> None:
    super().setUp()
    self.api = FakeMacOSInputApi(scale=2.0)
    self.clock = FakeClock()
    self.injector = MacOSInputInjector(
      self.api, sleep=self.clock.sleep, monotonic=self.clock.monotonic
    )
    self.injector.setup_virtual_devices(
      (
        KeyboardVirtualDeviceConfig(name="keyboard"),
        MouseVirtualDeviceConfig(name="mouse"),
        TouchscreenVirtualDeviceConfig(name="touch"),
      )
    )

  def test_setup_is_idempotent(self):
    self.injector.setup_virtual_devices(
      (TouchscreenVirtualDeviceConfig(name="touch"),)
    )
    self.injector.inject_input_events(
      "keyboard", (KeyEvent("KeyA", is_down=True),)
    )
    self.assertEqual(len(self.api.events), 1)

  def test_teardown_clears_devices(self):
    self.injector.teardown_virtual_devices()
    with self.assertRaisesRegex(RuntimeError, "not initialized"):
      self.injector.inject_input_events(
        "touch", (TouchEvent(Point(1, 1), is_down=True),)
      )

  def test_key(self):
    # KeyA maps to 0x00 on macOS (falsy int, must not be rejected).
    self.injector.inject_input_events(
      "keyboard",
      (
        KeyEvent("KeyA", is_down=True),
        KeyEvent("KeyA", is_down=False),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedKey(0x00, True, 0),
        RecordedKey(0x00, False, 0),
      ],
    )

  def test_key_shifted_sequence(self):
    self.injector.inject_input_events(
      "keyboard",
      (
        KeyEvent("ShiftLeft", is_down=True),
        KeyEvent("Digit1", is_down=True),
        KeyEvent("Digit1", is_down=False),
        KeyEvent("ShiftLeft", is_down=False),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedKey(0x38, True, CG_EVENT_FLAG_SHIFT),
        RecordedKey(0x12, True, CG_EVENT_FLAG_SHIFT),
        RecordedKey(0x12, False, CG_EVENT_FLAG_SHIFT),
        RecordedKey(0x38, False, 0),
      ],
    )

  def test_key_multiple_modifiers(self):
    self.injector.inject_input_events(
      "keyboard",
      (
        KeyEvent("MetaLeft", is_down=True),
        KeyEvent("ShiftLeft", is_down=True),
        KeyEvent("KeyZ", is_down=True),
        KeyEvent("KeyZ", is_down=False),
        KeyEvent("ShiftLeft", is_down=False),
        KeyEvent("MetaLeft", is_down=False),
      ),
    )
    both = CG_EVENT_FLAG_COMMAND | CG_EVENT_FLAG_SHIFT
    self.assertListEqual(
      self.api.events,
      [
        RecordedKey(0x37, True, CG_EVENT_FLAG_COMMAND),
        RecordedKey(0x38, True, both),
        RecordedKey(0x06, True, both),
        RecordedKey(0x06, False, both),
        RecordedKey(0x38, False, CG_EVENT_FLAG_COMMAND),
        RecordedKey(0x37, False, 0),
      ],
    )

  def test_all_us_keyboard_layout_keys_supported(self):
    for mapping in US_KEYBOARD_LAYOUT.values():
      self.assertIn(mapping.code, W3C_TO_MAC_VK)
    for w3c_code in W3C_TO_ANDROID_KEYCODE:
      self.assertIn(w3c_code, W3C_TO_MAC_VK)

  def test_unsupported_key(self):
    with self.assertRaisesRegex(ValueError, "NumpadEnter"):
      self.injector.inject_input_events(
        "keyboard", (KeyEvent("NumpadEnter", is_down=True),)
      )
    self.assertListEqual(self.api.events, [])

  def test_mouse_move_scales_retina_pixels_to_points(self):
    self.injector.inject_input_events(
      "mouse",
      (
        MouseMoveEvent(Point(0, 0)),
        MouseMoveEvent(Point(200, 400)),
        MouseMoveEvent(Point(3456, 2234)),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(CG_EVENT_MOUSE_MOVED, 0.0, 0.0, CG_MOUSE_BUTTON_LEFT, 0),
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 100.0, 200.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 1728.0, 1117.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
      ],
    )

  def test_mouse_buttons_and_drag(self):
    self.injector.inject_input_events(
      "mouse",
      (
        MouseMoveEvent(Point(100, 200)),
        MouseButtonEvent(ButtonClick.LEFT, is_down=True),
        MouseMoveEvent(Point(120, 240)),
        MouseButtonEvent(ButtonClick.LEFT, is_down=False),
        MouseButtonEvent(ButtonClick.RIGHT, is_down=True),
        MouseMoveEvent(Point(140, 260)),
        MouseButtonEvent(ButtonClick.RIGHT, is_down=False),
        MouseButtonEvent(ButtonClick.MIDDLE, is_down=True),
        MouseMoveEvent(Point(160, 280)),
        MouseButtonEvent(ButtonClick.MIDDLE, is_down=False),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 50.0, 100.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_DOWN, 50.0, 100.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_DRAGGED, 60.0, 120.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_UP, 60.0, 120.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_RIGHT_MOUSE_DOWN, 60.0, 120.0, CG_MOUSE_BUTTON_RIGHT, 0
        ),
        RecordedMouse(
          CG_EVENT_RIGHT_MOUSE_DRAGGED, 70.0, 130.0, CG_MOUSE_BUTTON_RIGHT, 0
        ),
        RecordedMouse(
          CG_EVENT_RIGHT_MOUSE_UP, 70.0, 130.0, CG_MOUSE_BUTTON_RIGHT, 0
        ),
        RecordedMouse(
          CG_EVENT_OTHER_MOUSE_DOWN, 70.0, 130.0, CG_MOUSE_BUTTON_CENTER, 0
        ),
        RecordedMouse(
          CG_EVENT_OTHER_MOUSE_DRAGGED, 80.0, 140.0, CG_MOUSE_BUTTON_CENTER, 0
        ),
        RecordedMouse(
          CG_EVENT_OTHER_MOUSE_UP, 80.0, 140.0, CG_MOUSE_BUTTON_CENTER, 0
        ),
      ],
    )

  def test_touch_tap(self):
    self.injector.inject_input_events(
      "touch",
      (
        TouchEvent(Point(20, 40), is_down=True),
        TouchEvent(Point(20, 40), is_down=False),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_DOWN, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_UP, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
      ],
    )

  def test_touch_swipe_scroll(self):
    self.injector.inject_input_events(
      "touch",
      (
        TouchEvent(Point(20, 200), is_down=True),
        TouchEvent(Point(20, 100), is_down=True),
        TouchEvent(Point(20, 0), is_down=True),
        TouchEvent(Point(20, 0), is_down=False),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 10.0, 100.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedScroll(0, -50, CG_SCROLL_PHASE_BEGAN, 0),
        RecordedScroll(0, -50, CG_SCROLL_PHASE_CHANGED, 0),
        RecordedScroll(0, 0, CG_SCROLL_PHASE_ENDED, 0),
      ],
    )

  def test_touch_two_event_swipe(self):
    self.injector.inject_input_events(
      "touch",
      (
        TouchEvent(Point(20, 200), is_down=True),
        TouchEvent(Point(60, 100), is_down=False),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 10.0, 100.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedScroll(20, -50, CG_SCROLL_PHASE_BEGAN, 0),
        RecordedScroll(0, 0, CG_SCROLL_PHASE_ENDED, 0),
      ],
    )

  def test_touch_secondary_slot_not_supported(self):
    with self.assertRaisesRegex(ValueError, "slot 1 is not supported"):
      self.injector.inject_input_events(
        "touch",
        (
          TouchEvent(Point(20, 100), is_down=True, slot=0),
          TouchEvent(Point(80, 100), is_down=True, slot=1),
        ),
      )
    # The sequence is rejected before anything is injected.
    self.assertListEqual(self.api.events, [])

  def test_touch_emulation_warns_once(self):
    tap = (
      TouchEvent(Point(20, 40), is_down=True),
      TouchEvent(Point(20, 40), is_down=False),
    )
    with self.assertLogs(level="WARNING") as logs:
      self.injector.inject_input_events("touch", tap)
      self.injector.inject_input_events("touch", tap)
    self.assertListEqual(
      logs.output, [f"WARNING:root:{TOUCH_EMULATION_WARNING}"]
    )

  def test_touch_release_without_down(self):
    with self.assertRaisesRegex(ValueError, "released but not down"):
      self.injector.inject_input_events(
        "touch", (TouchEvent(Point(1, 1), is_down=False),)
      )

  def test_touch_on_keyboard_device(self):
    with self.assertRaisesRegex(ValueError, "touchscreen"):
      self.injector.inject_input_events(
        "keyboard", (TouchEvent(Point(1, 1), is_down=True),)
      )

  def test_lazy_default_device(self):
    with self.assertLogs(level="WARNING") as logs:
      self.injector.inject_input_events(
        "default_touchscreen",
        (
          TouchEvent(Point(2, 4), is_down=True),
          TouchEvent(Point(2, 4), is_down=False),
        ),
      )
    self.assertIn("Lazily initializing", logs.output[0])
    self.assertEqual(len(self.api.events), 3)

  def test_missing_accessibility_permission(self):
    with self.assertRaisesRegex(PermissionError, "Accessibility"):
      MacOSInputInjector(FakeMacOSInputApi(trusted=False))

  def test_lazy_default_device_uses_setup_callback(self):
    setup_devices = mock.Mock()
    injector = MacOSInputInjector(
      self.api,
      sleep=self.clock.sleep,
      monotonic=self.clock.monotonic,
      setup_devices=setup_devices,
    )
    setup_devices.side_effect = injector.setup_virtual_devices
    with self.assertLogs(level="WARNING"):
      injector.inject_input_events(
        "default_mouse", (MouseMoveEvent(Point(1, 1)),)
      )
    setup_devices.assert_called_once()
    (configs,) = setup_devices.call_args.args
    self.assertEqual([config.name for config in configs], ["default_mouse"])

  def test_device_type_mismatch(self):
    with self.assertRaisesRegex(ValueError, "expected a mouse device"):
      self.injector.inject_input_events(
        "keyboard", (MouseMoveEvent(Point(1, 1)),)
      )
    with self.assertRaisesRegex(ValueError, "expected a keyboard device"):
      self.injector.inject_input_events(
        "mouse", (KeyEvent("KeyA", is_down=True),)
      )
    self.assertListEqual(self.api.events, [])

  def test_touch_tap_without_release(self):
    with self.assertLogs(level="WARNING") as logs:
      self.injector.inject_input_events(
        "touch", (TouchEvent(Point(20, 40), is_down=True),)
      )
    self.assertIn("Releasing the touch contact", "\n".join(logs.output))
    self.assertEqual(
      self.api.events[-1],
      RecordedMouse(
        CG_EVENT_LEFT_MOUSE_UP, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
      ),
    )
    # The next tap starts a new contact instead of moving the old one.
    self.injector.inject_input_events(
      "touch",
      (
        TouchEvent(Point(60, 80), is_down=True),
        TouchEvent(Point(60, 80), is_down=False),
      ),
    )
    self.assertEqual(
      self.api.events[-2],
      RecordedMouse(
        CG_EVENT_LEFT_MOUSE_DOWN, 30.0, 40.0, CG_MOUSE_BUTTON_LEFT, 0
      ),
    )

  def test_touch_released_after_failure(self):
    events = (
      TouchEvent(Point(20, 40), is_down=True),
      TouchEvent(Point(20, 40), is_down=False),
    )
    with (
      mock.patch.object(
        self.injector,
        "_inject_event",
        wraps=self.injector._inject_event,
        side_effect=(mock.DEFAULT, RuntimeError("injection failed")),
      ),
      self.assertLogs(level="WARNING"),
      self.assertRaisesRegex(RuntimeError, "injection failed"),
    ):
      self.injector.inject_input_events("touch", events)
    self.assertEqual(
      self.api.events[-1],
      RecordedMouse(
        CG_EVENT_LEFT_MOUSE_UP, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
      ),
    )

  def test_swipe_without_release_posts_no_click(self):
    with self.assertLogs(level="WARNING"):
      self.injector.inject_input_events(
        "touch",
        (
          TouchEvent(Point(20, 40), is_down=True),
          TouchEvent(Point(20, 140), is_down=True),
        ),
      )
    clicks = [
      event
      for event in self.api.events
      if isinstance(event, RecordedMouse)
      and event.event_type != CG_EVENT_MOUSE_MOVED
    ]
    self.assertListEqual(clicks, [])
    self.assertEqual(
      self.api.events[-1], RecordedScroll(0, 0, CG_SCROLL_PHASE_CANCELLED, 0)
    )

  def test_retina_one_pixel_move_is_a_tap(self):
    self.injector.inject_input_events(
      "touch",
      (
        TouchEvent(Point(20, 40), is_down=True),
        TouchEvent(Point(21, 40), is_down=False),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_DOWN, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_UP, 10.5, 20.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
      ],
    )

  def test_failed_touch_down_posts_no_mouse_up(self):
    with (
      mock.patch.object(
        self.api,
        "post_mouse_event",
        wraps=self.api.post_mouse_event,
        side_effect=(mock.DEFAULT, RuntimeError("down failed")),
      ),
      self.assertRaisesRegex(RuntimeError, "down failed"),
    ):
      self.injector.inject_input_events(
        "touch",
        (
          TouchEvent(Point(20, 40), is_down=True),
          TouchEvent(Point(20, 40), is_down=False),
        ),
      )
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(CG_EVENT_MOUSE_MOVED, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0)
      ],
    )

  def test_unknown_device(self):
    with self.assertRaisesRegex(RuntimeError, "not initialized"):
      self.injector.inject_input_events(
        "unknown", (KeyEvent("KeyA", is_down=True),)
      )

  def test_wait_events_use_deadlines(self):
    start = self.clock.now
    self.injector.inject_input_events(
      "keyboard",
      (
        KeyEvent("KeyA", is_down=True),
        WaitEvent(dt.timedelta(milliseconds=50)),
        KeyEvent("KeyA", is_down=False),
        WaitEvent(dt.timedelta(milliseconds=20)),
      ),
    )
    self.assertEqual(len(self.api.events), 2)
    self.assertAlmostEqual(self.clock.sleeps[0], 0.05)
    self.assertAlmostEqual(self.clock.sleeps[1], 0.02)
    self.assertAlmostEqual(
      self.clock.sleeps[2], INPUT_DRAIN_BUFFER.total_seconds()
    )
    self.assertAlmostEqual(
      self.clock.now - start, 0.07 + INPUT_DRAIN_BUFFER.total_seconds()
    )

  def test_wait_events_compensate_injection_time(self):

    def slow_post_key(virtual_key: int, is_down: bool, flags: int) -> None:
      del virtual_key, is_down, flags
      self.clock.now += 0.03

    self.api.post_keyboard_event = slow_post_key
    self.injector.inject_input_events(
      "keyboard",
      (
        KeyEvent("KeyA", is_down=True),
        WaitEvent(dt.timedelta(milliseconds=50)),
        KeyEvent("KeyA", is_down=False),
      ),
    )
    self.assertAlmostEqual(self.clock.sleeps[0], 0.02)

  def test_only_wait_events(self):
    self.injector.inject_input_events(
      "keyboard", (WaitEvent(dt.timedelta(milliseconds=10)),)
    )
    self.assertEqual(len(self.clock.sleeps), 1)
    self.assertAlmostEqual(self.clock.sleeps[0], 0.01)

  def test_click_without_move_uses_cursor_position(self):
    self.injector.inject_input_events(
      "mouse",
      (
        MouseButtonEvent(ButtonClick.LEFT, is_down=True),
        MouseButtonEvent(ButtonClick.LEFT, is_down=False),
      ),
    )
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_DOWN, 5.0, 6.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_LEFT_MOUSE_UP, 5.0, 6.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
      ],
    )

  def test_failure_releases_held_modifier(self):
    with (
      self.assertLogs(level="WARNING"),
      self.assertRaisesRegex(ValueError, "not supported"),
    ):
      self.injector.inject_input_events(
        "keyboard",
        (
          KeyEvent("ShiftLeft", is_down=True),
          KeyEvent("Unidentified", is_down=True),
        ),
      )
    self.assertEqual(
      self.api.events[-1], RecordedKey(W3C_TO_MAC_VK["ShiftLeft"], False, 0)
    )

  def test_teardown_releases_pressed_button(self):
    self.injector.inject_input_events(
      "mouse",
      (
        MouseMoveEvent(Point(20, 40)),
        MouseButtonEvent(ButtonClick.LEFT, is_down=True),
      ),
    )
    with self.assertLogs(level="WARNING"):
      self.injector.teardown_virtual_devices()
    self.assertEqual(
      self.api.events[-1],
      RecordedMouse(
        CG_EVENT_LEFT_MOUSE_UP, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
      ),
    )

  def test_scale_is_not_cached(self):
    self.injector.inject_input_events("mouse", (MouseMoveEvent(Point(20, 40)),))
    self.api.scale = 1.0
    self.injector.inject_input_events("mouse", (MouseMoveEvent(Point(20, 40)),))
    self.assertListEqual(
      self.api.events,
      [
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 10.0, 20.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
        RecordedMouse(
          CG_EVENT_MOUSE_MOVED, 20.0, 40.0, CG_MOUSE_BUTTON_LEFT, 0
        ),
      ],
    )


class CGPointStructTestCase(unittest.TestCase):
  def test_cgpoint_size(self):
    self.assertEqual(ctypes.sizeof(CGPoint), 16)

  @unittest.skipIf(sys.platform == "darwin", "Requires a non-macOS host")
  def test_ctypes_api_requires_macos(self):
    with self.assertRaisesRegex(RuntimeError, "macOS"):
      CtypesMacOSInputApi()


class CtypesMacOSInputApiTestCase(unittest.TestCase):
  @override
  def setUp(self) -> None:
    super().setUp()
    self.cg = mock.MagicMock()
    self.cf = mock.MagicMock()
    self.app_services = mock.MagicMock()
    self.load_patcher = mock.patch.object(
      CtypesMacOSInputApi,
      "_load_frameworks",
      return_value=(self.cg, self.cf, self.app_services),
    )
    self.load_patcher.start()
    self.addCleanup(self.load_patcher.stop)
    self.cg.CGEventSourceCreate.return_value = 900

  def test_macos_platform_create_macos_input_api(self):
    # MacOsMockPlatform returns a mock API, check the real implementation.
    api = MacOSPlatform._create_macos_input_api(MacOsMockPlatform())
    self.assertIsInstance(api, CtypesMacOSInputApi)

  def test_load_frameworks_on_darwin(self):
    self.load_patcher.stop()
    fake_cdll = mock.MagicMock(
      side_effect=[self.cg, self.cf, self.app_services]
    )
    with (
      mock.patch.object(sys, "platform", "darwin"),
      mock.patch.object(ctypes, "CDLL", fake_cdll),
    ):
      CtypesMacOSInputApi()
    self.assertListEqual(
      fake_cdll.call_args_list,
      [
        mock.call(CORE_GRAPHICS_PATH),
        mock.call(CORE_FOUNDATION_PATH),
        mock.call(APPLICATION_SERVICES_PATH),
      ],
    )

  def test_is_accessibility_trusted(self):
    api = CtypesMacOSInputApi()
    self.app_services.AXIsProcessTrusted.return_value = False
    self.assertFalse(api.is_accessibility_trusted())
    self.app_services.AXIsProcessTrusted.return_value = True
    self.assertTrue(api.is_accessibility_trusted())

  def test_post_keyboard_event_success_and_error(self):
    api = CtypesMacOSInputApi()
    self.cg.CGEventCreateKeyboardEvent.return_value = 1001
    api.post_keyboard_event(0x00, True, CG_EVENT_FLAG_SHIFT)
    self.cg.CGEventSourceCreate.assert_called_once_with(
      CG_EVENT_SOURCE_STATE_PRIVATE
    )
    self.cg.CGEventCreateKeyboardEvent.assert_called_once_with(900, 0x00, True)
    self.cg.CGEventSetType.assert_not_called()
    self.cg.CGEventSetFlags.assert_called_once_with(1001, CG_EVENT_FLAG_SHIFT)
    self.cg.CGEventPost.assert_called_once_with(CG_HID_EVENT_TAP, 1001)
    self.cf.CFRelease.assert_called_once_with(1001)

    self.cg.CGEventCreateKeyboardEvent.return_value = 0
    with self.assertRaisesRegex(
      RuntimeError, "CGEventCreateKeyboardEvent failed"
    ):
      api.post_keyboard_event(0x00, True, 0)

  def test_post_mouse_event_success_and_error(self):
    api = CtypesMacOSInputApi()
    self.cg.CGEventCreateMouseEvent.return_value = 1002
    point = CGPoint(12.5, 34.5)
    api.post_mouse_event(
      CG_EVENT_LEFT_MOUSE_DOWN, point, CG_MOUSE_BUTTON_LEFT, 0
    )
    src, event_type, pos, button = (
      self.cg.CGEventCreateMouseEvent.call_args.args
    )
    self.assertEqual(src, 900)
    self.assertEqual(event_type, CG_EVENT_LEFT_MOUSE_DOWN)
    self.assertAlmostEqual(pos.x, 12.5)
    self.assertAlmostEqual(pos.y, 34.5)
    self.assertEqual(button, CG_MOUSE_BUTTON_LEFT)
    self.cg.CGEventPost.assert_called_once_with(CG_HID_EVENT_TAP, 1002)
    self.cf.CFRelease.assert_called_once_with(1002)

    self.cg.CGEventCreateMouseEvent.return_value = 0
    with self.assertRaisesRegex(RuntimeError, "CGEventCreateMouseEvent failed"):
      api.post_mouse_event(
        CG_EVENT_LEFT_MOUSE_DOWN, point, CG_MOUSE_BUTTON_LEFT, 0
      )

  def test_post_modifier_key_event_is_flags_changed(self):
    api = CtypesMacOSInputApi()
    self.cg.CGEventCreateKeyboardEvent.return_value = 1003
    api.post_keyboard_event(
      W3C_TO_MAC_VK["ShiftLeft"], True, CG_EVENT_FLAG_SHIFT
    )
    self.cg.CGEventSetType.assert_called_once_with(1003, CG_EVENT_FLAGS_CHANGED)
    self.cg.CGEventSetFlags.assert_called_once_with(1003, CG_EVENT_FLAG_SHIFT)
    self.cf.CFRelease.assert_called_once_with(1003)

  def test_event_source_error(self):
    self.cg.CGEventSourceCreate.return_value = 0
    with self.assertRaisesRegex(RuntimeError, "CGEventSourceCreate failed"):
      CtypesMacOSInputApi()

  def test_cursor_position(self):
    api = CtypesMacOSInputApi()
    self.cg.CGEventCreate.return_value = 1004
    self.cg.CGEventGetLocation.return_value = CGPoint(7.0, 8.0)
    position = api.cursor_position()
    self.cg.CGEventCreate.assert_called_once_with(900)
    self.assertAlmostEqual(position.x, 7.0)
    self.assertAlmostEqual(position.y, 8.0)
    self.cf.CFRelease.assert_called_once_with(1004)

    self.cg.CGEventCreate.return_value = 0
    with self.assertRaisesRegex(RuntimeError, "CGEventCreate failed"):
      api.cursor_position()

  def test_backing_scale_factor(self):
    api = CtypesMacOSInputApi()
    self.cg.CGMainDisplayID.return_value = 1
    self.cg.CGDisplayCopyDisplayMode.return_value = 555
    self.cg.CGDisplayModeGetWidth.return_value = 1728
    self.cg.CGDisplayModeGetPixelWidth.return_value = 3456
    self.assertAlmostEqual(api.backing_scale_factor(), 2.0)
    self.cg.CGDisplayModeRelease.assert_called_once_with(555)

    self.cg.CGDisplayCopyDisplayMode.return_value = 0
    self.assertAlmostEqual(api.backing_scale_factor(), 1.0)

    self.cg.CGDisplayCopyDisplayMode.return_value = 556
    self.cg.CGDisplayModeGetWidth.return_value = 0
    self.assertAlmostEqual(api.backing_scale_factor(), 1.0)
    self.cg.CGDisplayModeRelease.assert_called_with(556)

  def test_post_scroll_wheel_event_success_and_error(self):
    api = CtypesMacOSInputApi()
    self.cg.CGEventCreateScrollWheelEvent2.return_value = 1003
    api.post_scroll_wheel_event(10, -40, CG_SCROLL_PHASE_BEGAN, 0)
    self.cg.CGEventCreateScrollWheelEvent2.assert_called_once_with(
      900, CG_SCROLL_EVENT_UNIT_PIXEL, SCROLL_WHEEL_COUNT, -40, 10, 0
    )
    self.cg.CGEventSetIntegerValueField.assert_called_once_with(
      1003, CG_SCROLL_WHEEL_EVENT_SCROLL_PHASE, CG_SCROLL_PHASE_BEGAN
    )
    self.cg.CGEventPost.assert_called_once_with(CG_HID_EVENT_TAP, 1003)
    self.cf.CFRelease.assert_called_once_with(1003)

    self.cg.CGEventCreateScrollWheelEvent2.return_value = 0
    with self.assertRaisesRegex(
      RuntimeError, "CGEventCreateScrollWheelEvent2 failed"
    ):
      api.post_scroll_wheel_event(10, -40, CG_SCROLL_PHASE_BEGAN, 0)


class MacOSPlatformInputTestCase(unittest.TestCase):
  @override
  def setUp(self) -> None:
    super().setUp()
    self.api = FakeMacOSInputApi(scale=2.0)
    patcher = mock.patch.object(
      MacOsMockPlatform, "_create_macos_input_api", return_value=self.api
    )
    self.create_api = patcher.start()
    self.addCleanup(patcher.stop)
    self.platform = MacOsMockPlatform()

  def test_teardown_without_setup(self):
    self.platform.teardown_virtual_devices()
    self.create_api.assert_not_called()

  def test_setup_without_devices(self):
    self.platform.setup_virtual_devices(())
    self.platform.teardown_virtual_devices()
    self.create_api.assert_not_called()

  def test_inject_input_events(self):
    self.platform.setup_virtual_devices(
      (TouchscreenVirtualDeviceConfig(name="touch"),)
    )
    self.platform.inject_input_events(
      "touch",
      (
        TouchEvent(Point(6, 8), is_down=True),
        TouchEvent(Point(6, 8), is_down=False),
      ),
    )
    self.assertEqual(len(self.api.events), 3)
    self.platform.teardown_virtual_devices()
    self.create_api.assert_called_once()

  def test_uses_platform_sleep(self):
    self.platform.setup_virtual_devices(
      (KeyboardVirtualDeviceConfig(name="keyboard"),)
    )
    self.platform.inject_input_events(
      "keyboard", (KeyEvent("KeyA", is_down=True),)
    )
    # MacOsMockPlatform records sleeps instead of blocking.
    self.assertIn(INPUT_DRAIN_BUFFER.total_seconds(), self.platform.sleeps)

  def test_lazy_default_device_is_listed_by_platform(self):
    with self.assertLogs(level="WARNING"):
      self.platform.inject_input_events(
        "default_keyboard", (KeyEvent("KeyA", is_down=True),)
      )
    self.assertIn("default_keyboard", self.platform.virtual_devices)


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
