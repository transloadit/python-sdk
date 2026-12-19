#!/usr/bin/env bash
set -euo pipefail

IMAGE_NAME=${IMAGE_NAME:-transloadit-python-sdk-dev}
CACHE_ROOT=${CACHE_ROOT:-.docker-cache}
POETRY_CACHE_DIR="$CACHE_ROOT/pypoetry"
PIP_CACHE_DIR="$CACHE_ROOT/pip"
HOME_DIR="$CACHE_ROOT/home"

usage() {
  cat <<'EOF'
Usage: scripts/notify-registry.sh [options]

Options:
  --dry-run         Build without loading .env, using credentials or publishing
  -h, --help        Show this help text

Environment:
  PYPI_TOKEN   Required only for publishing to pypi.org. Export it or set it
               in .env
EOF
}

err() {
  echo "notify-registry: $*" >&2
}

ensure_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    err "Docker is required to run this script."
    exit 1
  fi

  if ! docker info >/dev/null 2>&1; then
    if [[ -z "${DOCKER_HOST:-}" && -S "$HOME/.colima/default/docker.sock" ]]; then
      export DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"
    fi
  fi

  if ! docker info >/dev/null 2>&1; then
    err "Docker daemon is not reachable. Start Docker (or Colima) and retry."
    exit 1
  fi
}

configure_platform() {
  # Docker should use its native platform by default. Set DOCKER_PLATFORM when
  # an explicit cross-architecture run is needed.
  :
}

clear_pypi_tokens() {
  unset PYPI_TOKEN PYPI_API_TOKEN "${!POETRY_PYPI_TOKEN_@}"
}

