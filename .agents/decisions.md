# Design decisions and findings

This file records decisions made while reverse-engineering the My2N Android app
(version 5.3.1, versionCode 22236) and while turning the result into a release
project. Keep it updated when behavior or architecture changes.

## D1. Use the legacy mobile auth endpoint

`POST middleware/api/mobile/v1/auth` with compact JSON
`{"username": email, "password": password}` in that field order, UTF-8, media
type `application/json; charset=UTF-8`, and no Authorization header. The
response field is `accessToken`.

The app also contains an Ory/OAuth2 flow (`self-service/login`,
`self-service/login/api`, `oauth2/token`, `sessions/whoami`) and a
`users/lookup` endpoint. Those were inspected and not adopted: the legacy mobile
endpoint is the one used by the app's password login path, accepts the request
shape, and returns the token needed for the mobile device list. A non-existent
email on `users/lookup` returned 404; no Ory flow is needed for this CLI.

## D2. Token header selection

For regular tokens, send lowercase `x-api-key: <token>`. If the token starts
with `ory_`, send `Authorization: Bearer <token>`. Both the mobile device list
and mvsdk endpoints use the same rule in the app (`yc8.c` / token wrapper).

## D3. Mobile devices vs. door access devices

The API exposes two different device identities and they must not be confused:

1. `GET middleware/api/mobile/v1/users/current/devices?limit=1000&offset=0`
   returns account mobile/video devices. Each entry has `id`, `name`, `type`,
   `services`, `site`; `services.CREDENTIALS` contains `{id, password}`. Those
   credentials are the Basic-auth credentials for the mvsdk endpoints.
2. `GET middleware/api/mvsdk/v1/phonebook-with-device-list` (Basic auth from
   the above credentials) returns access devices (doors/intercoms) with their
   own `deviceId`, `name`, `switches` (`index`, `name`, optional `dtmfCode`),
   `features`, `deviceType`, and `deviceGroup`. `UNLOCK_OVER_API` in `features`
   marks API-openable doors.

The app's open-door handler passes the access-device `deviceId` from the
phonebook, not the mobile API device `id`.

**Important pitfall:** Sending the mobile API device ID to `open-door` produces
`HTTP 500` with a gateway wrapper `{"code":"ER05","message":"{\"detail\":null,
\"errorCode\":null,\"message\":null,\"uuid\":\"...\"}"}`. Sending the phonebook
access-device ID with a valid switch index returns `HTTP 204`. This was the root
cause of the original open-door failure; the CLI now resolves the phonebook
before opening and uses its `deviceId`.

## D4. Switch selection

Switch indexes come from the access device's `switches` array in the phonebook
(commonly `1`, `2`, etc.). The CLI:

- validates `--switch` against the advertised indexes when metadata exists;
- uses stored `switch` from credentials when present;
- otherwise uses `1` if offered, or the lowest advertised index;
- rejects unknown indexes with a message listing available switches.

## D5. Exact wire format

The app uses OkHttp 4.12.0 over HTTP/1.1/2. The stdlib transport emulates its
HTTP/1.1 wire layout closely enough that the real endpoint accepts requests:

- Retrofit `@Header` values come first (`Authorization` or `x-api-key`).
- OkHttp `BridgeInterceptor` then appends `Content-Type:
  application/json; charset=UTF-8` and `Content-Length` for bodies (because
  `Request.Builder.header()` removes and re-appends).
- Then `Host`, `Connection: Keep-Alive`, `Accept-Encoding: gzip`,
  `User-Agent: okhttp/4.12.0`.
- The app's `el4.a` builder adds a network interceptor that appends a fresh W3C
  `traceparent: 00-<32 hex>-<16 hex>-01`; the CLI does the same.
- No `Accept` header is added.
- Basic auth is `Basic base64(ISO-8859-1(credId + ":" + credPassword))`.
- gzip responses are decoded; redirect handling follows OkHttp semantics
  (301/302/303 switch non-GET/HEAD to GET and strip body headers; Authorization
  is dropped if the origin changes; 307/308 preserve the method and body).

Header order and `traceparent` were not the cause of the original 500; they
were aligned anyway to satisfy the "mimic the app's request" requirement.

## D6. Base URL normalization

Mirror the app's `it9.a` normalizer with case-sensitive prefix checks:

- if not starting with `https://`: replace a leading `http://` with `https://`,
  otherwise prepend `https://`;
