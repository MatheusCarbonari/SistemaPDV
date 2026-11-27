from os import environ
from pathlib import Path


stage = Path(environ["SISTEMA_PDV_BUILD_STAGE"]).resolve(strict=True)

analysis = Analysis(
    [str(stage / "main.py")],
    pathex=[str(stage)],
    binaries=[],
    datas=[],
    hiddenimports=[
        "services.coordenador_atualizacao_service",
        "services.manifesto_pacote_service",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["_pytest", "pytest", "pytestqt"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(analysis.pure)

executable = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="Sistema-PDV",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

distribution = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Sistema-PDV",
)

launcher_analysis = Analysis(
    [str(stage / "launcher.py")],
    pathex=[str(stage)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PySide6", "_pytest", "pytest", "pytestqt"],
    noarchive=False,
    optimize=0,
)
launcher_pyz = PYZ(launcher_analysis.pure)
launcher = EXE(
    launcher_pyz,
    launcher_analysis.scripts,
    launcher_analysis.binaries,
    launcher_analysis.datas,
    [],
    name="Sistema-PDV-Launcher",
    console=False,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
)

maintenance_analysis = Analysis(
    [str(stage / "maintenance_host.py")],
    pathex=[str(stage)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PySide6", "_pytest", "pytest", "pytestqt"],
    noarchive=False,
    optimize=0,
)
maintenance_pyz = PYZ(maintenance_analysis.pure)
maintenance = EXE(
    maintenance_pyz,
    maintenance_analysis.scripts,
    [],
    exclude_binaries=True,
    name="Sistema-PDV-Maintenance",
    console=True,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
)
maintenance_distribution = COLLECT(
    maintenance,
    maintenance_analysis.binaries,
    maintenance_analysis.datas,
    strip=False,
    upx=False,
    name="Sistema-PDV-Maintenance",
)
