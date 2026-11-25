"""탐색기에서 .cuspdf 파일을 두 번 누르면 이 프로그램으로 열리게 등록한다 (CLAUDE.md 4단계).

지금 사용자 계정에만 등록한다 (HKEY_CURRENT_USER\\Software\\Classes). 관리자 권한이 필요 없다.
"""

import ctypes
import sys
import winreg
from pathlib import Path

EXTENSION = ".cuspdf"
PROG_ID = "CusPDF.Project"
DESCRIPTION = "보고서 편집 기록"
ROOT = Path(__file__).resolve().parents[2]


def open_command() -> tuple[str, str]:
    """(파일을 열 명령, 아이콘 위치). 실행 파일(.exe)이면 그 파일, 개발 중이면 pythonw + main.py."""
    if getattr(sys, "frozen", False):
        exe = sys.executable
        return f'"{exe}" "%1"', f'"{exe}",0'
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    runner = pythonw if pythonw.exists() else python
    icon = ROOT / "app" / "resources" / "icon.ico"
    return f'"{runner}" "{ROOT / "main.py"}" "%1"', str(icon)


def is_registered() -> bool:
    """지금 실행 중인 프로그램으로 등록되어 있는지."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{PROG_ID}\shell\open\command") as key:
            value, _ = winreg.QueryValueEx(key, "")
        return value == open_command()[0]
    except OSError:
        return False


def register() -> None:
    command, icon = open_command()
    base = r"Software\Classes"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{EXTENSION}") as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, PROG_ID)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{PROG_ID}") as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, DESCRIPTION)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{PROG_ID}\DefaultIcon") as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, icon)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{PROG_ID}\shell\open\command") as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)
    # 탐색기에 알려 아이콘·연결을 바로 새로 고치게 한다 (SHCNE_ASSOCCHANGED)
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
