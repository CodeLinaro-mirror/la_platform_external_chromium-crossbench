# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""OS-level input injection for macOS.

Translates crossbench InputEvents into native macOS CoreGraphics events:
- KeyEvent:         CGEventCreateKeyboardEvent() + CGEventSetFlags() +
                    CGEventPost(kCGHIDEventTap).
- MouseMoveEvent /
  MouseButtonEvent: CGEventCreateMouseEvent() + CGEventPost(kCGHIDEventTap).
- TouchEvent:       Stationary taps map to native mouse clicks; moving swipes
                    map to continuous pixel scroll wheel events via
                    CGEventCreateScrollWheelEvent2().

Unlike JS-dispatched events, these go through the macOS HID event tap pipeline,
so the browser records them like real user input (e.g. EventLatency metrics).

Injection requires an interactive, unlocked desktop session and macOS
Accessibility permission granted to the terminal or host process running
crossbench.
"""

import abc
import collections
import ctypes
import dataclasses
import logging
import sys
import time
from typing import (
  TYPE_CHECKING,
  Callable,
  Final,
  Sequence,
  override,
)

from immutabledict import immutabledict

from crossbench import path as pth
from crossbench.action_runner.action.enums import ButtonClick
from crossbench.action_runner.input_events import (
  InputEvent,
  KeyEvent,
  MouseButtonEvent,
  MouseMoveEvent,
  TouchEvent,
)
from crossbench.plt.desktop_input import (
  DesktopInputInjector,
  DesktopVirtualDevice,
  SetupDevicesCallback,
)

if TYPE_CHECKING:
  from crossbench.action_runner.virtual_device.virtual_device_config import (
    VirtualDeviceConfig,
  )
  from crossbench.benchmarks.loading.point import Point

CORE_GRAPHICS_PATH: Final[pth.LocalPath] = pth.LocalPath(
  "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
)
CORE_FOUNDATION_PATH: Final[pth.LocalPath] = pth.LocalPath(
  "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
)
APPLICATION_SERVICES_PATH: Final[pth.LocalPath] = pth.LocalPath(
  "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
)
ACCESSIBILITY_PERMISSION_ERROR: Final[str] = (
  "Native input on macOS needs the Accessibility permission, otherwise macOS "
  "silently drops the injected events. Allow the app running crossbench "
  "(e.g. Terminal) in System Settings > Privacy & Security > Accessibility, "
  "then restart it."
)


class CGPoint(ctypes.Structure):
  """Mirrors the 64-bit macOS CoreGraphics CGPoint struct."""

  _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


# CGEventTapLocation (<CoreGraphics/CGEventTypes.h>)
CG_HID_EVENT_TAP: Final[int] = 0

# CGEventSourceStateID (<CoreGraphics/CGEventTypes.h>)
CG_EVENT_SOURCE_STATE_PRIVATE: Final[int] = -1

# CGEventType (<CoreGraphics/CGEventTypes.h>)
CG_EVENT_LEFT_MOUSE_DOWN: Final[int] = 1
CG_EVENT_LEFT_MOUSE_UP: Final[int] = 2
CG_EVENT_RIGHT_MOUSE_DOWN: Final[int] = 3
CG_EVENT_RIGHT_MOUSE_UP: Final[int] = 4
CG_EVENT_MOUSE_MOVED: Final[int] = 5
CG_EVENT_LEFT_MOUSE_DRAGGED: Final[int] = 6
CG_EVENT_RIGHT_MOUSE_DRAGGED: Final[int] = 7
CG_EVENT_FLAGS_CHANGED: Final[int] = 12
CG_EVENT_OTHER_MOUSE_DOWN: Final[int] = 25
CG_EVENT_OTHER_MOUSE_UP: Final[int] = 26
CG_EVENT_OTHER_MOUSE_DRAGGED: Final[int] = 27

# CGMouseButton (<CoreGraphics/CGEventTypes.h>)
CG_MOUSE_BUTTON_LEFT: Final[int] = 0
CG_MOUSE_BUTTON_RIGHT: Final[int] = 1
CG_MOUSE_BUTTON_CENTER: Final[int] = 2

# CGScrollEventUnit (<CoreGraphics/CGEventTypes.h>)
CG_SCROLL_EVENT_UNIT_PIXEL: Final[int] = 0
SCROLL_WHEEL_COUNT: Final[int] = 2

# kCGScrollWheelEventScrollPhase (CGEventField) and its CGScrollPhase values
# (<CoreGraphics/CGEventTypes.h>).
CG_SCROLL_WHEEL_EVENT_SCROLL_PHASE: Final[int] = 99
CG_SCROLL_PHASE_BEGAN: Final[int] = 1
CG_SCROLL_PHASE_CHANGED: Final[int] = 2
CG_SCROLL_PHASE_ENDED: Final[int] = 4
CG_SCROLL_PHASE_CANCELLED: Final[int] = 8

# CGEventFlags (<CoreGraphics/CGEventTypes.h>)
CG_EVENT_FLAG_ALPHA_SHIFT: Final[int] = 0x00010000
CG_EVENT_FLAG_SHIFT: Final[int] = 0x00020000
CG_EVENT_FLAG_CONTROL: Final[int] = 0x00040000
CG_EVENT_FLAG_ALTERNATE: Final[int] = 0x00080000
CG_EVENT_FLAG_COMMAND: Final[int] = 0x00100000

TOUCH_EMULATION_WARNING: Final[str] = (
  "macOS has no touchscreen input: touch taps are injected as mouse clicks "
  "and touch swipes as scroll wheel events, so touch-specific metrics are "
  "not recorded."
)

# W3C KeyboardEvent.code -> macOS virtual key code (CGKeyCode).
# See <Carbon/HIToolbox/Events.h> (kVK_ANSI_* and layout-independent kVK_*).
W3C_TO_MAC_VK: Final[immutabledict[str, int]] = immutabledict(
  {
    "KeyA": 0x00,
    "KeyS": 0x01,
    "KeyD": 0x02,
    "KeyF": 0x03,
    "KeyH": 0x04,
    "KeyG": 0x05,
    "KeyZ": 0x06,
    "KeyX": 0x07,
    "KeyC": 0x08,
    "KeyV": 0x09,
    "KeyB": 0x0B,
    "KeyQ": 0x0C,
    "KeyW": 0x0D,
    "KeyE": 0x0E,
    "KeyR": 0x0F,
    "KeyY": 0x10,
    "KeyT": 0x11,
    "Digit1": 0x12,
    "Digit2": 0x13,
    "Digit3": 0x14,
    "Digit4": 0x15,
    "Digit6": 0x16,
    "Digit5": 0x17,
    "Equal": 0x18,
    "Digit9": 0x19,
    "Digit7": 0x1A,
    "Minus": 0x1B,
    "Digit8": 0x1C,
    "Digit0": 0x1D,
    "BracketRight": 0x1E,
    "KeyO": 0x1F,
    "KeyU": 0x20,
    "BracketLeft": 0x21,
    "KeyI": 0x22,
    "KeyP": 0x23,
    "Enter": 0x24,
    "KeyL": 0x25,
    "KeyJ": 0x26,
    "Quote": 0x27,
    "KeyK": 0x28,
    "Semicolon": 0x29,
    "Backslash": 0x2A,
    "Comma": 0x2B,
    "Slash": 0x2C,
    "KeyN": 0x2D,
    "KeyM": 0x2E,
    "Period": 0x2F,
    "Tab": 0x30,
    "Space": 0x31,
    "Backquote": 0x32,
    "Backspace": 0x33,
    "Escape": 0x35,
    "MetaRight": 0x36,
    "MetaLeft": 0x37,
    "ShiftLeft": 0x38,
    "CapsLock": 0x39,
    "AltLeft": 0x3A,
    "ControlLeft": 0x3B,
    "ShiftRight": 0x3C,
    "AltRight": 0x3D,
    "ControlRight": 0x3E,
    "F5": 0x60,
    "F6": 0x61,
    "F7": 0x62,
    "F3": 0x63,
    "F8": 0x64,
    "F9": 0x65,
    "F11": 0x67,
    "F10": 0x6D,
    "F12": 0x6F,
    "Insert": 0x72,
    "Home": 0x73,
    "PageUp": 0x74,
    "Delete": 0x75,
    "F4": 0x76,
    "End": 0x77,
    "F2": 0x78,
    "PageDown": 0x79,
    "F1": 0x7A,
    "ArrowLeft": 0x7B,
    "ArrowRight": 0x7C,
    "ArrowDown": 0x7D,
    "ArrowUp": 0x7E,
  }
)

MODIFIER_FLAGS: Final[immutabledict[str, int]] = immutabledict(
  {
    "CapsLock": CG_EVENT_FLAG_ALPHA_SHIFT,
    "ShiftLeft": CG_EVENT_FLAG_SHIFT,
    "ShiftRight": CG_EVENT_FLAG_SHIFT,
    "ControlLeft": CG_EVENT_FLAG_CONTROL,
    "ControlRight": CG_EVENT_FLAG_CONTROL,
    "AltLeft": CG_EVENT_FLAG_ALTERNATE,
    "AltRight": CG_EVENT_FLAG_ALTERNATE,
    "MetaLeft": CG_EVENT_FLAG_COMMAND,
    "MetaRight": CG_EVENT_FLAG_COMMAND,
  }
)
# Physical modifier keys post kCGEventFlagsChanged instead of key down/up.
MODIFIER_VIRTUAL_KEYS: Final[frozenset[int]] = frozenset(
  W3C_TO_MAC_VK[key_code] for key_code in MODIFIER_FLAGS
)

BUTTON_CLICK_TO_MAC: Final[immutabledict[ButtonClick, tuple[int, int, int]]] = (
  immutabledict(
    {
      ButtonClick.LEFT: (
        CG_EVENT_LEFT_MOUSE_DOWN,
        CG_EVENT_LEFT_MOUSE_UP,
        CG_MOUSE_BUTTON_LEFT,
      ),
      ButtonClick.RIGHT: (
        CG_EVENT_RIGHT_MOUSE_DOWN,
        CG_EVENT_RIGHT_MOUSE_UP,
        CG_MOUSE_BUTTON_RIGHT,
      ),
      ButtonClick.MIDDLE: (
        CG_EVENT_OTHER_MOUSE_DOWN,
        CG_EVENT_OTHER_MOUSE_UP,
        CG_MOUSE_BUTTON_CENTER,
      ),
    }
  )
)


class MacOSInputApi(abc.ABC):
  """Thin abstraction over the CoreGraphics calls used for input injection."""

  @abc.abstractmethod
  def post_keyboard_event(
    self, virtual_key: int, is_down: bool, flags: int
  ) -> None:
    pass

  @abc.abstractmethod
  def post_mouse_event(
    self, event_type: int, position: CGPoint, button: int, flags: int
  ) -> None:
    pass

  @abc.abstractmethod
  def backing_scale_factor(self) -> float:
    pass

  @abc.abstractmethod
  def cursor_position(self) -> CGPoint:
    pass

  @abc.abstractmethod
  def is_accessibility_trusted(self) -> bool:
    pass

  @abc.abstractmethod
  def post_scroll_wheel_event(
    self, dx_points: int, dy_points: int, phase: int, flags: int
  ) -> None:
    """Posts a continuous scroll event.

    kCGScrollEventUnitPixel deltas are in display points, like event positions.
    """


class CtypesMacOSInputApi(MacOSInputApi):
  """MacOSInputApi implementation calling CoreGraphics through ctypes."""

  def __init__(self) -> None:
    cg, cf, app_services = self._load_frameworks()
    self._cg: Final[ctypes.CDLL] = cg
    self._cf: Final[ctypes.CDLL] = cf
    self._app_services: Final[ctypes.CDLL] = app_services
    self._declare_signatures()
    self._source: Final[int] = self._create_event_source()

  def _load_frameworks(self) -> tuple[ctypes.CDLL, ctypes.CDLL, ctypes.CDLL]:
    if sys.platform != "darwin":
      raise RuntimeError("macOS input injection requires a macOS host.")
    return (
      ctypes.CDLL(CORE_GRAPHICS_PATH),
      ctypes.CDLL(CORE_FOUNDATION_PATH),
      ctypes.CDLL(APPLICATION_SERVICES_PATH),
    )

  def _create_event_source(self) -> int:
    # A private source keeps the host's keyboard state (e.g. Caps Lock or a key
    # held by the operator) out of the injected events.
    if source := self._cg.CGEventSourceCreate(CG_EVENT_SOURCE_STATE_PRIVATE):
      return source
    raise RuntimeError("CGEventSourceCreate failed.")

  def _declare_signatures(self) -> None:
    cg = self._cg
    cf = self._cf
    cg.CGEventSourceCreate.argtypes = [ctypes.c_int32]
    cg.CGEventSourceCreate.restype = ctypes.c_void_p
    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = CGPoint
    cg.CGEventSetType.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    cg.CGEventSetType.restype = None
    cg.CGEventCreateKeyboardEvent.argtypes = [
      ctypes.c_void_p,
      ctypes.c_uint16,
      ctypes.c_bool,
    ]
    cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
    cg.CGEventCreateMouseEvent.argtypes = [
      ctypes.c_void_p,
      ctypes.c_uint32,
      CGPoint,
      ctypes.c_uint32,
    ]
    cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    cg.CGEventSetFlags.restype = None
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    cg.CGEventPost.restype = None
    cg.CGMainDisplayID.argtypes = []
    cg.CGMainDisplayID.restype = ctypes.c_uint32
    cg.CGDisplayCopyDisplayMode.argtypes = [ctypes.c_uint32]
    cg.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
    cg.CGDisplayModeGetWidth.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeGetWidth.restype = ctypes.c_size_t
    cg.CGDisplayModeGetPixelWidth.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeGetPixelWidth.restype = ctypes.c_size_t
    cg.CGDisplayModeRelease.argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeRelease.restype = None
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None
    self._app_services.AXIsProcessTrusted.argtypes = []
    self._app_services.AXIsProcessTrusted.restype = ctypes.c_bool
    # Use the non-variadic CGEventCreateScrollWheelEvent2 rather than the C
    # variadic CGEventCreateScrollWheelEvent so ctypes passes wheel deltas
    # using the standard fixed-argument ABI on Apple Silicon (arm64).
    cg.CGEventCreateScrollWheelEvent2.argtypes = [
      ctypes.c_void_p,
      ctypes.c_uint32,
      ctypes.c_uint32,
      ctypes.c_int32,
      ctypes.c_int32,
      ctypes.c_int32,
    ]
    cg.CGEventCreateScrollWheelEvent2.restype = ctypes.c_void_p
    cg.CGEventSetIntegerValueField.argtypes = [
      ctypes.c_void_p,
      ctypes.c_uint32,
      ctypes.c_int64,
    ]
    cg.CGEventSetIntegerValueField.restype = None

  def _post_and_release(
    self,
    event: int,
    flags: int,
    flags_changed: bool = False,
    scroll_phase: int = 0,
  ) -> None:
    try:
      if flags_changed:
        self._cg.CGEventSetType(event, CG_EVENT_FLAGS_CHANGED)
      if scroll_phase:
        self._cg.CGEventSetIntegerValueField(
          event, CG_SCROLL_WHEEL_EVENT_SCROLL_PHASE, scroll_phase
        )
      self._cg.CGEventSetFlags(event, flags)
      self._cg.CGEventPost(CG_HID_EVENT_TAP, event)
    finally:
      self._cf.CFRelease(event)

  @override
  def post_keyboard_event(
    self, virtual_key: int, is_down: bool, flags: int
  ) -> None:
    event = self._cg.CGEventCreateKeyboardEvent(
      self._source, virtual_key, is_down
    )
    if not event:
      raise RuntimeError("CGEventCreateKeyboardEvent failed.")
    self._post_and_release(
      event, flags, flags_changed=virtual_key in MODIFIER_VIRTUAL_KEYS
    )

  @override
  def post_mouse_event(
    self, event_type: int, position: CGPoint, button: int, flags: int
  ) -> None:
    # kCGMouseEventClickState is left at its default, so consecutive clicks
    # are not synthesized into double-clicks.
    event = self._cg.CGEventCreateMouseEvent(
      self._source, event_type, position, button
    )
    if not event:
      raise RuntimeError("CGEventCreateMouseEvent failed.")
    self._post_and_release(event, flags)

  @override
  def cursor_position(self) -> CGPoint:
    event = self._cg.CGEventCreate(self._source)
    if not event:
      raise RuntimeError("CGEventCreate failed.")
    try:
      return self._cg.CGEventGetLocation(event)
    finally:
      self._cf.CFRelease(event)

  @override
  def backing_scale_factor(self) -> float:
    # Assumes a single display: with several displays of different scales,
    # this would have to use the display under the target point.
    display_id = self._cg.CGMainDisplayID()
    if mode := self._cg.CGDisplayCopyDisplayMode(display_id):
      return self._display_mode_scale_factor(mode)
    return 1.0

  @override
  def is_accessibility_trusted(self) -> bool:
    return bool(self._app_services.AXIsProcessTrusted())

  def _display_mode_scale_factor(self, mode: int) -> float:
    try:
      point_width = self._cg.CGDisplayModeGetWidth(mode)
      pixel_width = self._cg.CGDisplayModeGetPixelWidth(mode)
    finally:
      self._cg.CGDisplayModeRelease(mode)
    if point_width <= 0 or pixel_width <= 0:
      return 1.0
    return float(pixel_width) / float(point_width)

  @override
  def post_scroll_wheel_event(
    self, dx_points: int, dy_points: int, phase: int, flags: int
  ) -> None:
    # In CoreGraphics, wheel1 is vertical (dy) and wheel2 is horizontal (dx).
    event = self._cg.CGEventCreateScrollWheelEvent2(
      self._source,
      CG_SCROLL_EVENT_UNIT_PIXEL,
      SCROLL_WHEEL_COUNT,
      dy_points,
      dx_points,
      0,
    )
    if not event:
      raise RuntimeError("CGEventCreateScrollWheelEvent2 failed.")
    self._post_and_release(event, flags, scroll_phase=phase)


@dataclasses.dataclass
class _TouchContact:
  point_x: int
  point_y: int
  is_swipe: bool
  # Whether a swipe already posted a scroll event (its phase began).
  scrolling: bool = False


@dataclasses.dataclass
class _MacOSVirtualDevice(DesktopVirtualDevice):
  # The active touch contact (only used for touchscreens).
  touch: _TouchContact | None = None


class MacOSInputInjector(DesktopInputInjector[_MacOSVirtualDevice]):
  """Injects crossbench InputEvents as native macOS CoreGraphics input."""

  def __init__(
    self,
    api: MacOSInputApi,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.perf_counter,
    setup_devices: SetupDevicesCallback | None = None,
  ) -> None:
    super().__init__(sleep, monotonic, setup_devices)
    if not api.is_accessibility_trusted():
      raise PermissionError(ACCESSIBILITY_PERMISSION_ERROR)
    self._api: Final[MacOSInputApi] = api
    self._held_modifiers: Final[set[str]] = set()
    self._pressed_buttons: Final[set[ButtonClick]] = set()
    # Unknown until the first move: clicks before it use the real cursor.
    self._cursor_position: CGPoint | None = None
    # Whether each touch stroke of the current sequence is a swipe, in order.
    self._swipe_strokes: collections.deque[bool] = collections.deque()
    self._warned_touch_emulation: bool = False

  @override
  def teardown_virtual_devices(self) -> None:
    self._release_held_input()
    super().teardown_virtual_devices()
    self._cursor_position = None

  @override
  def _inject_events(
    self, device: _MacOSVirtualDevice, events: Sequence[InputEvent]
  ) -> bool:
    self._swipe_strokes = collections.deque(
      self._classify_touch_strokes(events)
    )
    try:
      return super()._inject_events(device, events)
    except BaseException:
      self._release_held_input()
      raise

  def _release_held_input(self) -> None:
    """Releases the modifiers and mouse buttons that are still held.

    CGEventPost changes the global WindowServer state, so a key or button left
    down after an error would affect everything that runs afterwards.
    """
    self._release_held_modifiers()
    self._release_pressed_buttons()

  def _release_held_modifiers(self) -> None:
    held = tuple(self._held_modifiers)
    self._held_modifiers.clear()
    for key_code in held:
      logging.warning("Releasing the key %s that is still held.", key_code)
      try:
        self._api.post_keyboard_event(W3C_TO_MAC_VK[key_code], False, 0)
      except RuntimeError as e:
        logging.warning("Could not release the key %s: %s", key_code, e)

  def _release_pressed_buttons(self) -> None:
    pressed = tuple(self._pressed_buttons)
    self._pressed_buttons.clear()
    for button in pressed:
      logging.warning(
        "Releasing the mouse button %s that is still held.", button
      )
      _, up_type, cg_button = BUTTON_CLICK_TO_MAC[button]
      try:
        self._api.post_mouse_event(
          up_type, self._current_cursor_position(), cg_button, 0
        )
      except RuntimeError as e:
        logging.warning("Could not release the mouse button %s: %s", button, e)

  @override
  def _create_device(
    self, device_config: VirtualDeviceConfig
  ) -> _MacOSVirtualDevice:
    # CoreGraphics posts global events, only touch contacts are tracked.
    return _MacOSVirtualDevice(
      name=device_config.name, device_type=device_config.device_type
    )

  @override
  def _end_sequence(self, device: _MacOSVirtualDevice) -> None:
    """Lifts a touch contact that is still held after a sequence or an error.

    A leftover contact would otherwise turn later taps into moves and keep the
    left mouse button of a tap pressed.
    """
    if not (contact := device.touch):
      return
    logging.warning(
      "Releasing the touch contact still held on '%s'.", device.name
    )
    device.touch = None
    flags = self._modifier_flags
    try:
      if contact.is_swipe:
        self._end_swipe(contact, CG_SCROLL_PHASE_CANCELLED, flags)
        return
      self._api.post_mouse_event(
        CG_EVENT_LEFT_MOUSE_UP,
        self._current_cursor_position(),
        CG_MOUSE_BUTTON_LEFT,
        flags,
      )
    except RuntimeError as e:
      logging.warning("Could not release the touch contact: %s", e)

  def _classify_touch_strokes(self, events: Sequence[InputEvent]) -> list[bool]:
    """Returns whether each touch stroke in events is a swipe.

    Taps become mouse clicks and swipes become scroll wheel events, so the
    kind of a stroke must be known when its first touch down is injected.
    """
    strokes: list[bool] = []
    touching = False
    for index, event in enumerate(events):
      if not isinstance(event, TouchEvent):
        continue
      if event.slot != 0:
        raise ValueError(
          f"Touch slot {event.slot} is not supported: macOS touch emulation "
          "supports a single touch contact (slot 0)."
        )
      if event.is_down and not touching:
        strokes.append(self._is_swipe_stroke(events, index, event.position))
      touching = event.is_down
    if strokes:
      self._warn_touch_emulation()
    return strokes

  def _warn_touch_emulation(self) -> None:
    if self._warned_touch_emulation:
      return
    self._warned_touch_emulation = True
    logging.warning(TOUCH_EMULATION_WARNING)

  @override
  def _inject_event(
    self, device: _MacOSVirtualDevice, event: InputEvent
  ) -> None:
    match event:
      case KeyEvent():
        self._inject_key(event)
      case MouseMoveEvent():
        self._inject_mouse_move(event)
      case MouseButtonEvent():
        self._inject_mouse_button(event)
      case TouchEvent():
        self._inject_touch(device, event)
      case _:
        raise ValueError(f"Unsupported event type: {type(event).__name__}")

  @property
  def _modifier_flags(self) -> int:
    flags = 0
    for key_code in self._held_modifiers:
      flags |= MODIFIER_FLAGS[key_code]
    return flags

  def _inject_key(self, event: KeyEvent) -> None:
    virtual_key = W3C_TO_MAC_VK.get(event.key_code)
    if virtual_key is None:
      raise ValueError(f"Key code '{event.key_code}' is not supported.")
    if event.key_code in MODIFIER_FLAGS:
      if event.is_down:
        self._held_modifiers.add(event.key_code)
      else:
        self._held_modifiers.discard(event.key_code)
    self._api.post_keyboard_event(
      virtual_key, event.is_down, self._modifier_flags
    )

  def _to_cg_point(self, position: Point) -> CGPoint:
    # ViewportInfo produces physical backing pixels, whereas macOS CGEvent
    # coordinates are in global display points (DIPs). The scale is not
    # cached, since the display mode can change during a run.
    scale = self._api.backing_scale_factor()
    return CGPoint(position.x / scale, position.y / scale)

  def _move_event_type_and_button(self) -> tuple[int, int]:
    if ButtonClick.LEFT in self._pressed_buttons:
      return CG_EVENT_LEFT_MOUSE_DRAGGED, CG_MOUSE_BUTTON_LEFT
    if ButtonClick.RIGHT in self._pressed_buttons:
      return CG_EVENT_RIGHT_MOUSE_DRAGGED, CG_MOUSE_BUTTON_RIGHT
    if ButtonClick.MIDDLE in self._pressed_buttons:
      return CG_EVENT_OTHER_MOUSE_DRAGGED, CG_MOUSE_BUTTON_CENTER
    return CG_EVENT_MOUSE_MOVED, CG_MOUSE_BUTTON_LEFT

  def _inject_mouse_move(self, event: MouseMoveEvent) -> None:
    self._cursor_position = self._to_cg_point(event.position)
    event_type, button = self._move_event_type_and_button()
    self._api.post_mouse_event(
      event_type, self._cursor_position, button, self._modifier_flags
    )

  def _inject_mouse_button(self, event: MouseButtonEvent) -> None:
    try:
      down_type, up_type, cg_button = BUTTON_CLICK_TO_MAC[event.button]
    except KeyError as e:
      raise ValueError(
        f"Button click '{event.button}' is not supported."
      ) from e
    if event.is_down:
      self._pressed_buttons.add(event.button)
      event_type = down_type
    else:
      self._pressed_buttons.discard(event.button)
      event_type = up_type
    self._api.post_mouse_event(
      event_type,
      self._current_cursor_position(),
      cg_button,
      self._modifier_flags,
    )

  def _current_cursor_position(self) -> CGPoint:
    if position := self._cursor_position:
      return position
    return self._api.cursor_position()

  def _is_swipe_stroke(
    self, events: Sequence[InputEvent], start_index: int, start_pos: Point
  ) -> bool:
    # Compare display points, rounded like _inject_touch_down(): on Retina a
    # one-pixel move is no move, and as a swipe it would post nothing.
    start_point = self._rounded_point(start_pos)
    for future_event in events[start_index + 1 :]:
      if not isinstance(future_event, TouchEvent):
        continue
      if self._rounded_point(future_event.position) != start_point:
        return True
      if not future_event.is_down:
        return False
    return False

  def _inject_touch(
    self, device: _MacOSVirtualDevice, event: TouchEvent
  ) -> None:
    cg_point = self._to_cg_point(event.position)
    if event.is_down:
      self._inject_touch_down(device, cg_point)
      return
    self._inject_touch_up(device, cg_point)

  def _inject_touch_down(
    self, device: _MacOSVirtualDevice, cg_point: CGPoint
  ) -> None:
    point_x = round(cg_point.x)
    point_y = round(cg_point.y)
    flags = self._modifier_flags
    if contact := device.touch:
      dx = point_x - contact.point_x
      dy = point_y - contact.point_y
      contact.point_x = point_x
      contact.point_y = point_y
      if contact.is_swipe and (dx != 0 or dy != 0):
        self._scroll(contact, dx, dy, flags)
      return
    is_swipe = self._swipe_strokes.popleft()
    self._cursor_position = cg_point
    self._api.post_mouse_event(
      CG_EVENT_MOUSE_MOVED, cg_point, CG_MOUSE_BUTTON_LEFT, flags
    )
    if not is_swipe:
      self._api.post_mouse_event(
        CG_EVENT_LEFT_MOUSE_DOWN, cg_point, CG_MOUSE_BUTTON_LEFT, flags
      )
    # Only track the contact once the mouse is down, so that a failed down
    # doesn't lead to a mouse up in _end_sequence().
    device.touch = _TouchContact(point_x, point_y, is_swipe)

  def _inject_touch_up(
    self, device: _MacOSVirtualDevice, cg_point: CGPoint
  ) -> None:
    if not (contact := device.touch):
      raise ValueError("Touch released but not down.")
    device.touch = None
    flags = self._modifier_flags
    if contact.is_swipe:
      dx = round(cg_point.x) - contact.point_x
      dy = round(cg_point.y) - contact.point_y
      if dx != 0 or dy != 0:
        self._scroll(contact, dx, dy, flags)
      self._end_swipe(contact, CG_SCROLL_PHASE_ENDED, flags)
      return
    self._cursor_position = cg_point
    self._api.post_mouse_event(
      CG_EVENT_LEFT_MOUSE_UP, cg_point, CG_MOUSE_BUTTON_LEFT, flags
    )

  def _rounded_point(self, position: Point) -> tuple[int, int]:
    cg_point = self._to_cg_point(position)
    return round(cg_point.x), round(cg_point.y)

  def _scroll(
    self, contact: _TouchContact, dx: int, dy: int, flags: int
  ) -> None:
    # Scroll phases let Chrome end the scroll gesture when the touch lifts,
    # rather than after an idle timeout.
    phase = (
      CG_SCROLL_PHASE_CHANGED if contact.scrolling else CG_SCROLL_PHASE_BEGAN
    )
    self._api.post_scroll_wheel_event(dx, dy, phase, flags)
    contact.scrolling = True

  def _end_swipe(self, contact: _TouchContact, phase: int, flags: int) -> None:
    if contact.scrolling:
      self._api.post_scroll_wheel_event(0, 0, phase, flags)
