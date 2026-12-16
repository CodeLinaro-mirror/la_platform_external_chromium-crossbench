# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import contextlib
import datetime as dt
import enum
import http.server
import json
import logging
import threading
import urllib.parse
from typing import Final, Self, override

from crossbench import path as pth
from crossbench.benchmarks.web_power.touch_replay.recording import (
  TouchRecording,
)
from crossbench.helper.state import (
  BaseState,
  StateMachine,
  UnexpectedStateError,
)
from crossbench.network.local_file_server import LocalThreadingHTTPServer
from crossbench.parse import DurationParser, ObjectParser

DEFAULT_RECORDER_PAGE_PATH: Final[pth.LocalPath] = (
  pth.LocalPath(__file__).parent / "recorder.html"
)

_EMPTY_RECORDING_SENTINEL: Final[object] = object()


@enum.unique
class RecorderServerState(BaseState):
  """Ordered lifecycle states for a single-use TouchRecorderHttpServer."""

  WAITING_FOR_PAGE = enum.auto()
  PAGE_READY = enum.auto()
  RECORDING = enum.auto()
  COMPLETED = enum.auto()
  CLOSED = enum.auto()


class _RecorderHTTPServer(LocalThreadingHTTPServer):
  def __init__(
    self,
    server_address: tuple[str, int],
    handler_cls: type[http.server.BaseHTTPRequestHandler],
    owner: TouchRecorderHttpServer,
  ) -> None:
    self.owner: Final[TouchRecorderHttpServer] = owner
    super().__init__(server_address, handler_cls)


