# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Shared scheduling and device handling for desktop native input injection.

Subclasses translate crossbench InputEvents into OS input (see
crossbench.plt.win_input and crossbench.plt.macos_input). The base class
manages the virtual devices, checks that every event matches its device type
and replays event sequences against absolute deadlines.
"""

import abc
import dataclasses
import logging
import time
from typing import (
  TYPE_CHECKING,
  Callable,
  ClassVar,
  Final,
  Iterable,
  Mapping,
  Sequence,
)

from immutabledict import immutabledict

from crossbench.action_runner.input_events import (
  InputEvent,
  WaitEvent,
)
from crossbench.action_runner.virtual_device.all import (
  DEFAULT_VIRTUAL_DEVICES,
  EVENT_DEVICE_TYPES,
)
from crossbench.action_runner.virtual_device.virtual_device_type import (
  VirtualDeviceType,
)
from crossbench.plt.base import INPUT_DRAIN_BUFFER

if TYPE_CHECKING:
  from crossbench.action_runner.virtual_device.virtual_device_config import (
    VirtualDeviceConfig,
  )

type SetupDevicesCallback = Callable[[tuple[VirtualDeviceConfig, ...]], None]


@dataclasses.dataclass
class DesktopVirtualDevice:
  name: str
  device_type: VirtualDeviceType


class DesktopInputInjector[DesktopVirtualDeviceT: DesktopVirtualDevice](
  abc.ABC
):
  """Injects crossbench InputEvents as native OS input."""

  _DEFAULT_DEVICES: ClassVar[Mapping[str, VirtualDeviceConfig]] = immutabledict(
    {device.name: device for device in DEFAULT_VIRTUAL_DEVICES.values()}
  )
  _SUPPORTED_DEVICE_TYPES: ClassVar[frozenset[VirtualDeviceType]] = frozenset(
    (
      VirtualDeviceType.KEYBOARD,
      VirtualDeviceType.MOUSE,
      VirtualDeviceType.TOUCHSCREEN,
    )
  )

  def __init__(
    self,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.perf_counter,
    setup_devices: SetupDevicesCallback | None = None,
  ) -> None:
    self._sleep: Final[Callable[[float], None]] = sleep
    self._monotonic: Final[Callable[[], float]] = monotonic
    # Lazily created default devices are set up through the platform, so that
    # Platform.virtual_devices also lists them.
    self._setup_devices: Final[SetupDevicesCallback] = (
      setup_devices or self.setup_virtual_devices
    )
    self._devices: Final[dict[str, DesktopVirtualDeviceT]] = {}

  def setup_virtual_devices(
    self, virtual_devices: Iterable[VirtualDeviceConfig]
  ) -> None:
    for device_config in virtual_devices:
      self._init_device(device_config)

  def teardown_virtual_devices(self) -> None:
    for device in self._devices.values():
      self._destroy_device(device)
    self._devices.clear()

  def _init_device(
    self, device_config: VirtualDeviceConfig
  ) -> DesktopVirtualDeviceT:
    name = device_config.name
    device_type = device_config.device_type
    if device := self._devices.get(name):
      if device.device_type != device_type:
        raise ValueError(
          f"Virtual device '{name}' is already set up as a "
          f"{device.device_type.value}, cannot set it up as a "
          f"{device_type.value}."
        )
      return device
    if device_type not in self._SUPPORTED_DEVICE_TYPES:
      raise ValueError(f"Unsupported virtual device type: {device_type}")
    device = self._create_device(device_config)
    logging.debug("Initialized virtual %s '%s'", device_type.value, name)
    self._devices[name] = device
    return device

  @abc.abstractmethod
  def _create_device(
    self, device_config: VirtualDeviceConfig
  ) -> DesktopVirtualDeviceT:
    pass

  def _destroy_device(self, device: DesktopVirtualDeviceT) -> None:
    del device

  def _get_device(self, name: str) -> DesktopVirtualDeviceT:
    if device := self._devices.get(name):
      return device
    if device_config := self._DEFAULT_DEVICES.get(name):
      logging.warning(
        "Lazily initializing virtual device '%s' during test execution. "
        "Consider defining virtual devices in ActionRunnerConfig so they "
        "are initialized during test setup.",
        name,
      )
      self._setup_devices((device_config,))
      return self._devices[name]
    raise RuntimeError(
      f"Virtual device '{name}' was not initialized. "
      "Call setup_virtual_devices() first."
    )

  def inject_input_events(
    self, device_name: str, events: Iterable[InputEvent]
  ) -> None:
    """Injects events in order, honoring WaitEvent delays.

    Blocks until all events have been injected plus a short drain buffer.
    """
    device = self._get_device(device_name)
    events = tuple(events)
    for event in events:
      self._check_device_type(device, event)
    try:
      injected = self._inject_events(device, events)
    finally:
      self._end_sequence(device)
    if injected:
      self._sleep(INPUT_DRAIN_BUFFER.total_seconds())

  def _inject_events(
    self, device: DesktopVirtualDeviceT, events: Sequence[InputEvent]
  ) -> bool:
    deadline = self._monotonic()
    injected = False
    for event in events:
      if isinstance(event, WaitEvent):
        deadline += event.duration.total_seconds()
        continue
      self._wait_until(deadline, device)
      self._inject_event(device, event)
      injected = True
    self._wait_until(deadline, device)
    return injected

  def _wait_until(self, deadline: float, device: DesktopVirtualDeviceT) -> None:
    # Sleep against an absolute deadline so that per-event injection costs do
    # not accumulate as timing drift over long event sequences.
    while (remaining := deadline - self._monotonic()) > 0:
      keepalive = self._keepalive_interval(device)
      if keepalive <= 0 or remaining <= keepalive:
        self._sleep(remaining)
        return
      self._sleep(keepalive)
      self._keepalive(device)

  def _keepalive_interval(self, device: DesktopVirtualDeviceT) -> float:
    """Returns the maximum time in seconds between two _keepalive() calls.

    Returns 0 if the device state does not need to be kept alive.
    """
    del device
    return 0

  def _keepalive(self, device: DesktopVirtualDeviceT) -> None:
    del device

  def _end_sequence(self, device: DesktopVirtualDeviceT) -> None:
    """Called after each event sequence, also when injection failed."""
    del device

  def _check_device_type(
    self, device: DesktopVirtualDeviceT, event: InputEvent
  ) -> None:
    if isinstance(event, WaitEvent):
      return
    try:
      device_type = EVENT_DEVICE_TYPES[type(event)]
    except KeyError as e:
      raise ValueError(f"Unsupported event type: {type(event).__name__}") from e
    if device.device_type != device_type:
      raise ValueError(
        f"Cannot inject {type(event).__name__} on {device.device_type.value} "
        f"device '{device.name}', expected a {device_type.value} device."
      )

  @abc.abstractmethod
  def _inject_event(
    self, device: DesktopVirtualDeviceT, event: InputEvent
  ) -> None:
    pass
