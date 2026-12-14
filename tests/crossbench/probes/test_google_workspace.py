# Copyright 2026 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import datetime as dt
from unittest import mock

from crossbench.cli.config.secrets import (
  GoogleServiceAccount,
  GoogleWorkspaceSecrets,
)
from crossbench.probes.google_workspace import GoogleWorkspaceProbe
from tests import test_helper
from tests.crossbench.base import CrossbenchFakeFsTestCase


class GoogleWorkspaceProbeTestCase(CrossbenchFakeFsTestCase):
  def test_parse_default(self):
    probe = GoogleWorkspaceProbe.config_parser().parse({})
    self.assertIsInstance(probe, GoogleWorkspaceProbe)
    self.assertEqual(probe.name, "google_workspace")

  @mock.patch("crossbench.probes.google_workspace.build")
  def test_copy_and_redirect(self, mock_build):
    mock_files = mock.MagicMock()
    mock_drive = mock.MagicMock()
    mock_drive.files.return_value = mock_files
    mock_build.return_value = mock_drive

    mock_copy = mock.MagicMock()
    mock_copy.execute.return_value = {
      "id": "new_file_id",
      "webViewLink": "https://docs.google.com/document/d/new_file_id/edit",
    }
    mock_files.copy.return_value = mock_copy

    probe = GoogleWorkspaceProbe.config_parser().parse({})

    mock_creds = mock.MagicMock()
    mock_sa = mock.MagicMock(spec=GoogleServiceAccount)
    mock_sa.create_credentials.return_value = mock_creds

    run = mock.MagicMock()
    run.secrets.google_workspace = GoogleWorkspaceSecrets(
      service_account=mock_sa,
      shared_drive_id="test_drive_id",
    )

    context = probe.create_context(run)
    context.invoke(
      info_stack=("step",),
      timeout=dt.timedelta(seconds=1),
      action="copy_and_redirect",
      template_id="magic_template",
    )

    mock_sa.create_credentials.assert_called_once_with(
      scopes=["https://www.googleapis.com/auth/drive"]
    )
    mock_build.assert_called_once_with("drive", "v3", credentials=mock_creds)
    mock_files.copy.assert_called_once_with(
      fileId="magic_template",
      body={
        "name": "Crossbench-Test-Copy-magic_template",
        "parents": ["test_drive_id"],
        "appProperties": {
          "crossbench_test": "true",
          "template_id": "magic_template",
          "ttl": mock.ANY,
        },
      },
      supportsAllDrives=True,
      fields="id, webViewLink",
    )

    # Assert browser interaction
    # type: ignore[attr-defined]
    context.browser.show_url.assert_called_once_with(
      "https://docs.google.com/document/d/new_file_id/edit"
    )


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
