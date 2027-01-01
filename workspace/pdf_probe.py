"""Bounded page diagnostics for uploads already rejected on size."""
import subprocess
import sys
from io import BytesIO

# Diagnostic budget only. Never use it to authorize an import.
MAX_PROBE_BYTES = 8 * 1024 * 1024


def probe_pages(upload) -> int | None:
    if upload.size > MAX_PROBE_BYTES:
        return None
    try:
        header = upload.read(5)
        if header != b"%PDF-":
            return None
        data = header + upload.read(upload.size - len(header) + 1)
        if len(data) != upload.size:
            return None
        result = subprocess.run(
            [sys.executable, "-I", "-B", __file__], input=data, timeout=2,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={},
        )
        if result.returncode == 0 and result.stdout.isdigit():
            return int(result.stdout) or None
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        upload.seek(0)
    return None


def _count_pages():
    # Darwin aliases RLIMIT_AS to RSS. Only apply an address-space cap on Linux.
    if sys.platform == "linux":
        import resource

        current, hard = resource.getrlimit(resource.RLIMIT_AS)
        budget = 256 * 1024 * 1024
        if current == resource.RLIM_INFINITY or current > budget:
            resource.setrlimit(resource.RLIMIT_AS, (budget, hard))

    from pypdf import PdfReader, apply_configuration

    data = sys.stdin.buffer.read(MAX_PROBE_BYTES + 1)
    if len(data) > MAX_PROBE_BYTES:
        return
    # Walk the page tree. A declared /Count alone is unreliable.
    with apply_configuration(
        page_tree_maximum_entries=512, page_tree_maximum_depth=32,
        page_tree_maximum_page_entries=8192, array_maximum_element_count=8192,
        dictionary_maximum_element_count=4096, maximum_declared_stream_length=MAX_PROBE_BYTES,
        stream_decoding_work_maximum_length=MAX_PROBE_BYTES, zlib_maximum_output_length=MAX_PROBE_BYTES,
        jbig2dec_binary=None,
    ):
        reader = PdfReader(
            BytesIO(data), strict=True, xref_stream_maximum_entries=8192,
            xref_rebuild_maximum_entries=8192, root_object_recovery_limit=0,
        )
        if not reader.is_encrypted:
            sys.stdout.write(str(len(reader.pages)))


if __name__ == "__main__":
    _count_pages()
