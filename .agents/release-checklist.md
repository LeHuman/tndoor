# Release checklist

Use this before tagging or publishing a release. Do not push or tag unless the
user asks.

1. Update the version in both `my2n_door/__init__.py` and `pyproject.toml`.
2. Run the test suite from a clean checkout:

   ```sh
   python -m unittest discover -s tests -v
   ```

3. Verify both invocation paths:

   ```sh
   python -m my2n_door --version
   python -m my2n_door --help
   ```

4. Verify packaging in a throwaway virtual environment:

   ```sh
   python -m venv .work/venv-release
   .work/venv-release/bin/python -m pip install .
   .work/venv-release/bin/my2n-door --version
   ```

   On Windows use `.work\venv-release\Scripts\python.exe` and
   `.work\venv-release\Scripts\my2n-door.exe`.

5. Check the working tree and whitespace:

   ```sh
   git status --short
   git diff --check
   ```

6. Confirm no personal, account, site, or device data is present in tracked
   files. Review `README.md`, `.agents/`, tests, and fixtures for real emails,
   passwords, tokens, device IDs/names, hostnames, local paths, or UUIDs.
   `.work/` must remain ignored and untracked.

7. Confirm `README.md` matches the implemented commands and metadata contract,
   `LICENSE` is present, and `.agents/` reflects any new decisions or behavior.

8. Commit locally in reviewable chunks; only push or tag when explicitly
   instructed.
