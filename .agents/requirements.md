# Requirements and constraints

## Objective

TNDoor (slug: `tndoor`, pronounced "tandoor") opens a My2N-connected door
instantly from a terminal or script by replaying the My2N Android app's cloud
open-door request, without going through a call flow. A future Android widget
may call the same CLI/API logic, but no widget is implemented in this repository
yet.

## Functional requirements

- Log in with the user's My2N email and password using the app's legacy mobile
  auth endpoint and request shape.
- List account devices and extract the `CREDENTIALS` service (`id`, `password`)
  used by the mobile-video SDK.
- Resolve door access devices and their switches through
  `middleware/api/mvsdk/v1/phonebook-with-device-list`.
- Open a chosen switch through
  `middleware/api/mvsdk/v1/users/current/open-door`, treating any 2xx response
  as success.
- Provide a CLI with `open` (default), `list`, `setup`, and `forget`.
- Support credential selection via `--source auto|file|vault|keyring|prompt`,
  `--file PATH`, and `--base-url URL`.
- Support selecting a door with `--device ID|NAME|#` and a switch with
  `--switch N`.
- Store a default door device and switch during `setup`; `forget` removes stored
  credentials from the vault and/or file.

## Credential requirements

- Credentials must come from user input, a local file, or an OS credential
  vault/keystore. The repository and tool must never contain hard-coded
  credentials or read secrets from source control.
- Interactive prompts must hide the password.
- Credential files support JSON (`email`, `password`, optional `device`,
  `switch`, `base_url`) or `key=value` lines. Default paths are
  `%APPDATA%\tndoor\credentials.json` on Windows and
  `${XDG_CONFIG_HOME:-~/.config}/tndoor/credentials.json` on Linux.
- POSIX credential files are written with mode `0600`; group/other-readable
  files produce a warning. Reads fall back to the pre-rename default
  directories (`2ndoor`, then `my2n-door`) when the new `tndoor` file is absent;
  `forget` removes all of them.
- Windows uses Credential Manager (`CredWriteW`/`CredReadW`/`CredDeleteW`,
  generic target `tndoor:credentials`) through `ctypes`, with no admin
  requirement.
- Linux tries Secret Service (PyGObject `Secret` only when a default collection
  exists and is unlocked; otherwise `secret-tool` when installed), then the
  kernel user keyring (`keyctl` description `tndoor:credentials`).
- `keyctl` is not reboot-persistent. `setup --store auto` requires a persistent
  vault and falls back to the file when only keyctl is available; explicit
  `--store vault` may use keyctl with a reboot warning.
- Backends also read and delete pre-rename vault identifiers (`2ndoor` and
  `my2n-door`) so existing installations keep working; new writes use `tndoor`
  identifiers.
- `keyring` is not a dependency and should not be added.

## HTTP/request requirements

- Mirror the app's request bodies, field order, media type, auth headers, and
  Basic-auth encoding.
- Mirror the relevant OkHttp HTTP/1.1 header layout: Retrofit `@Header` values
  first, then `Content-Type`/`Content-Length` for bodies, `Host`,
  `Connection: Keep-Alive`, `Accept-Encoding: gzip`, `User-Agent: okhttp/4.12.0`,
  and the app's `traceparent` network-interceptor header. Do not add `Accept`.
- Decode gzip responses and follow 301/302/303/307/308 redirects with the same
  semantics as OkHttp (303 switches to GET and drops body headers; Authorization
  is dropped when the origin changes).
- Honor environment-configured HTTPS proxies.
- Normalize base URLs exactly like the app's normalizer.

## CLI and error requirements

- Error messages must be concise and must never include passwords or tokens.
- Login failures: HTTP 401 = invalid email/password; HTTP 403 = account rejected.
- Open-door 403 with JSON `errorCode` `IV78` = not authorized; `IV79` = switch not
  supported; 401 = device credentials rejected; 500/503 = temporary
  unavailability; 504 = timeout; client/network errors get readable messages.
- Any 2xx open-door response counts as success.

## Platform and packaging requirements

- Runtime: Python 3.10+; Windows and Linux; Linux is the primary target.
- Standard library only at runtime; no compiled extensions, shell launchers, or
  platform `.cmd` wrappers in the release repository.
- Proper release project layout: `pyproject.toml`, root `README.md` with
  reposcrape metadata, `LICENSE`, tests, `.gitignore`, `.gitattributes`, CI, and
  the `.agents/` context folder.
- License: MIT (copyright held by project contributors to avoid embedding
  personal details).

## Privacy and repository hygiene

- Do not commit personal or setup-specific information: real email addresses,
  passwords, tokens, account names, site/company/apartment names, device names,
  device IDs, request UUIDs, machine hostnames, local filesystem paths, or APK
  binaries/decompiled app sources.
- Local reverse-engineering artifacts belong under `.work/`, which is ignored.
- Examples and tests must use dummy identifiers only.

## Non-goals / not implemented

- Native Android widget or companion app.
- Alternative Ory/OAuth2 login flow.
- Call/DTMF fallback or SIP registration.
- Admin or apartment-management APIs.
- A permanent Linux keyring daemon/setup script.
