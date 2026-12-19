import shutil
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest


pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash"), reason="Requires POSIX and Bash"
)
SCRIPT = Path("scripts/notify-registry.sh")
WHEEL = "pytransloadit-1.2.3-py3-none-any.whl"
SDIST = "pytransloadit-1.2.3.tar.gz"


@pytest.fixture
def notify(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "decoy/scripts").mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[1] / SCRIPT, tmp_path / SCRIPT)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_request.py").write_text("python-sdk:1.2.3\n")
    (tmp_path / "CHANGELOG.md").write_text("### 1.2.3 / 2026-01-01 ###\n")
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    calls = tmp_path / "calls"
    calls.touch()
    for tool in "bash cat cut dirname grep id mkdir mktemp mv rm tail tar".split():
        (tmp_path / tool).symlink_to(shutil.which(tool))

    def stub(name, body):
        path = tmp_path / name
        path.write_text("#!/usr/bin/env bash\nset -eu\n" + dedent(body))
        path.chmod(0o755)

    stub("git", r"""
        echo "git $WHERE" >> "$CALLS"
        [[ $WHERE == host && $PWD == "$HOME" ]] || exit 128
        [[ -z ${GIT_DIR+x}${GIT_WORK_TREE+x}${GIT_COMMON_DIR+x}${GIT_INDEX_FILE+x} ]]
        [[ -z ${GIT_CONFIG_COUNT+x}${GIT_CONFIG_PARAMETERS+x} ]]
        if [[ $1 == ls-files ]]; then
            [[ $* == *-z* ]]
            printf '%s\0' Dockerfile scripts/notify-registry.sh tests/test_request.py CHANGELOG.md
            exit "${FILES_EXIT:-0}"
        fi
        [[ $1 == status && $* == *--untracked-files=normal* ]]
        printf %s "$GIT_STATUS"
        exit "$GIT_EXIT"
    """)
    stub("docker", """
        echo "docker $1" >> calls
        if [[ ${PYPI_TOKEN+x} || ${PYPI_API_TOKEN+x} || ${POETRY_PYPI_TOKEN_PYPI+x} ||
              $* == *PYPI_TOKEN* || $* == *--env-file* || $* == *dummy* ]]; then
            echo credentials >> calls
        fi
        if [[ $1 == build ]]; then
            [[ ${!#} == - ]]
            read -r line
            [[ $line == "FROM scratch" ]]
            exit 0
        fi
        [[ $1 == run ]] || exit 0
        [[ " $* " == *" --rm "* ]]
        token=${PYPI_TOKEN:-}
        unset PYPI_TOKEN PYPI_API_TOKEN
        export POETRY_PYPI_TOKEN_PYPI=dummy-container
        while [[ $1 != "$IMAGE_NAME" ]]; do
            case "$1" in
                --env-file) read -r assignment < "$2"; export "$assignment" ;;
                -v)
                    [[ -z ${workspace:-} && $2 == /*:/workspace ]]
                    workspace=${2%:/workspace} ;;
                -e)
                    case "$2" in
                        HOME=*) export "$2"; echo "$2" >> calls ;;
                        PYPI_TOKEN) export PYPI_TOKEN="$token" ;;
                        PYPI_TOKEN=*) export "$2" ;;
                    esac ;;
            esac
            shift
        done
        shift
        if [[ $workspace != "$PWD" ]]; then
            [[ $workspace == "$PWD/"* ]]
            echo "$workspace" > staged
            cd "$workspace"
            [[ ! -e .env && ! -e .docker-cache && ! -e .git && -x scripts/notify-registry.sh ]]
        fi
        export WHERE=container
        exec "$@"
    """)
    stub("python", 'echo "$PACKAGE_VERSION"')
    stub("poetry", """
        echo "poetry $1" >> "$CALLS"
        if [[ ${PYPI_TOKEN+x} || ${POETRY_PYPI_TOKEN_PYPI+x} || $* == *dummy* ]]; then
            echo credentials >> "$CALLS"
        fi
        case "$1" in
            version) echo 1.2.3 ;;
            build)
                mkdir dist
                if [[ -z ${EMPTY_BUILD:-} ]]; then
                    echo built > dist/pytransloadit-1.2.3-py3-none-any.whl
                    echo source > dist/pytransloadit-1.2.3.tar.gz
                fi
                exit "${BUILD_EXIT:-0}" ;;
            publish) [[ $POETRY_PYPI_TOKEN_PYPI == dummy ]] ;;
        esac
    """)

    def run(*args, **env):
        result = subprocess.run(
            ["bash", SCRIPT, *args],
            cwd=tmp_path,
            env={
                "HOME": str(tmp_path),
                "PATH": str(tmp_path),
                "CDPATH": str(tmp_path / "decoy"),
                "CALLS": str(calls),
                "IMAGE_NAME": "test-image",
                "WHERE": "host",
                "GIT_STATUS": "",
                "GIT_EXIT": "0",
                "PACKAGE_VERSION": "1.2.3",
                **env,
            },
            text=True,
            capture_output=True,
            timeout=10,
        )
        assert "dummy" not in result.stdout + result.stderr
        if (tmp_path / "staged").exists():
            assert not Path((tmp_path / "staged").read_text().strip()).exists()
        return result, calls.read_text().splitlines()

    return run


