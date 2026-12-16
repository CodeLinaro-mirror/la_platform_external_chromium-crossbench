# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import re
import unittest
from typing import Final
from unittest import mock

from crossbench.benchmarks.web_power.media_player_layout import (
  DesktopMediaPlayerLayout,
  MediaPlayerLayout,
  MobileMediaPlayerLayout,
)
from tests import test_helper

_ROOT_TAGS: Final[list[str]] = ["ytm-app", "ytd-app"]
_QUERY_RE: Final[re.Pattern[str]] = re.compile(
  r"querySelector(?:All)?\('([^']*)'\)"
)


def _js_calls(actions: mock.MagicMock) -> list[str]:
  """Returns every JS snippet passed to actions.js()."""
  return [call.args[0] for call in actions.js.call_args_list]


def _all_js(actions: mock.MagicMock) -> list[str]:
  """Returns every JS snippet passed to actions.js() or a JS wait."""
  waits = [call.args[0] for call in actions.wait_js_condition.call_args_list]
  return [*_js_calls(actions), *waits]


class MediaPlayerLayoutDetectTestCase(unittest.TestCase):
  def _detect(self, found: object) -> MediaPlayerLayout:
    actions = mock.MagicMock()
    actions.js.return_value = found
    layout = MediaPlayerLayout.detect(actions)
    actions.wait_js_condition.assert_called_once_with(
      mock.ANY, min_interval=0.2, timeout=5.0, arguments=(_ROOT_TAGS,)
    )
    actions.js.assert_called_once_with(mock.ANY, arguments=(_ROOT_TAGS,))
    return layout

  def test_detect_mobile(self) -> None:
    self.assertIsInstance(self._detect(["ytm-app"]), MobileMediaPlayerLayout)

  def test_detect_desktop(self) -> None:
    self.assertIsInstance(self._detect(["ytd-app"]), DesktopMediaPlayerLayout)

  def test_detect_no_root_times_out(self) -> None:
    actions = mock.MagicMock()
    actions.wait_js_condition.side_effect = TimeoutError("Waited for 5s")
    with self.assertRaisesRegex(ValueError, "none of .*ytm-app.*ytd-app"):
      MediaPlayerLayout.detect(actions)
    actions.js.assert_not_called()

  def test_detect_root_gone(self) -> None:
    with self.assertRaisesRegex(ValueError, "exactly one of"):
      self._detect([])

  def test_detect_both_roots(self) -> None:
    with self.assertRaisesRegex(ValueError, "exactly one of"):
      self._detect(["ytm-app", "ytd-app"])

  def test_accept_consent_waits_for_reload(self) -> None:
    actions = mock.MagicMock()
    MediaPlayerLayout.accept_consent(actions)
    accept = "document.querySelector('button[aria-label*=\"Accept\"]')"
    self.assertEqual(
      _js_calls(actions),
      ["window.__waiting_for_reload = true;", f"({accept}).click();"],
    )
    page_complete = "return document.readyState === 'complete';"
    waits = [call.args[0] for call in actions.wait_js_condition.call_args_list]
    self.assertEqual(
      waits,
      [
        page_complete,
        f"return !!({accept});",
        "return !window.__waiting_for_reload;",
        page_complete,
      ],
    )


class MediaPlayerLayoutSharedTestCase(unittest.TestCase):
  LAYOUTS: Final = (MobileMediaPlayerLayout, DesktopMediaPlayerLayout)

  def test_media_api_uses_video_selector(self) -> None:
    for layout_cls in self.LAYOUTS:
      with self.subTest(layout=layout_cls.__name__):
        layout = layout_cls()
        actions = mock.MagicMock()
        # Mobile seek() first checks if the controls are hidden; answering
        # False keeps it from clicking the video to show them.
        actions.js.return_value = False
        layout.pause(actions)
        layout.resume(actions)
        layout.seek(actions, 0)
        layout.focus_player(actions)
        video = layout_cls._VIDEO_SELECTOR
        self.assertEqual(
          [code for code in _js_calls(actions) if video in code],
          [
            f"{video}.pause();",
            f"{video}.play();",
            f"{video}.currentTime = 0;",
            f"({video}).click();",
          ],
        )

  def test_evaluate_with_gesture_delegates_to_browser(self) -> None:
    for layout_cls in self.LAYOUTS:
      with self.subTest(layout=layout_cls.__name__):
        browser = mock.Mock()
        layout_cls()._evaluate_with_gesture(browser, "button.click();")
        browser.js_with_user_gesture.assert_called_once_with("button.click();")

  def test_by_selector_and_text_matches_exact_text(self) -> None:
    layout = DesktopMediaPlayerLayout()
    self.assertEqual(
      layout._by_selector_and_text("div.label", "1080p HD"),
      "Array.from(document.querySelectorAll('div.label'))"
      ".find(el => el.textContent.trim() === '1080p HD')",
    )


