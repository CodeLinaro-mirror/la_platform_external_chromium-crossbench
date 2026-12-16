# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import dataclasses
import functools
import itertools
import json
from typing import TYPE_CHECKING, Self, override

from crossbench.config import ConfigObject, ConfigParser
from crossbench.parse import (
  DurationParser,
  NumberParser,
  ObjectParser,
  TimeUnit,
)

if TYPE_CHECKING:
  import datetime as dt

  from crossbench import path as pth
  from crossbench.types import JsonDict


@dataclasses.dataclass(frozen=True)
class TouchPoint(ConfigObject):
  """Single sampled contact point within a TouchGesture.

  Coordinates are in CSS viewport pixels relative to the recorded viewport's
  top-left corner; t_ms is elapsed milliseconds since touch-down.
  """

  t_ms: int
  x: int
  y: int

  @classmethod
  @override
  @functools.cache
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument(
      "t_ms", type=NumberParser.positive_zero_int, required=True
    )
    parser.add_argument("x", type=NumberParser.positive_zero_int, required=True)
    parser.add_argument("y", type=NumberParser.positive_zero_int, required=True)
    return parser

  @override
  def validate(self) -> None:
    super().validate()
    NumberParser.positive_zero_int(self.t_ms, "TouchPoint.t_ms")
    NumberParser.positive_zero_int(self.x, "TouchPoint.x")
    NumberParser.positive_zero_int(self.y, "TouchPoint.y")

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    parts = ObjectParser.non_empty_str(value, "touch_point").split(",")
    if len(parts) != 3:
      raise ValueError(
        f"Expected 't_ms,x,y' format for {cls.__name__}, got {value!r}"
      )
    return cls(
      t_ms=NumberParser.positive_zero_int(parts[0].strip(), "t_ms"),
      x=NumberParser.positive_zero_int(parts[1].strip(), "x"),
      y=NumberParser.positive_zero_int(parts[2].strip(), "y"),
    )

  def to_json(self) -> JsonDict:
    return {"t_ms": self.t_ms, "x": self.x, "y": self.y}


@dataclasses.dataclass(frozen=True)
class TouchViewport(ConfigObject):
  """Viewport dimensions in CSS pixels at recording time."""

  width: int
  height: int

  @classmethod
  @override
  @functools.cache
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument("width", type=NumberParser.positive_int, required=True)
    parser.add_argument("height", type=NumberParser.positive_int, required=True)
    return parser

  @override
  def validate(self) -> None:
    super().validate()
    NumberParser.positive_int(self.width, "TouchViewport.width")
    NumberParser.positive_int(self.height, "TouchViewport.height")

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    parts = ObjectParser.non_empty_str(value, "viewport").lower().split("x")
    if len(parts) != 2:
      raise ValueError(
        f"Expected 'WIDTHxHEIGHT' format for {cls.__name__}, got {value!r}"
      )
    return cls(
      width=NumberParser.positive_int(parts[0].strip(), "width"),
      height=NumberParser.positive_int(parts[1].strip(), "height"),
    )

  def to_json(self) -> JsonDict:
    return {
      "width": self.width,
      "height": self.height,
    }


@dataclasses.dataclass(frozen=True)
class TouchGesture(ConfigObject):
  """Single contiguous finger stroke from touchstart through touchend."""

  start_offset: dt.timedelta
  end_offset: dt.timedelta
  points: tuple[TouchPoint, ...]

  @classmethod
  def _parse_ms_offset(cls, value: object) -> dt.timedelta:
    return DurationParser.positive_or_zero_duration(
      value, "offset", default_time_unit=TimeUnit.MILLISECOND
    )

  @classmethod
  @override
  @functools.cache
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument(
      "start_offset",
      aliases=("start_time_ms",),
      type=cls._parse_ms_offset,
      required=True,
    )
    parser.add_argument(
      "end_offset",
      aliases=("end_time_ms",),
      type=cls._parse_ms_offset,
      required=True,
    )
    parser.add_argument("points", type=TouchPoint, is_list=True, required=True)
    return parser

  @override
  def validate(self) -> None:
    super().validate()
    DurationParser.positive_or_zero_duration(
      self.start_offset, "TouchGesture.start_offset"
    )
    DurationParser.positive_or_zero_duration(
      self.end_offset, "TouchGesture.end_offset"
    )
    if self.end_offset < self.start_offset:
      raise ValueError(
        f"TouchGesture.end_offset ({self.end_offset}) must be >= "
        f"start_offset ({self.start_offset})."
      )
    if len(self.points) < 2:
      raise ValueError("TouchGesture.points must contain at least 2 points.")
    if self.points[0].t_ms != 0:
      raise ValueError(
        f"First TouchPoint must have t_ms == 0, got {self.points[0].t_ms}."
      )
    for prev, curr in itertools.pairwise(self.points):
      if curr.t_ms < prev.t_ms:
        raise ValueError(
          f"TouchGesture.points timestamps must be non-decreasing "
          f"({curr.t_ms} must be >= {prev.t_ms})."
        )

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    del value
    raise ValueError(f"{cls.__name__} must be parsed from a dictionary.")

  def to_json(self) -> JsonDict:
    return {
      "start_time_ms": round(self.start_offset.total_seconds() * 1000),
      "end_time_ms": round(self.end_offset.total_seconds() * 1000),
      "points": [point.to_json() for point in self.points],
    }


@dataclasses.dataclass(frozen=True)
class TouchRecording(ConfigObject):
  """Recorded session of timed human touch gestures."""

  duration: dt.timedelta
  viewport: TouchViewport
  gestures: tuple[TouchGesture, ...]

  @classmethod
  def _parse_positive_ms_duration(cls, value: object) -> dt.timedelta:
    return DurationParser.positive_duration(
      value, "duration", default_time_unit=TimeUnit.MILLISECOND
    )

  @classmethod
  @override
  @functools.cache
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument(
      "duration",
      aliases=("duration_ms",),
      type=cls._parse_positive_ms_duration,
      required=True,
    )
    parser.add_argument("viewport", type=TouchViewport, required=True)
    parser.add_argument(
      "gestures", type=TouchGesture, is_list=True, required=True
    )
    return parser

  @override
  def validate(self) -> None:
    super().validate()
    DurationParser.positive_duration(self.duration, "TouchRecording.duration")
    if not self.gestures:
      raise ValueError("TouchRecording.gestures must not be empty.")
    for prev, curr in itertools.pairwise(self.gestures):
      if curr.start_offset < prev.start_offset:
        raise ValueError(
          "TouchRecording.gestures must be ordered by start_offset."
        )

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    del value
    raise ValueError(
      f"{cls.__name__} must be parsed from a JSON file or dictionary."
    )

  def to_json(self) -> JsonDict:
    return {
      "duration_ms": round(self.duration.total_seconds() * 1000),
      "viewport": self.viewport.to_json(),
      "gestures": [gesture.to_json() for gesture in self.gestures],
    }

  def save(self, path: pth.LocalPath) -> None:
    """Writes this recording to path as formatted UTF-8 JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
      json.dumps(self.to_json(), indent=2) + "\n", encoding="utf-8"
    )
