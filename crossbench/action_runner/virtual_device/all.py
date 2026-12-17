# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from typing import TYPE_CHECKING, Final

from immutabledict import immutabledict

from crossbench.action_runner.input_events import (
  EVENT_INPUT_SOURCES,
  InputEvent,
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
from crossbench.action_runner.virtual_device.virtual_device_config import (
  VIRTUAL_DEVICES,
  VirtualDeviceConfig,
)
from crossbench.benchmarks.loading.input_source import InputSource

if TYPE_CHECKING:
  from crossbench.action_runner.virtual_device.virtual_device_type import (
    VirtualDeviceType,
  )

DEFAULT_VIRTUAL_DEVICES: Final[
  immutabledict[InputSource, VirtualDeviceConfig]
] = immutabledict(
  {
    InputSource.KEYBOARD: KeyboardVirtualDeviceConfig(
      name=KeyboardVirtualDeviceConfig.default_name()
    ),
    InputSource.TOUCH: TouchscreenVirtualDeviceConfig(
      name=TouchscreenVirtualDeviceConfig.default_name()
    ),
    InputSource.MOUSE: MouseVirtualDeviceConfig(
      name=MouseVirtualDeviceConfig.default_name()
    ),
  }
)

EVENT_DEVICE_TYPES: Final[
  immutabledict[type[InputEvent], VirtualDeviceType]
] = immutabledict(
  {
    event_cls: DEFAULT_VIRTUAL_DEVICES[source].device_type
    for event_cls, source in EVENT_INPUT_SOURCES.items()
  }
)

VIRTUAL_DEVICES_TUPLE: Final[tuple[type[VirtualDeviceConfig], ...]] = (
  KeyboardVirtualDeviceConfig,
  TouchscreenVirtualDeviceConfig,
  MouseVirtualDeviceConfig,
)
for device_cls in VIRTUAL_DEVICES_TUPLE:
  VIRTUAL_DEVICES[device_cls.TYPE] = device_cls

assert len(VIRTUAL_DEVICES_TUPLE) == len(VIRTUAL_DEVICES), (
  "Non unique VirtualDeviceConfig.TYPE present"
)
