"""Shared constants for the My2N cloud client."""

from __future__ import annotations

DEFAULT_BASE_URL = "https://my2n.com/"
AUTH_PATH = "middleware/api/mobile/v1/auth"
DEVICES_PATH = "middleware/api/mobile/v1/users/current/devices"
PHONEBOOK_PATH = "middleware/api/mvsdk/v1/phonebook-with-device-list"
OPEN_DOOR_PATH = "middleware/api/mvsdk/v1/users/current/open-door"

DEFAULT_SWITCH = 1
HTTP_TIMEOUT = 25
MAX_REDIRECTS = 5
USER_AGENT = "okhttp/4.12.0"
JSON_MEDIA_TYPE = "application/json; charset=UTF-8"

VAULT_SERVICE = "my2n-door"
VAULT_ACCOUNT = "credentials"
VAULT_LABEL = "My2N door credentials"
WINDOWS_TARGET = "my2n-door:credentials"
KEYCTL_DESC = "my2n-door:credentials"

COMMANDS = ("open", "list", "setup", "forget")
CREDENTIAL_FILE_NAME = "credentials.json"
