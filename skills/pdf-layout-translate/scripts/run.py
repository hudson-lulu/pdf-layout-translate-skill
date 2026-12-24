#!/usr/bin/env python3
"""统一入口：自动准备依赖后运行各步骤。只需系统里有 Python 3.9 以上。

python3 run.py extract 论文.pdf 工作目录
python3 run.py tweak   工作目录 --skip s0003
python3 run.py check   工作目录 --lang zh
python3 run.py render  工作目录 输出.pdf --lang zh
python3 run.py learn   scan|add|backup|verify|clean|pack …   用新论文更新本技能
"""
import os, subprocess, sys

STEPS = ('extract', 'tweak', 'check', 'render', 'learn')


def ready(py):
    return subprocess.run([py, '-c', 'import fitz, fontTools'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in STEPS:
        sys.exit(__doc__)
    here = os.path.dirname(os.path.abspath(__file__))
    py = sys.executable
    if not ready(py):
        venv = os.path.join(os.path.expanduser('~'), '.cache', 'pdf-layout-translate', 'venv')
        py = os.path.join(venv, 'Scripts' if os.name == 'nt' else 'bin', 'python.exe' if os.name == 'nt' else 'python')
        if not (os.path.exists(py) and ready(py)):
            print('首次使用，正在安装 pymupdf 和 fonttools …', flush=True)
            subprocess.check_call([sys.executable, '-m', 'venv', venv])
            subprocess.check_call([py, '-m', 'pip', 'install', '-q', '--disable-pip-version-check', 'pymupdf>=1.24', 'fonttools'])
    env = dict(os.environ, PYTHONIOENCODING='utf-8')
    sys.exit(subprocess.call([py, os.path.join(here, sys.argv[1] + '.py')] + sys.argv[2:], env=env))


if __name__ == '__main__':
    main()
