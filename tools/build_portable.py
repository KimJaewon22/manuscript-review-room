"""Build a Windows folder distribution with embedded Python and vendored pypdf.

Run from a connected build machine; the downloaded interpreter is not stored in
the source repository. No installer or package manager runs on the user's PC.
"""

import argparse
import hashlib
import json
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath


PYTHON_VERSION = "3.14.8"
# Pinned inside requirements.txt's range (pypdf>=4.0,<7): PyPI's "latest" JSON is
# already 7.x, which that range (and the wheel check below) rejects.
PYPDF_VERSION = "6.21.4"
PYPDF_JSON = "https://pypi.org/pypi/pypdf/%s/json" % PYPDF_VERSION
PYTHON_EMBED = (
    "https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip"
    .format(version=PYTHON_VERSION)
)


# Everything a user's PC needs. journal_catalog.json is read from the app root
# (config.journal_catalog) and journal recommendation stops without it; the
# first-user guide is what README.md tells people to read first.
APP_FILES = (
    "media_review", "README.md", "requirements.txt", "실행.bat",
    "journal_catalog.json", "LICENSE.txt", "THIRD_PARTY.md", "SECURITY.md",
    "docs/START_HERE_ko.md",
)


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "media-paper-review-bundler"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def _extract_safe(archive_bytes, destination):
    destination = Path(destination).resolve()
    with zipfile.ZipFile(__import__("io").BytesIO(archive_bytes)) as archive:
        for member in archive.infolist():
            relative = PurePosixPath(member.filename)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("Unsafe archive member")
            target = (destination / Path(*relative.parts)).resolve()
            if destination not in target.parents and target != destination:
                raise ValueError("Unsafe archive member")
        archive.extractall(destination)


def _wheel_asset(metadata):
    version = metadata.get("info", {}).get("version", "")
    if not version or not version.startswith(("4.", "5.", "6.")):
        raise ValueError("pypdf wheel version must satisfy requirements.txt")
    wheels = [row for row in metadata.get("urls", [])
              if row.get("packagetype") == "bdist_wheel"
              and row.get("filename", "").endswith("-py3-none-any.whl")]
    if not wheels:
        raise ValueError("No universal pypdf wheel found")
    return wheels[0]


def _enable_site_packages(runtime):
    runtime = Path(runtime)
    pth = runtime / "python314._pth"
    if not pth.is_file():
        raise FileNotFoundError("Embedded Python path file is missing")
    lines = pth.read_text(encoding="utf-8").splitlines()
    lines = ["import site" if line.strip() == "#import site" else line for line in lines]
    if "Lib\\site-packages" not in lines:
        lines.append("Lib\\site-packages")
    # An embedded Python with a ._pth file ignores the current directory, so
    # `python -m media_review.app` could not find the app. Paths here are
    # relative to this file (runtime/), so ".." is the application folder.
    if ".." not in lines:
        lines.append("..")
    if "import site" not in lines:
        lines.append("import site")
    pth.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _copy_application(root, destination):
    root, destination = Path(root), Path(destination)
    for name in APP_FILES:
        source = root / name
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        elif source.is_file():
            shutil.copy2(source, target)
        else:
            raise FileNotFoundError(source)


def build_portable(output, root=None, downloader=None):
    """Build to an empty output directory. `downloader(url)->bytes` is testable."""
    root = Path(root or Path(__file__).resolve().parents[1])
    output = Path(output).resolve()
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("Output directory must be empty: %s" % output)
    output.mkdir(parents=True, exist_ok=True)
    downloader = downloader or fetch
    with tempfile.TemporaryDirectory(prefix="mpr-portable-", dir=str(output.parent)) as temp_name:
        stage = Path(temp_name) / "portable"
        stage.mkdir()
        runtime = stage / "runtime"
        runtime.mkdir()
        _extract_safe(downloader(PYTHON_EMBED), runtime)

        metadata = json.loads(downloader(PYPDF_JSON).decode("utf-8"))
        wheel = _wheel_asset(metadata)
        wheel_bytes = downloader(wheel["url"])
        digest = hashlib.sha256(wheel_bytes).hexdigest()
        if digest != wheel.get("digests", {}).get("sha256"):
            raise ValueError("pypdf wheel hash mismatch")
        site_packages = runtime / "Lib" / "site-packages"
        site_packages.mkdir(parents=True, exist_ok=True)
        _extract_safe(wheel_bytes, site_packages)
        _enable_site_packages(runtime)
        _copy_application(root, stage)
        (stage / "PORTABLE_RUNTIME.txt").write_text(
            "Python %s embedded; pypdf %s vendored.\n" % (PYTHON_VERSION, metadata["info"]["version"]),
            encoding="utf-8")
        shutil.copytree(stage, output, dirs_exist_ok=True)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="dist/portable", help="empty output folder")
    args = parser.parse_args(argv)
    path = build_portable(args.output)
    print("Portable package created: %s" % path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
