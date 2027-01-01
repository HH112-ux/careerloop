#!/usr/bin/env python3
"""Cross-platform launcher for the self-contained CareerLoop internal beta."""
from __future__ import annotations

import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path


MIN_PYTHON = (3, 12)
DEFAULT_VERSION = "careerloop-m8-internal-beta.3"
DEFAULT_TAG = "m8-internal-beta.3"
IMPORT_CHECK = (
    "import django, cryptography, pdfplumber, pypdf, apscheduler, "
    "truststore, playwright, fontTools"
)


def configure_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, OSError, ValueError):
            pass


def info(message: str = "") -> None:
    print(message, flush=True)


def fail(message: str) -> None:
    print(f"错误：{message}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def find_root() -> Path:
    script_dir = Path(__file__).resolve().parent
    if (script_dir / "manage.py").is_file():
        return script_dir
    if len(script_dir.parents) >= 2:
        repo_root = script_dir.parents[1]
        if (repo_root / "manage.py").is_file():
            return repo_root
    fail("找不到 manage.py；请在解压后的内测包目录中运行启动器。")
    raise AssertionError("unreachable")


def read_version_metadata(root: Path) -> dict[str, str]:
    metadata = {
        "version": DEFAULT_VERSION,
        "tag": DEFAULT_TAG,
        "commit": "",
        "base": "",
    }
    version_file = root / "VERSION.txt"
    if not version_file.is_file():
        return metadata
    try:
        lines = version_file.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        fail(f"无法读取 VERSION.txt：{exc}")
    for line in lines:
        key, separator, value = line.partition("=")
        if separator and key.strip() in metadata:
            metadata[key.strip()] = value.strip()
    return metadata


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


def tail(text: str, limit: int = 2500) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[-limit:]


def run_process(
    command: list[str],
    *,
    root: Path,
    env: dict[str, str],
    capture: bool = False,
) -> subprocess.CompletedProcess[str] | None:
    kwargs: dict[str, object] = {}
    if capture:
        kwargs.update(
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    try:
        return subprocess.run(command, cwd=root, env=env, **kwargs)
    except OSError:
        return None


def python_works(python_path: Path, code: str) -> bool:
    result = run_process(
        [str(python_path), "-c", code],
        root=python_path.parent,
        env=child_env(),
        capture=True,
    )
    return result is not None and result.returncode == 0


def inspect_python(python_path: Path) -> dict[str, object]:
    code = (
        "import json, platform, struct, sys; "
        "print(json.dumps({"
        "'major': sys.version_info.major, "
        "'minor': sys.version_info.minor, "
        "'platform': sys.platform, "
        "'machine': platform.machine(), "
        "'bits': struct.calcsize('P') * 8"
        "}))"
    )
    result = run_process(
        [str(python_path), "-c", code],
        root=Path.cwd(),
        env=child_env(),
        capture=True,
    )
    if result is None or result.returncode != 0:
        detail = result.stderr.strip() if result is not None else "无法执行解释器"
        fail(f"独立虚拟环境不可用：{detail or '解释器执行失败'}。请删除 .venv 后重试。")
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        fail(f"无法识别 .venv 中的 Python 环境：{exc}。请删除 .venv 后重试。")
    raise AssertionError("unreachable")


def ensure_venv(root: Path) -> tuple[Path, dict[str, object]]:
    if sys.version_info < MIN_PYTHON:
        fail(
            f"需要 Python 3.12 或更高版本，当前为 "
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}。"
        )

    venv_dir = root / ".venv"
    if os.name == "nt":
        venv_python = venv_dir / "Scripts" / "python.exe"
    else:
        venv_python = venv_dir / "bin" / "python"

    if not venv_dir.exists():
        info("正在创建独立虚拟环境 .venv ...")
        result = run_process(
            [sys.executable, "-m", "venv", str(venv_dir)],
            root=root,
            env=child_env(),
        )
        if result is None or result.returncode != 0:
            fail(
                "无法创建虚拟环境 .venv。请确认 Python 3.12 已包含 venv 与 ensurepip；"
                "Linux 可能需要安装 python3.12-venv。"
            )
    if not venv_python.is_file():
        fail(
            "检测到不完整或来自其他系统的 .venv（缺少虚拟环境 Python 可执行文件）。"
            "请删除解压目录中的 .venv 后重新运行。"
        )
    if not python_works(venv_python, "import sys; raise SystemExit(0)"):
        fail("检测到不可用的 .venv。请删除解压目录中的 .venv 后重新运行。")

    python_info = inspect_python(venv_python)
    version = (int(python_info["major"]), int(python_info["minor"]))
    if version < MIN_PYTHON:
        fail("虚拟环境中的 Python 低于 3.12；请删除 .venv 并使用 Python 3.12 重新运行。")

    if python_info["platform"] == "win32" and python_info["bits"] != 64:
        fail("Windows 内测包需要 64 位 Python 3.12（Windows x64），检测到 32 位解释器。")
    return venv_python, python_info


def wheel_platform_key(python_info: dict[str, object]) -> str | None:
    version = (int(python_info["major"]), int(python_info["minor"]))
    if version != (3, 12) or python_info["bits"] != 64:
        return None
    machine = str(python_info["machine"]).lower()
    if python_info["platform"] == "win32" and machine in {"amd64", "x86_64"}:
        return "windows-x64-cp312"
    if python_info["platform"] == "darwin" and machine in {"arm64", "aarch64"}:
        return "macos-arm64-cp312"
    return None


def pip_command(python_path: Path, root: Path) -> tuple[list[str] | None, bool]:
    result = run_process(
        [str(python_path), "-m", "pip", "--version"],
        root=root,
        env=child_env(),
        capture=True,
    )
    if result is not None and result.returncode == 0:
        return [str(python_path), "-m", "pip", "install"], True

    uv_path = shutil.which("uv")
    if uv_path:
        return [uv_path, "pip", "install", "--python", str(python_path)], False

    info("虚拟环境缺少 pip，尝试使用 ensurepip 初始化...")
    bootstrap = run_process(
        [str(python_path), "-m", "ensurepip", "--upgrade"],
        root=root,
        env=child_env(),
    )
    if bootstrap is not None and bootstrap.returncode == 0:
        result = run_process(
            [str(python_path), "-m", "pip", "--version"],
            root=root,
            env=child_env(),
            capture=True,
        )
        if result is not None and result.returncode == 0:
            return [str(python_path), "-m", "pip", "install"], True
    return None, True


def install_requirements(
    python_path: Path,
    root: Path,
    python_info: dict[str, object],
) -> None:
    if python_works(python_path, IMPORT_CHECK):
        return

    requirements = root / "requirements.txt"
    if not requirements.is_file():
        fail("内测包缺少 requirements.txt，无法安装依赖。")

    base_command, uses_pip = pip_command(python_path, root)
    if base_command is None:
        fail(
            "虚拟环境缺少可用的 pip，且 ensurepip 初始化失败。"
            "请重新安装包含 pip/ensurepip 的 Python 3.12，或安装 uv 后重试。"
        )

    def command_for(arguments: list[str]) -> list[str]:
        if uses_pip:
            return [*base_command, "--disable-pip-version-check", *arguments]
        return [*base_command, *arguments]

    offline_output = ""
    platform_key = wheel_platform_key(python_info)
    if platform_key:
        wheel_dir = root / "wheelhouse" / platform_key
        if wheel_dir.is_dir() and any(wheel_dir.glob("*.whl")):
            info(f"正在使用内置离线依赖安装（{platform_key}）...")
            offline_result = run_process(
                command_for(
                    [
                        "--no-index",
                        "--no-cache-dir",
                        "--find-links",
                        str(wheel_dir),
                        "-r",
                        str(requirements),
                    ]
                ),
                root=root,
                env=child_env(),
                capture=True,
            )
            if offline_result is not None and offline_result.returncode == 0:
                info(f"已使用内置离线依赖安装完成（{platform_key}）。")
                if not python_works(python_path, IMPORT_CHECK):
                    fail("离线依赖安装完成，但关键模块仍无法导入。请删除 .venv 后重试。")
                return
            if offline_result is not None:
                offline_output = (
                    (offline_result.stdout or "") + (offline_result.stderr or "")
                )
            info("内置离线依赖不可用或安装失败，将尝试从 PyPI 在线安装。")

    info("正在从 PyPI 在线安装公开依赖 ...")
    online_result = run_process(
        command_for(["-r", str(requirements)]),
        root=root,
        env=child_env(),
    )
    if online_result is None or online_result.returncode != 0:
        code = "无法启动 pip" if online_result is None else str(online_result.returncode)
        details = []
        if offline_output.strip():
            details.append(f"离线安装输出：\n{tail(offline_output)}")
        if os.environ.get("PIP_NO_INDEX"):
            details.append("当前设置了 PIP_NO_INDEX；如需在线安装请先取消该环境变量。")
        details_text = ("\n\n" + "\n\n".join(details)) if details else ""
        fail(
            "Windows/Linux/macOS 依赖安装失败。请检查网络可访问 https://pypi.org/simple/ "
            "及代理设置，或使用 CPython 3.12 x64 配合包内对应平台 wheelhouse；"
            f"在线安装退出码：{code}。{details_text}"
        )
    if not python_works(python_path, IMPORT_CHECK):
        fail("在线依赖安装完成，但关键模块仍无法导入。请删除 .venv 后重试。")
    info("已从 PyPI 在线安装依赖。")


def create_or_read_credentials(
    private_dir: Path,
) -> tuple[str, str, Path]:
    try:
        private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            private_dir.chmod(0o700)
        except OSError:
            pass
    except OSError as exc:
        fail(f"无法创建独立数据目录 {private_dir}：{exc}")

    credentials_path = private_dir / "beta-credentials.txt"
    if not credentials_path.is_file():
        account = os.environ.get("BETA_ACCOUNT", "beta.tester").strip()
        password = os.environ.get("BETA_PASSWORD", "")
        if not password:
            password = secrets.token_urlsafe(16)
        if not account or "\n" in account or "\r" in account:
            fail("BETA_ACCOUNT 不能为空且不能包含换行。")
        if not password or "\n" in password or "\r" in password:
            fail("BETA_PASSWORD 不能为空且不能包含换行。")
        payload = f"BETA_ACCOUNT={account}\nBETA_PASSWORD={password}\n"
        try:
            descriptor = os.open(
                credentials_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
            try:
                credentials_path.chmod(0o600)
            except OSError:
                pass
        except FileExistsError:
            pass
        except OSError as exc:
            fail(f"无法写入凭据文件 {credentials_path}：{exc}")

    try:
        content = credentials_path.read_text(encoding="utf-8")
    except OSError as exc:
        fail(f"无法读取凭据文件 {credentials_path}：{exc}")

    values: dict[str, str] = {}
    for line in content.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value
    account = values.get("BETA_ACCOUNT", "").strip()
    password = values.get("BETA_PASSWORD", "")
    if not account or not password:
        fail(
            f"凭据文件 {credentials_path} 缺少 BETA_ACCOUNT 或 BETA_PASSWORD。"
            "请删除该文件后重新运行以生成新凭据。"
        )
    return account, password, credentials_path


def select_port() -> int:
    requested = os.environ.get("BETA_PORT", "").strip()
    if requested:
        if not requested.isdigit():
            fail("BETA_PORT 应为 1-65535 的整数。")
        port = int(requested)
        if not 1 <= port <= 65535:
            fail("BETA_PORT 应为 1-65535 的整数。")
        candidates = [port]
    else:
        candidates = list(range(18901, 18941))

    for port in candidates:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port

    if requested:
        fail(f"BETA_PORT={requested} 已被占用或无法绑定到 127.0.0.1。")
    fail("没有可用的本机内测端口（127.0.0.1:18901-18940）。请关闭占用端口的程序后重试。")
    raise AssertionError("unreachable")


def run_checked(
    label: str,
    command: list[str],
    *,
    root: Path,
    env: dict[str, str],
) -> None:
    info(f"{label} ...")
    result = run_process(command, root=root, env=env)
    if result is None:
        fail(f"{label}失败：无法执行命令。")
    if result.returncode != 0:
        fail(f"{label}失败（退出码 {result.returncode}）。")


def main() -> int:
    configure_output()
    root = find_root()
    os.chdir(root)
    metadata = read_version_metadata(root)
    version_label = metadata.get("version") or DEFAULT_VERSION
    commit_label = metadata.get("commit", "")
    info(f"CareerLoop M8 内测包启动器（{version_label}）")
    if commit_label:
        info(f"提交：{commit_label}")

    venv_python, python_info = ensure_venv(root)
    install_requirements(venv_python, root, python_info)

    private_dir = root / ".private"
    account, password, credentials_path = create_or_read_credentials(private_dir)
    port = select_port()

    server_env = child_env(
        {
            "DB_ENGINE": "sqlite",
            "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost,[::1]",
            "BETA_ACCOUNT": account,
            "BETA_PASSWORD": password,
        }
    )

    run_checked(
        "正在初始化独立 SQLite 数据库",
        [str(venv_python), "manage.py", "migrate", "--noinput"],
        root=root,
        env=server_env,
    )
    run_checked(
        "正在检查 Django 配置",
        [str(venv_python), "manage.py", "check"],
        root=root,
        env=server_env,
    )
    run_checked(
        "正在写入合成测试数据",
        [str(venv_python), "release/beta/seed_beta.py"],
        root=root,
        env=server_env,
    )

    base_url = f"http://127.0.0.1:{port}"
    info("")
    info("CareerLoop M8 内测包已启动")
    info(f"  版本: {version_label}")
    info(f"  地址: {base_url}/")
    info(f"  演示入口: {base_url}/demo/")
    info(f"  测试账号: {account}")
    info(f"  测试密码: {password}")
    info(f"  凭据文件: {credentials_path}")
    info("  停止方式: 在本终端按 Ctrl+C")
    info("")

    try:
        server = subprocess.Popen(
            [
                str(venv_python),
                "manage.py",
                "runserver",
                f"127.0.0.1:{port}",
                "--noreload",
            ],
            cwd=root,
            env=server_env,
        )
    except OSError as exc:
        fail(f"无法启动本机服务：{exc}")

    try:
        return_code = server.wait()
    except KeyboardInterrupt:
        info("\n正在停止 CareerLoop 本机服务 ...")
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        info("服务已停止。")
        return 0

    if return_code != 0:
        print(f"错误：本机服务异常退出（退出码 {return_code}）。", file=sys.stderr, flush=True)
    return return_code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr, flush=True)
        raise SystemExit(130)
