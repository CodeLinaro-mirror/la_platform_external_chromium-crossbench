# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import abc
import datetime as dt
import logging
from typing import TYPE_CHECKING, ClassVar, Final, override

from crossbench.parse import ObjectParser

if TYPE_CHECKING:
  from crossbench.browsers.browser import Browser
  from crossbench.runner.actions import Actions


class MediaPlayerLayout(abc.ABC):
  """Drives the video player UI of one page layout.

  Steps that behave the same on every layout are implemented here and act on
  the subclass's _VIDEO_SELECTOR. Steps whose DOM differs are abstract.
  """

  # Tag name of the page's root element that identifies this layout.
  ROOT_TAG: ClassVar[str]

  # JS expression that evaluates to the main <video> element.
  _VIDEO_SELECTOR: ClassVar[str]

  # Attribute on the ambient mode toggle, or on one of its ancestors, whose
  # value is 'true' while ambient mode is on.
  _AMBIENT_MODE_STATE_ATTRIBUTE: ClassVar[str]

  _WAIT_INTERVAL: Final[float] = 0.2
  _WAIT_TIMEOUT: Final[float] = 5.0

  # The consent banner is the same on every layout, so it is accepted before
  # the layout is detected.
  @classmethod
  def accept_consent(cls, actions: Actions) -> None:
    """Accepts the consent banner and waits for the page to reload.

    Waits for the initial page load, clicks 'Accept', and blocks until the
    cookie-save page reload completes. The reload clears
    window.__waiting_for_reload.
    """
    page_complete = "return document.readyState === 'complete';"
    cls._wait_js_condition(actions, page_complete)
    actions.js("window.__waiting_for_reload = true;")
    cls._click_element(actions, cls._by_aria_label("button", "Accept"))
    cls._wait_js_condition(actions, "return !window.__waiting_for_reload;")
    cls._wait_js_condition(actions, page_complete)

  @classmethod
  def detect(cls, actions: Actions) -> MediaPlayerLayout:
    """Returns the layout matching the loaded page's root element."""
    tags = [layout.ROOT_TAG for layout in _LAYOUTS]
    try:
      actions.wait_js_condition(
        "return arguments[0].some(tag => !!document.querySelector(tag));",
        min_interval=cls._WAIT_INTERVAL,
        timeout=cls._WAIT_TIMEOUT,
        arguments=(tags,),
      )
    except TimeoutError as e:
      raise ValueError(f"Unknown layout: none of {tags} found.") from e
    found = ObjectParser.sequence(
      actions.js(
        "return arguments[0].filter(tag => !!document.querySelector(tag));",
        arguments=(tags,),
      ),
      "root tags",
    )
    layouts = [layout for layout in _LAYOUTS if layout.ROOT_TAG in found]
    if len(layouts) != 1:
      raise ValueError(f"Expected exactly one of {tags}, found {found}.")
    (layout_cls,) = layouts
    return layout_cls()

  def focus_player(self, actions: Actions) -> None:
    self._click_element(actions, self._VIDEO_SELECTOR)

  def pause(self, actions: Actions) -> None:
    self._control_video(actions, "pause")

  def resume(self, actions: Actions) -> None:
    self._control_video(actions, "play")

  def seek(self, actions: Actions, seconds: int) -> None:
    self._wait_js_condition(actions, f"return !!({self._VIDEO_SELECTOR});")
    actions.js(f"{self._VIDEO_SELECTOR}.currentTime = {seconds};")

  @abc.abstractmethod
  def enter_fullscreen(self, actions: Actions, browser: Browser) -> None:
    """Switches the player to fullscreen with a simulated user gesture."""

  @abc.abstractmethod
  def enable_stats(self, actions: Actions) -> None:
    """Shows the 'Stats for nerds' overlay."""

  @abc.abstractmethod
  def set_quality(self, actions: Actions, label: str) -> None:
    """Selects the playback quality matching `label`."""

  @abc.abstractmethod
  def set_ambient_mode(self, actions: Actions, on: bool) -> None:
    """Turns ambient mode on or off, if the player offers it."""

  @classmethod
  def _wait_js_condition(cls, actions: Actions, js_code: str) -> None:
    actions.wait_js_condition(
      js_code, min_interval=cls._WAIT_INTERVAL, timeout=cls._WAIT_TIMEOUT
    )

  @classmethod
  def _click_element(cls, actions: Actions, selector: str) -> None:
    cls._wait_js_condition(actions, f"return !!({selector});")
    actions.js(f"({selector}).click();")

  @classmethod
  def _verify_fullscreen_video(cls, actions: Actions) -> None:
    # Fail loudly if the click had no effect, rather than silently measuring
    # inline playback.
    cls._wait_js_condition(actions, "return !!document.fullscreenElement;")

  def _control_video(self, actions: Actions, command: str) -> None:
    # Wait for the video element to render in the DOM.
    self._wait_js_condition(actions, f"return !!({self._VIDEO_SELECTOR});")
    actions.js(f"{self._VIDEO_SELECTOR}.{command}();")
    actions.wait(dt.timedelta(seconds=1.0))

  @classmethod
  def _by_aria_label(cls, css_selector: str, label: str) -> str:
    return f"document.querySelector('{css_selector}[aria-label*=\"{label}\"]')"

  def _by_selector_and_text(self, css_selector: str, text: str) -> str:
    return (
      f"Array.from(document.querySelectorAll('{css_selector}'))"
      f".find(el => el.textContent.trim() === '{text}')"
    )

  @abc.abstractmethod
  def _ambient_mode_toggle(self) -> str:
    """Returns a JS expression that evaluates to the ambient mode toggle."""

  @abc.abstractmethod
  def _enter_settings(self, actions: Actions) -> None:
    """Opens the settings menu so that its items can be clicked.

    Implementations may skip opening a menu that is already visible. The menu
    is left open: the calling step closes it, unless picking an item does.
    """

  # Expects the menu that contains the ambient mode toggle to be open.
  def _should_toggle_ambient_mode(self, actions: Actions, on: bool) -> bool:
    if not self._has_ambient_mode(actions):
      return False
    return self._is_ambient_mode_on(actions) != on

  def _has_ambient_mode(self, actions: Actions) -> bool:
    selector = self._ambient_mode_toggle()
    return bool(actions.js(f"return !!({selector});"))

  def _is_ambient_mode_on(self, actions: Actions) -> bool:
    selector = self._ambient_mode_toggle()
    attribute = self._AMBIENT_MODE_STATE_ATTRIBUTE
    js_code = f"""
      const el = ({selector})?.closest('[{attribute}]');
      return el ? el.getAttribute('{attribute}') === 'true' : null;
    """
    self._wait_js_condition(actions, f"return !!({selector});")
    return ObjectParser.bool(
      actions.js(js_code), "ambient mode state", strict=True
    )

  def _evaluate_with_gesture(self, browser: Browser, js_code: str) -> None:
    browser.js_with_user_gesture(js_code)


