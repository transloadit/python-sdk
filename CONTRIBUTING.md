# Contributing to this SDK

Found a bug, a gap in the docs, or a feature you need? We'd love to hear from you. Please [open an Issue](https://github.com/transloadit/python-sdk/issues) rather than a pull request. You don't need to write a patch.

- **Bug:** Tell us your SDK and runtime versions, what you expected, and what happened. A small example with private data removed helps us reproduce it.
- **Feature or docs:** Tell us what you're trying to do and what's getting in the way.

**Security concerns:** Please [report them privately](https://transloadit.com/security/) to support@transloadit.com, not in an Issue or pull request. Never post credentials or customer data.

## Why we use Issues

We're moving toward generating our SDKs from a shared API contract. A patch made only here can be overwritten or leave other SDKs out of sync. Our team builds and tests accepted changes at the source — in the contract, the generator, or the SDK itself — using our quality and security checks.

We reserve pull requests for maintainers and approved automation. We close external pull requests without merging, including small fixes and documentation changes. If you've already sent one, we'll carry any actionable, non-sensitive feedback into an Issue and link it before closing. There's no need to file it again.

## API coverage

`poetry run python scripts/api_coverage.py` compares the requests the SDK sends to a loopback server with the public OpenAPI document (set `TRANSLOADIT_OPENAPI` to use a local copy). It fails when a public method has no sample call, or when the result differs from `scripts/api_coverage_baseline.txt`. After an intended change, run it again with `--update` and commit the baseline.

## Releasing

**Prerequisites**
- Docker installed (our helper scripts build and publish inside the project image)
- Push access to `transloadit/python-sdk`
- PyPI API token with publish rights (`PYPI_TOKEN`), exported or stored in `.env`

**Steps for version `2.0.0` (example)**
1. Bump version in `pyproject.toml`, `transloadit/__init__.py`, and `tests/test_request.py`, and update `version`/`release` in `docs/source/conf.py`. PR #56 prepares these as `2.0.0`/`2.0` already.
2. Replace `Unreleased` in the `### 2.0.0 / Unreleased ###` entry in `CHANGELOG.md` with the actual release date (`YYYY-MM-DD`). Review the breaking changes and upgrade notes in README and the Sphinx docs. The publishing helper rejects an `Unreleased` entry; `--dry-run` allows it so a prepared release can still be validated.
3. Run the full Python 3.12, 3.13, and 3.14 matrix, then the optional live upload with test-account credentials:
   ```bash
   ./scripts/test-in-docker.sh
   PYTHON_SDK_E2E=1 ./scripts/test-in-docker.sh --python 3.14 -- pytest tests/test_e2e_upload.py --no-cov
   ```
4. Commit on `main`: `git commit -am "Release v2.0.0"`
5. Tag & push:
   ```bash
   git tag v2.0.0
   git push origin main v2.0.0
   ```
6. Publish to PyPI via Docker helper (ensures clean tree & version alignment):
   ```bash
   PYPI_TOKEN=... ./scripts/notify-registry.sh
   ```
7. Publish the GitHub release (pulls notes from the changelog section):
   ```bash
   NOTES=$(python3 - <<'PY'
import pathlib, re
version = "2.0.0"
text = pathlib.Path("CHANGELOG.md").read_text()
pattern = rf"^### {re.escape(version)}.*?(?=^### |\Z)"
match = re.search(pattern, text, flags=re.MULTILINE | re.DOTALL)
print(match.group(0).strip() if match else "")
PY
)
   gh release create v2.0.0 --title "v2.0.0" --notes "$NOTES"
   ```
8. Verify the Read the Docs build kicked off: <https://transloadit.readthedocs.io/en/latest/>
9. Verify the published package and the security posture:
   ```bash
   python3 -m pip index versions pytransloadit | head
   gh api repos/transloadit/python-sdk/dependabot/alerts --jq 'map(select(.state == "open")) | length'
   ```

Additional background lives here: <https://github.com/transloadit/team-internals/blob/HEAD/_howtos/2020-12-14-maintain-python-sdk.md>.
