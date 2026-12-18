"""Shared constants for the 2ndoor My2N cloud client."""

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

# Current credential-store identifiers.
VAULT_SERVICE = "2ndoor"
VAULT_ACCOUNT = "credentials"
VAULT_LABEL = "2ndoor credentials"
WINDOWS_TARGET = "2ndoor:credentials"
KEYCTL_DESC = "2ndoor:credentials"
LIBSECRET_SCHEMA = "com.ndoor.credentials"

# Identifiers used before the project was renamed to 2ndoor. Backends read and
# delete these too so existing installs keep working without re-entering secrets.
LEGACY_VAULT_SERVICE = "my2n-door"
LEGACY_WINDOWS_TARGET = "my2n-door:credentials"
LEGACY_KEYCTL_DESC = "my2n-door:credentials"
LEGACY_LIBSECRET_SCHEMA = "com.my2n-door.credentials"

COMMANDS = ("open", "list", "setup", "forget")
CREDENTIAL_FILE_NAME = "credentials.json"
