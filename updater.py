#!/usr/bin/env python
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path


APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
VERSION_RE = re.compile(r"V\.(\d+)\.(\d+)\.(\d+)", re.IGNORECASE)
APP_FILE_RE = re.compile(r"^ImagesViewer_V\.(\d+)\.(\d+)\.(\d+)\.py$", re.IGNORECASE)


def load_config() -> dict:
    defaults = {
        "github_repo": "pawitrajantra21-droid/images-viewer",
        "base_main_file": "ImagesViewer.py",
        "file_prefix": "ImagesViewer_V.",
        "check_updates": True,
    }
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            defaults.update({k: v for k, v in data.items() if v is not None})
        except Exception as exc:
            print(f"Cannot read config.json: {exc}")
    return defaults


def version_tuple(value: str) -> tuple[int, int, int]:
    match = VERSION_RE.search(value)
    if not match:
        parts = [int(p) for p in re.findall(r"\d+", value)[:3]]
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts[:3])  # type: ignore[return-value]
    return tuple(int(match.group(i)) for i in range(1, 4))  # type: ignore[return-value]


def version_text(version: tuple[int, int, int]) -> str:
    return f"V.{version[0]}.{version[1]}.{version[2]}"


def local_version_files() -> list[tuple[tuple[int, int, int], Path]]:
    found: list[tuple[tuple[int, int, int], Path]] = []
    for path in APP_DIR.glob("ImagesViewer_V.*.*.*.py"):
        match = APP_FILE_RE.match(path.name)
        if match:
            found.append(((int(match.group(1)), int(match.group(2)), int(match.group(3))), path))
    base = APP_DIR / "ImagesViewer.py"
    if base.exists():
        text = base.read_text(encoding="utf-8", errors="ignore")
        match = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', text)
        if match:
            found.append((version_tuple(match.group(1)), base))
    return sorted(found, key=lambda item: item[0])


def latest_local_file() -> tuple[tuple[int, int, int], Path] | None:
    files = local_version_files()
    return files[-1] if files else None


def fetch_json(url: str) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": "ImagesViewer-updater"})
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def github_releases(repo: str) -> list[dict]:
    data = fetch_json(f"https://api.github.com/repos/{repo}/releases")
    return data if isinstance(data, list) else []


def latest_github_release(repo: str) -> tuple[tuple[int, int, int], dict] | None:
    candidates: list[tuple[tuple[int, int, int], dict]] = []
    for release in github_releases(repo):
        tag = str(release.get("tag_name", ""))
        if VERSION_RE.fullmatch(tag.strip()):
            candidates.append((version_tuple(tag), release))
    return max(candidates, key=lambda item: item[0]) if candidates else None


def choose_asset(release: dict, version: tuple[int, int, int]) -> dict | None:
    version_name = version_text(version).lower()
    assets = release.get("assets", [])
    if not isinstance(assets, list):
        return None
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if version_name in name and name.endswith(".py"):
            return asset
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if version_name in name and name.endswith(".zip"):
            return asset
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name.endswith(".py") or name.endswith(".zip"):
            return asset
    return None


def download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "ImagesViewer-updater"})
    with urllib.request.urlopen(req, timeout=60) as response:
        dest.write_bytes(response.read())


def extract_py_from_zip(downloaded: Path, version: tuple[int, int, int]) -> Path | None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        with zipfile.ZipFile(downloaded) as archive:
            archive.extractall(tmp_dir)
        exact = tmp_dir / f"ImagesViewer_{version_text(version)}.py"
        if exact.exists():
            target = APP_DIR / exact.name
            shutil.copy2(exact, target)
            return target
        py_files = sorted(tmp_dir.rglob("*.py"))
        if not py_files:
            return None
        target = APP_DIR / f"ImagesViewer_{version_text(version)}.py"
        shutil.copy2(py_files[0], target)
        return target


def save_new_version(asset: dict, version: tuple[int, int, int]) -> Path | None:
    url = str(asset["browser_download_url"])
    name = str(asset.get("name", "update"))
    with tempfile.TemporaryDirectory() as tmp:
        downloaded = Path(tmp) / name
        download(url, downloaded)
        target = APP_DIR / f"ImagesViewer_{version_text(version)}.py"
        if name.lower().endswith(".zip"):
            return extract_py_from_zip(downloaded, version)
        shutil.copy2(downloaded, target)
        return target


def ask_update(current: tuple[int, int, int], latest: tuple[int, int, int]) -> bool:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        answer = messagebox.askyesno(
            "ImagesViewer update",
            f"พบเวอร์ชั่นใหม่ {version_text(latest)}\n"
            f"เวอร์ชั่นในโฟลเดอร์คือ {version_text(current)}\n\n"
            "ต้องการดาวน์โหลดเวอร์ชั่นใหม่ไหม?",
        )
        root.destroy()
        return bool(answer)
    except Exception:
        text = input(f"Found {version_text(latest)}. Update? [y/N]: ").strip().lower()
        return text == "y"


def run_file(path: Path) -> int:
    import subprocess

    return subprocess.call([sys.executable, str(path)], cwd=str(APP_DIR))


def run_latest_local() -> int:
    latest = latest_local_file()
    if not latest:
        fallback = APP_DIR / "ImagesViewer.py"
        if fallback.exists():
            return run_file(fallback)
        print("No ImagesViewer python file found.")
        return 1
    return run_file(latest[1])


def check_update() -> Path | None:
    config = load_config()
    if not config.get("check_updates", True):
        return None
    repo = str(config.get("github_repo", "")).strip()
    if not repo:
        return None

    local = latest_local_file()
    current_version = local[0] if local else (0, 0, 0)
    remote = latest_github_release(repo)
    if not remote:
        return None
    latest_version, release = remote
    if latest_version <= current_version:
        return None
    if not ask_update(current_version, latest_version):
        return None
    asset = choose_asset(release, latest_version)
    if not asset:
        print(f"Found {version_text(latest_version)}, but no .py or .zip asset was found.")
        return None
    saved = save_new_version(asset, latest_version)
    if saved:
        print(f"Downloaded {saved.name}")
    return saved


def main() -> int:
    if "--launch" in sys.argv:
        check_update()
        return run_latest_local()
    check_update()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