- append `/` if missing;
- remove `middleware/api/hipmo/` and `middleware/api/hipmc/v1/`.

Default base URL: `https://my2n.com/`. Override with `--base-url` or stored
`base_url`.

## D7. Error mapping

- Login: 401 -> invalid email or password; 403 -> account rejected.
- Device list: 401/403 -> token rejected; other non-2xx -> HTTP status + detail.
- Phonebook: 401 -> device credentials rejected; other non-2xx -> status +
  detail.
- Open-door: any 2xx = success; 403 `errorCode` `IV78` = not authorized; 403
  `IV79` = switch not supported; 401 = device credentials rejected; 500/503 =
  temporary unavailability; 504 = timeout.
- The gateway may wrap an upstream error as `{"code":"ER05","message":"<json>"}`.
  `error_detail()` unwraps nested JSON `message` strings so users see `ER05`
  rather than escaped JSON. `extract_error_code()` also checks nested messages.
- Client/network errors are mapped to readable `ApiError` messages. Passwords
  and tokens are never included in errors.

## D8. Credential storage and vault chain

- Windows: `WindowsCredentialVault` uses `ctypes` calls to `advapi32`
  (`CredWriteW`/`CredReadW`/`CredDeleteW`) with generic target
  `tndoor:credentials`, `CRED_PERSIST_LOCAL_MACHINE`. No admin rights.
- Linux: `LibsecretVault` first tries PyGObject's `Secret` only when a default
  collection exists and is unlocked; if GI bindings are unavailable it uses
  `secret-tool` when installed (with timeouts, because a missing collection can
  leave `secret-tool` waiting on a prompt). Then `KeyctlVault` uses
  `keyctl` user keyring `@u` with description `tndoor:credentials`.
- `keyctl` is cleared on reboot. `setup --store auto` requires a persistent
  backend and falls back to a mode-`0600` credentials file; explicit
  `--store vault` may use keyctl with a reboot warning.
- File format: JSON (`email`, `password`, optional `device`, `switch`,
  `base_url`) or `email=`/`password=` lines. Default paths:
  `%APPDATA%\tndoor\credentials.json` and
  `${XDG_CONFIG_HOME:-~/.config}/tndoor/credentials.json`. POSIX files are
  atomic-written with mode `0600`; group/other-readable files warn.
- `auto` credential reading order: OS vault -> file -> interactive prompt if
  stdin is a TTY; otherwise a clear error.
- The `tndoor` identifiers are current (`tndoor` service, `tndoor:credentials`
  Windows/keyctl id, `com.tndoor.credentials` libsecret schema, `tndoor` config
  directory). All vault backends also read and delete the legacy identifiers
  from both earlier names: `2ndoor` (`2ndoor:credentials`,
  `com.ndoor.credentials`) and `my2n-door` (`my2n-door:credentials`,
  `com.my2n-door.credentials`). Default file reads fall back to the old
  `2ndoor` and `my2n-door` config directories. New writes use `tndoor`
  identifiers; `forget` removes new and legacy entries/files.
- `keyring` package is intentionally not a dependency.

## D9. CLI design

- `open` is the default command (`tndoor` == `tndoor open`).
- Commands: `open`, `list`, `setup`, `forget`.
- Stored `device` now holds the access-device ID from the phonebook. Older
  credential stores that still hold the mobile API device ID remain supported:
  `resolve_target()` accepts a unique `mobile_id` match as a legacy fallback.
- `setup` verifies login and resolves the default door unless `--no-verify` is
  used. `forget` removes from every accessible vault backend and the default
  file(s) (or a custom `--file`).

## D10. Release packaging and refactor

- Project title: `TNDoor`; slug/distribution/command: `tndoor`; version `0.3.0`
  after the latest rename.
- Replaced the single root script and shell/`.cmd` launchers with a pure
  Python package `tndoor/` and `pyproject.toml`. Distribution, console script,
  and import package are all `tndoor`; the repository folder was also renamed
  to `tndoor`.
- Runtime target: Python >= 3.10, standard library only.
- Console script: `tndoor = "tndoor.cli:main"`. Also runnable as
  `python -m tndoor`.
- Added `README.md` with reposcrape metadata, `LICENSE` (MIT, attributed to
  "TNDoor contributors"), `tests/` using stdlib `unittest`, CI workflow, and
  this `.agents/` context folder.
- Tests use fake transports and temporary files; they never touch real
  credential vault entries or the network.
