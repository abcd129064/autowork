"""构建 AutoWork 目录版和 AfterSale 单文件版，--qt-check 只检查构建环境。"""

import argparse
from contextlib import closing
from datetime import datetime
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parent

# 两种产物只用 pandas 内存表生成独立 HTML，不读 Parquet，也不启动测试或绘图工具。
EXCLUDES = [
    'qfluentwidgets.multimedia', 'scipy', 'simplejson', 'pyarrow', 'plotly',
    'tkinter', 'pytest', '_pytest', 'numpy.tests', 'pandas.tests',
]
DAHUA_PY = ('NetSDK.py', 'SDK_Callback.py', 'SDK_Enum.py', 'SDK_Struct.py')
DAHUA_DLL = (
    'ImageAlg.dll', 'Infra.dll', 'IvsDrawer.dll', 'RenderEngine.dll',
    'StreamConvertor.dll', 'avnetsdk.dll', 'dhconfigsdk.dll', 'dhnetsdk.dll',
    'libeay32.dll', 'play.dll', 'ssleay32.dll',
)


def prefer_system_icu():
    """让 Qt 优先解析 Windows 自带的 ICU，避开 PATH 中其他软件的同名 DLL。"""
    system = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32'
    if (system / 'icuuc.dll').is_file():
        os.environ['PATH'] = str(system) + os.pathsep + os.environ.get('PATH', '')


def keep_data(name):
    """PyInstaller 的 pygwalker hook 会补收整个包，收集结束后再过滤前端开发文件。"""
    path = name.replace('\\', '/')
    # IPython 会引入 Jedi，浏览器里的统计页不需要编辑器补全用的类型声明。
    if path.startswith('jedi/third_party/') and path.endswith('.pyi'):
        return False
    return not (path.startswith('pygwalker/templates/') and
                path.endswith(('/pygwalker-app.es.js', '.d.ts')))


def table_seed(workpath):
    """从只读快照提取球桌搜索字段，跳过密码、备注和其他业务表。"""
    from database.schema import to_sqlite_ddl

    # 用新库重建，原库的空闲页和 WAL 里也可能有历史数据。
    source = ROOT / 'database' / 'tables.db'
    dest = Path(workpath) / 'tables.db'
    fields = 'id, name, roomName, snk_code, city, tableType'
    with closing(sqlite3.connect(':memory:')) as seed:
        seed.executescript(to_sqlite_ddl('billiard_tables'))
        if source.is_file():
            with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db:
                rows = db.execute(f'SELECT {fields} FROM billiard_tables')
                seed.executemany(f'INSERT INTO billiard_tables ({fields}) VALUES (?,?,?,?,?,?)', rows)
        seed.commit()
        dest.write_bytes(seed.serialize())
    return str(dest), 'database'


def check_environment():
    """在构建前加载 Qt 并检查 Windows 平台插件。"""
    if (Path(sys.prefix) / 'conda-meta').is_dir() and not os.environ.get('AUTOWORK_ALLOW_CONDA_BUILD'):
        raise SystemExit('conda 的 Qt 插件可能和 PySide6 混用，请用 WorkBuddy venv 构建')

    # 先固定插件目录，避免从 PATH 中加载另一套 Qt。
    import PySide6
    plugins = Path(PySide6.__file__).parent / 'plugins'
    os.environ['QT_PLUGIN_PATH'] = str(plugins)
    os.environ['QT_QPA_PLATFORM_PLUGIN_PATH'] = str(plugins / 'platforms')
    from PySide6.QtCore import qVersion
    from PySide6.QtWidgets import QApplication
    from core.version import get_app_version

    if not (plugins / 'platforms' / 'qwindows.dll').is_file():
        raise SystemExit(f'缺少 Qt Windows 平台插件，检查 {plugins}')
    print('qt-ok', qVersion(), QApplication.__name__, get_app_version(), flush=True)


def validate_autowork(directory):
    """构建和跳过构建的发布都要检查完整的相机依赖。"""
    root = Path(directory)
    sdk = root / '_internal' / 'dahua' / 'NetSDK'
    files = [root / name for name in ('autowork.exe', 'frpc.exe', 'version.json', 'LICENSE', 'NOTICE')]
    files.extend(sdk / name for name in DAHUA_PY)
    files.extend(sdk / 'Libs' / 'win64' / name for name in DAHUA_DLL)
    files.append(root / '_internal' / 'PySide6' / 'plugins' / 'platforms' / 'qwindows.dll')
    missing = [str(p.relative_to(root)) for p in files if not p.is_file() or not p.stat().st_size]
    # python3.dll 只提供稳定 ABI，启动器还要加载带次版本号的解释器。
    if not any(p.is_file() and p.stat().st_size for p in (root / '_internal').glob('python3[0-9]*.dll')):
        missing.append('Python DLL')
    if not (root / 'licenses').is_dir():
        missing.append('licenses/')
    if missing:
        raise SystemExit('AutoWork 产物缺失或为空：' + ', '.join(missing))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qt-check', action='store_true')
    parser.add_argument('--version', help='指定写入两份产物的三段版本号')
    args = parser.parse_args()
    if args.version and not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', args.version):
        parser.error('版本号须为三段数字')
    check_environment()
    if args.qt_check:
        return

    # 打包前固定版本，避免两次构建之间的提交改变产物版本号。
    from core.version import get_app_version, get_branch_name
    version = args.version or get_app_version()
    branch = get_branch_name()
    dist = ROOT / 'dist'
    app = dist / 'AutoWork'
    for spec in ('AutoWork.spec', 'AfterSale.spec'):
        print(f'[build_exe] 开始构建 {spec}', flush=True)
        subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', spec],
                       cwd=ROOT, check=True)

    # 配置由客户端首启创建，分发目录不复制开发机的 config 和旧 settings.json。
    shutil.copy2(ROOT / 'frpc.exe', app / 'frpc.exe')
    info = dict(version=version, branch=branch, built_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    for dest in (app, dist):
        for name in ('LICENSE', 'NOTICE'):
            shutil.copy2(ROOT / name, dest / name)
        shutil.copytree(ROOT / 'licenses', dest / 'licenses', dirs_exist_ok=True)
        (dest / 'version.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')

    validate_autowork(app)
    standalone = dist / 'aftersale.exe'
    if not standalone.is_file() or not standalone.stat().st_size:
        raise SystemExit('售后独立版缺失或为空')
    print(f'[build_exe] 打包完成 {version}')


if __name__ == '__main__':
    main()
