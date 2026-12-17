# Copyright 2024 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import base64
import dataclasses
import json
import re
import unittest
from unittest import mock

import google.api_core.exceptions as gcloud_exceptions
import hjson
from google.auth import exceptions as google_auth_exceptions

from crossbench.cli.config.secrets import (
  AiSecrets,
  CycledUsernamePassword,
  GoogleServiceAccount,
  GoogleUsernamePassword,
  GoogleWorkspaceSecrets,
  ImpersonatedServiceAccount,
  Secrets,
  SecretsMergeError,
  ServiceAccount,
  UsernamePassword,
)
from tests import test_helper
from tests.crossbench.cli.config.base import BaseConfigTestCase


class SecretsConfigTestCase(BaseConfigTestCase):
  def bond_config_dict(self):
    return {
      "bond": {
        "type": "service_account",
        "project_id": "my-project",
        "private_key_id": "0BADC0DE",
        "private_key": "-----BEGIN PRIVATE KEY-----\n...",
        "client_email": "name@example.com",
        "client_id": "7",
        "auth_uri": "https://example.com/oauth",
        "token_uri": "https://example.com/token",
        "auth_provider_x509_cert_url": "https://example.com/certs",
        "client_x509_cert_url": "https://example.com/x509/my-project.cert",
        "universe_domain": "example.com",
      },
    }

  def google_workspace_config_dict(self):
    return {
      "google_workspace": {
        "service_account_key": {
          "type": "service_account",
          "project_id": "my-project",
          "private_key_id": "0BADC0DE",
          "private_key": "-----BEGIN PRIVATE KEY-----\n...",
          "client_email": "name@example.com",
          "client_id": "7",
          "auth_uri": "https://example.com/oauth",
          "token_uri": "https://example.com/token",
          "auth_provider_x509_cert_url": "https://example.com/certs",
          "client_x509_cert_url": "https://example.com/x509/my-project.cert",
          "universe_domain": "example.com",
        },
        "shared_drive_id": "my-shared-drive-id",
      },
    }

  def test_parse_empty(self):
    secrets = Secrets.parse({})
    self.assertEqual(secrets.google, None)

  def test_parse_interactive(self):
    secrets = Secrets.parse({"google": "interactive"})
    self.assertIsNotNone(secrets.google)
    self.assertTrue(secrets.google.is_interactive)

  def test_parse_google(self):
    secrets = Secrets.parse(
      {
        "google": {
          "password": "pw",
          "account": "user@test.com",
        }
      }
    )
    self.assertEqual(
      secrets.google, GoogleUsernamePassword("user@test.com", "pw")
    )
    self.assertIsNotNone(secrets.google)
    self.assertFalse(secrets.google.is_interactive)
    secrets = Secrets.parse(
      {
        "google": {
          "user": "user@test.com",
          "password": "",
        }
      }
    )
    self.assertEqual(
      secrets.google, GoogleUsernamePassword("user@test.com", "")
    )

  def test_parse_bond(self):
    secrets = Secrets.parse(self.bond_config_dict())
    self.assertEqual(
      secrets.bond,
      ServiceAccount(
        type="service_account",
        project_id="my-project",
        private_key_id="0BADC0DE",
        private_key="-----BEGIN PRIVATE KEY-----\n...",
        client_email="name@example.com",
        client_id="7",
        auth_uri="https://example.com/oauth",
        token_uri="https://example.com/token",
        auth_provider_x509_cert_url="https://example.com/certs",
        client_x509_cert_url="https://example.com/x509/my-project.cert",
        universe_domain="example.com",
      ),
    )
    self.assertIsNotNone(secrets.bond)
    self.assertFalse(secrets.bond.is_interactive)

  def test_parse_google_workspace(self):
    secrets = Secrets.parse(self.google_workspace_config_dict())
    self.assertEqual(
      secrets.google_workspace,
      GoogleWorkspaceSecrets(
        service_account=ServiceAccount(
          type="service_account",
          project_id="my-project",
          private_key_id="0BADC0DE",
          private_key="-----BEGIN PRIVATE KEY-----\n...",
          client_email="name@example.com",
          client_id="7",
          auth_uri="https://example.com/oauth",
          token_uri="https://example.com/token",
          auth_provider_x509_cert_url="https://example.com/certs",
          client_x509_cert_url="https://example.com/x509/my-project.cert",
          universe_domain="example.com",
        ),
        shared_drive_id="my-shared-drive-id",
      ),
    )
    self.assertIsNotNone(secrets.google_workspace)
    self.assertFalse(secrets.google_workspace.is_interactive)

  def test_parse_bond_impersonated(self) -> None:
    email = "bond@my-project.iam.gserviceaccount.com"
    expected = ImpersonatedServiceAccount(service_account_email=email)

    for config in (
      {
        "bond": {
          "type": "impersonated_service_account",
          "service_account_email": email,
        }
      },
      {"bond": {"service_account_email": email}},
      {"bond": {"email": email}},
      {"bond": {"target_principal": email}},
      {"bond": email},
    ):
      with self.subTest(config=config):
        secrets = Secrets.parse(config)
        self.assertEqual(secrets.bond, expected)
        self.assertIsNotNone(secrets.bond)
        self.assertFalse(secrets.bond.is_interactive)

    custom_lifetime = Secrets.parse(
      {
        "bond": {
          "type": "impersonated_service_account",
          "service_account_email": email,
          "lifetime": 1800,
        }
      }
    )
    self.assertEqual(
      custom_lifetime.bond,
      ImpersonatedServiceAccount(service_account_email=email, lifetime=1800),
    )

  def test_parse_bond_from_file(self) -> None:
    email = "bond@my-project.iam.gserviceaccount.com"
    impersonated_file = self.out_dir / "bond_impersonated.json"
    self.fs.create_file(
      impersonated_file,
      contents=json.dumps(
        {
          "type": "impersonated_service_account",
          "service_account_email": email,
        }
      ),
    )
    secrets = Secrets.parse({"bond": str(impersonated_file)})
    self.assertEqual(
      secrets.bond, ImpersonatedServiceAccount(service_account_email=email)
    )

    missing_file = self.out_dir / "missing_bond.json"
    with self.assertRaises(argparse.ArgumentTypeError):
      Secrets.parse({"bond": str(missing_file)})

  def test_parse_google_workspace_impersonated(self) -> None:
    email = "workspace@my-project.iam.gserviceaccount.com"
    expected = GoogleWorkspaceSecrets(
      service_account=ImpersonatedServiceAccount(service_account_email=email),
      shared_drive_id="my-shared-drive-id",
    )

    for config in (
      {
        "google_workspace": {
          "service_account_email": email,
          "shared_drive_id": "my-shared-drive-id",
        }
      },
      {
        "google_workspace": {
          "service_account": {
            "type": "impersonated_service_account",
            "service_account_email": email,
          },
          "shared_drive_id": "my-shared-drive-id",
        }
      },
      {
        "google_workspace": {
          "service_account_key": {"service_account_email": email},
          "shared_drive_id": "my-shared-drive-id",
        }
      },
    ):
      with self.subTest(config=config):
        secrets = Secrets.parse(config)
        self.assertEqual(secrets.google_workspace, expected)
        self.assertIsNotNone(secrets.google_workspace)
        self.assertFalse(secrets.google_workspace.is_interactive)

  def test_merge_impersonated_and_key_bond_secrets(self) -> None:
    key_secrets = Secrets.parse(self.bond_config_dict())
    imp_secrets = Secrets.parse(
      {"bond": "bond@my-project.iam.gserviceaccount.com"}
    )
    self.assertEqual(imp_secrets.merge(fallback=key_secrets), imp_secrets)
    self.assertEqual(
      imp_secrets.merge(fallback=imp_secrets, strict=True), imp_secrets
    )
    with self.assertRaisesRegex(SecretsMergeError, "Conflicting Bond secrets"):
      imp_secrets.merge(fallback=key_secrets, strict=True)

  def test_equal_empty(self):
    secrets_1 = Secrets.parse({})
    secrets_2 = Secrets.parse({})
    self.assertEqual(secrets_1, secrets_1)
    self.assertEqual(secrets_1, secrets_2)
    self.assertEqual(secrets_2, secrets_1)

  def test_equal_single_item(self):
    secrets_empty = Secrets.parse({})
    secrets_1 = Secrets.parse(
      {
        "google": {
          "password": "pw",
          "account": "user@test.com",
        }
      }
    )
    secrets_2 = Secrets.parse(
      {
        "google": {
          "password": "pw",
          "account": "user@test.com",
        }
      }
    )
    self.assertEqual(secrets_1, secrets_1)
    self.assertEqual(secrets_1, secrets_2)
    self.assertEqual(secrets_2, secrets_1)
    self.assertNotEqual(secrets_1, secrets_empty)
    self.assertNotEqual(secrets_empty, secrets_1)
    self.assertNotEqual(secrets_2, secrets_empty)
    self.assertNotEqual(secrets_empty, secrets_2)

  def test_not_equal_single_item(self):
    secrets_1 = Secrets.parse(
      {
        "google": {
          "password": "pw",
          "account": "user@test.com",
        }
      }
    )
    secrets_2 = Secrets.parse(
      {
        "google": {
          "password": "PASSWORD",
          "account": "user@test.com",
        }
      }
    )
    self.assertNotEqual(secrets_1, secrets_2)

  def test_equal_bond_item(self):
    secrets_empty = Secrets.parse({})
    bond_config = self.bond_config_dict()
    secrets_1 = Secrets.parse(bond_config)
    secrets_2 = Secrets.parse(bond_config)
    self.assertEqual(secrets_1, secrets_1)
    self.assertEqual(secrets_1, secrets_2)
    self.assertEqual(secrets_2, secrets_1)
    self.assertNotEqual(secrets_1, secrets_empty)
    self.assertNotEqual(secrets_empty, secrets_1)
    self.assertNotEqual(secrets_2, secrets_empty)
    self.assertNotEqual(secrets_empty, secrets_2)

  def test_not_equal_bond_item(self):
    bond_config_1 = self.bond_config_dict()
    bond_config_2 = self.bond_config_dict()
    bond_config_2["bond"]["private_key_id"] = "1BADBEEF"
    secrets_1 = Secrets.parse(bond_config_1)
    secrets_2 = Secrets.parse(bond_config_2)
    self.assertNotEqual(secrets_1, secrets_2)

  def test_parse_inline_hjson(self):
    config_data = {"google": {"password": "pw", "account": "user@test.com"}}
    secrets_inline_hjson = Secrets.parse(hjson.dumps(config_data))
    secrets_inline_json = Secrets.parse(json.dumps(config_data))
    secrets_dict = Secrets.parse(config_data)
    self.assertEqual(secrets_inline_hjson, secrets_dict)
    self.assertEqual(secrets_inline_json, secrets_dict)

  def test_merge(self):
    secrets_1 = Secrets.parse(
      {
        "google": {
          "password": "pw",
          "account": "user1@test.com",
        }
      }
    )
    secrets_2 = Secrets.parse(
      {
        "google": {
          "password": "PASSWORD",
          "account": "user2@test.com",
        }
      }
    )
    merged = secrets_1.merge(fallback=secrets_2)
    self.assertEqual(secrets_1, merged)

  def test_merge_strict(self):
    secrets_1 = Secrets.parse(
      {
        "google": {
          "password": "pw",
          "account": "user1@test.com",
        }
      }
    )
    secrets_2 = Secrets.parse(
      {
        "google": {
          "password": "PASSWORD",
          "account": "user2@test.com",
        }
      }
    )
    merged = secrets_1.merge(fallback=secrets_1, strict=True)
    self.assertEqual(secrets_1, merged)

    with self.assertRaisesRegex(
      SecretsMergeError, "Conflicting Google secrets"
    ):
      secrets_1.merge(fallback=secrets_2, strict=True)

  def test_parse_ai_secrets(self) -> None:
    secrets = Secrets.parse({"ai": {"api_key": "test-api-key"}})
    self.assertEqual(secrets.ai, AiSecrets(api_key="test-api-key"))
    self.assertIsNotNone(secrets.ai)
    self.assertFalse(secrets.ai.is_interactive)

    for alias in ("gemini", "llm"):
      with self.subTest(alias=alias):
        aliased = Secrets.parse({alias: {"key": "aliased-key"}})
        self.assertEqual(aliased.ai, AiSecrets(api_key="aliased-key"))

    token_secrets = Secrets.parse({"ai": {"token": "token-key"}})
    self.assertEqual(token_secrets.ai, AiSecrets(api_key="token-key"))

    shorthand = Secrets.parse({"ai": "shorthand-api-key"})
    self.assertEqual(shorthand.ai, AiSecrets(api_key="shorthand-api-key"))

  def test_merge_ai_secrets(self) -> None:
    primary = Secrets.parse({"ai": "primary-key"})
    fallback = Secrets.parse({"ai": "fallback-key"})
    empty = Secrets.parse({})

    self.assertEqual(empty.merge(fallback=fallback), fallback)
    self.assertEqual(primary.merge(fallback=fallback), primary)
    self.assertEqual(primary.merge(fallback=primary, strict=True), primary)
    with self.assertRaisesRegex(SecretsMergeError, "Conflicting AI secrets"):
      primary.merge(fallback=fallback, strict=True)

  def test_cycled_account_default(self):
    cycled_account = CycledUsernamePassword.parse(
      {
        "username": "user@user.com",
        "password": "password",
      }
    )

    self.assertEqual(cycled_account.username, "user@user.com")
    self.assertEqual(cycled_account.password, "password")

  def test_cycled_account_explicit_no_cycle(self):
    cycled_account = CycledUsernamePassword.parse(
      {
        "username": "user@user.com",
        "password": "password",
        "use_range": False,
        "start": 0,
        "end": 10,
      }
    )

    self.assertEqual(cycled_account.username, "user@user.com")
    self.assertEqual(cycled_account.password, "password")

  def test_cycled_account_explicit_cycle(self):
    cycled_account = CycledUsernamePassword.parse(
      {
        "username": "user%d@user.com",
        "password": "password",
        "use_range": True,
        "start": 0,
        "end": 9,
      }
    )

    self.assertTrue(re.match(r"user\d@user.com", cycled_account.username))
    self.assertEqual(cycled_account.password, "password")

  def test_cycled_account_end_is_inclusive(self):
    seen = {
      CycledUsernamePassword.create(
        username="user%d@user.com",
        password="password",
        use_range=True,
        start=4,
        end=5,
      ).username
      for _ in range(100)
    }
    self.assertEqual(seen, {"user4@user.com", "user5@user.com"})

  def test_cycled_account_immutability_and_dataclass_fields(self):
    cycled_account = CycledUsernamePassword.parse(
      {
        "username": "user%d@user.com",
        "password": "secret_password",
        "use_range": True,
        "start": 10,
        "end": 20,
      }
    )

    self.assertEqual(cycled_account.password, "secret_password")
    self.assertTrue(re.match(r"user(1\d|20)@user.com", cycled_account.username))

    # Validate complete serialization and metadata preservation.
    serialized_dict = dataclasses.asdict(cycled_account)
    self.assertEqual(serialized_dict["password"], "secret_password")
    self.assertEqual(serialized_dict["username"], cycled_account.username)

    # Validate strict Immutability.
    with self.assertRaises(dataclasses.FrozenInstanceError):
      # Intentionally mutating frozen dataclass field to test immutability.
      # pyrefly: ignore[read-only]
      cycled_account.username = "mutated_username"
    with self.assertRaises(dataclasses.FrozenInstanceError):
      # Intentionally mutating frozen dataclass field to test immutability.
      # pyrefly: ignore[read-only]
      cycled_account.password = "mutated_password"

  def test_cycled_account_invalid_range_raises_value_error(self):
    with self.assertRaisesRegex(ValueError, "start"):
      CycledUsernamePassword.parse(
        {
          "username": "user%d@user.com",
          "password": "password",
          "use_range": True,
          "start": 10,
          "end": 10,
        }
      )

    with self.assertRaisesRegex(ValueError, "start"):
      CycledUsernamePassword.parse(
        {
          "username": "user%d@user.com",
          "password": "password",
          "use_range": True,
          "start": 15,
          "end": 10,
        }
      )

  def test_google_username_password_inherited_frozen_invariants(self):
    google_account = GoogleUsernamePassword.parse(
      {
        "username": "googler%d@google.com",
        "password": "secret_google_password",
        "use_range": True,
        "start": 100,
        "end": 200,
      }
    )

    self.assertTrue(
      re.match(r"googler(1\d{2}|200)@google.com", google_account.username)
    )
    self.assertEqual(google_account.password, "secret_google_password")

    # Immutability validation on the inherited subclass
    with self.assertRaises(dataclasses.FrozenInstanceError):
      # Intentionally mutating frozen dataclass field to test immutability.
      # pyrefly: ignore[read-only]
      google_account.username = "new_username"

    # Serialization completeness on the GoogleUsernamePassword dataclass
    serialized = dataclasses.asdict(google_account)
    self.assertEqual(serialized["password"], "secret_google_password")
    self.assertEqual(serialized["username"], google_account.username)
    self.assertIsNone(serialized["account_util_apk"])

  def test_google_username_password_account_util_apk(self) -> None:
    gcs_uri = "gs://test-bucket/GoogleAccountUtil.apk"
    google_gcs = GoogleUsernamePassword.parse(
      {
        "username": "user@test.com",
        "password": "pw",
        "account_util_apk": gcs_uri,
      }
    )
    self.assertEqual(google_gcs.account_util_apk, gcs_uri)

    local_apk = self.out_dir / "GoogleAccountUtil.apk"
    self.fs.create_file(local_apk, st_size=100)
    google_local = GoogleUsernamePassword.parse(
      {
        "username": "user@test.com",
        "password": "pw",
        "account_util_apk": str(local_apk),
      }
    )
    self.assertEqual(google_local.account_util_apk, local_apk)

    google_cycled = GoogleUsernamePassword.parse(
      {
        "username": "user%d@test.com",
        "password": "pw",
        "use_range": True,
        "start": 4,
        "end": 5,
        "account_util_apk": gcs_uri,
      }
    )
    self.assertIn(google_cycled.username, ("user4@test.com", "user5@test.com"))
    self.assertEqual(google_cycled.account_util_apk, gcs_uri)

    with self.assertRaises(argparse.ArgumentTypeError):
      GoogleUsernamePassword.parse(
        {
          "username": "user@test.com",
          "password": "pw",
          "account_util_apk": "https://example.com/GoogleAccountUtil.apk",
        }
      )
    with self.assertRaises(argparse.ArgumentTypeError):
      GoogleUsernamePassword.parse(
        {
          "username": "user@test.com",
          "password": "pw",
          "account_util_apk": str(self.out_dir / "missing.apk"),
        }
      )

  def test_cycled_account_create_classmethod_factory(self):
    """Explicitly validates the create() factory for CycledUsernamePassword.

    Ensures programmatic access directly processes, validates, and interpolates
    arguments before construction without post-init runtime mutation, and
    enforces dataclass immutability.
    """
    # 1. Non-Cycling Creation
    account_no_cycle = CycledUsernamePassword.create(
      username="user@user.com",
      password="secret_password",
      use_range=False,
    )
    self.assertEqual(account_no_cycle.username, "user@user.com")
    self.assertEqual(account_no_cycle.password, "secret_password")

    # 2. Unexpected keyword argument raises TypeError
    with self.assertRaises(TypeError):
      CycledUsernamePassword.create(
        username="user@user.com",
        password="secret_password",
        # Intentionally passing unknown kwarg to test TypeError.
        # pyrefly: ignore[unexpected-keyword]
        extra_unused_kwarg="ignored",
      )

    # 3. Cycle-Enabled Creation with Range Validation and Interpolation
    account_cycle = CycledUsernamePassword.create(
      username="user%d@user.com",
      password="secret_password",
      use_range=True,
      start=10,
      end=20,
    )
    self.assertTrue(re.match(r"user\d{2}@user.com", account_cycle.username))
    self.assertEqual(account_cycle.password, "secret_password")

    # 4. Round-Trip Dictionary Serialization Retention
    serialized_no_cycle = dataclasses.asdict(account_no_cycle)
    self.assertEqual(serialized_no_cycle["username"], "user@user.com")
    self.assertEqual(serialized_no_cycle["password"], "secret_password")

    serialized_cycle = dataclasses.asdict(account_cycle)
    self.assertEqual(serialized_cycle["username"], account_cycle.username)
    self.assertEqual(serialized_cycle["password"], "secret_password")

    # 5. Invalid Range within create() invocation raises ValueError
    with self.assertRaisesRegex(
      ValueError,
      "strictly greater than 'start'",
    ):
      CycledUsernamePassword.create(
        username="user%d@user.com",
        password="secret_password",
        use_range=True,
        start=5,
        end=5,
      )

    with self.assertRaises(dataclasses.FrozenInstanceError):
      # Intentionally mutating frozen dataclass field to test immutability.
      # pyrefly: ignore[read-only]
      account_cycle.username = "mutated_username"


