### Unreleased ###
* The SDK no longer accepts version 1.2.0 of `tuspy`. With that version, resumable uploads took 30 seconds longer for each part of 5 MB, or failed if no retries were allowed. `tuspy` 1.2.1 works again.

### 2.1.0 / 2026-12-31 ###
* Steps passed as options, such as `new_assembly({"steps": {...}})`, are now sent. Before, only Steps added with `add_step()` were.
* Resumable uploads now send the `Transloadit-Client` header, like other requests.
* Two different requests with the same parameters within one second no longer fail.
* Signed Smart CDN URLs now work for file names with spaces and parentheses.
* Resumable uploads no longer follow redirects to another host. Such an upload now fails with a `TusCommunicationError`.
* A resumable upload now stops with a `TusCommunicationError` if the server does not store the file content, for example after a redirect with status 301, 302 or 303. Before, it could repeat without end.
* Network errors of API requests and resumable uploads no longer contain the request URL, only its scheme, host and port. Their classes stay the same.
* Credential headers (`Authorization`, `Proxy-Authorization` and `Cookie`) and proxy passwords are now missing from network errors.

### 2.0.0 / 2026-10-11 ###
* Added `AsyncTransloadit` with asyncio support for the existing synchronous client's Assembly, Template and billing methods, plus Smart CDN URL signing. Polling uses `asyncio.sleep`; resumable uploads run tuspy in worker threads.
* **Breaking Change**: Python 3.12 or newer is required. Upgrade development, CI and deployment interpreters before installing 2.0. Applications that need Python 3.9–3.11 can pin `pytransloadit<2` (latest 1.x: 1.0.4).
* **Upgrade notes**: Update application constraints for `requests>=2.33,<3` and `urllib3>=2.7,<3`, then regenerate your lockfile. Existing synchronous imports and methods remain available; asyncio applications can use `async with AsyncTransloadit(...)` and await network operations. See README for request-handling corrections, including explicit polling retry exhaustion, trusted Assembly URLs, redirect handling and Smart CDN validation/boolean serialization. Keep file context managers open around awaited uploads; cancellation waits for active file reads and resumable workers to finish. Resumable transfers do not inherit an injected aiohttp session's proxy/TLS settings. Source contributors use Poetry 2.4.1 with `[project]` metadata; isolated source builds require `poetry-core>=2.2,<3`.

### 1.0.4 / 2026-05-20 ###
* Refreshed locked runtime and development dependencies, including `aiohttp` 3.13.5, `idna` 3.15, `pygments` 2.20.0, Python-version-specific `requests` updates, and `tuspy` 1.1.0.
* Updated development tooling to Python 3.9-compatible majors: `pytest` 8.4, `pytest-cov` 7.1, `Sphinx` 7.4, and `sphinx-autobuild` 2024.10.
* Kept SDK runtime support at Python 3.9+ to match package metadata, README, and CI, and held back newer tooling majors that require a higher Python floor.
* Removed obsolete compatibility and documentation tooling from the dependency surface, including `six`, `livereload`, and `tornado`.

### 1.0.3/ 2025-28-10 ###
* Added a Docker-based test harness (`scripts/test-in-docker.sh`) that mirrors our GitHub Actions matrix locally, including optional Smart CDN parity checks via the official Transloadit CLI.
* Introduced an opt-in end-to-end image resize test (`tests/test_e2e_upload.py`) plus supporting `chameleon.jpg` fixture; enable by setting `PYTHON_SDK_E2E=1` along with `TRANSLOADIT_KEY`/`TRANSLOADIT_SECRET`.
* Updated CI to run the E2E upload on Python 3.12 with guarded secrets and to skip coverage for that targeted job.
* Documented the new workflows and ensured the Transloadit CLI integration replaces the legacy TypeScript helper.

### 1.0.2/ 2024-03-12 ###
* Add support for Python 3.13

### 1.0.1/ 2024-28-11 ###
* Added SDK support for signed Smart CDN URLs (see https://transloadit.com/docs/topics/signature-authentication/#smart-cdn).
  This is shipped within the new client#get_signed_smart_cdn_url() method.
* Version updates for dependencies.

### 1.0.0/ 2024-16-07 ###

* **Breaking Change**: Python versions prior to 3.9 have been deleted as they are no longer supported.
* Updating packages versions.

### 0.2.2/ 2024-10-04 ###
- Added `sha_384` as hash algorithm for the signature authentication.
- Drop Python 3.6 from CI. It has been unsupported since December 2021 and github actions runner don't support anymore (https://github.com/actions/setup-python/issues/544)

### 0.2.1/ 2022-29-08 ###

* Add documentation on publishing releases
* Avoid creating a new Assembly when a rate limit error is received from fetching an Assembly too frequently

### 0.2.0/ 2022-21-06 ###

* Drop Python versions before 3.7 as they are unsupported
* Update code to Python 3 syntax
* Prevent rate limiting when polling Assembly status

### 0.1.12/ 2020-14-12 ###

* Send `transloadit-client` header along with requests

### 0.1.10/ 2018-27-08 ###

* Drop the use of requirements.txt for dependencies
* Update dependency versions

### 0.1.9/ 2018-12-04 ###

* Loosen request module's version

### 0.1.8/ 2018-19-03 ###

* Update tuspy version
* Increase upload chunk size
