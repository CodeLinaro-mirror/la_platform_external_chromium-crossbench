# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import dataclasses
import datetime as dt
import logging
from typing import TYPE_CHECKING, ClassVar, Final, Protocol, Self

from crossbench import path as pth
from crossbench.parse import DurationParser, NumberParser
from crossbench.plt.wda import (
  GestureScheduleStatus,
  ScheduledGesture,
  TouchActionChain,
  ViewportOffset,
  WDAError,
  WDAUnsupportedError,
)

if TYPE_CHECKING:
  from typing import Callable, Sequence

  from crossbench.benchmarks.web_power.touch_replay.recording import (
    TouchPoint,
    TouchRecording,
  )
  from crossbench.plt.display_info import DisplayResolution


PATCH_PATH: Final[pth.LocalPath] = (
  pth.LocalPath(__file__).parent / "wda_scheduled_gestures.patch"
)

_PAUSE_HOLD_MS: Final[int] = 30
_WEBVIEW_INSET_PT: Final[int] = 8


class WdaGestureClient(Protocol):
  """Subset of WDAClient used by WdaTouchReplayer."""

  def ensure_session(self) -> str: ...

  def webview_offset(self) -> ViewportOffset: ...

  def prepare_scheduled_gestures(
    self, gestures: Sequence[ScheduledGesture]
  ) -> None: ...

  def start_scheduled_gestures(self) -> None: ...

  def scheduled_gestures_status(self) -> GestureScheduleStatus: ...

  def stop_device_runner(self) -> None: ...


@dataclasses.dataclass(frozen=True)
class WdaTouchConfig:
  """XCTest synthesis limits used when compiling TouchRecording for WDA.

  Controls waypoint thinning, 2-finger XCTest record packing within the
  synthesis busy window, and safe screen margins when replaying across
  devices with different display dimensions.
  """

  min_waypoint_interval: dt.timedelta = dt.timedelta(milliseconds=120)
  stationary_jitter_pt: int = 2
  record_busy_window: dt.timedelta = dt.timedelta(milliseconds=300)
  abutting_gap: dt.timedelta = dt.timedelta(milliseconds=100)
  # Screen-edge exclusion ratios avoiding iOS system gesture zones:
  # 5% left/right for edge back/forward swipes, 12% top for status bar /
  # Dynamic Island / top chrome, and 14% bottom for toolbar / home indicator.
  safe_x_margin_ratio: float = 0.05
  safe_y_top_ratio: float = 0.12
  safe_y_bottom_ratio: float = 0.86

  def __post_init__(self) -> None:
    DurationParser.positive_duration(
      self.min_waypoint_interval, "WdaTouchConfig.min_waypoint_interval"
    )
    NumberParser.positive_zero_int(
      self.stationary_jitter_pt, "WdaTouchConfig.stationary_jitter_pt"
    )
    DurationParser.positive_or_zero_duration(
      self.record_busy_window, "WdaTouchConfig.record_busy_window"
    )
    DurationParser.positive_duration(
      self.abutting_gap, "WdaTouchConfig.abutting_gap"
    )
    if not (0.0 <= self.safe_x_margin_ratio <= 0.45):
      raise ValueError(
        f"Invalid safe_x_margin_ratio: {self.safe_x_margin_ratio}"
      )
    if not (0.0 <= self.safe_y_top_ratio < self.safe_y_bottom_ratio <= 1.0):
      raise ValueError(
        "Expected 0.0 <= safe_y_top_ratio < safe_y_bottom_ratio <= 1.0."
      )


DEFAULT_WDA_TOUCH_CONFIG: Final[WdaTouchConfig] = WdaTouchConfig()


