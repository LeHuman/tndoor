"""Shared constants for the TNDoor My2N cloud client."""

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

# Current credential-store identifiers for TNDoor (slug: tndoor).
VAULT_SERVICE = "tndoor"
VAULT_ACCOUNT = "credentials"
VAULT_LABEL = "TNDoor credentials"
WINDOWS_TARGET = "tndoor:credentials"
KEYCTL_DESC = "tndoor:credentials"
LIBSECRET_SCHEMA = "com.tndoor.credentials"

# Identifiers used by earlier project names. Backends read and delete these too
# so existing installs keep working without re-entering secrets.
LEGACY_VAULT_SERVICES = ("2ndoor", "my2n-door")
LEGACY_WINDOWS_TARGETS = ("2ndoor:credentials", "my2n-door:credentials")
LEGACY_KEYCTL_DESCS = ("2ndoor:credentials", "my2n-door:credentials")
LEGACY_LIBSECRET_SCHEMAS = ("com.ndoor.credentials", "com.my2n-door.credentials")

COMMANDS = ("open", "list", "setup", "forget")
CREDENTIAL_FILE_NAME = "credentials.json"
