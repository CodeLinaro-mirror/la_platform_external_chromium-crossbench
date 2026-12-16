# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import datetime as dt
import json
import threading
import unittest
import urllib.error
import urllib.request
from typing import Mapping

from crossbench.benchmarks.web_power.touch_replay.recorder_server import (
  RecorderServerState,
  TouchRecorderHttpServer,
)
from crossbench.benchmarks.web_power.touch_replay.recording import (
  TouchGesture,
  TouchPoint,
  TouchRecording,
  TouchViewport,
)
from crossbench.helper.state import UnexpectedStateError
from tests import test_helper


class TouchRecorderHttpServerTestCase(unittest.TestCase):
  def _opener(self) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))

  def _http_get(self, url: str) -> tuple[int, bytes]:
    with self._opener().open(url, timeout=5) as resp:
      return resp.status, resp.read()

  def _http_post_json(self, url: str, body: Mapping[str, object]) -> int:
    req = urllib.request.Request(
      url,
      data=json.dumps(body).encode("utf-8"),
      headers={"Content-Type": "application/json"},
      method="POST",
    )
    with self._opener().open(req, timeout=5) as resp:
      return resp.status

  def test_full_recording_lifecycle_over_http(self) -> None:
    duration = dt.timedelta(seconds=5)
    expected = TouchRecording(
      duration=duration,
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=200),
          end_offset=dt.timedelta(milliseconds=450),
          points=(TouchPoint(0, 195, 580), TouchPoint(250, 195, 220)),
        ),
      ),
    )

    with TouchRecorderHttpServer("127.0.0.1", duration) as server:
      initial_port = server.port
      initial_url = server.url
      self.assertEqual(server.state, RecorderServerState.WAITING_FOR_PAGE)

      status, page_bytes = self._http_get(server.url)
      self.assertEqual(status, 200)
      self.assertIn(b"Touch Scroll Recorder", page_bytes)

      base = f"http://127.0.0.1:{server.port}"
      self.assertEqual(self._http_post_json(f"{base}/ready", {}), 200)
      server.wait_until_page_ready(dt.timedelta(seconds=2))
      self.assertEqual(server.state, RecorderServerState.PAGE_READY)

      wait_results: list[int] = []

      def client_wait_and_post() -> None:
        wait_status, _ = self._http_get(f"{base}/wait-start")
        wait_results.append(wait_status)
        self._http_post_json(f"{base}/recording", expected.to_json())

      worker = threading.Thread(target=client_wait_and_post, daemon=True)
      worker.start()

      server.start_recording()
      self.assertIn(
        server.state,
        (RecorderServerState.RECORDING, RecorderServerState.COMPLETED),
      )

      captured = server.wait_for_recording(dt.timedelta(seconds=2))
      worker.join(timeout=2)

      self.assertEqual(wait_results, [200])
      self.assertEqual(captured, expected)
      self.assertEqual(server.state, RecorderServerState.COMPLETED)
      self.assertEqual(server.port, initial_port)
      self.assertEqual(server.url, initial_url)

    self.assertEqual(server.state, RecorderServerState.CLOSED)

  def test_state_machine_violations_raise_unexpected_state_error(self) -> None:
    duration = dt.timedelta(seconds=3)
    sample_recording = TouchRecording(
      duration=duration,
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=100),
          end_offset=dt.timedelta(milliseconds=250),
          points=(TouchPoint(0, 195, 500), TouchPoint(150, 195, 250)),
        ),
      ),
    )

    with TouchRecorderHttpServer("127.0.0.1", duration) as server:
      # Cannot start recording or wait for recording before PAGE_READY.
      with self.assertRaises(UnexpectedStateError):
        server.start_recording()
      with self.assertRaises(UnexpectedStateError):
        server.wait_for_recording(dt.timedelta(seconds=1))
      with self.assertRaises(UnexpectedStateError):
        server.submit_recording(sample_recording)

      # HTTP /wait-start or /recording before /ready returns 409 Conflict.
      base = f"http://127.0.0.1:{server.port}"
      with self.assertRaises(urllib.error.HTTPError) as wait_err:
        self._http_get(f"{base}/wait-start")
      self.assertEqual(wait_err.exception.code, 409)
      wait_err.exception.close()

      server.mark_page_ready()
      # Duplicate mark_page_ready violates WAITING_FOR_PAGE -> PAGE_READY.
      with self.assertRaises(UnexpectedStateError):
        server.mark_page_ready()

      server.start_recording()
      # Duplicate start_recording violates PAGE_READY -> RECORDING.
      with self.assertRaises(UnexpectedStateError):
        server.start_recording()

      server.submit_recording(sample_recording)
      # Duplicate submit_recording violates RECORDING -> COMPLETED.
      with self.assertRaises(UnexpectedStateError):
        server.submit_recording(sample_recording)

    # Operations after close() raise UnexpectedStateError.
    with self.assertRaises(UnexpectedStateError):
      server.wait_until_page_ready(dt.timedelta(seconds=1))
    with self.assertRaises(UnexpectedStateError):
      server.wait_for_recording(dt.timedelta(seconds=1))

  def test_empty_recording_returns_400_and_fails_wait_immediately(self) -> None:
    duration = dt.timedelta(seconds=5)

    with TouchRecorderHttpServer("127.0.0.1", duration) as server:
      base = f"http://127.0.0.1:{server.port}"
      server.mark_page_ready()
      server.start_recording()

      with self.assertRaises(urllib.error.HTTPError) as post_err:
        self._http_post_json(
          f"{base}/recording",
          {
            "duration_ms": 5000,
            "viewport": {"width": 390, "height": 700},
            "gestures": [],
          },
        )
      self.assertEqual(post_err.exception.code, 400)
      post_err.exception.close()

      with self.assertRaisesRegex(ValueError, "must not be empty"):
        server.wait_for_recording(dt.timedelta(seconds=5))


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