class UsernamePasswordTestCase(unittest.TestCase):
  def test_parse_interactive(self):
    secret = UsernamePassword.parse("interactive")
    self.assertTrue(secret.is_interactive)

  def test_google(self):
    secret = GoogleUsernamePassword("user@test.com", "pw")
    self.assertFalse(secret.is_interactive)
    self.assertEqual(secret.username, "user@test.com")
    self.assertEqual(secret.password, "pw")

  def test_equality(self):
    secret_1 = GoogleUsernamePassword("user@test.com", "pw")
    self.assertEqual(secret_1, secret_1)

    secret_2 = GoogleUsernamePassword("user@test.com", "pw")
    self.assertEqual(secret_1, secret_2)

    secret_3 = GoogleUsernamePassword("other@test.com", "pw")
    self.assertNotEqual(secret_1, secret_3)


class ServiceAccountTestCase(unittest.TestCase):
  def test_equality(self):
    account_1 = ServiceAccount(
      type="service_account",
      project_id="my-project",
      private_key_id="0BADC0DE",
      private_key="-----BEGIN PRIVATE KEY-----\n...",
      client_email="name@example.com",
      client_id="7",
      auth_uri="https://example.com/oauth",
      token_uri="https://example.com/token",
      auth_provider_x509_cert_url="https://example.com/certs",
      client_x509_cert_url="https://example.com/x509/my-project.cert",
      universe_domain="example.com",
    )
    self.assertEqual(account_1, account_1)

    account_2 = ServiceAccount(
      type="service_account",
      project_id="my-project",
      private_key_id="0BADC0DE",
      private_key="-----BEGIN PRIVATE KEY-----\n...",
      client_email="name@example.com",
      client_id="7",
      auth_uri="https://example.com/oauth",
      token_uri="https://example.com/token",
      auth_provider_x509_cert_url="https://example.com/certs",
      client_x509_cert_url="https://example.com/x509/my-project.cert",
      universe_domain="example.com",
    )
    self.assertEqual(account_1, account_2)

    account_3 = ServiceAccount(
      type="service_account_other",
      project_id="my-project",
      private_key_id="0BADC0DE",
      private_key="-----BEGIN PRIVATE KEY-----\n...",
      client_email="name@example.com",
      client_id="7",
      auth_uri="https://example.com/oauth",
      token_uri="https://example.com/token",
      auth_provider_x509_cert_url="https://example.com/certs",
      client_x509_cert_url="https://example.com/x509/my-project.cert",
      universe_domain="example.com",
    )
    self.assertNotEqual(account_1, account_3)

  @mock.patch(
    "crossbench.cli.config.secrets.service_account.Credentials"
    ".from_service_account_info"
  )
  def test_create_credentials(self, mock_from_info: mock.MagicMock) -> None:
    account = ServiceAccount(
      type="service_account",
      project_id="my-project",
      private_key_id="0BADC0DE",
      private_key="-----BEGIN PRIVATE KEY-----\n...",
      client_email="name@example.com",
      client_id="7",
      auth_uri="https://example.com/oauth",
      token_uri="https://example.com/token",
      auth_provider_x509_cert_url="https://example.com/certs",
      client_x509_cert_url="https://example.com/x509/my-project.cert",
      universe_domain="example.com",
    )
    creds = account.create_credentials(
      scopes=["https://www.googleapis.com/auth/drive"]
    )
    self.assertIs(creds, mock_from_info.return_value)
    mock_from_info.assert_called_once_with(
      account.to_json(), scopes=["https://www.googleapis.com/auth/drive"]
    )


