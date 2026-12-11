"""Prepare the project environment before loading the Relix window."""

import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
ENVIRONMENT = ROOT / ".venv"
PYTHON = ENVIRONMENT / "bin" / "python"


def prepare_environment():
    ENVIRONMENT.mkdir(exist_ok=True)
    requirements = ROOT / "requirements.txt"
    installed = ENVIRONMENT / "relix-requirements.txt"

    with (ENVIRONMENT / "relix-setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if PYTHON.is_file() and installed.is_file() and installed.read_bytes() == requirements.read_bytes():
            return
        if not PYTHON.is_file():
            python = shutil.which("python3.12") or sys.executable
            subprocess.run([python, "-m", "venv", str(ENVIRONMENT)], check=True)
        print("Installing Relix dependencies for this checkout…", flush=True)
        subprocess.run([str(PYTHON), "-m", "pip", "install", "-r", str(requirements)], check=True)
        installed.write_bytes(requirements.read_bytes())


def start():
    if os.environ.get("CODESPACES") == "true" and not os.environ.get("RELIX_CODESPACE_DESKTOP"):
        raise SystemExit(
            "This Codespace predates the Relix desktop setup. Run "
            "Codespaces: Rebuild Container once, then retry python3 Relix.py."
        )
    try:
        prepare_environment()
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Relix could not prepare its Python environment: {error}") from error

    os.environ.setdefault("HF_HOME", str(ENVIRONMENT / "huggingface"))
    if Path(sys.prefix).resolve() != ENVIRONMENT.resolve():
        os.execv(str(PYTHON), [str(PYTHON), str(ROOT / "Relix.py"), *sys.argv[1:]])