class MobileMediaPlayerLayoutTestCase(unittest.TestCase):
  def test_show_controls_when_hidden(self) -> None:
    actions = mock.MagicMock()
    actions.js.return_value = True
    MobileMediaPlayerLayout()._show_controls(actions)
    self.assertEqual(
      _js_calls(actions)[-1], "(document.querySelector('video')).click();"
    )

  def test_show_controls_when_visible(self) -> None:
    actions = mock.MagicMock()
    actions.js.return_value = False
    MobileMediaPlayerLayout()._show_controls(actions)
    self.assertEqual(len(_js_calls(actions)), 1)

  def test_seek_shows_controls_first(self) -> None:
    actions = mock.MagicMock()
    # The controls are hidden, so they are shown by clicking the video.
    actions.js.return_value = True
    MobileMediaPlayerLayout().seek(actions, 0)
    video = MobileMediaPlayerLayout._VIDEO_SELECTOR
    js_calls = _js_calls(actions)
    self.assertIn("offsetParent === null", js_calls[0])
    self.assertEqual(
      js_calls[1:], [f"({video}).click();", f"{video}.currentTime = 0;"]
    )

  def test_enable_stats_opens_settings(self) -> None:
    layout = MobileMediaPlayerLayout()
    actions = mock.MagicMock()
    # The controls are visible, so only the settings menu is opened.
    actions.js.return_value = False
    layout.enable_stats(actions)
    js_calls = _js_calls(actions)
    self.assertIn("offsetParent === null", js_calls[0])
    self.assertEqual(
      js_calls[1:],
      [
        f"({layout._settings_button()}).click();",
        "(Array.from(document.querySelectorAll('span'))"
        ".find(el => el.textContent.trim() === 'Stats For Nerds')).click();",
      ],
    )

  def test_has_ambient_mode(self) -> None:
    layout = MobileMediaPlayerLayout()
    actions = mock.MagicMock()
    actions.js.return_value = True
    self.assertTrue(layout._has_ambient_mode(actions))
    actions.js.return_value = False
    self.assertFalse(layout._has_ambient_mode(actions))

  def test_enter_settings_with_visible_controls(self) -> None:
    layout = MobileMediaPlayerLayout()
    actions = mock.MagicMock()
    actions.js.return_value = False
    layout._enter_settings(actions)
    js_calls = _js_calls(actions)
    self.assertIn("offsetParent === null", js_calls[0])
    self.assertEqual(js_calls[1:], [f"({layout._settings_button()}).click();"])

  def test_enter_settings_shows_hidden_controls_first(self) -> None:
    layout = MobileMediaPlayerLayout()
    actions = mock.MagicMock()
    actions.js.return_value = True
    layout._enter_settings(actions)
    video = MobileMediaPlayerLayout._VIDEO_SELECTOR
    js_calls = _js_calls(actions)
    self.assertIn("offsetParent === null", js_calls[0])
    self.assertEqual(
      js_calls[1:],
      [f"({video}).click();", f"({layout._settings_button()}).click();"],
    )

  def test_is_ambient_mode_on(self) -> None:
    layout = MobileMediaPlayerLayout()
    actions = mock.MagicMock()
    actions.js.return_value = True
    self.assertTrue(layout._is_ambient_mode_on(actions))
    actions.js.return_value = False
    self.assertFalse(layout._is_ambient_mode_on(actions))

  def test_is_ambient_mode_on_requires_state(self) -> None:
    layout = MobileMediaPlayerLayout()
    actions = mock.MagicMock()
    actions.js.return_value = None
    with self.assertRaises(argparse.ArgumentTypeError):
      layout._is_ambient_mode_on(actions)
    self.assertIn("closest('[aria-pressed]')", _js_calls(actions)[-1])