@dataclasses.dataclass(frozen=True)
class _SafeScreenBounds:
  min_x: int
  max_x: int
  min_y: int
  max_y: int

  @classmethod
  def from_screen(
    cls,
    resolution: DisplayResolution,
    webview_offset: ViewportOffset,
    config: WdaTouchConfig,
  ) -> Self:
    min_x = max(
      1,
      webview_offset.x + _WEBVIEW_INSET_PT,
      round(resolution.width * config.safe_x_margin_ratio),
    )
    max_x = max(
      min_x + 1, round(resolution.width * (1.0 - config.safe_x_margin_ratio))
    )
    min_y = max(
      webview_offset.y + _WEBVIEW_INSET_PT,
      round(resolution.height * config.safe_y_top_ratio),
    )
    max_y = max(
      min_y + 1, round(resolution.height * config.safe_y_bottom_ratio)
    )
    return cls(min_x=min_x, max_x=max_x, min_y=min_y, max_y=max_y)

  def fit_axis(self, coords: Sequence[int], low: int, high: int) -> list[int]:
    lo = min(coords)
    hi = max(coords)
    span = hi - lo
    avail = high - low
    if span > avail:
      scale = avail / span
      return [
        min(high, max(low, low + round((coord - lo) * scale)))
        for coord in coords
      ]
    if lo < low:
      shift = low - lo
    elif hi > high:
      shift = high - hi
    else:
      shift = 0
    return [coord + shift for coord in coords]

  def map_points(
    self, points: Sequence[TouchPoint], offset: ViewportOffset
  ) -> list[tuple[int, int, int]]:
    """Maps viewport-relative TouchPoints into safe device screen bounds.

    Shifts strokes that fit within the safe screen span to preserve 1:1 point
    displacement, and proportionally scales oversized axes into [min, max] so
    endpoints do not collapse onto a clamped stationary plateau.
    """
    xs = self.fit_axis(
      [pt.x + offset.x for pt in points], self.min_x, self.max_x
    )
    ys = self.fit_axis(
      [pt.y + offset.y for pt in points], self.min_y, self.max_y
    )
    return [
      (pt.t_ms, cx, cy) for pt, cx, cy in zip(points, xs, ys, strict=True)
    ]


