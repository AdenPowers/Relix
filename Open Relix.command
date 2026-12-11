#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

if [[ ! -x .venv/bin/python ]]; then
    python=$(command -v python3.12 || command -v python3) || {
        echo "Install Python 3.12 for macOS, then reopen this launcher." >&2
        exit 1
    }
    "$python" -m venv .venv
fi

if ! cmp -s requirements.txt .venv/relix-requirements.txt; then
    .venv/bin/python -m pip install -r requirements.txt
    cp requirements.txt .venv/relix-requirements.txt
fi

export HF_HOME="${HF_HOME:-$PWD/.venv/huggingface}"
exec .venv/bin/python Relix.py
