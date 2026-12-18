# Agent guide for my2n-door

This directory is the entry point for future agents working on `my2n-door`.
Read this file first, then the topic files listed below.

## Project summary

`my2n-door` is a pure-Python, standard-library-only CLI that opens a
My2N-connected door through the My2N cloud API. It replays the relevant HTTP
requests of the My2N Android app (version 5.3.1) instead of placing a call.

The repository is a Python package with a `pyproject.toml`, a console script
`my2n-door`, and tests under `tests/`. The previous single-file script and
platform launcher shims were intentionally removed during the release cleanup.

## Files in this directory

- `requirements.md` — goals, constraints, supported platforms, and privacy rules.
- `decisions.md` — design decisions, root-cause findings, and rejected/explored paths.
- `protocol.md` — sanitized notes on the unofficial My2N cloud endpoints and wire format.
- `release-checklist.md` — checks to run before tagging or publishing a release.

## Repository map

```text
my2n_door/
├── __init__.py        package metadata and version
├── __main__.py        ``python -m my2n_door`` entry point
├── api.py             My2N API client and response parsing
├── cli.py             argparse commands: open, list, setup, forget
├── constants.py       endpoints, headers, vault identifiers, defaults
├── credentials.py     credential parsing, file storage, source resolution
├── errors.py          user-facing exception hierarchy
├── models.py          dataclasses for credentials, devices, doors, switches
├── targets.py         door resolution, selection, switch handling, table output
├── transport.py       stdlib HTTP/1.1 transport matching the app wire format
├── util.py            case-insensitive lookup and base URL normalizer
└── vaults.py          Windows Credential Manager, libsecret, and keyctl backends
tests/                 unittest suite using fake transports and temp files
```

## Common commands

Run the CLI from a checkout without installing:

```sh
python -m my2n_door --help
python -m my2n_door list --source file --file <path>
```

Install the console script locally:

```sh
python -m pip install .
```

Run tests (standard library only):

```sh
python -m unittest discover -s tests -v
```

## Working rules

- Keep the runtime dependency-free: use only the Python standard library.
- Preserve the app-compatible request details in `transport.py` and `api.py`.
  In particular, the open-door request must use the access-device ID from
  `phonebook-with-device-list`, not the mobile API device ID.
- Never print, log, test against, or commit real credentials, access tokens,
  account emails, site/company names, device names, device IDs, or request UUIDs.
  Tests and examples must use dummy values such as `user@example.com` and
  `9001`.
- Never run tests against a real Windows Credential Manager entry, real
  libsecret collection, or the default keyctl description. Use `FakeVault` or a
  unique temporary keyctl description instead.
- Keep commits small and reviewable. Do not push unless explicitly asked.
- Any new feature should update `README.md`, this directory, and `tests/` if it
  changes behavior or architecture.