class DesktopMediaPlayerLayoutTestCase(unittest.TestCase):
  SETTINGS_CLICK: Final[str] = (
    "(document.querySelector('#movie_player .ytp-settings-button')).click();"
  )
  # The context menu items are the only lookups outside of #movie_player.
  SELECTOR_SCOPES: Final[tuple[str, ...]] = (
    "#movie_player",
    ".ytp-contextmenu",
  )
  # Marks the JS that lists the quality labels starting with a prefix.
  QUALITY_LABELS_JS: Final[str] = ".map(el => el.textContent.trim())"

  def setUp(self) -> None:
    super().setUp()
    self.layout = DesktopMediaPlayerLayout()
    self.actions = mock.MagicMock()

  def _answer_menu_visible(self, visible: bool) -> None:
    """Answers the settings menu visibility check; other JS returns None."""
    self.actions.js.side_effect = lambda code: (
      visible if "offsetParent !== null" in code else None
    )

  def _set_quality(self, labels: list[str]) -> list[str]:
    """Sets the 1080p quality on a page whose matching labels are `labels`.

    The settings menu starts closed, so it is opened by clicking Settings.
    """

    def js(code: str) -> object:
      if self.QUALITY_LABELS_JS in code:
        return labels
      return None

    self.actions.js.side_effect = js
    self.layout.set_quality(self.actions, "1080p")
    return _js_calls(self.actions)

  def _quality_click(self, label: str) -> str:
    return f"({self.layout._menu_label(label)}).click();"

  def _set_ambient_mode(self, on: bool, state: bool | None) -> list[str]:
    """Sets ambient mode on a page where a None state means no toggle.

    The settings menu starts closed, so it is opened by clicking Settings.
    """

    def js(code: str) -> object:
      if "aria-checked" in code:
        return state
      if code.startswith("return !!(") and "'Ambient mode'" in code:
        return state is not None
      return None

    self.actions.js.side_effect = js
    self.layout.set_ambient_mode(self.actions, on)
    return _js_calls(self.actions)

  def _toggle_clicks(self, js_calls: list[str]) -> list[str]:
    return [
      code
      for code in js_calls
      if "'Ambient mode'" in code and code.endswith(".click();")
    ]

  def test_selectors_scoped_to_player(self) -> None:
    browser = mock.Mock()
    self.actions.js.side_effect = lambda code: (
      ["1080p HD"] if self.QUALITY_LABELS_JS in code else True
    )
    with mock.patch.object(
      DesktopMediaPlayerLayout, "_evaluate_with_gesture"
    ) as gesture:
      self.layout.enter_fullscreen(self.actions, browser)
      self.layout.enable_stats(self.actions)
      self.layout.set_quality(self.actions, "1080p")
      self.layout.set_ambient_mode(self.actions, False)
      self.layout.pause(self.actions)
    js_code = [*_all_js(self.actions), gesture.call_args.args[1]]
    queries = [q for code in js_code for q in _QUERY_RE.findall(code)]
    self.assertTrue(queries)
    for query in queries:
      with self.subTest(query=query):
        self.assertTrue(query.startswith(self.SELECTOR_SCOPES))
        self.assertNotIn("aria-label", query)

  def test_enter_fullscreen(self) -> None:
    browser = mock.Mock()
    with mock.patch.object(
      DesktopMediaPlayerLayout, "_evaluate_with_gesture"
    ) as gesture:
      self.layout.enter_fullscreen(self.actions, browser)
    gesture.assert_called_once_with(
      browser,
      "(document.querySelector('#movie_player .ytp-fullscreen-button'))"
      ".click();",
    )
    self.actions.js.assert_not_called()
    # A click without effect fails instead of measuring inline playback.
    self.assertEqual(
      self.actions.wait_js_condition.call_args.args[0],
      "return !!document.fullscreenElement;",
    )

  def test_enable_stats_uses_context_menu(self) -> None:
    self.layout.enable_stats(self.actions)
    js_calls = _js_calls(self.actions)
    self.assertEqual(len(js_calls), 2)
    self.assertIn("new MouseEvent('contextmenu'", js_calls[0])
    self.assertIn("=== 'Stats for nerds'", js_calls[1])
    self.assertTrue(js_calls[1].endswith(".click();"))

  def test_set_quality_matches_label_prefix(self) -> None:
    with self.assertLogs(level="INFO") as logs:
      js_calls = self._set_quality(["1080p HD"])
    self.assertEqual(js_calls[1], self.SETTINGS_CLICK)
    self.assertIn("=== 'Quality'", js_calls[2])
    self.assertTrue(js_calls[2].endswith(".click();"))
    self.assertIn(self.QUALITY_LABELS_JS, js_calls[3])
    self.assertIn(".filter(text => text.startsWith('1080p'))", js_calls[3])
    self.assertEqual(js_calls[4:], [self._quality_click("1080p HD")])
    self.assertIn("1080p HD", logs.output[-1])

  def test_set_quality_skips_premium(self) -> None:
    js_calls = self._set_quality(["1080p Premium Enhanced bitrate", "1080p HD"])
    self.assertEqual(js_calls[-1], self._quality_click("1080p HD"))

  def test_set_quality_fails_if_ambiguous(self) -> None:
    with self.assertRaisesRegex(ValueError, "1080p HD.*1080p60 HD"):
      self._set_quality(["1080p HD", "1080p60 HD"])
    self.assertNotIn(self._quality_click("1080p HD"), _js_calls(self.actions))

  def test_set_quality_fails_if_only_premium(self) -> None:
    with self.assertRaisesRegex(ValueError, "non-Premium.*1080p Premium"):
      self._set_quality(["1080p Premium"])

  def test_enter_settings_opens_hidden_menu(self) -> None:
    self._answer_menu_visible(False)
    self.layout._enter_settings(self.actions)
    js_calls = _js_calls(self.actions)
    self.assertIn("=== 'Quality'", js_calls[0])
    self.assertIn("offsetParent !== null", js_calls[0])
    self.assertEqual(js_calls[1:], [self.SETTINGS_CLICK])
    # The last wait is for the menu items to become visible.
    self.assertEqual(
      self.actions.wait_js_condition.call_args.args[0], js_calls[0]
    )

  def test_enter_settings_skips_click_if_menu_visible(self) -> None:
    self._answer_menu_visible(True)
    self.layout._enter_settings(self.actions)
    js_calls = _js_calls(self.actions)
    self.assertEqual(len(js_calls), 1)
    self.assertIn("offsetParent !== null", js_calls[0])
    self.actions.wait_js_condition.assert_called_once_with(
      js_calls[0], min_interval=mock.ANY, timeout=mock.ANY
    )

  def test_set_ambient_mode_toggles_then_closes(self) -> None:
    js_calls = self._set_ambient_mode(on=False, state=True)
    self.assertEqual(len(self._toggle_clicks(js_calls)), 1)
    self.assertEqual(js_calls[-1], self.SETTINGS_CLICK)

  def test_set_ambient_mode_already_set_closes(self) -> None:
    js_calls = self._set_ambient_mode(on=True, state=True)
    self.assertEqual(self._toggle_clicks(js_calls), [])
    self.assertEqual(js_calls[-1], self.SETTINGS_CLICK)

  def test_set_ambient_mode_without_toggle_closes(self) -> None:
    js_calls = self._set_ambient_mode(on=True, state=None)
    self.assertEqual(self._toggle_clicks(js_calls), [])
    self.assertEqual(js_calls[-1], self.SETTINGS_CLICK)

  def test_set_ambient_mode_checks_toggle_before_state(self) -> None:
    js_calls = self._set_ambient_mode(on=True, state=True)
    toggle = self.layout._ambient_mode_toggle()
    self.assertEqual(js_calls[1], self.SETTINGS_CLICK)
    self.assertEqual(js_calls[2], f"return !!({toggle});")
    self.assertIn("closest('[aria-checked]')", js_calls[3])
    self.assertEqual(len(js_calls), 5)

  def test_set_ambient_mode_unreadable_state_fails(self) -> None:
    def js(code: str) -> object:
      return None if "aria-checked" in code else True

    self.actions.js.side_effect = js
    with self.assertRaises(argparse.ArgumentTypeError):
      self.layout.set_ambient_mode(self.actions, True)


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
