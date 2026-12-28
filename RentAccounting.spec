from PyInstaller.utils.hooks import collect_data_files

a = Analysis(
    ["rent_accounting.pyw"],
    pathex=[],
    binaries=[],
    datas=[("update_config.json", ".")] + collect_data_files("sv_ttk"),
    hiddenimports=["openpyxl", "requests", "sqlite3", "tkinter"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RentAccounting",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="RentAccounting",
)
