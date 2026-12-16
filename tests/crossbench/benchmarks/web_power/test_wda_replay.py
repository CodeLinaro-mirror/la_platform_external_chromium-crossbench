# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import datetime as dt
import unittest
from typing import Sequence

from crossbench.benchmarks.web_power.touch_replay.recording import (
  TouchGesture,
  TouchPoint,
  TouchRecording,
  TouchViewport,
)
from crossbench.benchmarks.web_power.touch_replay.wda_replay import (
  PATCH_PATH,
  WdaTouchCompiler,
  WdaTouchConfig,
  WdaTouchReplayer,
)
from crossbench.plt.display_info import DisplayResolution
from crossbench.plt.wda import (
  DispatchedGestureStatus,
  GestureScheduleStatus,
  ScheduledGesture,
  ViewportOffset,
  WDAError,
  WDAUnsupportedError,
)
from tests import test_helper


class FakeWdaGestureClient:
  """In-memory WdaGestureClient fake for testing WdaTouchReplayer."""

  def __init__(
    self,
    offset: ViewportOffset = ViewportOffset(0, 94),
    statuses: Sequence[GestureScheduleStatus] = (
      GestureScheduleStatus(
        done=True, gestures=(DispatchedGestureStatus(offset_ms=300.0),)
      ),
    ),
    unsupported: bool = False,
    start_error: BaseException | None = None,
  ) -> None:
    self.offset: ViewportOffset = offset
    self.statuses: list[GestureScheduleStatus] = list(statuses)
    self.unsupported: bool = unsupported
    self.start_error: BaseException | None = start_error
    self.session_ensured: bool = False
    self.prepared: tuple[ScheduledGesture, ...] = ()
    self.started: bool = False
    self.status_polls: int = 0
    self.aborted: bool = False

  def ensure_session(self) -> str:
    self.session_ensured = True
    return "fake-session"

  def webview_offset(self) -> ViewportOffset:
    return self.offset

  def prepare_scheduled_gestures(
    self, gestures: Sequence[ScheduledGesture]
  ) -> None:
    if self.unsupported:
      raise WDAUnsupportedError("HTTP 404")
    self.prepared = tuple(gestures)

  def start_scheduled_gestures(self) -> None:
    if self.start_error is not None:
      raise self.start_error
    if self.unsupported:
      raise WDAUnsupportedError("HTTP 404")
    self.started = True

  def scheduled_gestures_status(self) -> GestureScheduleStatus:
    idx = min(self.status_polls, len(self.statuses) - 1)
    self.status_polls += 1
    return self.statuses[idx]

  def stop_device_runner(self) -> None:
    self.aborted = True


