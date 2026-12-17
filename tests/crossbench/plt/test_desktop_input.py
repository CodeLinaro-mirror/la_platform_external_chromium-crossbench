# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import datetime as dt
import unittest
from typing import TYPE_CHECKING, Final, override
from unittest import mock

from crossbench.action_runner.input_events import (
  InputEvent,
  KeyEvent,
  MouseMoveEvent,
  WaitEvent,
)
from crossbench.action_runner.virtual_device.keyboard import (
  KeyboardVirtualDeviceConfig,
)
from crossbench.action_runner.virtual_device.mouse import (
  MouseVirtualDeviceConfig,
)
from crossbench.benchmarks.loading.point import Point
from crossbench.plt.base import INPUT_DRAIN_BUFFER
from crossbench.plt.desktop_input import (
  DesktopInputInjector,
  DesktopVirtualDevice,
)
from tests import test_helper

if TYPE_CHECKING:
  from crossbench.action_runner.virtual_device.virtual_device_config import (
    VirtualDeviceConfig,
  )


class FakeClock:
  def __init__(self) -> None:
    self.now: float = 10.0
    self.sleeps: Final[list[float]] = []

  def monotonic(self) -> float:
    return self.now

  def sleep(self, seconds: float) -> None:
    self.sleeps.append(seconds)
    self.now += seconds


class FakeInjector(DesktopInputInjector[DesktopVirtualDevice]):
  def __init__(self, clock: FakeClock) -> None:
    super().__init__(sleep=clock.sleep, monotonic=clock.monotonic)
    self.keepalive_interval: float = 0
    self.fail_on_inject: bool = False
    self.created: Final[list[str]] = []
    self.destroyed: Final[list[str]] = []
    self.injected: Final[list[InputEvent]] = []
    self.keepalives: Final[list[float]] = []
    self.ended: Final[list[str]] = []
    self._clock: Final[FakeClock] = clock

  @override
  def _create_device(
    self, device_config: VirtualDeviceConfig
  ) -> DesktopVirtualDevice:
    self.created.append(device_config.name)
    return DesktopVirtualDevice(
      name=device_config.name, device_type=device_config.device_type
    )

  @override
  def _destroy_device(self, device: DesktopVirtualDevice) -> None:
    self.destroyed.append(device.name)

  @override
  def _keepalive_interval(self, device: DesktopVirtualDevice) -> float:
    del device
    return self.keepalive_interval

  @override
  def _keepalive(self, device: DesktopVirtualDevice) -> None:
    del device
    self.keepalives.append(self._clock.now)

  @override
  def _end_sequence(self, device: DesktopVirtualDevice) -> None:
    self.ended.append(device.name)

  @override
  def _inject_event(
    self, device: DesktopVirtualDevice, event: InputEvent
  ) -> None:
    if self.fail_on_inject:
      raise RuntimeError("injection failed")
    self.injected.append(event)


class DesktopInputInjectorTestCase(unittest.TestCase):
  @override
  def setUp(self) -> None:
    super().setUp()
    self.clock: FakeClock = FakeClock()
    self.injector: FakeInjector = FakeInjector(self.clock)
    self.injector.setup_virtual_devices(
      (KeyboardVirtualDeviceConfig(name="keyboard"),)
    )

  def test_setup_and_teardown(self) -> None:
    self.injector.setup_virtual_devices(
      (KeyboardVirtualDeviceConfig(name="keyboard"),)
    )
    self.assertListEqual(self.injector.created, ["keyboard"])
    self.injector.teardown_virtual_devices()
    self.assertListEqual(self.injector.destroyed, ["keyboard"])
    with self.assertRaisesRegex(RuntimeError, "not initialized"):
      self.injector.inject_input_events(
        "keyboard", (KeyEvent("KeyA", is_down=True),)
      )

  def test_end_sequence_after_failure(self) -> None:
    self.injector.fail_on_inject = True
    with self.assertRaisesRegex(RuntimeError, "injection failed"):
      self.injector.inject_input_events(
        "keyboard", (KeyEvent("KeyA", is_down=True),)
      )
    self.assertListEqual(self.injector.ended, ["keyboard"])
    self.assertListEqual(self.clock.sleeps, [])

  def test_drain_buffer_only_after_injected_events(self) -> None:
    self.injector.inject_input_events(
      "keyboard", (WaitEvent(dt.timedelta(milliseconds=10)),)
    )
    self.assertEqual(len(self.clock.sleeps), 1)
    self.assertAlmostEqual(self.clock.sleeps[0], 0.01)
    self.injector.inject_input_events(
      "keyboard", (KeyEvent("KeyA", is_down=True),)
    )
    self.assertEqual(len(self.clock.sleeps), 2)
    self.assertAlmostEqual(
      self.clock.sleeps[1], INPUT_DRAIN_BUFFER.total_seconds()
    )
    self.assertListEqual(self.injector.ended, ["keyboard", "keyboard"])

  def test_keepalive_during_wait(self) -> None:
    self.injector.keepalive_interval = 0.1
    start = self.clock.now
    self.injector.inject_input_events(
      "keyboard",
      (
        KeyEvent("KeyA", is_down=True),
        WaitEvent(dt.timedelta(milliseconds=250)),
        KeyEvent("KeyA", is_down=False),
      ),
    )
    self.assertEqual(len(self.injector.injected), 2)
    self.assertEqual(len(self.injector.keepalives), 2)
    self.assertAlmostEqual(self.injector.keepalives[0] - start, 0.1)
    self.assertAlmostEqual(self.injector.keepalives[1] - start, 0.2)
    self.assertAlmostEqual(
      self.clock.now - start, 0.25 + INPUT_DRAIN_BUFFER.total_seconds()
    )

  def test_no_keepalive_by_default(self) -> None:
    self.injector.inject_input_events(
      "keyboard",
      (
        KeyEvent("KeyA", is_down=True),
        WaitEvent(dt.timedelta(seconds=1)),
        KeyEvent("KeyA", is_down=False),
      ),
    )
    self.assertListEqual(self.injector.keepalives, [])
    self.assertAlmostEqual(self.clock.sleeps[0], 1)

  def test_unsupported_event_type(self) -> None:
    with self.assertRaisesRegex(ValueError, "Unsupported event type"):
      self.injector.inject_input_events(
        # Event types are matched exactly, not with isinstance().
        "keyboard",
        (mock.Mock(spec=KeyEvent),),
      )
    self.assertListEqual(self.injector.injected, [])

  def test_setup_same_name_different_type(self) -> None:
    with self.assertRaisesRegex(ValueError, "already set up as a keyboard"):
      self.injector.setup_virtual_devices(
        (MouseVirtualDeviceConfig(name="keyboard"),)
      )
    self.assertListEqual(self.injector.created, ["keyboard"])

  def test_device_type_checked_before_injecting(self) -> None:
    with self.assertRaisesRegex(ValueError, "Cannot inject MouseMoveEvent"):
      self.injector.inject_input_events(
        "keyboard",
        (
          KeyEvent("KeyA", is_down=True),
          WaitEvent(dt.timedelta(seconds=1)),
          MouseMoveEvent(Point(10, 10)),
        ),
      )
    self.assertListEqual(self.injector.injected, [])
    self.assertListEqual(self.clock.sleeps, [])


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
