"""Time a trusted Tables click until the stored estimate and SE are readable in Chromium."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hashlib
import re
import json
import math
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import urlopen

from websockets.sync.client import connect

from perf_evidence import require_space

ROOT = Path(__file__).resolve().parents[1]
OBSERVER = Path(__file__).with_suffix(".js")


def record(path, data):
    with path.open("x") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)


def specimen(artifact, term):
    artifact = artifact.resolve(strict=True)
    run = artifact.parent.parent
    if artifact.parent.name != "model_results" or run.parent.name != "runs":
        raise ValueError("select a stored runs/<run>/model_results/<model>.json")
    content = artifact.read_bytes()
    model = json.loads(content)
    coefficient = model["coefficients"][term]
    estimate, se = coefficient["estimate"], coefficient["std_error"]
    if not all(isinstance(value, (float, int)) and math.isfinite(value) for value in (estimate, se)):
        raise ValueError("selected term needs a finite estimate and standard error")
    inputs = (run / "run_inputs.json").read_bytes()
    digest = json.loads(inputs)["upload"]["sha256"]
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError("input needs a registered SHA-256")
    return dict(project=str(run.parent.parent), run=run.name, model=model["model_id"], term=term,
                estimate=estimate, se=se, input_sha256=digest,
                run_inputs_sha256=hashlib.sha256(inputs).hexdigest(), result_sha256=hashlib.sha256(content).hexdigest())


class Page:
    def __init__(self, socket):
        self.socket = socket
        self.sequence = 0
        self.requests = {}

    def command(self, method, **parameters):
        self.sequence += 1
        self.socket.send(json.dumps(dict(id=self.sequence, method=method, params=parameters)))
        while True:
            message = json.loads(self.socket.recv(timeout=10))
            event = message.get("method", "")
            if event.startswith("Network."):
                data = message["params"]
                request_id = data.get("requestId")
                if event == "Network.requestWillBeSent":
                    url = data["request"]["url"]
                    if urlsplit(url).path.startswith("/api/runs/"):
                        self.requests[request_id] = dict(url=url, start=data["timestamp"])
                elif request_id in self.requests:
                    if event == "Network.responseReceived":
                        self.requests[request_id]["status"] = data["response"]["status"]
                    elif event == "Network.loadingFinished":
                        self.requests[request_id]["end"] = data["timestamp"]
            if message.get("id") == self.sequence:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message["result"]

    def evaluate(self, expression):
        answer = self.command("Runtime.evaluate", expression=expression, returnByValue=True)
        if "exceptionDetails" in answer:
            raise RuntimeError(answer["exceptionDetails"].get("exception", {}).get("description", "browser script failed"))
        return answer["result"].get("value")


@contextmanager
def browser(binary, folder):
    with tempfile.TemporaryDirectory(prefix="arboris-ui-") as profile, (folder/"chromium.log").open("xb") as log:
        process = subprocess.Popen([str(binary), "--headless", "--user-data-dir=" + profile,
                                    "--remote-debugging-port=0", "--disable-background-networking",
                                    "--no-first-run", "about:blank"], stdout=log, stderr=log)
        try:
            portfile = Path(profile)/"DevToolsActivePort"
            until = time.monotonic() + 20
            while not portfile.is_file():
                if process.poll() is not None or time.monotonic() >= until:
                    raise RuntimeError("Chromium did not expose DevTools; see chromium.log")
                time.sleep(.05)
            port = portfile.read_text().splitlines()[0]
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=4) as response:
                tab = next(t for t in json.load(response) if t["type"] == "page")
            with connect(tab["webSocketDebuggerUrl"], proxy=None) as socket:
                page = Page(socket)
                try:
                    yield page
                except Exception:
                    # Retain what the user could see even when a selector or HTTP receipt fails.
                    try:
                        screenshot = page.command("Page.captureScreenshot", format="png")["data"]
                        (folder/"failed.png").write_bytes(base64.b64decode(screenshot))
                        diagnostic = page.evaluate("""({
                            path: location.pathname, title: document.title,
                            tab: document.querySelector('[role=tab][aria-selected=true]')?.textContent,
                            runs: [...document.querySelectorAll('[data-run-id]')].map(node => node.dataset.runId),
                            visibleText: document.body.innerText.slice(0, 2000),
                            state: window.__arborisDiagnostic
                        })""")
                        record(folder/"failed-view.json", diagnostic)
                    except Exception as error:
                        (folder/"capture-error.txt").write_text(str(error))
                    raise
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def measure(binary, folder, url, spec):
    with browser(binary, folder) as page:
        page.command("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
        version = page.command("Browser.getVersion")["product"]
        page.command("Network.enable")
        page.command("Performance.enable")
        page.command("Page.navigate", url=url)
        until = time.monotonic() + 40
        while not page.evaluate("""document.querySelector('[data-testid="workspace-view-home"]')?.getAttribute('aria-selected') === 'true' &&
                document.querySelector('[data-testid="workspace-view-table"]')?.getAttribute('aria-disabled') !== 'true'"""):
            if time.monotonic() >= until:
                raise RuntimeError("project Home did not become available")
            time.sleep(.08)
        point = page.evaluate("(" + OBSERVER.read_text() + ")(" + json.dumps(spec) + ")")
        for kind in ("mousePressed", "mouseReleased"):
            page.command("Input.dispatchMouseEvent", type=kind, button="left", clickCount=1, **point)
        until = time.monotonic() + 35
        wheel_count = 0
        while time.monotonic() < until:
            state = page.evaluate("window.__arborisDiagnostic")
            if state["ready"]:
                break
            if state["wheel"]:
                page.command("Input.dispatchMouseEvent", type="mouseWheel", deltaX=0, **state["wheel"])
                wheel_count += 1
            time.sleep(.05)
        else:
            raise RuntimeError(f"coefficient and SE did not become readable; last state {state}")
        metrics = page.command("Performance.getMetrics")["metrics"]
        navigation = next(m["value"] for m in metrics if m["name"] == "NavigationStart")
        requests = [dict(url=row["url"], status=row["status"], start=(row["start"]-navigation)*1000,
                         end=(row["end"]-navigation)*1000) for row in page.requests.values()
                    if "end" in row and "status" in row]
        record(folder/"run-requests.json", requests)
        receipts = {}
        for row in requests:
            parsed = urlsplit(row["url"])
            if (parse_qs(parsed.query).get("project_root") == [spec["project"]] and row["start"] >= state["start"]
                    and row["end"] <= state["ready"]["time"] and row["status"] == 200):
                receipts[parsed.path] = {key: row[key] for key in ("start", "end", "status")}
        path = "/api/runs/" + quote(spec["run"], safe="")
        if path not in receipts or path + "/artifacts" not in receipts:
            raise RuntimeError("missing real post-click HTTP 200 timing for this project's run detail or artifacts")
        screenshot = page.command("Page.captureScreenshot", format="png")["data"]
        (folder/"readable.png").write_bytes(base64.b64decode(screenshot))
        return dict(browser=version, start_ms=state["start"], readable_ms=state["ready"]["time"],
                    elapsed_ms=state["ready"]["time"]-state["start"], cells=state["ready"]["cells"],
                    wheel_events=wheel_count, http=receipts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="real Workbench HTTP origin on loopback")
    parser.add_argument("--model-result", type=Path, required=True)
    parser.add_argument("--term", required=True)
    parser.add_argument("--chromium", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    origin = urlsplit(args.origin)
    if origin.scheme != "http" or origin.hostname not in {"localhost", "127.0.0.1", "::1"} or origin.path not in {"", "/"}:
        parser.error("select a local Workbench HTTP origin")
    if args.samples <= 0:
        parser.error("samples must be positive")
    args.out.mkdir(parents=True, exist_ok=False)
    spec = specimen(args.model_result, args.term)
    slug = base64.urlsafe_b64encode(spec["project"].encode()).decode().rstrip("=")
    url = args.origin.rstrip("/") + f"/p/{slug}/graph?" + urlencode(dict(run=spec["run"], view="home"))
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in [Path(__file__), OBSERVER]}
    record(args.out/"input.json", dict(spec=spec, url=url, viewport=[1440,1000], samples=args.samples,
           driver_files_sha256=hashes,
           driver_commit=subprocess.check_output(["git","rev-parse","HEAD"], cwd=ROOT, text=True).strip()))
    for number in range(1, args.samples+1):
        require_space(args.out)
        folder = args.out / f"sample-{number:03}"
        folder.mkdir()
        try:
            outcome = measure(args.chromium.resolve(strict=True), folder, url, spec)
            if specimen(args.model_result, args.term) != spec:
                raise RuntimeError("registered model result or run input changed during sample")
        except Exception as exc:
            record(folder/"result.json", dict(status="failed", error=str(exc)))
            raise
        record(folder/"result.json", dict(status="passed", **outcome))
        print(folder, outcome["elapsed_ms"], "ms", flush=True)


if __name__ == "__main__":
    main()
