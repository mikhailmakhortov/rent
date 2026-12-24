import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import requests

from .. import __version__


def version_tuple(value):
    numbers = [int(part) for part in re.findall(r"\d+", value or "0")]
    return tuple((numbers + [0, 0, 0])[:3])


def repository(config):
    value = config.get("repository", "").strip().rstrip("/")
    value = re.sub(r"^https?://github\.com/", "", value)
    value = re.sub(r"\.git$", "", value)
    if len(value.split("/")) != 2 or not all(value.split("/")):
        raise ValueError("GitHub-репозиторий пока не настроен")
    return value


def check_for_updates(root):
    config_path = Path(root) / "update_config.json"
    if not config_path.exists() and getattr(sys, "frozen", False):
        config_path = Path(sys._MEIPASS) / "update_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    repo = repository(config)
    response = requests.get(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={"Accept": "application/vnd.github+json"},
        timeout=30,
    )
    if response.status_code != 200:
        raise RuntimeError(f"GitHub Releases: HTTP {response.status_code}")
    release = response.json()
    version = release.get("tag_name") or release.get("name")
    assets = release.get("assets") or []
    expected_name = f"RentAccounting-Setup-{version_tuple_to_text(version)}.exe"
    installer = next((item for item in assets if item["name"] == expected_name), None)
    if not installer:
        installer = next((item for item in assets if item["name"].endswith(".exe")), None)
    if not installer:
        raise RuntimeError("В последнем релизе нет установщика .exe")
    checksum_asset = next((item for item in assets if item["name"] == expected_name + ".sha256"), None)
    return {
        "version": version, "current_version": __version__,
        "is_newer": version_tuple(version) > version_tuple(__version__),
        "name": release.get("name") or version,
        "notes": release.get("body") or "",
        "installer": installer, "checksum_asset": checksum_asset,
    }


def version_tuple_to_text(value):
    return ".".join(str(part) for part in version_tuple(value))


def download_update(root, update):
    update_dir = Path(root) / "data" / "updates"
    update_dir.mkdir(parents=True, exist_ok=True)
    asset = update["installer"]
    target = update_dir / asset["name"]
    response = requests.get(asset["browser_download_url"], stream=True, timeout=120)
    response.raise_for_status()
    with target.open("wb") as output:
        for chunk in response.iter_content(1024 * 256):
            if chunk:
                output.write(chunk)
    checksum_asset = update.get("checksum_asset")
    if not checksum_asset:
        raise RuntimeError("В релизе отсутствует файл контрольной суммы .sha256")
    checksum_response = requests.get(checksum_asset["browser_download_url"], timeout=30)
    checksum_response.raise_for_status()
    expected = checksum_response.text.strip().split()[0].lower()
    actual = hashlib.sha256(target.read_bytes()).hexdigest().lower()
    if actual != expected:
        target.unlink(missing_ok=True)
        raise RuntimeError("Контрольная сумма обновления не совпала")
    return target


def launch_update(root, installer_path):
    root = Path(root)
    if getattr(sys, "frozen", False):
        install_dir = Path(sys.executable).resolve().parent
    else:
        install_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "RentAccounting"
    target_exe = install_dir / "RentAccounting.exe"
    helper = Path(installer_path).parent / "apply-update.cmd"
    helper.write_text(
        "@echo off\n"
        "timeout /t 2 /nobreak >nul\n"
        f'"{installer_path}" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /NOICONS /DIR="{install_dir}"\n'
        "if errorlevel 1 exit /b 1\n"
        f'set RENT_ACCOUNTING_HOME={root}\n'
        f'start "" "{target_exe}"\n',
        encoding="cp1251",
    )
    subprocess.Popen(
        ["cmd", "/c", str(helper)],
        cwd=str(helper.parent),
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
    )
