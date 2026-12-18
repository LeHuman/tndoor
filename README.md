<!-- TITLE: TNDoor -->
<!-- KEYWORDS: TNDoor, tandoor, My2N, 2N, intercom, door access, CLI, smart home -->
<!-- LANGUAGES: Python -->

# TNDoor

## Status

<!-- STATUS -->
**Beta**

## About

<!-- DESCRIPTION START -->
TNDoor (pronounced "tandoor") is a dependency-free Python command-line tool for opening a My2N-connected door through the My2N cloud API without placing a call. It lists the door devices and switches available to an account, stores credentials in an OS vault or a local file, and replays the same HTTP requests used by the My2N Android app for login, device discovery, phonebook lookup, and door opening.
<!-- DESCRIPTION END -->

### Why

<!-- WHY START -->
The My2N mobile app normally requires navigating a call or unlock flow to open a door. This project exposes the underlying cloud request as a small, scriptable CLI so a door can be opened directly from a terminal or integrated with other automation, while keeping credentials in the operating system's credential store where possible.
<!-- WHY END -->

## Features

- Lists My2N door access devices, their switches, and whether API opening is advertised.
- Opens a selected door switch through the My2N mobile-video SDK `open-door` endpoint.
- Uses the same request bodies, media type, Basic authentication encoding, header ordering, and gzip/redirect handling as the Android app.
- Loads credentials from an interactive prompt, a JSON or `key=value` file, or the OS credential vault.
- Supports Windows Credential Manager, Linux Secret Service (PyGObject or `secret-tool`), and the Linux kernel user keyring (`keyctl`).
- Standard library only at runtime; no third-party runtime dependencies.
- `forget` command removes stored credentials from the vault and/or credentials file.

## Requirements

- Python 3.10 or newer.
- A My2N account and a door/intercom that supports opening over the API (`UNLOCK_OVER_API`).
- Optional on Linux: PyGObject Secret bindings or the `secret-tool` command; `keyctl` for kernel keyring fallback.
- No administrator privileges are required for normal per-user use.

## Installation

Install the package to get the `tndoor` command:

```sh
python -m pip install .
```

On Linux distributions that mark the system Python as externally managed (PEP 668), install into a virtual environment instead:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

Or run directly from a checkout without installing:

```sh
python -m tndoor --help
```

## Usage

`open` is the default command, so `tndoor` with no subcommand opens the default door.

```sh
tndoor setup
tndoor list
tndoor
tndoor open --device <device-id> --switch 1
tndoor setup --store file
tndoor setup --store vault
tndoor --source prompt
tndoor --source file --file ~/tndoor.json
tndoor forget
```

Without installation, replace `tndoor` with `python -m tndoor`.

### Commands

- `open` — Log in, resolve the selected door device, and open the chosen switch. This is the default command.
- `list` — Log in and print the account's door devices, their switch indexes, and API availability.
- `setup` — Prompt for email and password, optionally verify the login and save a default door device and switch, then store credentials in the OS vault or credentials file.
- `forget` — Remove stored credentials from the OS vault and/or credentials file.

### Common options

- `--source auto|file|vault|keyring|prompt` — Where to read credentials. `auto` tries the OS vault, then the credentials file, then an interactive prompt. `keyring` is an alias for `vault`.
- `--file PATH` — Credentials file path.
- `--base-url URL` — Override the My2N API base URL (default `https://my2n.com/`).
- `--device ID|NAME|#` — Door device ID, name, or row number from `list`.
- `--switch N` — Door switch index (default: stored value, or `1` / lowest available).
- `--store auto|vault|file` — Storage location for `setup` (default `auto`).
- `--no-verify` — With `setup`, store credentials without logging in or resolving a default door.

## Configuration

### Credential storage

By default credentials are stored in the first persistent OS vault that is available; if none is usable, `setup` falls back to a restricted local file.

- Windows: Credential Manager generic credential named `tndoor:credentials`.
- Linux: Secret Service default keyring collection through PyGObject or `secret-tool`, then the kernel user keyring (`@u`) through `keyctl`.
- `setup --store auto` requires a persistent vault and falls back to the credentials file when only the reboot-ephemeral `keyctl` keyring is available.
- `setup --store vault` may use `keyctl` with a warning that the keyring is cleared on reboot.
- Entries created by earlier project names (`my2n-door` or `2ndoor`) are still read and removed for compatibility; new entries use the `tndoor` names above.

### Credentials file

Default paths:

- Windows: `%APPDATA%\tndoor\credentials.json`
- Linux: `${XDG_CONFIG_HOME:-~/.config}/tndoor/credentials.json`

JSON format:

```json
{
  "email": "user@example.com",
  "password": "account-password",
  "device": "123456",
  "switch": 1,
  "base_url": "https://my2n.com/"
}
```

`device`, `switch`, and `base_url` are optional. The `device` value is the access-device ID shown by `tndoor list`. Simple `email=` and `password=` lines are also accepted. On POSIX systems the file is written with mode `0600`, and the CLI warns if an existing file is accessible by group or others.

## Security

- This project uses an unofficial, undocumented My2N cloud API modeled on the My2N Android app (version 5.3.1). Endpoints, payloads, and behavior may change without notice.
- Only use this tool with doors and accounts you own or are authorized to open.
- The CLI does not print or log passwords or access tokens. Credentials are sent only to the configured My2N API endpoint (through the environment-configured proxy, if any).
- Prefer an OS credential vault over a plaintext file. Use `tndoor forget` to remove stored credentials.
- On Linux, the kernel keyring backend is cleared on reboot; use a persistent Secret Service collection or the `0600` file if credentials must survive a reboot.

## Development

Install the package with the development tools (Ruff and mypy), then run the
lint, format, type, and test checks:

```sh
python -m pip install ".[dev]"
ruff check .
ruff format --check .
mypy
python -m unittest discover -s tests -v
```

Ruff and mypy configuration live in `pyproject.toml`. The package lives in
`tndoor/`; tests live in `tests/`.

## License

This project is distributed under the MIT license. See [LICENSE](LICENSE).