class _RecorderRequestHandler(http.server.BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"

  @property
  def _owner(self) -> TouchRecorderHttpServer:
    assert isinstance(self.server, _RecorderHTTPServer)
    return self.server.owner

  @override
  def log_message(self, format: str, *args: object) -> None:
    logging.debug("TouchRecorderHttpServer: %s", format % args)

  def _send_bytes(self, status: int, content_type: str, payload: bytes) -> None:
    self.send_response(status)
    self.send_header("Content-Type", content_type)
    self.send_header("Content-Length", str(len(payload)))
    self.send_header("Cache-Control", "no-store")
    self.end_headers()
    if payload:
      self.wfile.write(payload)

  def _send_json(self, status: int, data: dict[str, object]) -> None:
    self._send_bytes(
      status,
      "application/json; charset=utf-8",
      json.dumps(data).encode("utf-8"),
    )

  def do_GET(self) -> None:  # noqa: N802
    route = urllib.parse.urlsplit(self.path).path
    page_route = f"/{self._owner.page_path.name}"
    match route:
      case _ if route in ("/", page_route):
        html = self._owner.page_path.read_bytes()
        self._send_bytes(200, "text/html; charset=utf-8", html)
      case "/favicon.ico":
        self._send_bytes(204, "text/plain; charset=utf-8", b"")
      case "/wait-start":
        try:
          started = self._owner.await_recording_start()
        except UnexpectedStateError as e:
          self._send_json(409, {"error": str(e)})
          return
        if not started:
          self._send_json(503, {"started": False})
          return
        self._send_json(200, {"started": True})
      case _:
        self._send_json(404, {"error": "not found"})

  def do_POST(self) -> None:  # noqa: N802
    route = urllib.parse.urlsplit(self.path).path
    length = int(self.headers.get("Content-Length", "0"))
    raw_body = self.rfile.read(length) if length > 0 else b""
    match route:
      case "/ready":
        try:
          self._owner.mark_page_ready()
        except UnexpectedStateError as e:
          self._send_json(409, {"error": str(e)})
          return
        self._send_json(200, {"ok": True})
      case "/recording":
        try:
          parsed = ObjectParser.dict(
            json.loads(raw_body.decode("utf-8")), "recording"
          )
          recording = TouchRecording.parse_dict(parsed)
          self._owner.submit_recording(recording)
        except UnexpectedStateError as e:
          self._send_json(409, {"error": str(e)})
          return
        except (
          ValueError,
          KeyError,
          TypeError,
          argparse.ArgumentTypeError,
        ) as e:
          self._owner.fail_recording(str(e))
          self._send_json(400, {"error": str(e)})
          return
        self._send_json(200, {"ok": True})
      case _:
        self._send_json(404, {"error": "not found"})

  @override
  def handle(self) -> None:
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
      super().handle()

  @override
  def finish(self) -> None:
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
      super().finish()


class TouchRecorderHttpServer:
  """Single-use local HTTP server that captures one TouchRecording from a page.

  Advances strictly through RecorderServerState via Crossbench's StateMachine,
  raising UnexpectedStateError on any out-of-order transition or call.
  """

  WAIT_START_POLL: Final[dt.timedelta] = dt.timedelta(seconds=60)

  def __init__(
    self,
    host: str,
    duration: dt.timedelta,
    page_path: pth.LocalPath = DEFAULT_RECORDER_PAGE_PATH,
  ) -> None:
    ObjectParser.non_empty_str(host, "host")
    DurationParser.positive_duration(duration, "duration")
    if not page_path.is_file():
      raise FileNotFoundError(f"Recorder HTML page not found: {page_path}")
    self.page_path: Final[pth.LocalPath] = page_path
    self._condition: Final[threading.Condition] = threading.Condition()
    self._state: Final[StateMachine[RecorderServerState]] = StateMachine(
      RecorderServerState.WAITING_FOR_PAGE
    )
    self._recording: object = _EMPTY_RECORDING_SENTINEL
    self._recording_error: str = ""
    self._httpd: Final[_RecorderHTTPServer] = _RecorderHTTPServer(
      (host, 0),
      _RecorderRequestHandler,
      self,
    )
    self.port: Final[int] = int(self._httpd.server_port)
    duration_ms = round(duration.total_seconds() * 1000)
    query = urllib.parse.urlencode({"duration_ms": duration_ms})
    self.url: Final[str] = (
      f"http://{host}:{self.port}/{self.page_path.name}?{query}"
    )
    self._thread: Final[threading.Thread] = threading.Thread(
      target=self._httpd.serve_forever,
      name="TouchRecorderHttpServer",
      daemon=True,
    )
    self._thread.start()
    logging.info("Started TouchRecorderHttpServer on port %d", self.port)

  def __enter__(self) -> Self:
    with self._condition:
      self._state.expect_before(RecorderServerState.CLOSED)
    return self

  def __exit__(self, *_: object) -> None:
    self.close()

  @property
  def state(self) -> RecorderServerState:
    with self._condition:
      return self._state.state

  def mark_page_ready(self) -> None:
    """Transitions WAITING_FOR_PAGE -> PAGE_READY when the page connects."""
    with self._condition:
      self._state.transition(
        RecorderServerState.WAITING_FOR_PAGE,
        to=RecorderServerState.PAGE_READY,
      )
      self._condition.notify_all()

  def wait_until_page_ready(self, timeout: dt.timedelta) -> None:
    """Blocks until the browser loads self.url and reaches PAGE_READY."""
    DurationParser.positive_duration(timeout, "timeout")
    with self._condition:
      self._state.expect(
        RecorderServerState.WAITING_FOR_PAGE,
        RecorderServerState.PAGE_READY,
      )
      ok = self._condition.wait_for(
        lambda: self._state.state >= RecorderServerState.PAGE_READY,
        timeout=timeout.total_seconds(),
      )
      if self._state == RecorderServerState.CLOSED:
        raise UnexpectedStateError(
          self._state.state, (RecorderServerState.PAGE_READY,)
        )
      if not ok:
        raise TimeoutError(
          f"Timed out after {timeout} waiting for recorder page to load."
        )

  def start_recording(self) -> None:
    """Transitions PAGE_READY -> RECORDING, lifting the page wait overlay."""
    with self._condition:
      self._state.transition(
        RecorderServerState.PAGE_READY,
        to=RecorderServerState.RECORDING,
      )
      self._condition.notify_all()

  def await_recording_start(self) -> bool:
    """Blocks a waiting page GET /wait-start request until RECORDING begins."""
    with self._condition:
      self._state.expect(
        RecorderServerState.PAGE_READY,
        RecorderServerState.RECORDING,
        RecorderServerState.COMPLETED,
      )
      self._condition.wait_for(
        lambda: self._state.state >= RecorderServerState.RECORDING,
        timeout=self.WAIT_START_POLL.total_seconds(),
      )
      return self._state.state in (
        RecorderServerState.RECORDING,
        RecorderServerState.COMPLETED,
      )

  def submit_recording(self, recording: TouchRecording) -> None:
    """Transitions RECORDING -> COMPLETED with the captured TouchRecording."""
    with self._condition:
      self._state.transition(
        RecorderServerState.RECORDING,
        to=RecorderServerState.COMPLETED,
      )
      self._recording = recording
      self._condition.notify_all()

  def fail_recording(self, message: str) -> None:
    """Records a validation error from POST /recording and wakes waiters."""
    with self._condition:
      if self._state.state == RecorderServerState.RECORDING:
        self._recording_error = message
        self._condition.notify_all()

  def wait_for_recording(self, timeout: dt.timedelta) -> TouchRecording:
    """Blocks until COMPLETED and returns the validated TouchRecording."""
    DurationParser.positive_duration(timeout, "timeout")
    with self._condition:
      self._state.expect(
        RecorderServerState.RECORDING,
        RecorderServerState.COMPLETED,
      )
      ok = self._condition.wait_for(
        lambda: (
          self._state.state >= RecorderServerState.COMPLETED
          or bool(self._recording_error)
        ),
        timeout=timeout.total_seconds(),
      )
      if self._recording_error:
        raise ValueError(
          f"Invalid touch recording submitted: {self._recording_error}"
        )
      if self._state == RecorderServerState.CLOSED:
        raise UnexpectedStateError(
          self._state.state, (RecorderServerState.COMPLETED,)
        )
      if not ok or not isinstance(self._recording, TouchRecording):
        raise TimeoutError(
          f"Timed out after {timeout} waiting for recorded touch data."
        )
      return self._recording

  def close(self) -> None:
    """Idempotently transitions to CLOSED, wakes waiters, and stops HTTP."""
    with self._condition:
      if self._state == RecorderServerState.CLOSED:
        return
      self._state.transition(
        *RecorderServerState, to=RecorderServerState.CLOSED
      )
      self._condition.notify_all()
    self._httpd.shutdown()
    self._httpd.server_close()
    self._thread.join(timeout=5)