class MobileMediaPlayerLayout(MediaPlayerLayout):
  """YouTube's mobile layout (m.youtube.com, `ytm-*` elements)."""

  ROOT_TAG: ClassVar[str] = "ytm-app"
  _VIDEO_SELECTOR: ClassVar[str] = "document.querySelector('video')"
  _AMBIENT_MODE_STATE_ATTRIBUTE: ClassVar[str] = "aria-pressed"

  # Shows the main player UI overlay containing basic interaction buttons.
  # If the overlay is already visible, avoid toggling it off.
  def _show_controls(self, actions: Actions) -> None:
    settings = self._settings_button()
    # If the Settings button is hidden, click the video to show controls.
    if actions.js(
      f"let el = {settings}; return !el || el.offsetParent === null;"
    ):
      self._click_element(actions, self._VIDEO_SELECTOR)

  @override
  def enter_fullscreen(self, actions: Actions, browser: Browser) -> None:
    self._show_controls(actions)
    selector = self._by_aria_label("button", "screen")
    self._wait_js_condition(actions, f"return !!({selector});")
    self._evaluate_with_gesture(browser, f"({selector}).click();")
    self._verify_fullscreen_video(actions)

  @override
  def enable_stats(self, actions: Actions) -> None:
    self._enter_settings(actions)
    self._click_element(
      actions, self._by_selector_and_text("span", "Stats For Nerds")
    )

  @override
  def seek(self, actions: Actions, seconds: int) -> None:
    self._show_controls(actions)
    super().seek(actions, seconds)

  @override
  def set_quality(self, actions: Actions, label: str) -> None:
    self._enter_settings(actions)
    self._click_element(actions, self._by_selector_and_text("span", "Quality"))
    self._click_element(actions, self._by_selector_and_text("span", label))

  @override
  def set_ambient_mode(self, actions: Actions, on: bool) -> None:
    self._enter_settings(actions)
    if self._should_toggle_ambient_mode(actions, on):
      self._click_element(actions, self._ambient_mode_toggle())
      return
    self._click_element(
      actions, self._by_aria_label("bottom-sheet-container button", "Close")
    )

  def _settings_button(self) -> str:
    return self._by_aria_label("button", "Settings")

  @override
  def _ambient_mode_toggle(self) -> str:
    return self._by_selector_and_text("span", "Ambient mode")

  # Opens the settings bottom sheet menu containing playback parameters
  # (e.g. video quality, stats for nerds, ambient mode toggles).
  @override
  def _enter_settings(self, actions: Actions) -> None:
    self._show_controls(actions)
    self._click_element(actions, self._settings_button())