class WdaTouchCompiler:
  """Compiles a TouchRecording into device-coordinate WDA ScheduledGestures."""

  def __init__(self, config: WdaTouchConfig = DEFAULT_WDA_TOUCH_CONFIG) -> None:
    self.config: Final[WdaTouchConfig] = config

  def compile(
    self,
    recording: TouchRecording,
    screen_resolution: DisplayResolution,
    webview_offset: ViewportOffset = ViewportOffset(),
  ) -> tuple[ScheduledGesture, ...]:
    """Compiles a TouchRecording into device-coordinate WDA ScheduledGestures.

    Preserves 1:1 point displacements shifted by webview_offset and clamped
    within safe screen margins, thins dense touchmove samples, and packs
    back-to-back strokes within record_busy_window as two fingers in a single
    XCTest record.
    """
    if not recording.gestures:
      return ()
    bounds = _SafeScreenBounds.from_screen(
      screen_resolution, webview_offset, self.config
    )
    records: list[ScheduledGesture] = []
    prev_record_end = dt.timedelta()
    cumulative_dy = 0
    warned_pull_past_top = False

    for stroke_idx, stroke in enumerate(recording.gestures):
      cumulative_dy += stroke.points[-1].y - stroke.points[0].y
      if cumulative_dy > 0 and not warned_pull_past_top:
        warned_pull_past_top = True
        logging.warning(
          "TouchRecording pulls above the starting scroll position at stroke "
          "%d (cumulative vertical finger displacement +%d px), which may "
          "trigger pull-to-refresh during replay.",
          stroke_idx,
          cumulative_dy,
        )
      mapped = bounds.map_points(stroke.points, webview_offset)
      thinned = self._thin_screen_points(mapped)
      can_pack_second_finger = (
        bool(records)
        and self.config.record_busy_window > dt.timedelta()
        and stroke.start_offset - prev_record_end
        < self.config.record_busy_window
        and len(records[-1].finger_chains)
        < ScheduledGesture.MAX_FINGERS_PER_RECORD
      )
      if can_pack_second_finger:
        prev = records[-1]
        effective_start = max(
          stroke.start_offset, prev_record_end + dt.timedelta(milliseconds=1)
        )
        pause_ms = max(
          1,
          round((effective_start - prev.start_delay).total_seconds() * 1000),
        )
        chain = self._build_chain(thinned, initial_pause_ms=pause_ms)
        records[-1] = ScheduledGesture(
          start_delay=prev.start_delay,
          finger_chains=(*prev.finger_chains, chain),
        )
        stroke_end = (
          prev.start_delay
          + dt.timedelta(milliseconds=pause_ms)
          + chain.active_duration
        )
        prev_record_end = max(prev_record_end, stroke_end)
        continue

      start_delay = stroke.start_offset
      if records:
        start_delay = max(
          start_delay, prev_record_end + self.config.abutting_gap
        )
      chain = self._build_chain(thinned)
      records.append(
        ScheduledGesture(start_delay=start_delay, finger_chains=(chain,))
      )
      prev_record_end = start_delay + chain.active_duration

    return tuple(records)

  def _reversal_waypoint_indices(
    self, pts: Sequence[tuple[int, int, int]]
  ) -> set[int]:
    indices: set[int] = set()
    last_index = len(pts) - 1
    idx = 1
    while idx < last_index:
      end = idx
      while end + 1 < last_index and pts[end + 1][2] == pts[idx][2]:
        end += 1
      dy_before = pts[idx][2] - pts[idx - 1][2]
      dy_after = pts[end + 1][2] - pts[end][2]
      if dy_before * dy_after < 0:
        indices.add(idx)
        indices.add(end)
      idx = end + 1
    return indices

  def _pause_waypoint_indices(
    self, pts: Sequence[tuple[int, int, int]]
  ) -> set[int]:
    jitter_pt = self.config.stationary_jitter_pt
    indices: set[int] = set()
    n = len(pts)
    start = 0
    while start < n - 1:
      anchor_t, anchor_x, anchor_y = pts[start]
      end = start
      while (
        end + 1 < n
        and abs(pts[end + 1][1] - anchor_x) <= jitter_pt
        and abs(pts[end + 1][2] - anchor_y) <= jitter_pt
      ):
        end += 1
      if pts[end][0] - anchor_t >= _PAUSE_HOLD_MS:
        indices.add(start)
        indices.add(end)
        start = end
      else:
        start += 1
    return indices

  def _thin_screen_points(
    self, pts: Sequence[tuple[int, int, int]]
  ) -> list[tuple[int, int, int]]:
    # Safari fires touchend at the last touchmove's (x, y) coordinates (often
    # preceded by 1-2 identical final samples). Trim brief trailing runs of
    # identical (x, y) points (< _PAUSE_HOLD_MS) to preserve flick release
    # velocity while keeping deliberate holds (>= _PAUSE_HOLD_MS).
    run_start = len(pts) - 1
    while run_start > 0 and pts[run_start - 1][1:] == pts[-1][1:]:
      run_start -= 1
    if (
      run_start > 0
      and run_start < len(pts) - 1
      and pts[-1][0] - pts[run_start][0] < _PAUSE_HOLD_MS
    ):
      pts = pts[: run_start + 1]
    if len(pts) <= 2:
      return list(pts)
    min_interval_ms = round(
      self.config.min_waypoint_interval.total_seconds() * 1000
    )
    key_indices = self._reversal_waypoint_indices(
      pts
    ) | self._pause_waypoint_indices(pts)
    kept: list[tuple[int, int, int]] = [pts[0]]
    last_index = len(pts) - 1
    for idx in range(1, last_index):
      # Always preserve the sample immediately preceding lift so flick release
      # velocity over the final move step is not averaged across an entire drag.
      if (
        idx == last_index - 1
        or idx in key_indices
        or pts[idx][0] - kept[-1][0] >= min_interval_ms
      ):
        kept.append(pts[idx])
    kept.append(pts[-1])
    return kept

  def _build_chain(
    self,
    thinned: Sequence[tuple[int, int, int]],
    initial_pause_ms: int = 0,
  ) -> TouchActionChain:
    _, start_x, start_y = thinned[0]
    moves: list[TouchActionChain.MoveStep] = []
    prev_ms = thinned[0][0]
    for t_ms, x, y in thinned[1:]:
      dt_ms = max(1, t_ms - prev_ms)
      moves.append(TouchActionChain.MoveStep(duration_ms=dt_ms, x=x, y=y))
      prev_ms += dt_ms
    return TouchActionChain(
      start_x=start_x,
      start_y=start_y,
      moves=tuple(moves),
      initial_pause_ms=initial_pause_ms,
    )


