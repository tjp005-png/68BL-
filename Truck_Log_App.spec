# -*- mode: python ; coding: utf-8 -*-
import os

datas_list = [
    ('templates', 'templates'),
    ('static', 'static'),
    ('ldr_options.json', '.'),
]
if os.path.exists('voc_cache.json'):
    datas_list.append(('voc_cache.json', '.'))
if os.path.exists('voc_profile_cache.json'):
    datas_list.append(('voc_profile_cache.json', '.'))
if os.path.exists(os.path.join('scripts', 'safety_sds_manifest.json')):
    datas_list.append((os.path.join('scripts', 'safety_sds_manifest.json'), 'scripts'))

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
        'domain_metrics',
        'profile_services',
        'excel_exports',
        'stu_services',
        'tonnage_services',
        'compliance_services',
        'compliance_search_services',
        'dtsc_inspection_services',
        'safety_services',
        'video_services',
        'admin_services',
        'deleted_bin_services',
        'lab_inventory_services',
        'drum_tagging_rules',
        'drum_wvi_templates',
        'receiving_report_pdf',
        'schedule_utils',
        'email_utils',
        'database',
        'shared_state',
        'routes_approvals',
        'routes_stu',
        'routes_reports',
        'routes_schedule',
        'routes_chemist',
        'routes_receiving',
        'routes_lab_inventory',
        'routes_departments',
        'routes_safety',
        'routes_videos',
        'routes_admin',
        'routes_backups',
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
