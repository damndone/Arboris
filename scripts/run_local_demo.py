"""Run the contained Arboris API and Vite together on loopback until interrupted."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler


def terminate(child):
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()


def require_free_port(port):
    """Refuse a port something listens on; one whose last connections are only closing is free."""
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise OSError(f"Port {port} is already in use. Stop that program or choose another port.")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))


def run(root, api_port, ui_port):
    if api_port == ui_port or any(not 1 <= port <= 65535 for port in (api_port, ui_port)):
        raise ValueError("Choose two different ports between 1 and 65535.")
    for port in (api_port, ui_port):
        require_free_port(port)
    api, ui = (f"http://127.0.0.1:{port}" for port in (api_port, ui_port))
    env = dict(os.environ, WORKBENCH_PORT=str(api_port), WORKBENCH_UI_ORIGIN=ui, VITE_API_PROXY_TARGET=api)
    frontend = root / "frontend"
    http = build_opener(ProxyHandler({}))
    with ExitStack() as cleanup:
        jobs = {}
        for name, cwd, command in (
            ("backend", root, [root / "scripts/run-local-contained.sh"]),
            ("frontend", frontend, [frontend / "node_modules/.bin/vite", "--host", "127.0.0.1",
                                    "--port", str(ui_port), "--strictPort"]),
        ):
            child = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True)
            cleanup.callback(terminate, child)
            jobs[name] = child

        deadline = time.monotonic() + 45
        consecutive = 0
        while True:
            for name, child in jobs.items():
                if (status := child.poll()) is not None:
                    raise RuntimeError(f"{name} exited with status {status}.")
            if consecutive < 2:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for {ui}/api/health")
                try:
                    with http.open(ui + "/api/health", timeout=2) as response:
                        health = json.load(response)
                    if isinstance(health, dict) and health.get("status") == "ok" and health.get("execution_profile") == "local_contained":
                        consecutive += 1
                    else:
                        consecutive = 0
                except (URLError, OSError, ValueError):
                    consecutive = 0
                if consecutive == 2:
                    print(f"Arboris ready at {ui}/ (frontend {jobs['frontend'].pid}, backend {jobs['backend'].pid})",
                          flush=True)
            time.sleep(0.3 if consecutive < 2 else 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", type=int, default=8000)
    parser.add_argument("--ui-port", type=int, default=5173)
    args = parser.parse_args()

    def stop(signum, frame):
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    try:
        run(Path(__file__).resolve().parents[1], args.api_port, args.ui_port)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Arboris local demo: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