save_dry_run_artifacts() {
  local workspace=$1 file stale=()
  if [[ -L dist ]]; then
    err "Refusing to write build artifacts through a dist symlink."
    exit 1
  fi
  shopt -s nullglob
  local packages=(
    "$workspace"/dist/pytransloadit-[0-9]*.whl
    "$workspace"/dist/pytransloadit-[0-9]*.tar.gz
  )
  if (( ${#packages[@]} == 0 )); then
    err "The build produced no package artifacts."
    exit 1
  fi
  local distribution='^dist/pytransloadit-[0-9]+\.[0-9]+\.[0-9]+(\.tar\.gz|-py3-none-any\.whl)$'
  for file in dist/pytransloadit-*; do
    if [[ "$file" =~ $distribution && -f "$file" && ! -e "$workspace/$file" ]]; then
      stale+=("$file")
    fi
  done
  mkdir -p dist
  mv "${packages[@]}" dist/
  if (( ${#stale[@]} )); then
    rm -f -- "${stale[@]}"
  fi
}

run_outside_container() (
  local dry_run=$1 workspace=$PWD
  if [[ "$dry_run" == "1" ]]; then
    mkdir -p "$CACHE_ROOT"
    workspace=$(mktemp -d "$CACHE_ROOT/notify.XXXXXXXX")
    [[ "$workspace" == /* ]] || workspace="$PWD/$workspace"
    trap 'rm -rf -- "$workspace"' EXIT
    git ls-files -z -- ':!.env' | tar -cf - --null --no-recursion -T - | tar -xf - -C "$workspace"
  fi

  ensure_docker
  configure_platform

  local build_args=(-t "$IMAGE_NAME")
  if [[ -n "${DOCKER_PLATFORM:-}" ]]; then
    build_args+=(--platform "$DOCKER_PLATFORM")
  fi

  docker build "${build_args[@]}" - < "$workspace/Dockerfile"

  local docker_args=(
    --rm
    --user "$(id -u):$(id -g)"
    -e POETRY_VIRTUALENVS_IN_PROJECT=false
    -v "$workspace:/workspace"
    -w /workspace
  )

  if [[ -n "${DOCKER_PLATFORM:-}" ]]; then
    docker_args+=(--platform "$DOCKER_PLATFORM")
  fi

  if [[ "$dry_run" == "1" ]]; then
    docker_args+=(-e HOME=/tmp)
  else
    mkdir -p "$HOME_DIR" "$POETRY_CACHE_DIR" "$PIP_CACHE_DIR"
    docker_args+=(
      -e "HOME=/workspace/$HOME_DIR"
      -e "POETRY_CACHE_DIR=/workspace/$POETRY_CACHE_DIR"
      -e "PIP_CACHE_DIR=/workspace/$PIP_CACHE_DIR"
    )
    if [[ -f .env ]]; then
      docker_args+=(--env-file "$PWD/.env")
    fi
    if [[ -n "${PYPI_TOKEN:-}" ]]; then
      docker_args+=(-e PYPI_TOKEN)
    fi
  fi

  docker run "${docker_args[@]}" "$IMAGE_NAME" bash -c \
    'source scripts/notify-registry.sh; publish_inside_container "$1"' bash "$dry_run"

  if [[ "$dry_run" == "1" ]]; then
    save_dry_run_artifacts "$workspace"
    err "Dry run complete. Built artifacts in dist/ but skipped publishing."
  fi
)

load_env_var() {
  local var_name=$1
  if [[ -n "${!var_name:-}" ]]; then
    return 0
  fi

  if [[ -f .env ]]; then
    # shellcheck disable=SC1091
    source .env || err "Failed to source .env"
  fi
}

verify_repo_state() {
  local status
  if ! status=$(git status --porcelain --untracked-files=normal); then
    err "Could not verify Git working tree status."
    exit 1
  fi
  if [[ -n "$status" ]]; then
    err "Git working tree is not clean. Commit or stash changes before publishing."
    exit 1
  fi
}

verify_versions_consistent() {
  local version python_version header_version
  local dry_run=${1:-0}
  version=$(poetry version -s)
  python_version=$(python -c "import transloadit; print(transloadit.__version__)")
  header_version=$(grep -oE 'python-sdk:[0-9]+\.[0-9]+\.[0-9]+' tests/test_request.py | tail -n1 | cut -d: -f2)

  if [[ "$version" != "$python_version" ]]; then
    err "Version mismatch: pyproject.toml=$version but transloadit/__init__.py=$python_version"
    exit 1
  fi
  if [[ "$version" != "$header_version" ]]; then
    err "Version mismatch: tests/test_request.py expects $header_version but pyproject.toml has $version"
    exit 1
  fi
  if ! grep -Eq "^### ${version}([[:space:]/]|$)" CHANGELOG.md; then
    err "CHANGELOG.md does not contain an entry for ${version}"
    exit 1
  fi
  # Dry runs can build a prepared release before its release date is set.
  if [[ "$dry_run" != "1" ]] && grep -Eq "^### ${version}[[:space:]/]+Unreleased([[:space:]/]|$)" CHANGELOG.md; then
    err "CHANGELOG.md still marks ${version} as Unreleased. Set the release date before publishing."
    exit 1
  fi
}

publish_inside_container() {
  local -r dry_run=$1

  if [[ "$dry_run" == "1" ]]; then
    clear_pypi_tokens
  else
    load_env_var "PYPI_TOKEN"
    if [[ -z "${PYPI_TOKEN:-}" ]]; then
      err "PYPI_TOKEN is not set. Export it or add it to .env before publishing."
      exit 1
    fi
    export POETRY_PYPI_TOKEN_PYPI="$PYPI_TOKEN"
  fi

  verify_versions_consistent "$dry_run"

  rm -rf dist
  poetry build

  if [[ "$dry_run" != "1" ]]; then
    poetry publish --no-interaction --no-ansi
    err "Published package to pypi.org."
  fi
}

main() {
  local arg dry_run=0
  for arg in "$@"; do
    case "$arg" in
      --dry-run)
        dry_run=1
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        err "Unknown option"
        usage
        exit 1
        ;;
    esac
  done

  if [[ "$dry_run" == "1" ]]; then
    clear_pypi_tokens
  fi

  unset CDPATH GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE
  unset GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS
  cd -P -- "$(dirname "${BASH_SOURCE[0]}")/.."
  verify_repo_state
  run_outside_container "$dry_run"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