class DesktopMediaPlayerLayout(MediaPlayerLayout):
  """YouTube's desktop layout (`ytd-*` elements, `.ytp-*` player controls).

  All selectors are scoped under #movie_player, since the page masthead also
  has buttons such as `aria-label="Settings"`; only the context menu items
  are looked up under .ytp-contextmenu instead. JS clicks work while the
  player controls are auto-hidden.
  """

  ROOT_TAG: ClassVar[str] = "ytd-app"
  _VIDEO_SELECTOR: ClassVar[str] = (
    "document.querySelector('#movie_player video.html5-main-video')"
  )
  _AMBIENT_MODE_STATE_ATTRIBUTE: ClassVar[str] = "aria-checked"
  _PLAYER: ClassVar[str] = "document.querySelector('#movie_player')"
  _SETTINGS: ClassVar[str] = (
    "document.querySelector('#movie_player .ytp-settings-button')"
  )
  _FULLSCREEN: ClassVar[str] = (
    "document.querySelector('#movie_player .ytp-fullscreen-button')"
  )
  _MENU_LABEL: ClassVar[str] = "#movie_player .ytp-menuitem-label"
  _CONTEXT_MENU_LABEL: ClassVar[str] = ".ytp-contextmenu .ytp-menuitem-label"

  @override
  def enter_fullscreen(self, actions: Actions, browser: Browser) -> None:
    self._wait_js_condition(actions, f"return !!({self._FULLSCREEN});")
    self._evaluate_with_gesture(browser, f"({self._FULLSCREEN}).click();")
    self._verify_fullscreen_video(actions)

  # 'Stats for nerds' is only available from the player's context menu.
  @override
  def enable_stats(self, actions: Actions) -> None:
    self._wait_js_condition(actions, f"return !!({self._PLAYER});")
    actions.js(
      f"({self._PLAYER}).dispatchEvent(new MouseEvent('contextmenu', "
      "{bubbles: true, cancelable: true}));"
    )
    self._click_element(
      actions,
      self._by_selector_and_text(self._CONTEXT_MENU_LABEL, "Stats for nerds"),
    )

  # The settings menu closes by itself after a quality is picked.
  # Desktop labels carry suffixes (e.g. "1080p HD"), hence the prefix match.
  # Entries containing "Premium" (e.g. "1080p Premium Enhanced bitrate") are
  # YouTube Premium upsells listed above the regular ones, so they are
  # skipped. Any other ambiguity fails instead of clicking the first match.
  @override
  def set_quality(self, actions: Actions, label: str) -> None:
    self._enter_settings(actions)
    self._click_element(actions, self._menu_label("Quality"))
    quality = self._find_quality_label(actions, label)
    logging.info("Selecting media playback quality: %s", quality)
    self._click_element(actions, self._menu_label(quality))

  # The settings menu stays open after toggling, so it is always closed by
  # clicking the settings button again.
  @override
  def set_ambient_mode(self, actions: Actions, on: bool) -> None:
    self._enter_settings(actions)
    if self._should_toggle_ambient_mode(actions, on):
      self._click_element(actions, self._ambient_mode_toggle())
    self._click_element(actions, self._SETTINGS)

  @override
  def _ambient_mode_toggle(self) -> str:
    return self._menu_label("Ambient mode")

  def _menu_label(self, text: str) -> str:
    return self._by_selector_and_text(self._MENU_LABEL, text)

  # Returns the only non-Premium quality menu label that starts with `label`.
  def _find_quality_label(self, actions: Actions, label: str) -> str:
    labels_js = (
      f"Array.from(document.querySelectorAll('{self._MENU_LABEL}'))"
      ".map(el => el.textContent.trim())"
      f".filter(text => text.startsWith('{label}'))"
    )
    # Wait for the quality submenu to render.
    self._wait_js_condition(actions, f"return {labels_js}.length > 0;")
    candidates = [
      ObjectParser.any_str(text, "quality label")
      for text in ObjectParser.sequence(
        actions.js(f"return {labels_js};"), "quality labels"
      )
    ]
    qualities = [text for text in candidates if "Premium" not in text]
    if len(qualities) != 1:
      raise ValueError(
        f"Expected one non-Premium quality {label!r}, found {candidates}."
      )
    (quality,) = qualities
    return quality

  # Opens the settings popup if not already open and waits until menu items are
  # visible.
  @override
  def _enter_settings(self, actions: Actions) -> None:
    label = self._menu_label("Quality")
    visible = f"let el = {label}; return !!el && el.offsetParent !== null;"
    if not actions.js(visible):
      self._click_element(actions, self._SETTINGS)
    self._wait_js_condition(actions, visible)


_LAYOUTS: Final[tuple[type[MediaPlayerLayout], ...]] = (
  MobileMediaPlayerLayout,
  DesktopMediaPlayerLayout,
)
