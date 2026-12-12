"""Forward the native Relix window through the Codespace's private browser port."""

from contextlib import ExitStack
import ctypes
import os
from pathlib import Path
from select import select
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

DESKTOP_PORT = 6080
NOVNC = Path("/usr/share/novnc")


def install_tools():
    commands = ("Xvfb", "x11vnc", "websockify")
    try:
        ctypes.CDLL("libGL.so.1")
        ctypes.CDLL("libxcb-cursor.so.0")
        if all(shutil.which(command) for command in commands) and (NOVNC / "vnc.html").is_file():
            return
    except OSError:
        pass

    print("Installing the Codespaces display and graphics libraries once…", flush=True)
    apt = ["sudo", "-n", "apt-get"]
    subprocess.run([*apt, "update"], check=True)
    sound = subprocess.run(
        ["apt-cache", "show", "libasound2t64"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    subprocess.run([
        *apt, "install", "-y", "--no-install-recommends",
        "xvfb", "x11vnc", "novnc", "websockify", "libegl1", "libgbm1", "libgl1",
        "libgl1-mesa-dri", "libnss3", "libopengl0", "libvulkan1", "libx11-xcb1",
        "libxcb-cursor0", "libxcb-icccm4", "libxcb-image0", "libxcb-keysyms1",
        "libxcb-render-util0", "libxcb-xinerama0", "libxcb-xinput0", "libxcb-xkb1",
        "libxcomposite1", "libxcursor1", "libxdamage1", "libxkbcommon-x11-0",
        "libxrandr2", "libxss1", "libxtst6", "fonts-dejavu-core",
        "libasound2t64" if sound.returncode == 0 else "libasound2",
    ], check=True)


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def wait_for_port(port, process):
    end = monotonic() + 10
    while process.poll() is None and monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.2):
                return
        except OSError:
            sleep(.1)
    raise RuntimeError(f"The Codespaces display service could not start on port {port}.")


def run_desktop():
    install_tools()
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="relix-desktop-")))
        log_path = root / "display.log"
        log = stack.enter_context(log_path.open("w+"))

        def launch(args, **kw):
            process = subprocess.Popen(args, stderr=log, **kw)
            stack.callback(stop_process, process)
            return process

        # A dynamically allocated display keeps us separate from other X applications.
        xserver = launch(
            ["Xvfb", "-displayfd", "1", "-nolisten", "tcp", "-screen", "0", "940x900x24"],
            stdout=subprocess.PIPE,
        )
        if not select([xserver.stdout], [], [], 10)[0]:
            raise RuntimeError("Xvfb did not provide a display.")
        number = xserver.stdout.readline().strip()
        if not number.isdigit():
            raise RuntimeError("Xvfb failed to start.")
        display = ":" + number.decode("ascii")

        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            vnc_port = port.getsockname()[1]
        vnc = launch([
            "x11vnc", "-display", display, "-localhost", "-nopw", "-forever",
            "-shared", "-rfbport", str(vnc_port),
        ], stdout=log)
        wait_for_port(vnc_port, vnc)

        web = root / "web"
        web.mkdir()
        for asset in NOVNC.iterdir():
            if asset.name != "index.html":
                (web / asset.name).symlink_to(asset)
        (web / "index.html").write_text(
            '<meta http-equiv="refresh" content="0; url=vnc.html?autoconnect=true&amp;resize=scale">'
        )
        proxy = launch([
            "websockify", "--web", str(web), f"127.0.0.1:{DESKTOP_PORT}", f"127.0.0.1:{vnc_port}",
        ], stdout=log)
        wait_for_port(DESKTOP_PORT, proxy)

        print(f"Relix desktop listening on http://localhost:{DESKTOP_PORT}/", flush=True)
        name = os.environ.get("CODESPACE_NAME")
        domain = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN")
        if name and domain:
            print(f"Relix desktop: https://{name}-{DESKTOP_PORT}.{domain}/", flush=True)

        env = dict(os.environ, DISPLAY=display, RELIX_REMOTE_WINDOW="1", QT_QPA_PLATFORM="xcb")
        env.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader")
        child = subprocess.Popen([sys.executable, str(Path(__file__).with_name("Relix.py"))], env=env)
        stack.callback(stop_process, child)
        try:
            return child.wait()
        except KeyboardInterrupt:
            return 130
