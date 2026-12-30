"""One private, bounded rendering job per download. No persistent PDF cache."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings


class ExportError(Exception):
    pass


def render_pdf(text):
    worker = Path(__file__).with_name("pdf_worker.py")
    font = settings.PRIVATE_DIR / "review.ttf"
    try:
        with tempfile.TemporaryDirectory(dir=settings.PRIVATE_DIR) as directory:
            env = {key: os.environ[key] for key in (
                "PATH", "SYSTEMROOT", "PLAYWRIGHT_BROWSERS_PATH", "HOME",
            ) if key in os.environ}
            env.update(TMPDIR=directory, TEMP=directory, TMP=directory)
            result = subprocess.run(
                [sys.executable, "-I", str(worker), str(font)],
                input=text.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=directory, env=env, timeout=45, check=True,
            )
    except (OSError, subprocess.SubprocessError):
        raise ExportError from None
    if not result.stdout.startswith(b"%PDF-") or not result.stdout.rstrip().endswith(b"%%EOF"):
        raise ExportError
    return result.stdout
