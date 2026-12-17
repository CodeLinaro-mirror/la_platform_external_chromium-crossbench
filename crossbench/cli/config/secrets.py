# Copyright 2024 The Chromium Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import abc
import argparse
import base64
import dataclasses
import secrets
import warnings
from typing import TYPE_CHECKING, ClassVar, Final, Self, cast, override

import google.api_core.exceptions as gcloud_exceptions
import google.auth
from google.auth import exceptions as google_auth_exceptions
from google.auth import impersonated_credentials
from google.oauth2 import service_account
from googleapiclient import errors as googleapiclient_errors
from googleapiclient.discovery import build

from crossbench import plt
from crossbench.config import ConfigObject, ConfigParser
from crossbench.parse import NumberParser, ObjectParser, PathParser

if TYPE_CHECKING:
  from collections.abc import Sequence
  from urllib import parse as urlparse

  from google.auth import credentials as google_auth_credentials

  from crossbench import path as pth
  from crossbench.types import JsonDict


_CLOUD_PLATFORM_SCOPE: Final[str] = (
  "https://www.googleapis.com/auth/cloud-platform"
)


def _fetch_gcp_secret(url: urlparse.ParseResult) -> str:
  parts = [p for p in url.path.strip("/").split("/") if p]
  if len(parts) not in (1, 2):
    raise argparse.ArgumentTypeError(
      "Expected gcp-secret://<project>/<secret>[/<version>], "
      f"got: {url.geturl()}"
    )
  secret_name = parts[0]
  version = parts[1] if len(parts) == 2 else "latest"
  resource_name = (
    f"projects/{url.netloc}/secrets/{secret_name}/versions/{version}"
  )
  with warnings.catch_warnings():
    warnings.filterwarnings("ignore", module=r"google\.auth\._default")
    service = build("secretmanager", "v1")
  response = (
    service.projects().secrets().versions().access(name=resource_name).execute()
  )
  return base64.b64decode(response["payload"]["data"]).decode("utf-8")


class SecretsMergeError(ValueError):
  def __init__(self, name: str, primary: Secret, fallback: Secret) -> None:
    super().__init__(f"Conflicting {name} secrets: {primary} vs {fallback}")
    self.name: Final[str] = name
    self.primary: Final[Secret] = primary
    self.fallback: Final[Secret] = fallback


@dataclasses.dataclass(frozen=True)
class Secrets(ConfigObject):
  """A set of predefined secrets for common logins."""

  VALID_SCHEMES: ClassVar[tuple[str, ...]] = ("gcp-secret", "gs")

  google: UsernamePassword | None = None
  bond: GoogleServiceAccount | None = None
  google_workspace: GoogleWorkspaceSecrets | None = None
  ai: AiSecrets | None = None

  @classmethod
  @override
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument("google", type=GoogleUsernamePassword)
    parser.add_argument("bond", type=GoogleServiceAccount)
    parser.add_argument("google_workspace", type=GoogleWorkspaceSecrets)
    parser.add_argument(
      "ai",
      aliases=("gemini", "llm"),
      type=AiSecrets,
      help="API key configuration for AI/LLM services.",
    )
    return parser

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    raise NotImplementedError("Cannot create secrets from string")

  @classmethod
  @override
  def parse_url(cls, url: urlparse.ParseResult, **kwargs) -> Self:
    try:
      if url.scheme == "gcp-secret":
        raw_text = _fetch_gcp_secret(url)
      elif url.scheme == "gs":
        raw_text = plt.PLATFORM.get_gcs_blob(url.geturl()).download_as_text(
          encoding="utf-8"
        )
      else:
        raise argparse.ArgumentTypeError(
          f"Unsupported secrets URL scheme: {url.geturl()}"
        )
    except (
      gcloud_exceptions.GoogleAPICallError,
      google_auth_exceptions.GoogleAuthError,
      googleapiclient_errors.HttpError,
      OSError,
    ) as e:
      raise argparse.ArgumentTypeError(
        f"Failed to fetch secrets from {url.geturl()}: {e}"
      ) from e
    return cls.parse(raw_text, **kwargs)

  def merge(self, fallback: Secrets, strict: bool = False) -> Self:
    return type(self)(
      self._merge_secret("Google", self.google, fallback.google, strict),
      self._merge_secret("Bond", self.bond, fallback.bond, strict),
      self._merge_secret(
        "Google Workspace",
        self.google_workspace,
        fallback.google_workspace,
        strict,
      ),
      self._merge_secret("AI", self.ai, fallback.ai, strict),
    )

  def _merge_secret[SecretT: Secret](
    self,
    name: str,
    primary: SecretT | None,
    fallback: SecretT | None,
    strict: bool,
  ) -> SecretT | None:
    if strict and primary and fallback and primary != fallback:
      raise SecretsMergeError(name, primary, fallback)
    return primary or fallback


class Secret(ConfigObject):
  """A single username / password combination."""

  @property
  def is_interactive(self) -> bool:
    return False


