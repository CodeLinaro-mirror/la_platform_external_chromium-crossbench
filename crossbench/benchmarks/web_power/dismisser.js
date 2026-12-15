// Copyright 2026 The Chromium Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

function __dismissBanners() {
  'use strict';

  // The following values will be injected by the caller.
  const ELEMENT_TYPE = INJECTED_TYPE;
  const ELEMENT_ROLE = INJECTED_ROLE;
  const ELEMENT_TEXT = INJECTED_TEXT;

  const findAndClick = (observer) => {
    const selector =
        ELEMENT_ROLE ? `${ELEMENT_TYPE}[role="${ELEMENT_ROLE}"]` : ELEMENT_TYPE;
    const links = Array.from(document.querySelectorAll(selector));
    const link = links.find(el => el.textContent.trim() === ELEMENT_TEXT);

    if (!link) {
      return false;
    }

    link.click();
    if (observer) {
      observer.disconnect();
    }
    return true;
  };

  if (!findAndClick(null)) {
    const observer =
        new MutationObserver((mutations, obs) => { findAndClick(obs); });
    observer.observe(document.documentElement,
                     {childList : true, subtree : true});
  }
}

if (typeof self === 'object' && self) {
  if (self.__DISMISS_BANNERS_INJECTED) {
    // Script already injected.
  } else {
    self.__DISMISS_BANNERS_INJECTED = true;
    // Wait until window load so clicking consent buttons that trigger a reload
    // does not abort in-flight page subresources.
    if (document.readyState === 'complete') {
      __dismissBanners();
    } else {
      self.addEventListener('load', __dismissBanners, {once: true});
    }
  }
} else {
  // Environment lacks 'self' global (e.g. Node.js); skipping overrides.
}
