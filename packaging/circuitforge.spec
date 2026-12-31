# PyInstaller recipe. Run through packaging/build_windows.ps1, or directly:
#   pyinstaller packaging/circuitforge.spec --noconfirm
from importlib.util import find_spec
from pathlib import Path

root = Path(SPECPATH).parent

# cascadio reads STEP files. Only its compiled part is used, because the rest would bring in numpy.
# The files are copied as they are; circuitforge/core/meshes.py loads them from these folders.
cascadio = Path(find_spec("cascadio").origin).parent
step_reader = [(str(f), "cascadio") for f in cascadio.glob("_core.*") if f.suffix in (".pyd", ".so")]
step_reader += [(str(f), "cascadio.libs") for f in (cascadio.parent / "cascadio.libs").glob("*")]

# The simulator is a program of its own. packaging/get_ngspice.py puts it here.
simulator = root / "build" / "ngspice"
if not (simulator / "bin").is_dir():
    raise SystemExit("Run packaging/get_ngspice.py first")
engine = [(str(f), str(Path("ngspice") / f.relative_to(simulator).parent)) for f in simulator.rglob("*") if f.is_file()]

a = Analysis(
    [str(root / "packaging" / "launcher.py")],
    pathex=[str(root)],
    datas=[
        (str(root / "circuitforge" / "resources"), "circuitforge/resources"),
        (str(root / "examples"), "examples"),
        (str(root / "packaging" / "THIRD-PARTY-NOTICES.txt"), "."),
        *step_reader,
        *engine,
    ],
    excludes=["tkinter", "numpy", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick"],
)
# Looking for libraries would turn the simulator's own files into libraries of this program, in another folder.
kept = {str(Path(place) / Path(source).name) for source, place in engine}
a.binaries = [b for b in a.binaries if str(Path(b[0])) not in kept]
a.datas = [d for d in a.datas if str(Path(d[0])) not in kept] + [
    (str(Path(place) / Path(source).name), source, "DATA") for source, place in engine
]
# opengl32sw.dll stays in: it draws the 3D view on computers without a usable graphics driver.
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name="CircuitForge",
    console=False,
    upx=False,
    icon=str(root / "packaging" / "circuitforge.ico"),
)
coll = COLLECT(exe, a.binaries, a.datas, name="CircuitForge", upx=False)

# The same program as one self-contained file. It unpacks itself at every start,
# so it opens a little more slowly than the folder version.
single = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name="CircuitForge-single",
    console=False,
    upx=False,
    icon=str(root / "packaging" / "circuitforge.ico"),
)
