"""Build InvestApp-Setup.exe, the Windows installer. Run on 64-bit Windows with Python 3.13 and Inno Setup 6:

    py -3.13 installer/windows/build.py 1.2.0

The result has its own Python inside, so the person needs neither Python nor Git. The program is not
frozen into one file: it runs the same source as a normal install, which also hands over the source
code as the AGPL asks, and unpacks nothing at each start, which virus scanners often distrust.
"""

import hashlib
import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

PYTHON_VERSION = "3.13.17"
# From https://www.python.org/downloads/release/python-31317/
PYTHON_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build" / "windows"
STAGE = BUILD / "stage"
PYTHON = STAGE / "python"
APP = STAGE / "app"
PACKAGES = PYTHON / "packages"


def add_python() -> None:
    archive = BUILD / PYTHON_URL.rsplit("/", 1)[1]
    if not archive.exists():
        urllib.request.urlretrieve(PYTHON_URL, archive)
    found = hashlib.sha256(archive.read_bytes()).hexdigest()
    if found != PYTHON_SHA256:
        raise SystemExit(f"{archive.name} is not the expected file (SHA-256 {found})")
    with zipfile.ZipFile(archive) as z:
        z.extractall(PYTHON)
    # This file is the whole search path. With it, Python ignores any other Python on the computer
    # and every PYTHON* variable.
    major_minor = "".join(PYTHON_VERSION.split(".")[:2])
    (PYTHON / f"python{major_minor}._pth").write_text(
        f"python{major_minor}.zip\n.\npackages\n..\\app\\src\n", encoding="utf-8")


def add_packages() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    wanted = project["dependencies"] + project["optional-dependencies"]["ai"]
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    "--only-binary=:all:", "--no-compile", "--target", str(PACKAGES), *wanted], check=True)
    shutil.rmtree(PACKAGES / "bin", ignore_errors=True)  # commands that hold this computer's paths


def add_app() -> None:
    ignore = shutil.ignore_patterns("__pycache__", "*.egg-info")
    # The same files as in the Dockerfile.
    for folder in ("src", "scripts", "data/universes"):
        shutil.copytree(ROOT / folder, APP / folder, ignore=ignore)
    for name in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, APP / name)
    marker = re.search(r'^INSTALLED_MARKER = "(.+)"$',
                       (ROOT / "src/investapp/config.py").read_text(encoding="utf-8"), re.M).group(1)
    (APP / marker).write_text(
        "InvestApp was installed by InvestApp-Setup.exe. This file tells it to keep your records in\n"
        "%LOCALAPPDATA%\\InvestApp, so that updating or uninstalling leaves them alone.\n", encoding="utf-8")


def _licence(meta) -> str:
    named = [c.rsplit(" :: ", 1)[1] for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    text = meta.get("License-Expression") or ", ".join(named) or (meta.get("License") or "").strip()
    return text.splitlines()[0] if text else "see its folder"


def list_packages() -> None:
    lines = ["Packages in this installer. Each one's licence is in its .dist-info folder in",
             "python\\packages. Python's own licence is in python\\LICENSE.txt.", ""]
    for dist in sorted(importlib.metadata.distributions(path=[str(PACKAGES)]), key=lambda d: d.name.lower()):
        licence = _licence(dist.metadata)
        # Commercial licences of InvestApp are sold too, so nothing under the GPL may be shipped.
        if re.search(r"\bA?GPL|General Public", licence):
            raise SystemExit(f"{dist.name} is under {licence}: it can't be part of InvestApp")
        lines.append(f"{dist.name} {dist.version}: {licence}, https://pypi.org/project/{dist.name}/{dist.version}/")
    (APP / "PACKAGES.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def compile_all() -> None:
    """Compiled ahead, the first start is faster. "Unchecked", because installing changes file times."""
    subprocess.run([str(PYTHON / "python.exe"), "-m", "compileall", "-q", "-j", "0", "--invalidation-mode",
                    "unchecked-hash", str(PACKAGES), str(APP / "src"), str(APP / "scripts")], check=True)


def make_installer(version: str) -> Path:
    found = shutil.which("ISCC") or Path(os.environ["ProgramFiles(x86)"]) / "Inno Setup 6" / "ISCC.exe"
    subprocess.run([str(found), "/Q", f"/DAppVersion={version}", f"/DStage={STAGE}", f"/O{ROOT / 'dist'}",
                    str(Path(__file__).with_name("investapp.iss"))], check=True)
    return ROOT / "dist" / "InvestApp-Setup.exe"


def main() -> None:
    version = sys.argv[1].removeprefix("v") if len(sys.argv) > 1 else "0.0.0"
    if not re.fullmatch(r"\d+(\.\d+){1,3}", version):
        raise SystemExit(f"The version must be numbers and dots, not {version!r}")
    if os.name != "nt" or sys.version_info[:2] != tuple(map(int, PYTHON_VERSION.split(".")[:2])):
        raise SystemExit(f"Build on Windows with Python {PYTHON_VERSION.rsplit('.', 1)[0]}")
    shutil.rmtree(STAGE, ignore_errors=True)
    STAGE.mkdir(parents=True)
    add_python()
    add_packages()
    add_app()
    list_packages()
    compile_all()
    result = make_installer(version)
    digest = hashlib.sha256(result.read_bytes()).hexdigest()
    result.with_suffix(".exe.sha256").write_text(f"{digest}  {result.name}\n", encoding="ascii")
    print(f"{result}: {result.stat().st_size / 1e6:.0f} MB, SHA-256 {digest}")


if __name__ == "__main__":
    main()