class ImpersonatedServiceAccountTestCase(unittest.TestCase):
  EMAIL = "bond@my-project.iam.gserviceaccount.com"

  def test_parse_invalid(self) -> None:
    with self.assertRaises(argparse.ArgumentTypeError):
      ImpersonatedServiceAccount.parse("not-an-email")

    with self.assertRaises(argparse.ArgumentTypeError):
      ImpersonatedServiceAccount.parse(
        {"type": "service_account", "service_account_email": self.EMAIL}
      )

    for bad_lifetime in (0, 43201):
      with self.subTest(bad_lifetime=bad_lifetime):
        with self.assertRaises(argparse.ArgumentTypeError):
          ImpersonatedServiceAccount.parse(
            {"service_account_email": self.EMAIL, "lifetime": bad_lifetime}
          )

  def test_equality_and_immutability(self) -> None:
    sa_1 = GoogleServiceAccount.parse(self.EMAIL)
    sa_2 = ImpersonatedServiceAccount(service_account_email=self.EMAIL)
    sa_3 = ImpersonatedServiceAccount(
      service_account_email="other@my-project.iam.gserviceaccount.com"
    )
    self.assertEqual(sa_1, sa_2)
    self.assertNotEqual(sa_1, sa_3)
    with self.assertRaises(dataclasses.FrozenInstanceError):
      # Intentionally mutating frozen dataclass field to test immutability.
      # pyrefly: ignore[read-only]
      sa_2.service_account_email = "mutated@example.com"

  @mock.patch(
    "crossbench.cli.config.secrets.impersonated_credentials.Credentials"
  )
  @mock.patch("crossbench.cli.config.secrets.google.auth.default")
  def test_create_credentials(
    self,
    mock_auth_default: mock.MagicMock,
    mock_imp_creds: mock.MagicMock,
  ) -> None:
    source_creds = mock.MagicMock()
    mock_auth_default.return_value = (source_creds, None)

    sa = ImpersonatedServiceAccount(
      service_account_email=self.EMAIL, lifetime=1800
    )
    creds = sa.create_credentials(
      scopes=["https://www.googleapis.com/auth/meetings"]
    )
    self.assertIs(creds, mock_imp_creds.return_value)
    mock_auth_default.assert_called_once_with(
      scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    mock_imp_creds.assert_called_once_with(
      source_credentials=source_creds,
      target_principal=self.EMAIL,
      target_scopes=["https://www.googleapis.com/auth/meetings"],
      lifetime=1800,
    )

  @mock.patch("crossbench.cli.config.secrets.google.auth.default")
  def test_create_credentials_missing_adc(
    self, mock_auth_default: mock.MagicMock
  ) -> None:
    mock_auth_default.side_effect = (
      google_auth_exceptions.DefaultCredentialsError("no adc")
    )
    sa = ImpersonatedServiceAccount(service_account_email=self.EMAIL)
    with self.assertRaisesRegex(
      RuntimeError, "gcloud auth application-default login"
    ):
      sa.create_credentials(scopes=["https://www.googleapis.com/auth/meetings"])


class AiSecretsTestCase(unittest.TestCase):
  def test_parse_variants(self) -> None:
    secret_str = AiSecrets.parse("my-secret-key")
    secret_dict = AiSecrets.parse({"api_key": "my-secret-key"})
    secret_hjson = AiSecrets.parse('{api_key: "my-secret-key"}')
    self.assertEqual(secret_str, AiSecrets(api_key="my-secret-key"))
    self.assertEqual(secret_str, secret_dict)
    self.assertEqual(secret_str, secret_hjson)

  def test_parse_empty_invalid(self) -> None:
    with self.assertRaises(argparse.ArgumentTypeError):
      AiSecrets.parse("")
    with self.assertRaises(argparse.ArgumentTypeError):
      AiSecrets.parse({"api_key": ""})
    with self.assertRaises(argparse.ArgumentTypeError):
      AiSecrets(api_key="")

  def test_immutability(self) -> None:
    secret = AiSecrets(api_key="immutable-key")
    with self.assertRaises(dataclasses.FrozenInstanceError):
      # Intentionally mutating frozen dataclass field to test immutability.
      # pyrefly: ignore[read-only]
      secret.api_key = "mutated-key"


class SecretsUrlTestCase(unittest.TestCase):
  @mock.patch("crossbench.cli.config.secrets.build")
  def test_parse_gcp_secret_default_latest(
    self, mock_build: mock.MagicMock
  ) -> None:
    payload = b'{\n  bond: "bond@my-project.iam.gserviceaccount.com"\n}\n'
    secrets_api = mock_build.return_value.projects.return_value.secrets
    mock_access = secrets_api.return_value.versions.return_value.access
    mock_access.return_value.execute.return_value = {
      "payload": {"data": base64.b64encode(payload).decode("ascii")}
    }

    parsed = Secrets.parse("gcp-secret://my-project/my-secret")

    self.assertEqual(
      parsed.bond,
      ImpersonatedServiceAccount(
        service_account_email="bond@my-project.iam.gserviceaccount.com"
      ),
    )
    mock_build.assert_called_once_with("secretmanager", "v1")
    mock_access.assert_called_once_with(
      name="projects/my-project/secrets/my-secret/versions/latest"
    )

  @mock.patch("crossbench.cli.config.secrets.build")
  def test_parse_gcp_secret_explicit_version(
    self, mock_build: mock.MagicMock
  ) -> None:
    secrets_api = mock_build.return_value.projects.return_value.secrets
    mock_access = secrets_api.return_value.versions.return_value.access
    mock_access.return_value.execute.return_value = {
      "payload": {"data": base64.b64encode(b'{"ai": "k"}').decode("ascii")}
    }

    parsed = Secrets.parse("gcp-secret://my-project/my-secret/3")

    self.assertEqual(parsed.ai, AiSecrets(api_key="k"))
    mock_access.assert_called_once_with(
      name="projects/my-project/secrets/my-secret/versions/3"
    )

  def test_parse_invalid_urls(self) -> None:
    for bad_url in (
      "gcp-secret://my-project",
      "gcp-secret://my-project/",
      "gcp-secret://my-project/my-secret/3/extra",
      "https://example.com/secrets.json",
    ):
      with self.subTest(bad_url=bad_url):
        with self.assertRaises(argparse.ArgumentTypeError):
          Secrets.parse(bad_url)

  @mock.patch("crossbench.cli.config.secrets.build")
  def test_parse_gcp_secret_fetch_error_raises(
    self, mock_build: mock.MagicMock
  ) -> None:
    mock_build.side_effect = google_auth_exceptions.DefaultCredentialsError(
      "no adc"
    )
    with self.assertRaisesRegex(
      argparse.ArgumentTypeError, "Failed to fetch secrets.*no adc"
    ):
      Secrets.parse("gcp-secret://my-project/my-secret")

  @mock.patch("crossbench.cli.config.secrets.plt.PLATFORM.get_gcs_blob")
  def test_parse_gcs_secret_success(
    self, mock_get_blob: mock.MagicMock
  ) -> None:
    blob = mock.MagicMock()
    blob.download_as_text.return_value = '{"ai": "gcs-api-key"}'
    mock_get_blob.return_value = blob

    parsed = Secrets.parse("gs://my-bucket/path/secrets.hjson")

    self.assertEqual(parsed.ai, AiSecrets(api_key="gcs-api-key"))
    mock_get_blob.assert_called_once_with("gs://my-bucket/path/secrets.hjson")
    blob.download_as_text.assert_called_once_with(encoding="utf-8")

  @mock.patch("crossbench.cli.config.secrets.plt.PLATFORM.get_gcs_blob")
  def test_parse_gcs_secret_fetch_error_raises(
    self, mock_get_blob: mock.MagicMock
  ) -> None:
    blob = mock.MagicMock()
    blob.download_as_text.side_effect = gcloud_exceptions.Forbidden("denied")
    mock_get_blob.return_value = blob

    with self.assertRaisesRegex(
      argparse.ArgumentTypeError, "Failed to fetch secrets.*denied"
    ):
      Secrets.parse("gs://my-bucket/secrets.hjson")


if __name__ == "__main__":
  test_helper.run_pytest(__file__)
