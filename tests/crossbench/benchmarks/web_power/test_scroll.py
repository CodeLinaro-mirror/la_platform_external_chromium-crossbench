# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import contextlib
import datetime as dt
import unittest.mock as mock
from typing import Iterator, override

from crossbench import path as pth
from crossbench.benchmarks.web_power.base import WebPowerSiteConfig
from crossbench.benchmarks.web_power.consolidated import WebPowerBenchmark
from crossbench.benchmarks.web_power.scroll import (
  ReplayTouchScrollMode,
  WebPowerScrollBenchmark,
  WebPowerScrollStory,
)
from crossbench.benchmarks.web_power.scroll_gen import GeneratorConfig
from crossbench.benchmarks.web_power.touch_replay.recording import (
  TouchGesture,
  TouchPoint,
  TouchRecording,
  TouchViewport,
)
from crossbench.cli.config.browser import BrowserConfig
from crossbench.cli.config.driver import DriverConfig
from crossbench.cli.config.driver_type import BrowserDriverType
from crossbench.cli.config.network import NetworkConfig
from crossbench.cli.parser import CBArgumentParser
from crossbench.plt.display_info import DisplayResolution
from crossbench.plt.ios import IOSPlatform
from crossbench.plt.wda import (
  DispatchedGestureStatus,
  GestureScheduleStatus,
  ViewportOffset,
)
from tests import test_helper
from tests.crossbench.base import BaseCrossbenchTestCase
from tests.crossbench.benchmarks.web_power.test_base import (
  BaseWebPowerBenchmarkTestCase,
  MockWebPowerStory,
)


class WebPowerScrollStoryTestCase(BaseCrossbenchTestCase):
  def test_instantiate_default(self) -> None:
    story = WebPowerScrollStory(
      name_suffix="test",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
    )
    self.assertEqual(story.url, "https://www.cnn.com")
    self.assertEqual(story.scroll_count, story.DEFAULT_SCROLL_COUNT)
    self.assertEqual(story.fling_count, story.DEFAULT_FLING_COUNT)
    self.assertEqual(
      story.sequence.configs,
      (GeneratorConfig(story.DEFAULT_INPUT_RATE, story.DEFAULT_SCROLL_COUNT),),
    )
    self.assertEqual(story.input_rate, story.DEFAULT_INPUT_RATE)

  def test_instantiate_custom(self) -> None:
    story = WebPowerScrollStory(
      name_suffix="test",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
      scroll_count=1,
      fling_count=4,
      input_rate=120,
    )
    self.assertEqual(story.url, "https://www.cnn.com")
    self.assertEqual(story.scroll_count, 1)
    self.assertEqual(story.fling_count, 4)
    self.assertEqual(
      story.sequence.configs,
      (
        GeneratorConfig(120, 1),
        GeneratorConfig.fling(120, 4),
      ),
    )
    self.assertEqual(story.input_rate, 120)

  def test_duration_with_fling(self) -> None:
    story = WebPowerScrollStory(
      name_suffix="test",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
      scroll_count=1,
      fling_count=4,
    )
    # Scroll pass: 1 pass * (5 down + 5 up) * 1.0s = 10s
    # Fling passes: 4 passes * (5 down + 5 up) * (0.625s swipe + 0.95s lift)
    #             = 40 * 1.575s = 63s
    # Total: 10s + 63s + 10s stabilization + 20s grace = 103s
    self.assertEqual(story.duration, dt.timedelta(seconds=103))

  def test_setup_unsupported_platform(self) -> None:
    story = WebPowerScrollStory(
      name_suffix="test",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
    )
    mock_run = mock.MagicMock()
    mock_run.browser_platform.is_android = False
    mock_run.browser_platform.is_ios = False
    with self.assertRaisesRegex(
      RuntimeError,
      "only supported on Android and iOS",
    ):
      story.setup(mock_run)

  def test_setup_and_run_ios(self) -> None:
    story = WebPowerScrollStory(
      name_suffix="test",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
    )
    mock_run = mock.MagicMock()
    mock_ios_platform = mock.MagicMock(spec=IOSPlatform)
    mock_ios_platform.is_android = False
    mock_ios_platform.is_ios = True
    mock_ios_platform.display_resolution.return_value = DisplayResolution(
      400, 800
    )
    mock_run.browser_platform = mock_ios_platform

    story.setup(mock_run)
    mock_ios_platform.wda.ensure_session.assert_called_once()

    story.run(mock_run)
    mock_ios_platform.display_resolution.assert_called_once()
    expected_cycle = [(200, 640, 200, 160)] * 5 + [(200, 160, 200, 640)] * 5
    mock_ios_platform.wda.swipe_sequence.assert_called_once_with(
      expected_cycle * 5,
      duration=dt.timedelta(milliseconds=750),
      settle_duration=dt.timedelta(milliseconds=150),
      lift_duration=dt.timedelta(milliseconds=100),
    )

  def _setup_and_run_android(
    self,
    scroll_count: int = WebPowerScrollStory.DEFAULT_SCROLL_COUNT,
    fling_count: int = WebPowerScrollStory.DEFAULT_FLING_COUNT,
  ) -> str:
    story = WebPowerScrollStory(
      name_suffix="test",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
      scroll_count=scroll_count,
      fling_count=fling_count,
    )
    mock_run = mock.MagicMock()
    mock_run.browser_platform.is_android = True
    mock_run.browser_platform.is_ios = False
    mock_run.browser_platform.display_resolution.return_value = (
      DisplayResolution(1000, 2000)
    )
    pushed: list[str] = []
    mock_run.browser_platform.push.side_effect = lambda local, _remote: (
      pushed.append(local.read_text(encoding="utf-8"))
    )

    story.setup(mock_run)
    remote_file = story.remote_file
    self.assertIsNotNone(story.local_file)
    self.assertIsNotNone(remote_file)
    mock_run.browser_platform.push.assert_called_once()

    story.run(mock_run)
    mock_run.browser_platform.sh.assert_called_once_with("uinput", remote_file)
    self.assertIsNone(story.local_file)
    self.assertIsNone(story.remote_file)
    self.assertEqual(len(pushed), 1)
    return pushed[0]

  def test_setup_and_run_android(self) -> None:
    evemu_data = self._setup_and_run_android()
    self.assertNotIn("E: 73.000000 0000 0000 0000", evemu_data)

  def test_setup_and_run_android_fling(self) -> None:
    evemu_data = self._setup_and_run_android(scroll_count=1, fling_count=4)
    self.assertEqual(evemu_data.splitlines()[-1], "E: 73.000000 0000 0000 0000")

  def test_setup_ios_warns_on_custom_input_rate(self) -> None:
    story = WebPowerScrollStory(
      name_suffix="test",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
      input_rate=120,
    )
    mock_run = mock.MagicMock()
    mock_run.browser_platform = mock.MagicMock(spec=IOSPlatform)
    with self.assertLogs(level="WARNING") as logs:
      story.setup(mock_run)
    self.assertTrue(any("--input-rate" in line for line in logs.output))


