"""本地工作区。沿用 MoneyPrinterTurbo 的内容指纹、原子写入和进程锁。"""

import hashlib
import json
import os
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("VIDEO_AGENT_DATA") or ROOT / "data").resolve()
ASSETS = DATA / "assets"
TASKS = DATA / "tasks"
SETTINGS = DATA / "settings.json"


class ProjectError(ValueError):
    pass


def read(path, default=None):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProjectError(f"无法读取 {path.name}，请检查文件或从备份恢复。") from exc


def save_upload(upload):
    extension = Path(upload.name).suffix.lower()
    if extension not in {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".mov",
        ".mp4",
        ".webm",
        ".wav",
        ".mp3",
        ".m4a",
        ".aac",
        ".flac",
    }:
        raise ProjectError("文件格式不支持。")
    data = upload.getbuffer()
    path = ASSETS / (hashlib.sha256(data).hexdigest() + extension)
    if not path.exists():
        ASSETS.mkdir(parents=True, exist_ok=True)
        with staging(path) as temp:
            temp.write_bytes(data)
    return path.name


@contextmanager
def staging(destination):
    """临时文件与目标同目录，只有处理成功才发布。"""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f".{uuid4().hex}{destination.suffix}")
    try:
        yield temp
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


def output_folder(value):
    if not value:
        raise ProjectError("请先在右上角「保存位置」选择成片文件夹。")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise ProjectError("请重新选择本机文件夹。")
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=path):
        pass
    return path


def pick_file(extensions):
    """本地单机模式的备用选择器。仅接收 Windows 对话框返回的文件。"""
    pattern = ";".join("*." + ext for ext in extensions)
    script = """
    $ErrorActionPreference = 'Stop'
    Add-Type -AssemblyName System.Windows.Forms
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
    $dialog = New-Object Windows.Forms.OpenFileDialog
    $owner = New-Object Windows.Forms.Form
    try {
        $owner.TopMost = $true
        $owner.ShowInTaskbar = $false
        $dialog.Filter = "Files|"+$env:NIVO_PATTERN
        $dialog.CheckFileExists = $true
        $dialog.RestoreDirectory = $true
        if ($dialog.ShowDialog($owner) -eq 'OK') { [Console]::WriteLine($dialog.FileName) }
    } finally { $dialog.Dispose(); $owner.Dispose() }
    """
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-Command", script],
        env={**os.environ, "NIVO_PATTERN": pattern},
        capture_output=True,
        encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=True,
    )
    selected = result.stdout.strip()
    return Path(selected) if selected else None


def pick_folder(current):
    script = """
    Add-Type -AssemblyName System.Windows.Forms
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
    $dialog = New-Object Windows.Forms.FolderBrowserDialog
    try {
        $dialog.SelectedPath = $env:VIDEO_AGENT_FOLDER
        if ($dialog.ShowDialog() -eq 'OK') { [Console]::WriteLine($dialog.SelectedPath) }
    } finally { $dialog.Dispose() }
    """
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-Command", script],
        env={**os.environ, "VIDEO_AGENT_FOLDER": current},
        capture_output=True,
        encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=True,
    )
    return result.stdout.strip()


def digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def fingerprint(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(value, target, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
            target.flush()
            os.fsync(target.fileno())
        # Windows 上界面轮询进度时可能短暂占用状态文件。只重试原子替换，不重跑任务。
        for attempt in range(6):
            try:
                os.replace(name, path)
                break
            except PermissionError as exc:
                if (
                    path.name != "status.json"
                    or getattr(exc, "winerror", None) not in (5, 32)
                    or attempt == 5
                ):
                    raise
                time.sleep(0.01 * 2**attempt)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def lock(path: Path, timeout: float = 30) -> Iterator[None]:
    """OS-owned locks are released after process death; no stale PID deletion."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"0")
            handle.flush()
        end = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (OSError, BlockingIOError):
                if time.monotonic() >= end:
                    raise ProjectError("当前任务正在处理，请稍后重试。")
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_UN)
