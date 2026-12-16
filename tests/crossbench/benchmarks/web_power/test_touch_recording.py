# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import datetime as dt
import json

from crossbench import path as pth
from crossbench.benchmarks.web_power.touch_replay.recording import (
  TouchGesture,
  TouchPoint,
  TouchRecording,
  TouchViewport,
)
from tests import test_helper
from tests.crossbench.base import CrossbenchFakeFsTestCase


class TouchRecordingTestCase(CrossbenchFakeFsTestCase):
  def test_touch_point_parse_and_validate(self) -> None:
    pt = TouchPoint.parse("120,200,450")

    self.assertEqual(pt, TouchPoint(t_ms=120, x=200, y=450))
    self.assertEqual(pt.to_json(), {"t_ms": 120, "x": 200, "y": 450})

    with self.assertRaises(argparse.ArgumentTypeError):
      TouchPoint(t_ms=-1, x=10, y=10)
    with self.assertRaises(argparse.ArgumentTypeError):
      TouchPoint(t_ms=0, x=-1, y=10)
    with self.assertRaises(argparse.ArgumentTypeError):
      TouchPoint.parse("10,20")

  def test_touch_viewport_parse_and_validate(self) -> None:
    vp = TouchViewport.parse("390x700")

    self.assertEqual(vp, TouchViewport(width=390, height=700))
    self.assertEqual(vp.to_json(), {"width": 390, "height": 700})

    with self.assertRaises(argparse.ArgumentTypeError):
      TouchViewport(width=0, height=700)
    with self.assertRaises(argparse.ArgumentTypeError):
      TouchViewport(width=390, height=0)

  def test_touch_gesture_validation(self) -> None:
    valid = TouchGesture(
      start_offset=dt.timedelta(milliseconds=400),
      end_offset=dt.timedelta(milliseconds=650),
      points=(
        TouchPoint(0, 200, 600),
        TouchPoint(250, 200, 250),
      ),
    )
    self.assertEqual(
      valid.to_json(),
      {
        "start_time_ms": 400,
        "end_time_ms": 650,
        "points": [
          {"t_ms": 0, "x": 200, "y": 600},
          {"t_ms": 250, "x": 200, "y": 250},
        ],
      },
    )

    with self.assertRaisesRegex(ValueError, "at least 2 points"):
      TouchGesture(
        start_offset=dt.timedelta(),
        end_offset=dt.timedelta(milliseconds=50),
        points=(TouchPoint(0, 100, 100),),
      )

    with self.assertRaisesRegex(ValueError, "t_ms == 0"):
      TouchGesture(
        start_offset=dt.timedelta(),
        end_offset=dt.timedelta(milliseconds=50),
        points=(TouchPoint(10, 100, 100), TouchPoint(50, 100, 80)),
      )

    with self.assertRaisesRegex(ValueError, "non-decreasing"):
      TouchGesture(
        start_offset=dt.timedelta(),
        end_offset=dt.timedelta(milliseconds=50),
        points=(
          TouchPoint(0, 100, 100),
          TouchPoint(40, 100, 90),
          TouchPoint(20, 100, 80),
        ),
      )

    with self.assertRaisesRegex(ValueError, "end_offset"):
      TouchGesture(
        start_offset=dt.timedelta(milliseconds=200),
        end_offset=dt.timedelta(milliseconds=100),
        points=(TouchPoint(0, 100, 100), TouchPoint(50, 100, 80)),
      )

  def test_touch_recording_save_and_parse_roundtrip(self) -> None:
    recording = TouchRecording(
      duration=dt.timedelta(seconds=15),
      viewport=TouchViewport(width=393, height=659),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=500),
          end_offset=dt.timedelta(milliseconds=750),
          points=(TouchPoint(0, 200, 600), TouchPoint(250, 200, 250)),
        ),
      ),
    )
    out_path = pth.LocalPath("/tmp/recorded_scroll.json")

    recording.save(out_path)
    loaded = TouchRecording.parse(out_path)

    self.assertEqual(loaded, recording)
    raw = json.loads(out_path.read_text(encoding="utf-8"))
    self.assertEqual(raw["duration_ms"], 15000)

  def test_touch_recording_empty_or_order_raises(self) -> None:
    vp = TouchViewport(width=390, height=700)
    g1 = TouchGesture(
      start_offset=dt.timedelta(milliseconds=800),
      end_offset=dt.timedelta(milliseconds=900),
      points=(TouchPoint(0, 100, 500), TouchPoint(100, 100, 300)),
    )
    g2 = TouchGesture(
      start_offset=dt.timedelta(milliseconds=300),
      end_offset=dt.timedelta(milliseconds=400),
      points=(TouchPoint(0, 100, 500), TouchPoint(100, 100, 300)),
    )

    with self.assertRaisesRegex(ValueError, "must not be empty"):
      TouchRecording(duration=dt.timedelta(seconds=5), viewport=vp, gestures=())

    with self.assertRaisesRegex(ValueError, "must not be empty"):
      TouchRecording.parse_dict(
        {
          "duration_ms": 5000,
          "viewport": {"width": 390, "height": 700},
          "gestures": [],
        }
      )

    with self.assertRaisesRegex(ValueError, "ordered by start_offset"):
      TouchRecording(
        duration=dt.timedelta(seconds=5),
        viewport=vp,
        gestures=(g1, g2),
      )


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