class WebPowerScrollBenchmarkTestCase(BaseWebPowerBenchmarkTestCase):
  @property
  @override
  def benchmark_cls(self) -> type[WebPowerScrollBenchmark]:
    return WebPowerScrollBenchmark

  def test_kwargs_from_cli_defaults(self) -> None:
    args = self.parse_args("--site", "cnn")
    kwargs = WebPowerScrollBenchmark.kwargs_from_cli(args)
    story = self.extract_single_story(kwargs, WebPowerScrollStory)
    self.assertEqual(story.url, "https://www.cnn.com")
    self.assertEqual(
      story.scroll_count, WebPowerScrollStory.DEFAULT_SCROLL_COUNT
    )
    self.assertEqual(
      story.sequence.configs,
      (
        GeneratorConfig(
          WebPowerScrollStory.DEFAULT_INPUT_RATE,
          WebPowerScrollStory.DEFAULT_SCROLL_COUNT,
        ),
      ),
    )
    self.assertEqual(story.input_rate, WebPowerScrollStory.DEFAULT_INPUT_RATE)
    self.assertEqual(story.fling_count, WebPowerScrollStory.DEFAULT_FLING_COUNT)
    self.assertEqual(
      story.stabilization_time, story.site_config.default_stabilization_time
    )

  def test_kwargs_from_cli_fling_count(self) -> None:
    args = self.parse_args("--site=cnn", "--scroll-count=1", "--fling-count=4")
    kwargs = WebPowerScrollBenchmark.kwargs_from_cli(args)
    story = self.extract_single_story(kwargs, WebPowerScrollStory)
    self.assertEqual(story.scroll_count, 1)
    self.assertEqual(story.fling_count, 4)
    self.assertEqual(
      story.sequence.configs,
      (
        GeneratorConfig(WebPowerScrollStory.DEFAULT_INPUT_RATE, 1),
        GeneratorConfig.fling(WebPowerScrollStory.DEFAULT_INPUT_RATE, 4),
      ),
    )

  def test_kwargs_from_cli_fling_alias(self) -> None:
    args = self.parse_args("--site=cnn", "--flings=3")
    kwargs = WebPowerScrollBenchmark.kwargs_from_cli(args)
    story = self.extract_single_story(kwargs, WebPowerScrollStory)
    self.assertEqual(story.fling_count, 3)

  def test_kwargs_from_cli_fling_count_zero(self) -> None:
    args = self.parse_args("--site=cnn", "--fling-count=0")
    kwargs = WebPowerScrollBenchmark.kwargs_from_cli(args)
    story = self.extract_single_story(kwargs, WebPowerScrollStory)
    self.assertEqual(story.fling_count, 0)
    self.assertEqual(
      story.sequence.configs,
      (
        GeneratorConfig(
          WebPowerScrollStory.DEFAULT_INPUT_RATE,
          WebPowerScrollStory.DEFAULT_SCROLL_COUNT,
        ),
      ),
    )

  def test_kwargs_from_cli_fling_count_invalid(self) -> None:
    with self.assertRaisesRegex(argparse.ArgumentError, "--fling-count"):
      self.parse_args("--fling-count=-1")
    with self.assertRaisesRegex(argparse.ArgumentError, "--fling-count"):
      self.parse_args("--fling-count=foo")
    with self.assertRaisesRegex(argparse.ArgumentError, "--flings"):
      self.parse_args("--flings=-1")

  def test_kwargs_from_cli_zero_scroll_and_fling_raises(self) -> None:
    args = self.parse_args("--site=cnn", "--scroll-count=0", "--fling-count=0")
    with self.assertRaisesRegex(
      ValueError, "At least one of --scroll-count or --fling-count"
    ):
      WebPowerScrollBenchmark.kwargs_from_cli(args)

  def test_kwargs_from_cli_fling_low_input_rate_raises(self) -> None:
    args = self.parse_args("--site=cnn", "--fling-count=4", "--input-rate=25")
    with self.assertRaisesRegex(ValueError, "--input-rate >= 30Hz"):
      WebPowerScrollBenchmark.kwargs_from_cli(args)

  def test_kwargs_from_cli_fling_min_input_rate_allowed(self) -> None:
    args = self.parse_args("--site=cnn", "--fling-count=4", "--input-rate=30")
    kwargs = WebPowerScrollBenchmark.kwargs_from_cli(args)
    story = self.extract_single_story(kwargs, WebPowerScrollStory)
    self.assertEqual(story.input_rate, 30)
    self.assertEqual(story.fling_count, 4)

  def test_kwargs_from_cli_custom(self) -> None:
    args = self.parse_args(
      "--site=cnn",
      "--scrolls=12",
      "--input-rate=100",
      "--stabilization-time=15s",
    )
    kwargs = WebPowerScrollBenchmark.kwargs_from_cli(args)
    story = self.extract_single_story(kwargs, WebPowerScrollStory)
    self.assertEqual(story.url, "https://www.cnn.com")
    self.assertEqual(story.scroll_count, 12)
    self.assertEqual(story.input_rate, 100)
    self.assertEqual(story.stabilization_time, dt.timedelta(seconds=15))

  def test_kwargs_from_cli_aliases(self) -> None:
    args = self.parse_args(
      "--site=cnn",
      "--scroll-count=15",
      "--rate=90",
    )
    kwargs = WebPowerScrollBenchmark.kwargs_from_cli(args)
    story = self.extract_single_story(kwargs, WebPowerScrollStory)
    self.assertEqual(story.scroll_count, 15)
    self.assertEqual(story.input_rate, 90)

  def test_kwargs_from_cli_scrolls_invalid(self) -> None:
    with self.assertRaisesRegex(argparse.ArgumentError, "--scrolls"):
      self.parse_args("--scrolls=-1")
    with self.assertRaisesRegex(argparse.ArgumentError, "--scrolls"):
      self.parse_args("--scrolls=foo")
    with self.assertRaisesRegex(argparse.ArgumentError, "--scroll-count"):
      self.parse_args("--scroll-count=-1")
    with self.assertRaisesRegex(argparse.ArgumentError, "--scroll-count"):
      self.parse_args("--scroll-count=foo")

  def test_kwargs_from_cli_input_rate_invalid(self) -> None:
    with self.assertRaisesRegex(argparse.ArgumentError, "--input-rate"):
      self.parse_args("--input-rate=-100")
    with self.assertRaisesRegex(argparse.ArgumentError, "--input-rate"):
      self.parse_args("--input-rate=0")
    with self.assertRaisesRegex(argparse.ArgumentError, "--input-rate"):
      self.parse_args("--input-rate=bar")
    with self.assertRaisesRegex(argparse.ArgumentError, "--rate"):
      self.parse_args("--rate=-100")
    with self.assertRaisesRegex(argparse.ArgumentError, "--rate"):
      self.parse_args("--rate=0")
    with self.assertRaisesRegex(argparse.ArgumentError, "--rate"):
      self.parse_args("--rate=bar")

  def test_from_cli_args(self) -> None:
    args = self.parse_args(
      "--site=cnn",
      "--scroll-count=8",
      "--rate=60",
    )
    benchmark = WebPowerScrollBenchmark.from_cli_args(args)
    self.assertEqual(len(benchmark.stories), 1)
    story = benchmark.stories[0]
    self.assertIsInstance(story, WebPowerScrollStory)
    self.assertEqual(story.scroll_count, 8)
    self.assertEqual(story.input_rate, 60)

  def test_configure_ios_browsers_upgrades_to_wda(self) -> None:
    args = self.parse_args("--site=cnn")
    with mock.patch.object(DriverConfig, "validate_ios"):
      ios_driver = DriverConfig(BrowserDriverType.IOS, device_id="00001111")
      args.browser = [BrowserConfig("safari", ios_driver)]
      WebPowerScrollBenchmark.kwargs_from_cli(args)
    self.assertEqual(
      args.browser[0].driver.driver_type, BrowserDriverType.IOS_WDA
    )

  def test_configure_ios_browsers_mixed_wda_raises(self) -> None:
    args = self.parse_args("--site=cnn")
    with mock.patch.object(DriverConfig, "validate_ios"):
      ios_driver = DriverConfig(BrowserDriverType.IOS, device_id="00001111")
    args.browser = [BrowserConfig("safari", ios_driver)]
    site_cfg = WebPowerSiteConfig(url="https://www.cnn.com")
    stories = [
      WebPowerScrollStory("cnn", site_cfg),
      MockWebPowerStory("cnn", site_cfg),
    ]
    with self.assertRaisesRegex(
      ValueError, "Cannot mix WDA and non-WDA stories on iOS."
    ):
      WebPowerScrollBenchmark._configure_ios_browsers(args, stories)

  def test_configure_ios_browsers_fling_raises(self) -> None:
    args = self.parse_args("--site=cnn", "--fling-count=4")
    with mock.patch.object(DriverConfig, "validate_ios"):
      ios_driver = DriverConfig(BrowserDriverType.IOS, device_id="00001111")
      args.browser = [BrowserConfig("safari", ios_driver)]
      with self.assertRaisesRegex(
        ValueError, "--fling-count > 0 is not yet supported on iOS"
      ):
        WebPowerScrollBenchmark.kwargs_from_cli(args)

  def test_setup_ios_fling_raises(self) -> None:
    story = WebPowerScrollStory(
      name_suffix="cnn",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
      fling_count=4,
    )
    benchmark = WebPowerScrollBenchmark([story])
    mock_runner = mock.MagicMock()
    mock_browser = mock.MagicMock()
    mock_browser.platform.is_ios = True
    mock_runner.browsers = (mock_browser,)
    mock_runner.platforms = (mock_browser.platform,)
    with self.assertRaisesRegex(
      ValueError, "--fling-count > 0 is not yet supported on iOS"
    ):
      benchmark.setup(mock_runner)

  def _write_recording_file(self) -> pth.LocalPath:
    recording = TouchRecording(
      duration=dt.timedelta(seconds=4),
      viewport=TouchViewport(width=390, height=700),
      gestures=(
        TouchGesture(
          start_offset=dt.timedelta(milliseconds=250),
          end_offset=dt.timedelta(milliseconds=450),
          points=(TouchPoint(0, 195, 550), TouchPoint(200, 195, 250)),
        ),
      ),
    )
    path = pth.LocalPath("/tmp/replay_scroll.json")
    recording.save(path)
    return path

  def test_replay_scroll_setup_prepares_before_stabilization(self) -> None:
    recording_path = self._write_recording_file()
    recording = TouchRecording.parse(recording_path)
    story = WebPowerScrollStory(
      name_suffix="cnn",
      site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
      stabilization_time=dt.timedelta(seconds=5),
      replay_scroll=recording,
    )
    action_names: list[str] = []

    @contextlib.contextmanager
    def record_actions(
      name: str, verbose: bool = False, performance_mark: str | None = None
    ) -> Iterator[mock.MagicMock]:
      del verbose, performance_mark
      action_names.append(name)
      yield mock.MagicMock()

    mock_run = mock.MagicMock()
    mock_run.actions.side_effect = record_actions
    mock_ios = mock.MagicMock(spec=IOSPlatform)
    mock_ios.display_resolution.return_value = DisplayResolution(390, 844)
    mock_ios.wda.webview_offset.return_value = ViewportOffset(0, 94)
    mock_ios.wda.scheduled_gestures_status.return_value = GestureScheduleStatus(
      done=True,
      gestures=(DispatchedGestureStatus(offset_ms=250.0),),
    )
    mock_run.browser_platform = mock_ios

    story.setup(mock_run)
    story.run(mock_run)

    self.assertEqual(
      action_names,
      [
        "Init_WDA",
        "Show URL",
        "Prepare_Scrolls",
        "Stabilization",
        "Run",
        "Scroll",
      ],
    )
    mock_ios.wda.prepare_scheduled_gestures.assert_called_once()
    mock_ios.wda.start_scheduled_gestures.assert_called_once()

  def test_story_rejects_replay_scroll_with_custom_scroll_mode(self) -> None:
    recording = TouchRecording.parse(self._write_recording_file())
    with self.assertRaisesRegex(ValueError, "non-default scroll_mode"):
      WebPowerScrollStory(
        name_suffix="cnn",
        site_config=WebPowerSiteConfig(url="https://www.cnn.com"),
        replay_scroll=recording,
        scroll_mode=ReplayTouchScrollMode(recording),
      )

  def test_replay_scroll_cli_conflicts_and_fast_mode(self) -> None:
    recording_path = self._write_recording_file()

    # Fast mode sets scroll_count default without marking it explicit.
    parser = self.create_parser()
    parser.set_defaults(**WebPowerScrollBenchmark.fast_mode_default_overrides())
    fast_args = parser.parse_args(
      ["--site=cnn", f"--replay-scroll={recording_path}"]
    )
    fast_args.network_config = NetworkConfig.default()
    fast_args.browser = []
    kwargs = WebPowerScrollBenchmark.kwargs_from_cli(fast_args)
    story = self.extract_single_story(kwargs, WebPowerScrollStory)
    expected_duration = (
      dt.timedelta(seconds=4)
      + story.stabilization_time
      + story.DEFAULT_GRACE_PERIOD
    )
    self.assertEqual(story.duration, expected_duration)

    # Explicit --scroll-count=1 even with --fast overrides is rejected.
    explicit_fast_args = parser.parse_args(
      ["--site=cnn", f"--replay-scroll={recording_path}", "--scroll-count=1"]
    )
    with self.assertRaisesRegex(ValueError, "--replay-scroll cannot"):
      WebPowerScrollBenchmark.kwargs_from_cli(explicit_fast_args)

    rate_args = self.parse_args(
      "--site=cnn", f"--replay-scroll={recording_path}", "--input-rate=120"
    )
    with self.assertRaisesRegex(ValueError, "--replay-scroll cannot"):
      WebPowerScrollBenchmark.kwargs_from_cli(rate_args)

    fling_args = self.parse_args(
      "--site=cnn", f"--replay-scroll={recording_path}", "--fling-count=2"
    )
    with self.assertRaisesRegex(ValueError, "--replay-scroll cannot"):
      WebPowerScrollBenchmark.kwargs_from_cli(fling_args)

  def test_consolidated_web_power_validates_replay_scroll_and_ios(self) -> None:
    recording_path = self._write_recording_file()
    parser = CBArgumentParser()
    WebPowerBenchmark.add_cli_arguments(parser)

    conflict_args = parser.parse_args(
      [
        "--stories=scroll-cnn",
        f"--replay-scroll={recording_path}",
        "--scroll-count=2",
      ]
    )
    with self.assertRaisesRegex(ValueError, "--replay-scroll cannot"):
      WebPowerBenchmark.kwargs_from_cli(conflict_args)

    valid_args = parser.parse_args(
      ["--stories=idle-cnn,scroll-cnn", f"--replay-scroll={recording_path}"]
    )
    valid_args.network_config = NetworkConfig.default()
    valid_args.browser = []
    valid_args.action_runner_config = None
    benchmark = WebPowerBenchmark.from_cli_args(valid_args)
    mock_runner = mock.MagicMock()
    mock_browser = mock.MagicMock()
    mock_browser.platform.is_ios = False
    mock_runner.browsers = [mock_browser]
    mock_runner.platforms = [mock_browser.platform]

    with self.assertRaisesRegex(RuntimeError, "only supported on iOS"):
      benchmark.setup(mock_runner)


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
