"""Check the two local demo listeners in a real browser, then interrupt the backend."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener


def available_ports():
    with socket.socket() as api, socket.socket() as ui:
        api.bind(("127.0.0.1", 0))
        ui.bind(("127.0.0.1", 0))
        return api.getsockname()[1], ui.getsockname()[1]


def ready_pids(process, log_path):
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Launcher exited before readiness; see {log_path}")
        match = re.search(r"Arboris ready at .*?\(frontend (\d+), backend (\d+)\)", log_path.read_text())
        if match:
            return tuple(map(int, match.groups()))
        time.sleep(0.2)
    raise TimeoutError(f"Demo did not become ready; see {log_path}")


def check(root, output, browser):
    output.mkdir(parents=True, exist_ok=False)
    api, ui = available_ports()
    script = root / "scripts/run_local_demo.py"
    command = [sys.executable, str(script), "--api-port", str(api), "--ui-port", str(ui)]
    log_path = output / "demo-pair.log"
    origin = f"http://127.0.0.1:{ui}"
    health_url = origin + "/api/health"
    http = build_opener(ProxyHandler({}))
    with log_path.open("xb") as log:
        proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
        try:
            frontend, backend = ready_pids(proc, log_path)
            with http.open(origin, timeout=5) as response:
                assert response.status == 200 and b'<div id="root">' in response.read()
            with http.open(health_url, timeout=5) as response:
                health = json.load(response)
            assert health["status"] == "ok" and health["execution_profile"] == "local_contained"
            with tempfile.TemporaryDirectory(prefix="arboris-demo-browser-") as profile:
                dom = subprocess.check_output(
                    [browser, "--headless", "--no-first-run", "--disable-sync", "--disable-gpu",
                     "--disable-background-networking", "--disable-component-update",
                     "--disk-cache-size=1000000", "--user-data-dir=" + profile, "--dump-dom", health_url],
                    stderr=log, timeout=30, text=True)
                assert '"status":"ok"' in dom and '"execution_profile":"local_contained"' in dom
            os.kill(frontend, 0)
            os.kill(backend, signal.SIGTERM)
            assert proc.wait(timeout=12) == 1
            for port in (api, ui):
                with socket.socket() as probe:
                    assert probe.connect_ex(("127.0.0.1", port)) != 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=12)
    result = {
        "time": datetime.now(timezone.utc).isoformat(), "api_port": api, "ui_port": ui,
        "browser_health": health["status"], "profile": health["execution_profile"],
        "two_processes_alive_before_fault": True, "both_ports_closed_after_fault": True,
        "supervisor_exit": proc.returncode, "candidate_path": str(script),
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
    }
    (output / "startup-acceptance.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new directory for the log and receipt")
    default_browser = (shutil.which("chromium") or shutil.which("google-chrome")
                       or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    parser.add_argument("--browser", type=Path, default=Path(default_browser))
    args = parser.parse_args()
    if not args.browser.is_file():
        parser.error("Supply --browser with the path to a Chrome or Chromium executable.")
    print(check(Path.cwd(), args.output.resolve(), str(args.browser)))
