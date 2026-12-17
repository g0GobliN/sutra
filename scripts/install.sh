#!/usr/bin/env bash
# SUTRA universal installer for Linux and macOS.
#
# Creates an isolated virtual environment, installs the `sutra-agent`
# distribution into it, verifies the CLI, and wires every detected supported
# agent host with `sutra install`. Safe to re-run: an existing environment is
# reused and the package is upgraded in place. A missing host or a failed
# integration never aborts the install; the package stays installed.
#
#   curl -fsSL https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.sh | bash
#   ./scripts/install.sh --dry-run
#   ./scripts/install.sh --no-integrations
#
# Environment overrides:
#   SUTRA_VENV              virtual environment location (default: ~/.sutra-venv)
#   SUTRA_PACKAGE           distribution to install (default: sutra-agent)
#   SUTRA_PYTHON            interpreter to use (default: newest python >= 3.11 found)
#   SUTRA_NO_INTEGRATIONS   set to 1 to install the package only
set -euo pipefail

VENV="${SUTRA_VENV:-$HOME/.sutra-venv}"
PACKAGE="${SUTRA_PACKAGE:-sutra-agent}"
DRY_RUN=0
NO_INTEGRATIONS=0
if [ "${SUTRA_NO_INTEGRATIONS:-0}" != "0" ] && [ -n "${SUTRA_NO_INTEGRATIONS:-}" ]; then
    NO_INTEGRATIONS=1
fi

usage() {
    cat <<EOF
SUTRA installer

usage: install.sh [--dry-run] [--no-integrations] [--venv PATH] [--help]

  --dry-run         print the actions without writing anything
  --no-integrations install the package only; do not run sutra install
  --venv PATH       install into PATH (default: \$SUTRA_VENV or ~/.sutra-venv)
  --help            show this message

Detected supported agent hosts are wired automatically after the package
verifies. Set SUTRA_NO_INTEGRATIONS=1 for the same opt-out as
--no-integrations.
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run|-n) DRY_RUN=1; shift ;;
        --no-integrations) NO_INTEGRATIONS=1; shift ;;
        --venv)
            if [ "$#" -lt 2 ]; then
                echo "sutra: --venv needs a path" >&2
                exit 2
            fi
            VENV="$2"; shift 2 ;;
        --help|-h) usage; exit 0 ;;
        *)
            echo "sutra: unknown option $1" >&2
            usage >&2
            exit 2 ;;
    esac
done

supports_python() {
    "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' \
        >/dev/null 2>&1
}

find_python() {
    if [ -n "${SUTRA_PYTHON:-}" ]; then
        if supports_python "$SUTRA_PYTHON"; then
            printf '%s\n' "$SUTRA_PYTHON"
            return 0
        fi
        echo "sutra: SUTRA_PYTHON=$SUTRA_PYTHON is not Python 3.11 or newer" >&2
        return 1
    fi
    for candidate in python3.14 python3.13 python3.12 python3.11 python3 python; do
        if command -v "$candidate" >/dev/null 2>&1 && supports_python "$candidate"; then
            command -v "$candidate"
            return 0
        fi
    done
    return 1
}

if ! PYTHON="$(find_python)"; then
    cat >&2 <<'EOF'
sutra: Python 3.11 or newer is required and none was found.

Install Python first, then re-run this script:
  - Debian/Ubuntu:  sudo apt install python3 python3-venv
  - Fedora:         sudo dnf install python3
  - macOS:          brew install python
EOF
    exit 1
fi

echo "sutra: using $("$PYTHON" --version 2>&1) at $PYTHON"
echo "sutra: virtual environment: $VENV"

if [ "$DRY_RUN" -eq 1 ]; then
    if [ -d "$VENV" ]; then
        echo "sutra: would reuse the existing environment"
    else
        echo "sutra: would create the environment"
    fi
    echo "sutra: would install or upgrade $PACKAGE"
    echo "sutra: would verify $VENV/bin/sutra --version"
    if [ "$NO_INTEGRATIONS" -eq 1 ]; then
        echo "sutra: would skip agent wiring (--no-integrations)"
    else
        echo "sutra: would wire detected agent hosts with $VENV/bin/sutra install"
    fi
    echo "sutra: dry run; nothing was written"
    exit 0
fi

if [ -d "$VENV" ]; then
    echo "sutra: reusing the existing environment"
else
    "$PYTHON" -m venv "$VENV"
fi

"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet --upgrade "$PACKAGE"
"$VENV/bin/sutra" --version

WIRING_OK=1
if [ "$NO_INTEGRATIONS" -eq 0 ]; then
    echo "sutra: wiring detected agent hosts"
    if INSTALL_OUTPUT="$("$VENV/bin/sutra" install 2>&1)"; then
        printf '%s\n' "$INSTALL_OUTPUT"
    else
        INSTALL_STATUS=$?
        WIRING_OK=0
        printf '%s\n' "$INSTALL_OUTPUT"
        case "$INSTALL_OUTPUT" in
            *"no supported client detected"*)
                echo "sutra: warning: no supported agent host was detected; no integrations were configured." >&2
                ;;
            *)
                echo "sutra: warning: sutra install exited with status $INSTALL_STATUS; some integrations may not be configured." >&2
                ;;
        esac
        echo "sutra: the package is installed. Once a supported host is installed, run:" >&2
        echo "  $VENV/bin/sutra install" >&2
    fi
fi

cat <<EOF

sutra: installed.

Add it to this shell:
  export PATH="$VENV/bin:\$PATH"
EOF

if [ "$NO_INTEGRATIONS" -eq 0 ]; then
    if [ "$WIRING_OK" -eq 1 ]; then
        cat <<EOF

Detected agent hosts were wired automatically.
Verify the integrations with:
  $VENV/bin/sutra doctor

To configure a host installed later, run:
  $VENV/bin/sutra install
EOF
    else
        cat <<EOF

Agent wiring reported a problem; see the warning above.
Verify the integrations with:
  $VENV/bin/sutra doctor

Once a supported host is available or the issue is fixed, run:
  $VENV/bin/sutra install
EOF
    fi
else
    cat <<EOF

Agent wiring was skipped (--no-integrations).
Once a supported host is installed, wire it with:
  $VENV/bin/sutra install

Verify the integrations with:
  $VENV/bin/sutra doctor
EOF
fi
