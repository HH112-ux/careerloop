#!/usr/bin/env python3
"""Build the self-contained CareerLoop M8 internal beta archives."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path


DEFAULT_VERSION = "careerloop-m8-internal-beta.4"
DEFAULT_TAG = "m8-internal-beta.4"
DEFAULT_BASE = "0a83c0a900b86d5f1da3809677033a13697cfeeb"

WHEEL_TARGETS: dict[str, dict[str, list[str]]] = {
    "windows-x64-cp312": {
        "pip_args": [
            "--platform",
            "win_amd64",
            "--python-version",
            "3.12",
            "--implementation",
            "cp",
            "--abi",
            "cp312",
        ],
        # pip evaluates environment markers on the build host, so Windows-only
        # runtime requirements must be requested explicitly. Reviewing the base
        # dependency metadata for requirements.txt found tzdata as the only
        # Windows-only transitive requirement (Django, psycopg, and tzlocal).
        "extra_requirements": ["tzdata==2026.6"],
    },
    "macos-arm64-cp312": {
        "pip_args": [
            "--platform",
            "macosx_13_0_arm64",
            "--platform",
            "macosx_11_0_arm64",
            "--platform",
            "macosx_10_13_universal2",
            "--python-version",
            "3.12",
            "--implementation",
            "cp",
            "--abi",
            "cp312",
        ],
        "extra_requirements": [],
    },
}

FORBIDDEN_NAMES = {
    ".git",
    ".private",
    ".venv",
    ".env",
    "snapshot",
    "evidence",
    "__pycache__",
}
FORBIDDEN_SUFFIXES = (".sqlite3", ".log", ".pem", ".key", ".dump", ".pyc", ".pyo")
LOCAL_PATH_PATTERNS = (
    re.compile(r"/Users/[A-Za-z0-9._-]+/"),
    re.compile(r"/home/[A-Za-z0-9._-]+/"),
    re.compile(r"[A-Za-z]:\\Users\\[A-Za-z0-9._ -]+\\", re.IGNORECASE),
)
PRIVATE_KEY_MARKERS = (
    b"-----BEGIN " + b"PRIVATE KEY-----",
    b"-----BEGIN " + b"RSA PRIVATE KEY-----",
    b"-----BEGIN " + b"EC PRIVATE KEY-----",
)


class BuildError(RuntimeError):
    pass


def git_output(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise BuildError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def normalize_text(data: bytes) -> str:
    return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def write_normalized(path: Path, source: Path, *, crlf: bool = False) -> None:
    text = normalize_text(source.read_bytes())
    if crlf:
        text = text.replace("\n", "\r\n")
        payload = text.encode("utf-8")
    else:
        payload = text.encode("utf-8")
    path.write_bytes(payload)


def extract_git_archive(repo: Path, ref: str, stage: Path) -> None:
    result = subprocess.run(
        ["git", "archive", "--format=tar", ref],
        cwd=repo,
        capture_output=True,
    )
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise BuildError(message or f"git archive {ref} failed")
    with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
        archive.extractall(stage, filter="data")


def overlay_package_files(stage: Path, version: str, tag: str, commit: str, base: str) -> None:
    beta_dir = stage / "release" / "beta"
    for name in ("start-beta.cmd", "start-beta.ps1"):
        write_normalized(beta_dir / name, beta_dir / name, crlf=True)
    for name in (
        "start-local.sh",
        "start-beta.py",
        "build-package.sh",
        "build-package.py",
        "seed_beta.py",
        "smoke_beta.py",
    ):
        write_normalized(beta_dir / name, beta_dir / name)
    write_normalized(stage / "start-beta.py", beta_dir / "start-beta.py")
    write_normalized(stage / "start-beta.cmd", beta_dir / "start-beta.cmd", crlf=True)
    write_normalized(stage / "start-beta.ps1", beta_dir / "start-beta.ps1", crlf=True)
    write_normalized(stage / "start-beta.sh", beta_dir / "start-local.sh")
    write_normalized(stage / "INVITE.md", stage / "docs" / "14-m8-internal-beta.md")
    version_text = (
        f"version={version}\n"
        f"tag={tag}\n"
        f"commit={commit}\n"
        f"base={base}\n"
    )
    (stage / "VERSION.txt").write_bytes(version_text.encode("utf-8"))


def parse_wheel_targets(raw: str) -> list[str]:
    if not raw.strip():
        return []
    if raw.strip().lower() == "all":
        return list(WHEEL_TARGETS)
    targets: list[str] = []
    for item in raw.split(","):
        target = item.strip()
        if not target:
            continue
        if target not in WHEEL_TARGETS:
            known = ", ".join(WHEEL_TARGETS)
            raise BuildError(f"Unknown wheel target {target!r}; expected one of: {known}")
        if target not in targets:
            targets.append(target)
    return targets


def validate_wheelhouse(directory: Path, target: str) -> int:
    wheels = sorted(directory.glob("*.whl"))
    if len(wheels) < 10:
        raise BuildError(f"{target}: wheelhouse is incomplete ({len(wheels)} wheels)")
    extras = [path.name for path in directory.iterdir() if path.suffix != ".whl"]
    if extras:
        raise BuildError(f"{target}: unexpected non-wheel files: {', '.join(extras)}")
    for wheel in wheels:
        lower = wheel.name.lower()
        if lower.endswith("-none-any.whl"):
            continue
        if target.startswith("windows-") and "win_amd64" not in lower:
            raise BuildError(f"{target}: mismatched wheel {wheel.name}")
        if target.startswith("macos-") and "macosx" not in lower:
            raise BuildError(f"{target}: mismatched wheel {wheel.name}")
    if target.startswith("windows-") and not any(
        wheel.name.lower().startswith("tzdata-") for wheel in wheels
    ):
        raise BuildError(f"{target}: missing Windows runtime dependency tzdata")
    return len(wheels)


def download_wheelhouses(stage: Path, targets: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    requirements = stage / "requirements.txt"
    if not requirements.is_file():
        raise BuildError("requirements.txt is missing from the staged package")
    for target in targets:
        directory = stage / "wheelhouse" / target
        directory.mkdir(parents=True, exist_ok=True)
        print(f"Downloading {target} wheels ...", flush=True)
        command = [
            sys.executable,
            "-m",
            "pip",
            "download",
            "--disable-pip-version-check",
            "--only-binary=:all:",
            *WHEEL_TARGETS[target]["pip_args"],
            "-r",
            str(requirements),
            *WHEEL_TARGETS[target]["extra_requirements"],
            "-d",
            str(directory),
        ]
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            detail = (result.stdout + "\n" + result.stderr).strip()
            raise BuildError(f"{target}: pip download failed\n{detail}")
        counts[target] = validate_wheelhouse(directory, target)
        print(f"Downloaded {counts[target]} {target} wheels.", flush=True)
    return counts


def read_local_secret_values(repo: Path) -> list[bytes]:
    values: list[bytes] = []
    private_dir = repo / ".private"
    for name in ("DJANGO_SECRET_KEY", "MODEL_ENCRYPTION_KEY"):
        path = private_dir / name
        if path.is_file():
            value = path.read_bytes().strip()
            if len(value) >= 16:
                values.append(value)
    credentials = private_dir / "beta-credentials.txt"
    if credentials.is_file():
        for line in credentials.read_text(encoding="utf-8", errors="replace").splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() == "BETA_PASSWORD" and len(value) >= 12:
                values.append(value.encode("utf-8"))
    return values


def audit_package(stage: Path, repo: Path, version: str) -> None:
    forbidden_paths: list[str] = []
    for path in stage.rglob("*"):
        rel = path.relative_to(stage)
        if path.is_symlink():
            raise BuildError(f"Refusing symlink in package: {rel.as_posix()}")
        if path.name in FORBIDDEN_NAMES:
            forbidden_paths.append(rel.as_posix())
        if path.is_file() and path.name != ".env.example":
            if any(path.name.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES) or ".sqlite3" in path.name:
                forbidden_paths.append(rel.as_posix())
    if forbidden_paths:
        raise BuildError(
            "Forbidden package content:\n" + "\n".join(sorted(forbidden_paths))
        )

    forbidden_values = [
        str(repo.resolve()).encode("utf-8"),
        str(Path.home().resolve()).encode("utf-8"),
        *read_local_secret_values(repo),
        *PRIVATE_KEY_MARKERS,
    ]
    for path in stage.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(stage)
        if rel.parts and rel.parts[0] == "wheelhouse":
            continue
        if path.stat().st_size > 8 * 1024 * 1024:
            continue
        payload = path.read_bytes()
        if b"\x00" in payload[:4096]:
            continue
        for value in forbidden_values:
            if value and value in payload:
                raise BuildError(
                    f"Private/local content detected in package file: {rel.as_posix()}"
                )
        text = payload.decode("utf-8", "ignore")
        for pattern in LOCAL_PATH_PATTERNS:
            if pattern.search(text):
                raise BuildError(
                    f"Local absolute path detected in package file: {rel.as_posix()}"
                )

    version_file = stage / "VERSION.txt"
    if version not in version_file.read_text(encoding="utf-8"):
        raise BuildError("VERSION.txt does not match the requested version")


def desired_mode(path: Path, stage: Path) -> int:
    if path.is_dir():
        return 0o755
    rel = path.relative_to(stage).as_posix()
    if path.suffix == ".sh" or rel == "manage.py" or rel == "start-beta.py":
        return 0o755
    if rel.startswith("release/beta/") and path.suffix == ".py":
        return 0o755
    return 0o644


def archive_entries(stage: Path, version: str) -> list[tuple[Path, str]]:
    entries = [(stage, version)]
    for path in sorted(stage.rglob("*"), key=lambda item: item.relative_to(stage).as_posix()):
        rel = path.relative_to(stage).as_posix()
        entries.append((path, f"{version}/{rel}"))
    return entries


def build_tar(stage: Path, output: Path, version: str, commit_timestamp: int) -> None:
    with output.open("wb") as raw:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=raw,
            compresslevel=6,
            mtime=commit_timestamp,
        ) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                for path, arcname in archive_entries(stage, version):
                    info = archive.gettarinfo(str(path), arcname=arcname)
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mtime = commit_timestamp
                    info.mode = desired_mode(path, stage)
                    if path.is_dir():
                        archive.addfile(info)
                    else:
                        with path.open("rb") as handle:
                            archive.addfile(info, handle)


def build_zip(stage: Path, output: Path, version: str, commit_timestamp: int) -> None:
    zip_time = time.gmtime(max(commit_timestamp, 315532800))[:6]
    with zipfile.ZipFile(
        output,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
    ) as archive:
        for path, arcname in archive_entries(stage, version):
            is_dir = path.is_dir()
            name = arcname + "/" if is_dir else arcname
            info = zipfile.ZipInfo(name, date_time=zip_time)
            info.create_system = 3
            mode = desired_mode(path, stage)
            info.external_attr = (mode & 0xFFFF) << 16
            if is_dir:
                info.external_attr |= 0x10
                archive.writestr(info, b"")
            else:
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes(), compresslevel=6)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build(args: argparse.Namespace) -> None:
    repo = Path(args.repo).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve()
    version = args.version
    tag = args.tag
    commit = git_output(repo, "rev-parse", f"{args.ref}^{{commit}}")
    commit_timestamp = int(git_output(repo, "show", "-s", "--format=%ct", commit))
    wheel_targets = parse_wheel_targets(args.wheel_platforms)

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="careerloop-beta-") as temporary:
        temp_root = Path(temporary)
        stage = temp_root / version
        stage.mkdir(parents=True, exist_ok=True)
        extract_git_archive(repo, args.ref, stage)
        overlay_package_files(stage, version, tag, commit, args.base)
        wheel_counts = download_wheelhouses(stage, wheel_targets)
        audit_package(stage, repo, version)

        tar_path = out_dir / f"{version}.tar.gz"
        zip_path = out_dir / f"{version}.zip"
        build_tar(stage, tar_path, version, commit_timestamp)
        build_zip(stage, zip_path, version, commit_timestamp)
        tar_hash = sha256_file(tar_path)
        zip_hash = sha256_file(zip_path)
        checksum_path = out_dir / f"{version}.sha256"
        checksum_path.write_text(
            f"{tar_hash}  {tar_path.name}\n{zip_hash}  {zip_path.name}\n",
            encoding="utf-8",
            newline="\n",
        )
        wheel_summary = (
            ", ".join(f"{name}={count}" for name, count in wheel_counts.items())
            if wheel_counts
            else "none"
        )
        print(f"Built {tar_path}", flush=True)
        print(f"Built {zip_path}", flush=True)
        print(f"Wheels: {wheel_summary}", flush=True)
        print(checksum_path.read_text(encoding="utf-8"), end="", flush=True)


def main() -> int:
    default_repo = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=str(default_repo))
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--version", default=os.getenv("BETA_VERSION", DEFAULT_VERSION))
    parser.add_argument("--tag", default=os.getenv("BETA_TAG", DEFAULT_TAG))
    parser.add_argument("--base", default=os.getenv("BETA_BASE_COMMIT", DEFAULT_BASE))
    parser.add_argument("--out", default=str(default_repo / ".private" / "dist"))
    parser.add_argument(
        "--wheel-platforms",
        default=os.getenv("BETA_WHEEL_PLATFORMS", ""),
        help="Comma-separated targets or 'all': windows-x64-cp312, macos-arm64-cp312",
    )
    args = parser.parse_args()
    try:
        build(args)
    except BuildError as exc:
        print(f"错误：{exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