class WdaReplayCompilerTestCase(unittest.TestCase):
  def test_preserves_one_to_one_displacement_across_larger_screen(self) -> None:
    recording = TouchRecording(
      duration=dt.timedelta(seconds=5),
      viewport=TouchViewport(width=390, height=660),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=400),
          end_offset=dt.timedelta(milliseconds=650),
          points=(TouchPoint(0, 195, 500), TouchPoint(250, 195, 200)),
        ),
      ),
    )

    # Replayed on a larger 440x956 Pro Max screen with webview_offset_y=94.
    compiled = WdaTouchCompiler().compile(
      recording,
      DisplayResolution(440, 956),
      ViewportOffset(0, 94),
    )

    self.assertEqual(len(compiled), 1)
    chain = compiled[0].finger_chains[0]
    self.assertEqual(chain.start_x, 195)
    self.assertEqual(chain.start_y, 594)
    self.assertEqual(chain.moves[-1].y, 294)
    self.assertEqual(chain.start_y - chain.moves[-1].y, 300)

  def test_scales_oversized_stroke_proportionally_within_safe_bounds(
    self,
  ) -> None:
    recording = TouchRecording(
      duration=dt.timedelta(seconds=5),
      viewport=TouchViewport(width=440, height=900),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=100),
          end_offset=dt.timedelta(milliseconds=400),
          points=(
            TouchPoint(0, 220, 850),
            TouchPoint(150, 220, 700),
            TouchPoint(300, 220, 10),
          ),
        ),
      ),
    )

    compiled = WdaTouchCompiler().compile(
      recording,
      DisplayResolution(375, 667),
      ViewportOffset(0, 80),
    )

    chain = compiled[0].finger_chains[0]
    safe_top = max(80 + 8, round(667 * 0.12))
    safe_bottom = round(667 * 0.86)
    self.assertEqual(chain.start_y, safe_bottom)
    self.assertEqual(chain.moves[-1].y, safe_top)
    self.assertLess(chain.moves[0].y, safe_bottom)
    self.assertGreater(chain.moves[0].y, safe_top)

  def test_webview_offset_x_keeps_touches_inside_webview(self) -> None:
    recording = TouchRecording(
      duration=dt.timedelta(seconds=4),
      viewport=TouchViewport(width=300, height=300),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=100),
          end_offset=dt.timedelta(milliseconds=200),
          points=(TouchPoint(0, 0, 200), TouchPoint(100, 20, 100)),
        ),
      ),
    )

    compiled = WdaTouchCompiler().compile(
      recording,
      DisplayResolution(844, 390),
      ViewportOffset(80, 0),
    )

    chain = compiled[0].finger_chains[0]
    self.assertGreaterEqual(chain.start_x, 88)
    for move in chain.moves:
      self.assertGreaterEqual(move.x, 88)

  def test_thins_dense_samples_while_preserving_reversal_and_release(
    self,
  ) -> None:
    dense_points = (
      TouchPoint(0, 200, 600),
      TouchPoint(20, 200, 560),
      TouchPoint(40, 200, 520),
      TouchPoint(60, 200, 480),
      TouchPoint(80, 200, 510),  # Direction reversal: must be kept.
      TouchPoint(100, 200, 470),
      TouchPoint(120, 200, 430),
      TouchPoint(140, 200, 390),  # Pre-lift point: must be kept.
      TouchPoint(160, 200, 340),  # Lift point.
    )
    recording = TouchRecording(
      duration=dt.timedelta(seconds=3),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=200),
          end_offset=dt.timedelta(milliseconds=360),
          points=dense_points,
        ),
      ),
    )

    compiled = WdaTouchCompiler().compile(
      recording, DisplayResolution(390, 844), ViewportOffset(0, 0)
    )

    chain = compiled[0].finger_chains[0]
    ys = [move.y for move in chain.moves]
    self.assertLess(len(chain.moves), len(dense_points) - 1)
    self.assertIn(510, ys)
    self.assertEqual(ys[-2:], [390, 340])

  def test_packs_second_finger_within_busy_window_and_delays_third(
    self,
  ) -> None:
    pts = (TouchPoint(0, 200, 550), TouchPoint(100, 200, 350))
    recording = TouchRecording(
      duration=dt.timedelta(seconds=5),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=200),
          end_offset=dt.timedelta(milliseconds=300),
          points=pts,
        ),
        # Starts 120ms after stroke 1 lifted (< 300ms): packed as 2nd finger.
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=420),
          end_offset=dt.timedelta(milliseconds=520),
          points=pts,
        ),
        # Starts 80ms after 2-finger record lifted: delayed by 100ms gap.
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=600),
          end_offset=dt.timedelta(milliseconds=700),
          points=pts,
        ),
      ),
    )

    compiled = WdaTouchCompiler().compile(
      recording, DisplayResolution(390, 844), ViewportOffset(0, 0)
    )

    self.assertEqual(len(compiled), 2)
    self.assertEqual(len(compiled[0].finger_chains), 2)
    self.assertEqual(compiled[0].finger_chains[1].initial_pause_ms, 220)
    self.assertEqual(len(compiled[1].finger_chains), 1)
    self.assertEqual(compiled[1].start_delay, dt.timedelta(milliseconds=620))

  def test_rapid_four_stroke_burst_does_not_overlap_packed_second_finger(
    self,
  ) -> None:
    pts = (TouchPoint(0, 200, 550), TouchPoint(100, 200, 350))
    recording = TouchRecording(
      duration=dt.timedelta(seconds=5),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=200),
          end_offset=dt.timedelta(milliseconds=300),
          points=pts,
        ),
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=420),
          end_offset=dt.timedelta(milliseconds=520),
          points=pts,
        ),
        # Delayed to 520 + 100 = 620ms (ends at 720ms).
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=550),
          end_offset=dt.timedelta(milliseconds=650),
          points=pts,
        ),
        # Recorded at 700ms (< 720ms): packed onto record 1 after finger 1 ends.
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=700),
          end_offset=dt.timedelta(milliseconds=800),
          points=pts,
        ),
      ),
    )

    compiled = WdaTouchCompiler().compile(
      recording, DisplayResolution(390, 844), ViewportOffset(0, 0)
    )

    self.assertEqual(len(compiled), 2)
    self.assertEqual(compiled[1].start_delay, dt.timedelta(milliseconds=620))
    self.assertEqual(len(compiled[1].finger_chains), 2)
    # Finger 1 runs 100ms ([620..720]); finger 2 must start strictly after it.
    self.assertEqual(compiled[1].finger_chains[1].initial_pause_ms, 101)

  def test_unpacked_stroke_between_abutting_gap_and_busy_window_not_pulled_back(
    self,
  ) -> None:
    pts = (TouchPoint(0, 200, 550), TouchPoint(100, 200, 350))
    recording = TouchRecording(
      duration=dt.timedelta(seconds=5),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=200),
          end_offset=dt.timedelta(milliseconds=300),
          points=pts,
        ),
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=420),
          end_offset=dt.timedelta(milliseconds=520),
          points=pts,
        ),
        # Gap of 200ms after record 0 (between 100ms abutting_gap and 300ms
        # record_busy_window): must keep its 720ms offset, not pull back to 620.
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=720),
          end_offset=dt.timedelta(milliseconds=820),
          points=pts,
        ),
      ),
    )

    compiled = WdaTouchCompiler().compile(
      recording, DisplayResolution(390, 844), ViewportOffset(0, 0)
    )

    self.assertEqual(len(compiled), 2)
    self.assertEqual(compiled[1].start_delay, dt.timedelta(milliseconds=720))

  def test_strips_brief_duplicate_touchend_but_keeps_deliberate_hold(
    self,
  ) -> None:
    flick_recording = TouchRecording(
      duration=dt.timedelta(seconds=3),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=100),
          end_offset=dt.timedelta(milliseconds=211),
          points=(
            TouchPoint(0, 200, 600),
            TouchPoint(40, 200, 520),
            TouchPoint(75, 200, 450),
            TouchPoint(93, 200, 390),
            TouchPoint(110, 200, 340),
            TouchPoint(111, 200, 340),  # 1ms duplicate touchend.
          ),
        ),
      ),
    )
    hold_recording = TouchRecording(
      duration=dt.timedelta(seconds=3),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=100),
          end_offset=dt.timedelta(milliseconds=350),
          points=(
            TouchPoint(0, 200, 600),
            TouchPoint(100, 200, 340),
            TouchPoint(250, 200, 340),  # 150ms deliberate hold before lift.
          ),
        ),
      ),
    )

    flick_chain = (
      WdaTouchCompiler()
      .compile(
        flick_recording, DisplayResolution(390, 844), ViewportOffset(0, 0)
      )[0]
      .finger_chains[0]
    )
    hold_chain = (
      WdaTouchCompiler()
      .compile(
        hold_recording, DisplayResolution(390, 844), ViewportOffset(0, 0)
      )[0]
      .finger_chains[0]
    )

    self.assertEqual([m.y for m in flick_chain.moves[-2:]], [390, 340])
    self.assertEqual(flick_chain.moves[-1].duration_ms, 17)
    self.assertEqual([m.y for m in hold_chain.moves[-2:]], [340, 340])
    self.assertEqual(hold_chain.moves[-1].duration_ms, 150)

  def test_warns_when_cumulative_displacement_pulls_past_top(self) -> None:
    recording = TouchRecording(
      duration=dt.timedelta(seconds=4),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=100),
          end_offset=dt.timedelta(milliseconds=300),
          points=(TouchPoint(0, 200, 500), TouchPoint(200, 200, 400)),
        ),
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=700),
          end_offset=dt.timedelta(milliseconds=900),
          points=(TouchPoint(0, 200, 200), TouchPoint(200, 200, 500)),
        ),
      ),
    )

    with self.assertLogs(level="WARNING") as logs:
      WdaTouchCompiler().compile(
        recording, DisplayResolution(390, 844), ViewportOffset(0, 0)
      )

    self.assertTrue(any("pull-to-refresh" in line for line in logs.output))

  def test_record_busy_window_zero_disables_two_finger_packing(self) -> None:
    pts = (TouchPoint(0, 200, 550), TouchPoint(100, 200, 350))
    recording = TouchRecording(
      duration=dt.timedelta(seconds=4),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=200),
          end_offset=dt.timedelta(milliseconds=300),
          points=pts,
        ),
        # Delayed by abutting_gap to 400..500ms, pushing past stroke 3 (450ms).
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=310),
          end_offset=dt.timedelta(milliseconds=410),
          points=pts,
        ),
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=450),
          end_offset=dt.timedelta(milliseconds=550),
          points=pts,
        ),
      ),
    )
    compiler = WdaTouchCompiler(
      WdaTouchConfig(record_busy_window=dt.timedelta())
    )

    compiled = compiler.compile(
      recording, DisplayResolution(390, 844), ViewportOffset(0, 0)
    )

    self.assertEqual(len(compiled), 3)
    self.assertTrue(all(len(g.finger_chains) == 1 for g in compiled))

  def test_preserves_multi_sample_reversal_plateau_and_jittery_hold(
    self,
  ) -> None:
    recording = TouchRecording(
      duration=dt.timedelta(seconds=3),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=100),
          end_offset=dt.timedelta(milliseconds=278),
          points=(
            TouchPoint(0, 331, 217),
            TouchPoint(43, 312, 268),
            TouchPoint(94, 299, 341),
            TouchPoint(110, 301, 342),
            TouchPoint(127, 303, 342),
            TouchPoint(144, 303, 342),
            TouchPoint(161, 304, 340),
            TouchPoint(177, 305, 337),
          ),
        ),
      ),
    )

    chain = (
      WdaTouchCompiler()
      .compile(recording, DisplayResolution(390, 844), ViewportOffset(0, 0))[0]
      .finger_chains[0]
    )

    coords = [(m.x, m.y) for m in chain.moves]
    self.assertIn((301, 342), coords)
    self.assertIn((303, 342), coords)

  def test_strips_multi_sample_brief_trailing_duplicate_run(self) -> None:
    recording = TouchRecording(
      duration=dt.timedelta(seconds=3),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=100),
          end_offset=dt.timedelta(milliseconds=228),
          points=(
            TouchPoint(0, 319, 518),
            TouchPoint(60, 309, 617),
            TouchPoint(94, 305, 708),
            TouchPoint(110, 305, 720),
            TouchPoint(127, 305, 720),
            TouchPoint(128, 305, 720),
          ),
        ),
      ),
    )

    chain = (
      WdaTouchCompiler()
      .compile(recording, DisplayResolution(390, 844), ViewportOffset(0, 0))[0]
      .finger_chains[0]
    )

    self.assertEqual([m.y for m in chain.moves[-2:]], [708, 720])
    self.assertEqual(chain.moves[-1].duration_ms, 16)

  def test_checked_in_scroll_recording_parses_and_compiles(self) -> None:
    recording_path = (
      test_helper.config_dir() / "benchmark/web_power/scroll.json"
    )
    recording = TouchRecording.parse(recording_path)

    compiled = WdaTouchCompiler().compile(
      recording, DisplayResolution(440, 956), ViewportOffset(0, 94)
    )

    self.assertTrue(compiled)


