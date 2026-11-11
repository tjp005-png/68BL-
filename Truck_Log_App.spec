# -*- mode: python ; coding: utf-8 -*-
import os

datas_list = [
    ('templates', 'templates'),
    ('static', 'static'),
    ('ldr_options.json', '.'),
    ('voc_cache.json', '.'),
]
if os.path.exists('voc_profile_cache.json'):
    datas_list.append(('voc_profile_cache.json', '.'))

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=datas_list,
    hiddenimports=[
        'openpyxl',
        'pandas',
        'xlrd',
        'pypdf',
        'pdfplumber',
        'reportlab',
        'PIL',
        'profile_services',
        'excel_exports',
        'stu_services',
        'tonnage_services',
        'drum_tagging_rules',
        'schedule_utils',
        'email_utils',
        'database',
        'shared_state',
        'routes_approvals',
        'routes_stu',
        'routes_reports',
        'routes_schedule',
        'routes_yellow',
        'routes_chemist',
        'routes_receiving',
        'routes_lab_inventory',
        'migrations',
        'parsing_utils',
        'simple_websocket',
        'engineio.async_drivers.threading',
    ],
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
    name='Truck_Log_App',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['icon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Truck_Log_App',
)
