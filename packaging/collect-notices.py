"""Save runtime package notices and matching source archives alongside the binary."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request

app, output, quickshell, qt_version, qt_root = map(Path, sys.argv[1:])
qt_version = str(qt_version)
qt_libraries = {path.name for path in qt_root.rglob("*.so*")}
sources = output / "../work/corresponding-sources"
shutil.rmtree(sources, ignore_errors=True)
sources.mkdir()
notices = app / "usr/share/licenses/quickshell-calendar"
repo = Path(__file__).resolve().parents[1]
for path in (repo / "LICENSE", repo / "LICENSES/Unicode-3.0.txt", repo / "packaging/THIRD_PARTY.md"):
    shutil.copy(path, notices)
shutil.copy(quickshell / "LICENSE", notices / "Quickshell-LICENSE")
shutil.copytree(quickshell, sources / "quickshell", ignore=shutil.ignore_patterns(".git"))
shutil.copytree(repo / "packaging", sources / "packaging", ignore=shutil.ignore_patterns("__pycache__"))
zones, = (app / "usr/lib/python3.12").glob("tzdata-*.dist-info")
shutil.copytree(zones, notices / "tzdata")


def package_of(pattern):
    found = subprocess.run(["dpkg-query", "-S", pattern], capture_output=True, text=True)
    return found.stdout.splitlines()[0].split(": ", 1)[0] if found.returncode == 0 else None


packages = {"python3.12-minimal", "libpython3.12-stdlib", "libpython3.12-minimal", "libcli11-dev", "wayland-protocols"}
for path in (app / "usr").rglob("*"):
    if not path.is_file() or path.is_symlink():
        continue
    with path.open("rb") as stream:
        if stream.read(4) != b"\x7fELF":
            continue
    # Resolve bundled ELF names to the exact Ubuntu package used by this build.
    places = [Path("/usr/bin") / path.name, Path("/usr/lib/x86_64-linux-gnu") / path.name,
              Path("/lib/x86_64-linux-gnu") / path.name, Path("/usr") / path.relative_to(app / "usr")]
    package = next(filter(None, (package_of(str(place)) for place in places if place.exists())), None) \
        or package_of("*/" + path.name)
    if package:
        packages.add(package)
    elif path.name not in qt_libraries and path.name != "qs":
        raise RuntimeError(f"No source package identified for bundled ELF: {path}")
inventory = []
for package in sorted(packages):
    result = subprocess.check_output(["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}", package], text=True)
    name, version, source, source_version = result.split("\t")
    inventory.append(dict(package=name, version=version, source=source, source_version=source_version))
    shutil.copy(Path("/usr/share/doc") / name.split(":")[0] / "copyright", notices / (name.replace(":", "_") + "-copyright"))
for source, version in sorted({(each["source"], each["source_version"]) for each in inventory}):
    subprocess.run(["apt-get", "source", "--download-only", f"{source}={version}"], cwd=sources, check=True)
(notices / "ubuntu-packages.json").write_text(json.dumps(inventory, indent=2) + "\n")
# Qt's complete source release includes third-party notices and all SDK modules.
qt_url = f"https://download.qt.io/archive/qt/6.8/{qt_version}/single/qt-everywhere-src-{qt_version}.tar.xz"
qt_archive = output / f"../cache/qt-everywhere-src-{qt_version}.tar.xz"
if not qt_archive.exists():
    subprocess.run(["curl", "--fail", "--location", "--retry", "3", "--max-time", "1200", qt_url, "-o", str(qt_archive)], check=True)
with urllib.request.urlopen(qt_url + ".sha256", timeout=30) as response:
    expected = response.read().decode().split()[0]
with qt_archive.open("rb") as stream:
    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
        raise RuntimeError("Qt source checksum mismatch")
with tarfile.open(qt_archive, "r|xz") as tar:
    for info in tar:
        if info.isfile() and "/LICENSES/" in info.name:
            destination = notices / "Qt" / Path(info.name).relative_to(f"qt-everywhere-src-{qt_version}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(info) as incoming, destination.open("wb") as target:
                shutil.copyfileobj(incoming, target)
font_license = "https://raw.githubusercontent.com/ryanoasis/nerd-fonts/v3.3.0/patched-fonts/JetBrainsMono/Ligatures/Regular/OFL.txt"
with urllib.request.urlopen(font_license, timeout=30) as response:
    (notices / "JetBrainsMono-LICENSE").write_bytes(response.read())
# The AppImage runtime and packaging tools are independently licensed.
for project, revision in (("linuxdeploy/linuxdeploy", "07333c6e942c7d71782b66be924c5d867f9dfdfc"),
                          ("AppImage/type2-runtime", "fedfad51acc2860b2916a1eef32ba4a500ff31ef")):
    checkout = sources / project.rsplit("/", 1)[-1]
    subprocess.run(["git", "clone", "--filter=blob:none", f"https://github.com/{project}.git", str(checkout)], check=True)
    subprocess.run(["git", "-C", str(checkout), "checkout", "--detach", revision], check=True)
    subprocess.run(["git", "-C", str(checkout), "submodule", "update", "--init", "--recursive"], check=True)
    (sources / f"{checkout.name}-revision.txt").write_text(revision + "\n")
shutil.copytree(notices, sources / "notices")
with tarfile.open(output / "Quickshell_Calendar-corresponding-sources.tar", "w") as tar:
    tar.add(sources, arcname="corresponding-sources", filter=lambda info: None if "/.git" in info.name else info)
    tar.add(qt_archive, arcname=f"corresponding-sources/{qt_archive.name}")