@dataclasses.dataclass(frozen=True)
class AiSecrets(Secret):
  """API key secret for AI/LLM providers (e.g. Gemini)."""

  api_key: str

  @override
  def validate(self) -> None:
    super().validate()
    ObjectParser.non_empty_str(self.api_key, "api_key")

  @classmethod
  @override
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_default_argument(
      "api_key",
      aliases=("key", "token"),
      type=ObjectParser.non_empty_str,
      required=True,
      help="API key for authenticating with the AI model service.",
    )
    return parser

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    return cls.config_parser().parse_str(value)


@dataclasses.dataclass(frozen=True)
class GoogleWorkspaceSecrets(Secret):
  service_account: GoogleServiceAccount
  shared_drive_id: str

  @classmethod
  @override
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument(
      "service_account",
      aliases=("service_account_key", "service_account_email"),
      type=GoogleServiceAccount,
      required=True,
    )
    parser.add_argument(
      "shared_drive_id", type=ObjectParser.non_empty_str, required=True
    )
    return parser

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    raise NotImplementedError(
      "GoogleWorkspaceSecrets from string not supported"
    )


@dataclasses.dataclass(frozen=True)
class UsernamePassword(Secret):
  username: str
  password: str

  @classmethod
  @override
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument(
      "username",
      aliases=("user", "usr", "account", "account-name"),
      type=ObjectParser.non_empty_str,
      required=True,
    )
    parser.add_argument(
      "password",
      aliases=("pass", "pw", "account-password"),
      type=ObjectParser.any_str,
      required=True,
    )
    return parser

  @classmethod
  @override
  def parse_str(cls, value: str) -> UsernamePassword:
    if value == "interactive":
      return InteractiveUsernamePassword()
    # TODO: maybe support passwd style string format
    raise NotImplementedError("Cannot support")


@dataclasses.dataclass(frozen=True)
class InteractiveUsernamePassword(UsernamePassword):
  """Interactive secret that defers the input to the user so we can
  live test the login process."""

  username: str = dataclasses.field(default="", init=False)
  password: str = dataclasses.field(default="", init=False)

  @property
  @override
  def is_interactive(self) -> bool:
    return True


@dataclasses.dataclass(frozen=True)
class CycledUsernamePassword(UsernamePassword):
  @classmethod
  @override
  def config_parser(cls) -> ConfigParser[Self]:
    parser = super().config_parser()
    parser.add_argument(
      "use_range",
      aliases=("use-account-range", "enable-range"),
      type=ObjectParser.bool,
      default=False,
    )
    parser.add_argument(
      "start",
      aliases=("account-range-start", "range-start"),
      type=NumberParser.positive_zero_int,
      default=0,
    )
    parser.add_argument(
      "end",
      aliases=("account-range-end", "range-end"),
      type=NumberParser.positive_zero_int,
      default=0,
    )
    return parser

  @classmethod
  @override
  def create(
    cls,
    username: str,
    password: str,
    use_range: bool = False,
    start: int = 0,
    end: int = 0,
    **kwargs,
  ) -> Self:
    if use_range:
      if end <= start:
        raise ValueError(
          f"CycledUsernamePassword 'end' boundary ({end}) must be "
          f"strictly greater than 'start' ({start}) when 'use_range' "
          "is enabled."
        )

      account_selection = secrets.randbelow(end - start + 1) + start
      username = username % account_selection

    return cls(username=username, password=password, **kwargs)


@dataclasses.dataclass(frozen=True)
class GoogleUsernamePassword(CycledUsernamePassword):
  account_util_apk: str | pth.LocalPath | None = None

  @classmethod
  def parse_account_util_apk(cls, value: object) -> str | pth.LocalPath:
    try:
      return ObjectParser.gcs_url_str(value, "account_util_apk")
    except argparse.ArgumentTypeError:
      return PathParser.non_empty_file_path(value, "account_util_apk")

  @classmethod
  @override
  def config_parser(cls) -> ConfigParser[Self]:
    parser = super().config_parser()
    parser.add_argument(
      "account_util_apk",
      aliases=("account-util-apk",),
      type=cls.parse_account_util_apk,
      default=None,
      help=(
        "Optional gs:// URI or local path to GoogleAccountUtil.apk for "
        "provisioning the account at the Android OS level."
      ),
    )
    return parser


_DEFAULT_IMPERSONATION_LIFETIME_SECS: Final[int] = 3600
_MAX_IMPERSONATION_LIFETIME_SECS: Final[int] = 43200


class GoogleServiceAccount(Secret, abc.ABC):
  """Base class for Google Cloud service account credentials."""

  @abc.abstractmethod
  def create_credentials(
    self, scopes: Sequence[str]
  ) -> google_auth_credentials.Credentials:
    raise NotImplementedError

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    return cast(Self, ImpersonatedServiceAccount.parse_str(value))

  @classmethod
  @override
  def parse_dict(cls, config: dict[str, object], **kwargs) -> Self:
    if cls is GoogleServiceAccount:
      sa_type = config.get("type")
      if sa_type == ImpersonatedServiceAccount.TYPE or (
        sa_type is None
        and any(
          key in config
          for key in ("service_account_email", "email", "target_principal")
        )
      ):
        return cast(
          Self, ImpersonatedServiceAccount.parse_dict(config, **kwargs)
        )
      return cast(Self, ServiceAccount.parse_dict(config, **kwargs))
    return super().parse_dict(config, **kwargs)