class WdaTouchReplayerTestCase(unittest.TestCase):
  def _sample_recording(self) -> TouchRecording:
    return TouchRecording(
      duration=dt.timedelta(seconds=4),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=300),
          end_offset=dt.timedelta(milliseconds=500),
          points=(TouchPoint(0, 195, 550), TouchPoint(200, 195, 250)),
        ),
      ),
    )

  def test_setup_and_run_waits_until_schedule_completes(self) -> None:
    statuses = (
      GestureScheduleStatus(done=False),
      GestureScheduleStatus(
        done=True,
        gestures=(DispatchedGestureStatus(offset_ms=300.0),),
      ),
    )
    client = FakeWdaGestureClient(statuses=statuses)
    sleeps: list[dt.timedelta] = []
    replayer = WdaTouchReplayer(self._sample_recording())

    replayer.setup(client, DisplayResolution(390, 844))
    replayer.run(client, sleeps.append)

    self.assertTrue(client.session_ensured)
    self.assertEqual(len(client.prepared), 1)
    self.assertTrue(client.started)
    self.assertEqual(
      sleeps,
      [dt.timedelta(seconds=4), WdaTouchReplayer.POLL_INTERVAL],
    )

  def test_unpatched_wda_raises_error_pointing_to_patch(self) -> None:
    client = FakeWdaGestureClient(unsupported=True)
    replayer = WdaTouchReplayer(self._sample_recording())

    with self.assertRaisesRegex(
      WDAUnsupportedError, "wda_scheduled_gestures.patch"
    ) as ctx:
      replayer.setup(client, DisplayResolution(390, 844))

    self.assertIn(str(PATCH_PATH), str(ctx.exception))
    self.assertTrue(PATCH_PATH.is_file())

  def test_run_raises_wda_error_when_gesture_fails_or_times_out(self) -> None:
    failed_client = FakeWdaGestureClient(
      statuses=(
        GestureScheduleStatus(
          done=True,
          gestures=(
            DispatchedGestureStatus(
              offset_ms=300.0, error="XCTDaemonErrorDomain code 21"
            ),
          ),
        ),
      )
    )
    replayer = WdaTouchReplayer(self._sample_recording())
    replayer.setup(failed_client, DisplayResolution(390, 844))

    with self.assertRaisesRegex(WDAError, "1 of 1 scheduled gesture"):
      replayer.run(failed_client, lambda _: None)
    self.assertFalse(failed_client.aborted)

    stuck_client = FakeWdaGestureClient(
      statuses=(GestureScheduleStatus(done=False),)
    )
    replayer.setup(stuck_client, DisplayResolution(390, 844))

    with self.assertRaisesRegex(WDAError, "Timed out"):
      replayer.run(stuck_client, lambda _: None)
    self.assertTrue(stuck_client.aborted)

  def test_run_aborts_device_actions_on_interrupt(self) -> None:
    client = FakeWdaGestureClient()
    replayer = WdaTouchReplayer(self._sample_recording())
    replayer.setup(client, DisplayResolution(390, 844))

    def raise_interrupt(_duration: dt.timedelta) -> None:
      raise KeyboardInterrupt

    with self.assertRaises(KeyboardInterrupt):
      replayer.run(client, raise_interrupt)

    self.assertTrue(client.aborted)

  def test_run_before_setup_raises_runtime_error(self) -> None:
    client = FakeWdaGestureClient()
    replayer = WdaTouchReplayer(self._sample_recording())

    with self.assertRaisesRegex(RuntimeError, r"setup\(\) must be called"):
      replayer.run(client, lambda _: None)

  def test_setup_failure_clears_previous_prepared_state(self) -> None:
    ok_client = FakeWdaGestureClient()
    failing_client = FakeWdaGestureClient(unsupported=True)
    replayer = WdaTouchReplayer(self._sample_recording())
    replayer.setup(ok_client, DisplayResolution(390, 844))

    with self.assertRaises(WDAUnsupportedError):
      replayer.setup(failing_client, DisplayResolution(390, 844))
    with self.assertRaisesRegex(RuntimeError, r"setup\(\) must be called"):
      replayer.run(ok_client, lambda _: None)

  def test_run_stops_device_runner_when_start_raises(self) -> None:
    client = FakeWdaGestureClient(start_error=KeyboardInterrupt())
    replayer = WdaTouchReplayer(self._sample_recording())
    replayer.setup(client, DisplayResolution(390, 844))

    with self.assertRaises(KeyboardInterrupt):
      replayer.run(client, lambda _: None)

    self.assertTrue(client.aborted)

  def test_run_sleeps_until_compiled_end_when_past_recording_duration(
    self,
  ) -> None:
    recording = TouchRecording(
      duration=dt.timedelta(milliseconds=400),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=300),
          end_offset=dt.timedelta(milliseconds=700),
          points=(TouchPoint(0, 195, 550), TouchPoint(400, 195, 250)),
        ),
      ),
    )
    client = FakeWdaGestureClient()
    sleeps: list[dt.timedelta] = []
    replayer = WdaTouchReplayer(recording)
    replayer.setup(client, DisplayResolution(390, 844))

    replayer.run(client, sleeps.append)

    self.assertEqual(sleeps, [dt.timedelta(milliseconds=700)])

  def test_run_raises_wda_error_when_status_count_mismatches_prepared(
    self,
  ) -> None:
    client = FakeWdaGestureClient(statuses=(GestureScheduleStatus(done=True),))
    replayer = WdaTouchReplayer(self._sample_recording())
    replayer.setup(client, DisplayResolution(390, 844))

    with self.assertRaisesRegex(WDAError, "Expected 1 scheduled gesture"):
      replayer.run(client, lambda _: None)


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
