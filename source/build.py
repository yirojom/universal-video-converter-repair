"""Run with the build environment's Python. Creates a fresh onedir bundle."""
from pathlib import Path
import subprocess
import sys
import shutil

src=Path(__file__).resolve().parent
cwd=Path.cwd()
if __name__=='__main__':
    name='Universal Video Converter & Repair'
    dest=cwd/'dist'/name
    if dest.exists():
        raise SystemExit('Папка сборки уже существует. Выберите новую рабочую папку.')
    subprocess.run([sys.executable,'-m','PyInstaller','--noconfirm','--windowed','--onedir',
                    '--noupx','--add-data',str(src/'scenarios.json')+';.', '--name',name,'--icon',str(src/'app.ico'),
                    '--exclude-module','tkinter','--exclude-module','PySide6.QtNetwork',
                    '--exclude-module','PySide6.QtQml','--exclude-module','PySide6.QtQuick',
                    '--log-level','WARN',str(src/'suite.py')],check=True)
    shutil.copytree(src,dest/'source',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    for folder in ('bin','licenses'):
        if (src.parent/folder).is_dir():
            shutil.copytree(src.parent/folder,dest/folder)
    for f in ('README.md','TESTS.md'):
        if (src.parent/f).is_file():
            shutil.copy2(src.parent/f,dest/f)
    print(dest)
