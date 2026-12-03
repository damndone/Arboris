"""Offline macOS report preview. Only a trusted executable, bundle and private job are mounted."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
import time
import zipfile

from .report_svg_helper import appkit_helper
from .sandbox import SandboxLimits

_SLOTS = BoundedSemaphore(2)
_FIGURE = re.compile(r"figures/[A-Za-z0-9._-]+\.(png|svg|pdf|jpe?g)", re.ASCII)
_LIMIT = 48 * 1024 * 1024


class ReportSourceError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _binary(env: str, name: str, runtime: str) -> Path:
    path = os.environ.get(env) or shutil.which(name)
    if path:
        candidate = Path(path).resolve()
        if not os.environ.get(env):
            bundled = candidate.parent.parent.parent / "native" / runtime
            if bundled.is_file():
                candidate = bundled.resolve()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            with candidate.open("rb") as handle:
                if not handle.read(2).startswith(b"#!"):
                    return candidate
    raise ReportSourceError("REPORT_COMPILER_UNAVAILABLE", f"Configure the installed {name} executable using {env}.")


def _run(executable: Path, arguments: list[str], job: Path, read_roots: list[Path], *, label: str) -> None:
    if platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise ReportSourceError("REPORT_COMPILER_UNAVAILABLE", "Report preview requires the macOS Seatbelt backend.")
    # sandbox-exec accepts the same argument quoting as JSON for these literal path strings.
    paths = [Path("/System/Library"), Path("/usr/lib"), Path("/Library/Fonts"), *read_roots, job]
    readable = " ".join(f"(subpath {json.dumps(str(path), ensure_ascii=False)})" for path in paths)
    binary = json.dumps(str(executable), ensure_ascii=False)
    writable = json.dumps(str(job), ensure_ascii=False)
    profile = "\n".join([
        "(version 1)", "(deny default)", '(import "system.sb")', "(deny network*)", "(allow sysctl-read)",
        f"(allow file-read-metadata file-test-existence (path-ancestors {binary}) (path-ancestors {writable}))",
        f"(allow process-exec (literal {binary}))", "(allow signal (target self))",
        f"(allow file-read* file-map-executable (literal {binary}) {readable})",
        f"(allow file-write* (subpath {writable}))", '(allow file-write-data (literal "/dev/null"))',
        '(allow file-read* (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))',
    ])
    limits = SandboxLimits(cpu_seconds=25, wall_seconds=40, output_bytes=_LIMIT)
    env = {"HOME": str(job), "TMPDIR": str(job), "TECTONIC_CACHE_DIR": str(job / "cache"),
           "TECTONIC_UNTRUSTED_MODE": "1", "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin"}
    log_path = job / "compiler-output.log"
    def child_limits():
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (limits.output_bytes, limits.output_bytes))

    with log_path.open("wb") as log:
        process = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile, str(executable), *arguments],
                                   cwd=job, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   close_fds=True, preexec_fn=child_limits)
        deadline = time.monotonic() + limits.wall_seconds
        try:
            while process.poll() is None:
                try:
                    process.wait(timeout=.3)
                except subprocess.TimeoutExpired:
                    # The Seatbelt profile denies fork. Measure the compiler itself.
                    sample = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(process.pid)],
                                            capture_output=True, text=True, timeout=2)
                    if process.poll() is not None:
                        break
                    if not sample.stdout.strip().isdigit():
                        raise ReportSourceError("REPORT_COMPILE_LIMIT", "Unable to measure compiler memory.")
                    if time.monotonic() >= deadline or int(sample.stdout) * 1024 > limits.memory_bytes:
                        raise ReportSourceError("REPORT_COMPILE_LIMIT", f"{label} exceeded its time or memory budget.")
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    if process.returncode:
        with log_path.open("rb") as log:
            log.seek(max(0, log_path.stat().st_size - 4096))
            diagnostic = log.read(4096).decode("utf-8", "replace").replace(str(job), ".")
        if "sandbox_apply:" in diagnostic:
            raise ReportSourceError("REPORT_COMPILER_UNAVAILABLE", "The host refused to start the report sandbox.")
        raise ReportSourceError("REPORT_COMPILE_FAILED", f"{label} failed (exit {process.returncode}). {diagnostic.strip()}")


def _pdf(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT:
            raise ReportSourceError("REPORT_COMPILE_FAILED", "The compiler output exceeds the PDF size limit.")
        content = stream.read()
    if not content.startswith(b"%PDF-"):
        raise ReportSourceError("REPORT_COMPILE_FAILED", "The tool did not produce a PDF.")
    return content


def render_registered_svg(data: bytes) -> bytes:
    """Draw only this registered SVG in a separate, network-denied graphics job."""
    try:
        executable = appkit_helper()
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise ReportSourceError("REPORT_COMPILER_UNAVAILABLE", str(exc)) from exc
    with TemporaryDirectory(prefix="wb-report-svg-") as temp:
        job = Path(temp).resolve()
        (job / "figure.svg").write_bytes(data)
        _run(executable, [], job, [], label="AppKit SVG rendering")
        if not (job / "figure.pdf").is_file():
            raise ReportSourceError("REPORT_COMPILE_FAILED", "AppKit did not produce the selected figure.")
        return _pdf(job / "figure.pdf")


def _repository_bundle(checkout: Path) -> Path:
    git = checkout / ".git"
    if git.is_file():
        line = git.read_text().strip()
        if line.startswith("gitdir: "):
            admin = (checkout / line.removeprefix("gitdir: ")).resolve()
            common = admin / "commondir"
            if common.is_file():
                git = (admin / common.read_text().strip()).resolve()
    return git.parent / "local" / "toolchains" / "tectonic-v33" / "bundle"


def compile_tex(source: bytes, tex_zip: bytes) -> bytes:
    configured = os.environ.get("WORKBENCH_TEX_BUNDLE")
    bundle = (Path(configured) if configured else _repository_bundle(Path(__file__).resolve().parents[2])).resolve()
    if not (bundle / "SHA256SUM").is_file():
        raise ReportSourceError("REPORT_COMPILER_UNAVAILABLE", "The offline TeX bundle is incomplete. Configure WORKBENCH_TEX_BUNDLE.")
    compiler = _binary("WORKBENCH_TECTONIC", "tectonic", "tectonic/tectonic")
    if not _SLOTS.acquire(blocking=False):
        raise ReportSourceError("REPORT_COMPILER_BUSY", "Two report previews are already running.")
    try:
        with TemporaryDirectory(prefix="wb-report-tex-") as temp:
            job = Path(temp).resolve()
            read_roots = [bundle]
            if not (bundle / "latex.fmt").is_file():
                prepared = bundle.parent / "client-cache" / "formats"
                digest = (bundle / "SHA256SUM").read_text().strip()
                if not re.fullmatch(r"[0-9a-f]{64}", digest) or not (prepared / f"{digest}-latex-33.fmt").is_file():
                    raise ReportSourceError("REPORT_COMPILER_UNAVAILABLE", "The installed TeX bundle needs its precompiled LaTeX format.")
                (job / "cache").mkdir()
                (job / "cache" / "formats").symlink_to(prepared.resolve(), target_is_directory=True)
                read_roots.append(prepared.resolve())
            (job / "figures").mkdir()
            total = 0
            has_svg = False
            with zipfile.ZipFile(io.BytesIO(tex_zip)) as archive:
                items = [item for item in archive.infolist() if _FIGURE.fullmatch(item.filename)]
                names = {item.filename.casefold() for item in items}
                if len(items) != len(names) or any(name + ".pdf" in names for name in names if name.endswith(".svg")):
                    raise ReportSourceError("REPORT_SOURCE_INVALID", "Figure names overlap in this preview package.")
                for item in items:
                    total += item.file_size
                    if item.file_size > _LIMIT or total > 2 * _LIMIT:
                        raise ReportSourceError("REPORT_COMPILE_LIMIT", "The selected figures exceed the preview budget.")
                    data = archive.read(item)
                    (job / item.filename).write_bytes(data)
                    if item.filename.endswith(".svg"):
                        has_svg = True
                        derivative = render_registered_svg(data)
                        total += len(derivative)
                        if total > 2 * _LIMIT:
                            raise ReportSourceError("REPORT_COMPILE_LIMIT", "The rendered figures exceed the preview budget.")
                        (job / (item.filename + ".pdf")).write_bytes(derivative)
            if has_svg:
                # graphicx reads the original filename from the editable source. Direct
                # its dimension reader and PDF backend to the same-rendering derivative.
                (job / "source.tex").write_bytes(source)
                (job / "report.tex").write_text(
                    r"\makeatletter\AddToHook{package/graphicx/after}{"
                    r"\def\Gread@wbsvg{\def\Gin@ext{.svg.pdf}\Gread@pdf}"
                    r"\let\Ginclude@wbsvg\Ginclude@pdf"
                    r"\DeclareGraphicsRule{.svg}{wbsvg}{.svg.pdf}{\noexpand\Gin@base.svg.pdf}}"
                    r"\makeatother\input{source.tex}" + "\n")
            else:
                (job / "report.tex").write_bytes(source)
            _run(compiler, ["--untrusted", "--only-cached", "--bundle", str(bundle), "--reruns", "1",
                            "report.tex"], job, read_roots, label="LaTeX")
            if not (job / "report.pdf").is_file():
                raise ReportSourceError("REPORT_COMPILE_FAILED", "LaTeX did not produce a PDF.")
            return _pdf(job / "report.pdf")
    finally:
        _SLOTS.release()