@dataclasses.dataclass(frozen=True)
class ImpersonatedServiceAccount(GoogleServiceAccount):
  """Google Cloud service account authenticated via IAM impersonation using
  Application Default Credentials (no exported private key required)."""

  TYPE: ClassVar[str] = "impersonated_service_account"

  service_account_email: str
  lifetime: int = _DEFAULT_IMPERSONATION_LIFETIME_SECS
  type: str = TYPE

  @classmethod
  @override
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument(
      "type",
      type=ObjectParser.non_empty_str,
      choices=(cls.TYPE,),
      default=cls.TYPE,
    )
    parser.add_default_argument(
      "service_account_email",
      aliases=("email", "target_principal"),
      type=ObjectParser.email,
      required=True,
      help="Target Google Cloud service account email to impersonate.",
    )
    parser.add_argument(
      "lifetime",
      type=NumberParser.int_range(
        1, _MAX_IMPERSONATION_LIFETIME_SECS, "lifetime"
      ),
      default=_DEFAULT_IMPERSONATION_LIFETIME_SECS,
      help="Impersonated access token lifetime in seconds (max 43200).",
    )
    return parser

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    return cls.config_parser().parse_str(value)

  @override
  def create_credentials(
    self, scopes: Sequence[str]
  ) -> impersonated_credentials.Credentials:
    try:
      with warnings.catch_warnings():
        warnings.filterwarnings("ignore", module=r"google\.auth\._default")
        source_credentials, _ = google.auth.default(
          scopes=[_CLOUD_PLATFORM_SCOPE]
        )
    except google_auth_exceptions.DefaultCredentialsError as e:
      raise RuntimeError(
        "Failed to load Google Application Default Credentials to "
        f"impersonate {self.service_account_email}. "
        "Run 'gcloud auth application-default login' or set "
        "GOOGLE_APPLICATION_CREDENTIALS."
      ) from e
    return impersonated_credentials.Credentials(
      source_credentials=source_credentials,
      target_principal=self.service_account_email,
      target_scopes=list(scopes),
      lifetime=self.lifetime,
    )


@dataclasses.dataclass(frozen=True)
class ServiceAccount(GoogleServiceAccount):
  type: str
  project_id: str
  private_key_id: str
  private_key: str
  client_email: str
  client_id: str
  auth_uri: str
  token_uri: str
  auth_provider_x509_cert_url: str
  client_x509_cert_url: str
  universe_domain: str

  @classmethod
  @override
  def config_parser(cls) -> ConfigParser[Self]:
    parser = ConfigParser(cls)
    parser.add_argument("type", type=ObjectParser.non_empty_str, required=True)
    parser.add_argument(
      "project_id", type=ObjectParser.non_empty_str, required=True
    )
    parser.add_argument(
      "private_key_id", type=ObjectParser.non_empty_str, required=True
    )
    parser.add_argument(
      "private_key", type=ObjectParser.non_empty_str, required=True
    )
    parser.add_argument(
      "client_email", type=ObjectParser.non_empty_str, required=True
    )
    parser.add_argument(
      "client_id", type=ObjectParser.non_empty_str, required=True
    )
    parser.add_argument(
      "auth_uri", type=ObjectParser.non_empty_str, required=True
    )
    parser.add_argument(
      "token_uri", type=ObjectParser.non_empty_str, required=True
    )
    parser.add_argument(
      "auth_provider_x509_cert_url",
      type=ObjectParser.non_empty_str,
      required=True,
    )
    parser.add_argument(
      "client_x509_cert_url", type=ObjectParser.non_empty_str, required=True
    )
    parser.add_argument(
      "universe_domain", type=ObjectParser.non_empty_str, required=True
    )
    return parser

  @classmethod
  @override
  def parse_str(cls, value: str) -> Self:
    del value
    raise NotImplementedError("ServiceAccount from string not supported")

  @override
  def create_credentials(
    self, scopes: Sequence[str]
  ) -> service_account.Credentials:
    return service_account.Credentials.from_service_account_info(
      self.to_json(), scopes=scopes
    )

  def to_json(self) -> JsonDict:
    return {
      "type": self.type,
      "project_id": self.project_id,
      "private_key_id": self.private_key_id,
      "private_key": self.private_key,
      "client_email": self.client_email,
      "client_id": self.client_id,
      "auth_uri": self.auth_uri,
      "token_uri": self.token_uri,
      "auth_provider_x509_cert_url": self.auth_provider_x509_cert_url,
      "client_x509_cert_url": self.client_x509_cert_url,
      "universe_domain": self.universe_domain,
    }