class WdaTouchReplayer:
  """Replays a TouchRecording on iOS via WDAClient scheduled gestures."""

  POLL_INTERVAL: ClassVar[dt.timedelta] = dt.timedelta(milliseconds=50)
  COMPLETION_GRACE: ClassVar[dt.timedelta] = dt.timedelta(seconds=5)

  def __init__(
    self,
    recording: TouchRecording,
    config: WdaTouchConfig = DEFAULT_WDA_TOUCH_CONFIG,
  ) -> None:
    self.recording: Final[TouchRecording] = recording
    self.config: Final[WdaTouchConfig] = config
    self._compiler: Final[WdaTouchCompiler] = WdaTouchCompiler(config)
    self._prepared: tuple[ScheduledGesture, ...] = ()

  def setup(
    self, wda: WdaGestureClient, screen_resolution: DisplayResolution
  ) -> None:
    """Compiles and uploads the gesture schedule to WebDriverAgent."""
    self._prepared = ()
    wda.ensure_session()
    offset = wda.webview_offset()
    prepared = self._compiler.compile(self.recording, screen_resolution, offset)
    assert prepared, "Expected compiled gestures from non-empty TouchRecording."
    try:
      wda.prepare_scheduled_gestures(prepared)
    except WDAUnsupportedError as e:
      raise WDAUnsupportedError(
        "The connected WebDriverAgent build does not support scheduled touch "
        "gestures. Apply "
        f"{PATCH_PATH} to your WebDriverAgent checkout and rebuild "
        "WebDriverAgentRunner."
      ) from e
    self._prepared = prepared

  def run(
    self,
    wda: WdaGestureClient,
    sleep_fn: Callable[[dt.timedelta], None],
  ) -> None:
    """Starts scheduled gesture playback and waits until completion."""
    if not self._prepared:
      raise RuntimeError("setup() must be called before run().")
    compiled_end = max(
      gesture.start_delay
      + dt.timedelta(milliseconds=chain.initial_pause_ms)
      + chain.active_duration
      for gesture in self._prepared
      for chain in gesture.finger_chains
    )
    try:
      wda.start_scheduled_gestures()
      sleep_fn(max(self.recording.duration, compiled_end))
      waited = dt.timedelta()
      status = wda.scheduled_gestures_status()
      while not status.done and waited < self.COMPLETION_GRACE:
        sleep_fn(self.POLL_INTERVAL)
        waited += self.POLL_INTERVAL
        status = wda.scheduled_gestures_status()
      if not status.done:
        raise WDAError(
          f"Timed out after {self.COMPLETION_GRACE} waiting for scheduled "
          "gestures to complete."
        )
    except BaseException:
      wda.stop_device_runner()
      raise
    if len(status.gestures) != len(self._prepared):
      raise WDAError(
        f"Expected {len(self._prepared)} scheduled gesture status entries, "
        f"got {len(status.gestures)} "
        "(WebDriverAgent may have restarted mid-run)."
      )
    if failed := [item for item in status.gestures if item.error]:
      first = failed[0]
      raise WDAError(
        f"{len(failed)} of {len(status.gestures)} scheduled gesture(s) failed; "
        f"first error at {first.offset_ms:.0f}ms: {first.error}"
      )