@pytest.mark.parametrize("status, code", [("", "128"), (" M tracked", "0"), ("?? new", "0")])
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_requires_clean_host_before_docker(notify, tmp_path, status, code, args):
    result, calls = notify(*args, GIT_STATUS=status, GIT_EXIT=code, PYPI_TOKEN="dummy")
    assert result.returncode != 0
    assert calls == ["git host"]
    assert not (tmp_path / ".docker-cache").exists()


def test_checks_host_checkout_despite_git_overrides(notify):
    overrides = (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
        "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS",
    )
    result, calls = notify("--dry-run", **dict.fromkeys(overrides, "decoy"))
    assert result.returncode == 0, result.stderr
    assert calls[0] == "git host"


@pytest.mark.parametrize(
    "args, code",
    [(("--help",), 0), (("--dry-run", "--bad=dummy"), 1), (("--inside-container",), 1)],
)
def test_cli_exits_before_side_effects(notify, tmp_path, args, code):
    (tmp_path / ".env").write_text("MARKER=$(echo sourced >> calls)\n")
    result, calls = notify(*args, PYPI_TOKEN="dummy")
    assert result.returncode == code
    assert calls == []
    assert not (tmp_path / ".docker-cache").exists()


@pytest.mark.parametrize("dotenv, exported", [(False, False), (True, False), (True, True)])
def test_dry_run_builds_without_credentials_or_container_git(notify, tmp_path, dotenv, exported):
    old_home = tmp_path / ".docker-cache/old/home"
    old_home.mkdir(parents=True)
    (old_home / "marker").write_text("dummy")
    marker = "PYPI_TOKEN=dummy\necho sourced >> calls\n"
    if dotenv:
        (tmp_path / ".env").write_text(marker)
    (tmp_path / "CHANGELOG.md").write_text("### 1.2.3 / Unreleased ###\n")
    env = {}
    if exported:
        env.update(
            PYPI_TOKEN="dummy", PYPI_API_TOKEN="dummy", POETRY_PYPI_TOKEN_PYPI="dummy",
            CACHE_ROOT=str(tmp_path / "custom cache"),
        )
    result, calls = notify("--dry-run", **env)
    assert result.returncode == 0, result.stderr
    assert calls[0] == "git host"
    assert "git container" not in calls
    assert "credentials" not in calls
    assert "sourced" not in calls
    assert "HOME=/tmp" in calls
    assert (tmp_path / "staged").exists()
    assert (tmp_path / "dist" / WHEEL).read_text() == "built\n"
    assert (old_home / "marker").read_text() == "dummy"
    if dotenv:
        assert (tmp_path / ".env").read_text() == marker
    assert "docker build" in calls
    assert "poetry build" in calls
    assert "poetry publish" not in calls


