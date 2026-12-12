"""Prepare the checkout before loading Qt."""

import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
ENVIRONMENT = ROOT / ".venv"
PYTHON = ENVIRONMENT / "bin" / "python"
_plugin_alias = None

PROBE_QT = """
import importlib
from pathlib import Path
import sys

for module in sys.argv[1:]:
    importlib.import_module(module)
from PySide6.QtCore import QLibraryInfo
from PySide6.QtWebEngineWidgets import QWebEngineView

plugins = Path(QLibraryInfo.path(QLibraryInfo.PluginsPath)) / "platforms"
plugin = "libqcocoa.dylib" if sys.platform == "darwin" else "libqxcb.so"
if not (plugins / plugin).is_file():
    raise RuntimeError(f"Missing {plugin} in {plugins}")
print(plugins)
"""


def qt_plugins(check_dependencies=False):
    modules = ["numpy", "trimesh", "onnxruntime", "PIL", "huggingface_hub", "requests"]
    result = subprocess.run(
        [str(PYTHON), "-E", "-s", "-c", PROBE_QT, *(modules if check_dependencies else [])],
        capture_output=True, text=True,
    )
    return (Path(result.stdout.strip().splitlines()[-1]), "") if result.returncode == 0 else (None, result.stderr)


def prepare_environment():
    ENVIRONMENT.mkdir(exist_ok=True)
    requirements = ROOT / "requirements.txt"
    installed = ENVIRONMENT / "relix-requirements.txt"
    expected = requirements.read_bytes()

    with (ENVIRONMENT / "relix-setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not PYTHON.is_file():
            python = shutil.which("python3.12") or sys.executable
            subprocess.run([python, "-m", "venv", str(ENVIRONMENT)], check=True)

        recorded = installed.read_bytes() if installed.is_file() else None
        plugins, error = qt_plugins(check_dependencies=recorded != expected)
        if plugins and recorded in (None, expected):
            if recorded is None:
                installed.write_bytes(expected)
            return plugins

        pip = [str(PYTHON), "-E", "-s", "-m", "pip"]
        print("Setting up Relix for this checkout…", flush=True)
        subprocess.run([*pip, "install", "-r", str(requirements)], check=True)
        plugins, error = qt_plugins(check_dependencies=True)
        if not plugins and ("libqcocoa" in error or "PySide6" in error):
            update = subprocess.run([*pip, "show", "PySide6"], capture_output=True, text=True)
            version = next((line[9:] for line in update.stdout.splitlines() if line.startswith("Version: ")), "")
            package = f"PySide6=={version}" if version else "PySide6>=6.8"
            subprocess.run([*pip, "install", "--force-reinstall", package], check=True)
            plugins, error = qt_plugins(check_dependencies=True)
        if not plugins:
            raise RuntimeError(error.strip() or "Qt libraries are unavailable.")
        installed.write_bytes(expected)
        return plugins


def platform_directory(plugins):
    global _plugin_alias
    if sys.platform != "darwin":
        return plugins
    from PySide6.QtCore import QDir

    if "libqcocoa.dylib" in QDir(str(plugins)).entryList(QDir.Files):
        return plugins

    # Qt can load these files directly even where its Desktop directory scan is empty.
    _plugin_alias = TemporaryDirectory(prefix="relix-qt-")
    alias = Path(_plugin_alias.name) / "platforms"
    alias.mkdir()
    for plugin in plugins.glob("*.dylib"):
        (alias / plugin.name).symlink_to(plugin)
    return alias


def start():
    codespace = sys.platform == "linux" and os.environ.get("CODESPACES") == "true"
    try:
        if codespace and not os.environ.get("RELIX_REMOTE_WINDOW"):
            from relix_codespace import run_desktop

            raise SystemExit(run_desktop())
        plugins = prepare_environment()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Relix could not start: {error}") from error

    os.environ.setdefault("HF_HOME", str(ENVIRONMENT / "huggingface"))
    if Path(sys.prefix).resolve() != ENVIRONMENT.resolve():
        os.execv(str(PYTHON), [str(PYTHON), "-E", "-s", str(ROOT / "Relix.py"), *sys.argv[1:]])
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(platform_directory(plugins))
