# PyInstaller recipe. Run through packaging/build_windows.ps1, or directly:
#   pyinstaller packaging/circuitforge.spec --noconfirm
from pathlib import Path

root = Path(SPECPATH).parent

a = Analysis(
    [str(root / "packaging" / "launcher.py")],
    pathex=[str(root)],
    datas=[
        (str(root / "circuitforge" / "resources"), "circuitforge/resources"),
        (str(root / "examples"), "examples"),
        (str(root / "packaging" / "THIRD-PARTY-NOTICES.txt"), "."),
    ],
    excludes=["tkinter", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick"],
)
# The software OpenGL library is large and a widgets application never loads it.
a.binaries = [b for b in a.binaries if Path(b[0]).name.lower() != "opengl32sw.dll"]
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
