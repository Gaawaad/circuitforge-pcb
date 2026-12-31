"""Fetches the simulator ngspice for the Windows program and keeps only what is needed in build/ngspice.

Needs a program that unpacks 7z files: the tar that comes with Windows, or 7-Zip.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

VERSION = "47"
URL = (
    "https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/old-releases/"
    f"{VERSION}/ngspice-{VERSION}_64.7z"
)
SHA256 = "59225971bd68cdd1199443649aa4615a9e6d684933f205ab49006a3942518f5a"
#: The models of table.cm are under the GPL and nothing here uses them, so they stay out, like all OSDI models.
FILES = {
    "bin/ngspice_con.exe": "bin",
    "bin/libomp140.x86_64.dll": "bin",
    "bin/samplerate.dll": "bin",
    "bin/sndfile.dll": "bin",
    "lib/ngspice/spice2poly.cm": "lib/ngspice",
    "lib/ngspice/analog.cm": "lib/ngspice",
    "docs/COPYING": "docs",
}
START = """* Start file of the ngspice that belongs to CircuitForge
set num_threads=2
unset osdi_enabled
if $?xspice_enabled
 codemodel ../lib/ngspice/spice2poly.cm
 codemodel ../lib/ngspice/analog.cm
end
"""


def download(target: Path) -> None:
    for attempt in range(3):
        try:
            with urllib.request.urlopen(URL, timeout=120) as response, target.open("wb") as stream:
                shutil.copyfileobj(response, stream)
            break
        except OSError:
            if attempt == 2:
                raise
    if hashlib.sha256(target.read_bytes()).hexdigest() != SHA256:
        raise SystemExit("The downloaded ngspice is not the expected file")


def unpack(archive: Path, folder: Path) -> None:
    system_tar = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "tar.exe"
    ways = [["7z", "x", "-y", f"-o{folder}", str(archive)], [str(system_tar), "-xf", str(archive), "-C", str(folder)]]
    for way in ways:
        if shutil.which(way[0]) and subprocess.run(way, stdout=subprocess.DEVNULL).returncode == 0:
            return
    raise SystemExit("Nothing here can unpack a 7z file. Install 7-Zip")


def main() -> None:
    target = Path(__file__).resolve().parents[1] / "build" / "ngspice"
    mark = target / "version.txt"
    if mark.is_file() and mark.read_text() == SHA256:
        return
    with tempfile.TemporaryDirectory() as name:
        archive, folder = Path(name) / "ngspice.7z", Path(name) / "x"
        folder.mkdir()
        download(archive)
        unpack(archive, folder)
        shutil.rmtree(target, ignore_errors=True)
        for file, place in FILES.items():
            (target / place).mkdir(parents=True, exist_ok=True)
            shutil.copy2(folder / "Spice64" / file, target / place)
    scripts = target / "share" / "ngspice" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "spinit").write_text(START, newline="\n")
    mark.write_text(SHA256)
    print(f"ngspice {VERSION} is in {target}")


if __name__ == "__main__":
    main()
