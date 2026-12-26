#!/usr/bin/env bash
# Run all tox test environments and report results: all in parallel, except
# sync, whose tests need the machine to themselves and so run once the rest end.
# Usage: ./scripts/good_to_go.sh [--py 313] [-- extra tox args]
#
# Runs the tox environments as background jobs, captures output to temp files,
# then prints a summary showing which passed and which failed (with output).

set -euo pipefail

# Require Bash 4+ for associative arrays
if [[ "${BASH_VERSINFO[0]}" -lt 4 ]]; then
    echo "Error: Bash 4+ required (found ${BASH_VERSION}). On macOS, install via: brew install bash" >&2
    exit 1
fi

# Install tox if not available
if ! command -v tox &>/dev/null; then
    echo "tox not found, installing..."
    pip install tox
fi

# Determine python version slug (default: auto-detect)
PY_VERSION=""
TOX_EXTRA_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --py)
            if [[ -z "${2:-}" || "${2-}" == -* ]]; then
                echo "Error: --py requires a version slug (e.g. 311, 312, 313)" >&2
                exit 1
            fi
            PY_VERSION="$2"
            shift 2
            ;;
        --)
            shift
            TOX_EXTRA_ARGS=("$@")
            break
            ;;
        *)
            echo "Unknown argument: $1" >&2
            echo "Usage: $0 [--py 311|312|313] [-- extra tox args]" >&2
            exit 1
            ;;
    esac
done

# Auto-detect python version if not specified
if [[ -z "$PY_VERSION" ]]; then
    PY_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}{sys.version_info.minor}")')
fi

echo "Using Python version slug: py${PY_VERSION}"

# Define the environments to run
SYNC_ENV="py${PY_VERSION}-django52-sync"
ENVS=(
    "py${PY_VERSION}-django52-parallel"
    "py${PY_VERSION}-django52-integration"
    "py${PY_VERSION}-django52-parallel-unit"
    "py${PY_VERSION}-django52-sync-actor"
    "py${PY_VERSION}-django52-selenium"
    "py${PY_VERSION}-black"
    "py${PY_VERSION}-mypy"
    "prettier"
    "$SYNC_ENV"
)

TMPDIR_BASE=$(mktemp -d)

declare -A PIDS
declare -A LOGFILES

start_env() {
    local env="$1" logfile
    logfile="${TMPDIR_BASE}/${env}.log"
    LOGFILES["$env"]="$logfile"
    if [[ ${#TOX_EXTRA_ARGS[@]} -gt 0 ]]; then
        tox -e "$env" "${TOX_EXTRA_ARGS[@]}" > "$logfile" 2>&1 &
    else
        tox -e "$env" > "$logfile" 2>&1 &
    fi
    PIDS["$env"]=$!
    echo "  Started: $env (PID ${PIDS[$env]})"
}

echo "Starting $((${#ENVS[@]} - 1)) tox environments in parallel, then $SYNC_ENV..."
echo ""

for env in "${ENVS[@]}"; do
    [[ "$env" == "$SYNC_ENV" ]] || start_env "$env"
done

echo ""
echo "Waiting for all environments to finish..."
echo ""

# Collect results
declare -A RESULTS
FAILED_ENVS=()

for env in "${ENVS[@]}"; do
    # Last in ENVS, so everything else has finished by now.
    [[ "$env" != "$SYNC_ENV" ]] || start_env "$env"
    pid="${PIDS[$env]}"
    if wait "$pid"; then
        RESULTS["$env"]=0
    else
        RESULTS["$env"]=$?
        FAILED_ENVS+=("$env")
    fi
done

# Print summary
echo "============================================"
echo "                 RESULTS"
echo "============================================"
echo ""

for env in "${ENVS[@]}"; do
    rc="${RESULTS[$env]}"
    if [[ "$rc" -eq 0 ]]; then
        echo "  PASS  $env"
    else
        echo "  FAIL  $env (exit code $rc)"
    fi
done

echo ""

# Print failure details
if [[ ${#FAILED_ENVS[@]} -gt 0 ]]; then
    echo "============================================"
    echo "            FAILURE DETAILS"
    echo "============================================"

    for env in "${FAILED_ENVS[@]}"; do
        echo ""
        echo "--------------------------------------------"
        echo "  FAILED: $env"
        echo "--------------------------------------------"
        # Show last 50 lines of output for failed envs
        tail -n 50 "${LOGFILES[$env]}"
        echo ""
        echo "  Full log: ${LOGFILES[$env]}"
    done

    echo ""
    echo "  Logs preserved in: $TMPDIR_BASE"
    echo ""
    echo "NOT GOOD TO GO: ${#FAILED_ENVS[@]} environment(s) failed."
    exit 1
else
    rm -rf "$TMPDIR_BASE"
    echo "ALL GOOD TO GO: all ${#ENVS[@]} environments passed."
    exit 0
fi