- Split modules by responsibility: `transport.py` (wire/HTTP), `api.py`
  (endpoints/parsing), `credentials.py` (sources/files/vault helpers),
  `vaults.py` (platform backends), `targets.py` (door resolution/selection),
  `cli.py` (commands/argparse), `models.py`, `util.py`, `constants.py`,
  `errors.py`.

## D11. Historical: rename from my2n-door to 2ndoor (superseded by D12)

- This intermediate rename used `2ndoor` as the user-facing name, `ndoor/` as
  the import package (because Python module identifiers cannot start with a
  digit), and version `0.2.0`. It was superseded by the TNDoor rename.
- Its credential identifiers (`2ndoor`, `2ndoor:credentials`,
  `com.ndoor.credentials`, `2ndoor` config directory) are retained only as
  legacy read/delete fallbacks.

## D12. Rename to TNDoor (slug: tndoor, pronounced "tandoor")

- Project title is `TNDoor`; slug, distribution name, console script, import
  package, repository folder, default config directory, and documentation
  command are `tndoor`.
- Renamed the Python package directory from `ndoor/` to `tndoor/` and updated
  all imports, tests, docs, and absolute references. Unlike `2ndoor`, `tndoor`
  is a valid Python identifier, so `python -m tndoor` and
  `from tndoor...` work directly.
- Bumped the version to `0.3.0`.
- New credential stores use `tndoor` identifiers. Legacy `2ndoor` and
  `my2n-door` entries remain readable and deletable; no automatic migration is
  performed. Running `setup` again writes the new identifier, while
  `list`/`open` continue to read the legacy entry.
- The API host `my2n.com`, My2N product names, and endpoint paths are unchanged
  because they belong to the external service, not the project name.

## D13. Explored but not needed

- `middleware/api/mvsdk/v1/device` and `/sip-proxy` work with Basic auth but
  are not needed for opening a door.
- `middleware/api/mvsdk/v1/call-log` is for call audit submissions, not unlock.
- `MOBILE_VIDEO.status: NOT_REGISTERED` in the mobile device list is normal when
  the mobile app's SIP account is not registered; it was not the cause of the
  unlock failure.
- The app negotiates HTTP/2 via OkHttp; stdlib HTTP/1.1 succeeds against the
  same endpoints, so HTTP/2 is not required.
- Switch `0`, `1`, and `2` all returned 500 while the mobile API device ID was
  used; once the phonebook access-device ID was used, switch `1` returned 204.

## D14. Quality baseline and lint/type cleanup

- A dedicated Python quality pass cleaned up lint and type diagnostics without
  adding runtime dependencies:
  - vault backend labels are read-only properties, so the dynamic libsecret
    label is compatible with the base backend class;
  - imports use `collections.abc`; subprocess calls whose return codes are
    inspected pass `check=False`; exception handling catches expected
    backend/transport/OS errors instead of broad `Exception`;
  - setup and transport logic are split into smaller helpers, and target
    resolution accepts a narrow `TargetApi` protocol so tests can use
    structural doubles;
  - tests narrow platform-specific vault fields before access and omit unused
    parameter names.
- The baseline lives in `pyproject.toml`: Ruff with `target-version = "py310"`,
  `line-length = 120`, and rules `E4, E7, E9, F, I, UP, B, SIM`; mypy with
  `python_version = "3.10"` over `tndoor` and `tests`. Ruff and mypy are
  dev-only optional dependencies; runtime dependencies remain empty.
- CI runs the unittest suite plus Ruff check, Ruff format check, and mypy
  across the supported OS/Python matrix.
- Follow-ups (not required for the current release):
  - Distinguish a missing vault key from an inaccessible keyring/tool error so
    read/delete do not report "not found" when a backend failed.
  - Audit credential-file permission handling and vault subprocess behavior on
    each platform, preserving atomic replacement and avoiding secrets in output.
  - Keep protocol-sensitive HTTP behavior anchored to focused transport tests;
    cleanup must not change headers, redirects, Basic-auth encoding, or the
    distinction between mobile-device and access-device IDs.

## Open / deferred decisions

- Android widget: not started. A future implementation could invoke the CLI or
  reuse `My2nApi`, but no design is committed. Decide whether to build a native
  widget, a shortcut/Tasker integration, or both before coding.
- Persistent Linux keyring: the CLI supports Secret Service and file fallback,
  but does not create a keyring collection or install `secret-tool`.
- Real-device integration tests are intentionally excluded from the repository
  to avoid storing credentials or account/device metadata.
