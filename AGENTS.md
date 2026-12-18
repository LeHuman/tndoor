# AGENTS.md

Project-specific agent context lives in [`.agents/README.md`](.agents/README.md).
Read that file first, then `.agents/requirements.md`, `.agents/decisions.md`,
`.agents/protocol.md`, and `.agents/release-checklist.md` as needed.

Key rules:

- Keep the package standard-library-only at runtime.
- Never commit credentials, tokens, real account/site/device identifiers, local
  paths, or machine hostnames. Use dummy values in tests and docs.
- The open-door request must use the access-device ID from
  `phonebook-with-device-list`, not the mobile API device ID.
- Run `python -m unittest discover -s tests -v` before reporting done.
