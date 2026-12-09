from os import environ
from pathlib import Path


stage = Path(environ["SISTEMA_PDV_BUILD_STAGE"]).resolve(strict=True)
analysis = Analysis(
    [str(stage / "graphic_trust_launcher.py")],
    pathex=[str(stage)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=["PySide6", "_pytest", "pytest", "pytestqt"],
    noarchive=False,
    optimize=0,
)
launcher = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="Sistema-PDV-Graphic-Trust",
    contents_directory="_graphic-trust-runtime",
    console=True,
    debug=False,
    strip=False,
    upx=False,
)
distribution = COLLECT(
    launcher,
    analysis.binaries,
    analysis.datas,
    name="Sistema-PDV-Graphic-Trust",
    strip=False,
    upx=False,
)
