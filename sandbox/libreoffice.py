"""Headless LibreOffice runner for the sandbox.

Problems with calling ``libreoffice --headless`` directly, all seen in the first version:

* Two conversions at once share the default user profile. The second one exits quietly
  without writing anything, so the agent was told "conversion failed" for no visible reason.
  The same clash happens when a LibreOffice window is open on the desktop.
* ``subprocess.run`` inside an ``async def`` froze the whole FastAPI event loop, including
  the browser API, for the length of the conversion.
* A hung soffice process was never killed and left lock files behind.

This module uses one dedicated profile directory, serialises runs with a lock, runs the
blocking call in a worker thread, kills the whole process group on timeout, and checks that
the output file is new and non-empty before reporting success.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path


class LibreOfficeError(RuntimeError):
    pass


SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")
PROFILE = Path(os.environ.get("XALGV_LO_PROFILE", str(Path(tempfile.gettempdir()) / "xalgv-lo-profile")))
DEFAULT_TIMEOUT = int(os.environ.get("XALGV_LO_TIMEOUT", "120"))
_lock = threading.Lock()

# target name -> (output extension, --convert-to argument)
FORMATS: dict[str, tuple[str, str]] = {
    "pdf": ("pdf", "pdf"),
    "docx": ("docx", "docx"),
    "doc": ("doc", "doc"),
    "odt": ("odt", "odt"),
    "rtf": ("rtf", "rtf"),
    "txt": ("txt", "txt:Text (encoded):UTF8"),
    "html": ("html", "html"),
    "xlsx": ("xlsx", "xlsx"),
    "xls": ("xls", "xls"),
    "ods": ("ods", "ods"),
    "csv": ("csv", "csv:Text - txt - csv (StarCalc):44,34,76,1"),
    "pptx": ("pptx", "pptx"),
    "ppt": ("ppt", "ppt"),
    "odp": ("odp", "odp"),
    "png": ("png", "png"),
}

INPUT_SUFFIXES = {".docx", ".doc", ".odt", ".rtf", ".txt", ".html", ".htm", ".md", ".xlsx", ".xls", ".ods", ".csv",
                  ".pptx", ".ppt", ".odp", ".pdf"}


def available() -> bool:
    return SOFFICE is not None


def version() -> str | None:
    if not SOFFICE:
        return None
    try:
        out = subprocess.run([SOFFICE, "--version"], capture_output=True, text=True, timeout=30,
                             env=_env()).stdout.strip()
        return out or None
    except (OSError, subprocess.SubprocessError):
        return None


def _env() -> dict[str, str]:
    env = dict(os.environ)
    home = Path(env.get("HOME", "/tmp"))
    if not os.access(home, os.W_OK):
        env["HOME"] = tempfile.gettempdir()
    env.setdefault("SAL_USE_VCLPLUGIN", "svp")  # No X display needed for conversions.
    return env


def _clear_locks(directory: Path) -> None:
    for pattern in (".~lock.*#",):
        for stale in directory.glob(pattern):
            stale.unlink(missing_ok=True)
    (PROFILE / "user" / ".lock").unlink(missing_ok=True)


def convert(source: Path, target: str, out_dir: Path, *, timeout: int = DEFAULT_TIMEOUT) -> Path:
    """Convert ``source`` to ``target`` (a key of FORMATS) inside ``out_dir`` and return the new file."""
    if not SOFFICE:
        raise LibreOfficeError("LibreOffice is not installed (soffice not found on PATH)")
    target = target.lower().lstrip(".")
    if target not in FORMATS:
        raise LibreOfficeError(f"Unsupported target format '{target}'. Choose one of: {', '.join(sorted(FORMATS))}")
    if not source.is_file():
        raise LibreOfficeError(f"Source file not found: {source}")
    if source.suffix.lower() not in INPUT_SUFFIXES:
        raise LibreOfficeError(f"Unsupported source type '{source.suffix}'")
    extension, spec = FORMATS[target]
    out_dir.mkdir(parents=True, exist_ok=True)
    expected = out_dir / f"{source.stem}.{extension}"
    if expected.resolve() == source.resolve():
        raise LibreOfficeError("Output would overwrite the source file; choose a different output directory")
    command = [
        SOFFICE, f"-env:UserInstallation={PROFILE.as_uri()}", "--headless", "--invisible", "--norestore",
        "--nolockcheck", "--nodefault", "--nologo", "--nofirststartwizard",
        "--convert-to", spec, "--outdir", str(out_dir), str(source),
    ]
    PROFILE.mkdir(parents=True, exist_ok=True)
    with _lock:
        started = time.time() - 1
        expected.unlink(missing_ok=True)  # A stale file must never be mistaken for fresh output.
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=_env(), start_new_session=True)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            _clear_locks(source.parent)
            raise LibreOfficeError(f"LibreOffice timed out after {timeout}s converting {source.name}") from None
        _clear_locks(source.parent)
    if not expected.is_file() or expected.stat().st_size == 0 or expected.stat().st_mtime < started:
        detail = (stderr or stdout or "").strip()[:600]
        raise LibreOfficeError(f"LibreOffice produced no output (exit {process.returncode}). {detail}")
    return expected