def test_dry_run_replaces_only_package_artifacts(notify, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    old = {"pytransloadit-1.2.2-py3-none-any.whl", "pytransloadit-1.2.2.tar.gz"}
    unrelated = {
        "requests-2.34.2-py3-none-any.whl",
        "pytransloadit-2.0.0-docs.tar.gz",
        "backup.tar.gz",
        "notes.txt",
    }
    for name in old | unrelated:
        (dist / name).write_text("original")
    result, _ = notify("--dry-run")
    assert result.returncode == 0, result.stderr
    assert {path.name for path in dist.iterdir()} == unrelated | {WHEEL, SDIST}
    for name in unrelated:
        assert (dist / name).read_text() == "original"


def test_dry_run_rejects_symlinked_dist(notify, tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / WHEEL).write_text("original")
    (tmp_path / "dist").symlink_to(target)
    result, _ = notify("--dry-run")
    assert result.returncode != 0
    assert list(target.iterdir()) == [target / WHEEL]
    assert (target / WHEEL).read_text() == "original"


@pytest.mark.parametrize("failure", ["FILES_EXIT", "BUILD_EXIT", "EMPTY_BUILD"])
def test_failed_dry_run_cleans_up_and_preserves_dist(notify, tmp_path, failure):
    (tmp_path / "dist").mkdir()
    output = tmp_path / "dist" / WHEEL
    output.write_text("original")
    result, calls = notify("--dry-run", **{failure: "1"})
    assert result.returncode != 0
    assert output.read_text() == "original"
    assert not any((tmp_path / ".docker-cache").iterdir())
    assert ("docker info" in calls) == (failure != "FILES_EXIT")
    assert ("poetry build" in calls) == (failure != "FILES_EXIT")
    assert "poetry publish" not in calls


def test_publish_requires_token(notify):
    result, calls = notify()
    assert result.returncode != 0
    assert "PYPI_TOKEN" in result.stderr
    assert "poetry build" not in calls
    assert "poetry publish" not in calls


@pytest.mark.parametrize("dotenv", [True, False])
def test_publish_with_token(notify, tmp_path, dotenv):
    if dotenv:
        (tmp_path / ".env").write_text("PYPI_TOKEN=dummy\n")
        result, calls = notify()
    else:
        result, calls = notify(PYPI_TOKEN="dummy")
    assert result.returncode == 0, result.stderr
    assert calls[0] == "git host"
    assert "git container" not in calls
    assert "HOME=/workspace/.docker-cache/home" in calls
    assert not (tmp_path / "staged").exists()
    assert calls.index("poetry build") < calls.index("poetry publish")


@pytest.mark.parametrize(
    "package, header, entry, error",
    [
        ("1.2.4", "1.2.3", "1.2.3", "Version mismatch"),
        ("1.2.3", "1.2.4", "1.2.3", "Version mismatch"),
        ("1.2.3", "1.2.3", "1.2.4", "CHANGELOG.md"),
        ("1.2.3", "1.2.3", "1.2.3 / Unreleased", "Unreleased"),
    ],
)
def test_release_guards_prevent_build(notify, tmp_path, package, header, entry, error):
    (tmp_path / "tests/test_request.py").write_text(f"python-sdk:{header}\n")
    (tmp_path / "CHANGELOG.md").write_text(f"### {entry} ###\n")
    args = () if error == "Unreleased" else ("--dry-run",)
    result, calls = notify(*args, PYPI_TOKEN="dummy", PACKAGE_VERSION=package)
    assert result.returncode != 0
    assert error in result.stderr
    assert "poetry build" not in calls
    assert "poetry publish" not in calls
