"""한글(hwp·hwpx) → PDF (CLAUDE.md 7-1). 반드시 설치된 한글로 변환한다.
글자 수정 연동: PDF에서 고친 글자를 원본 hwp에서도 찾아 고친다 (고치기 전 '백업' 폴더에 사본).

- 보안 승인 팝업이 뜨지 않도록 한컴 보안 모듈(FilePathCheckerModule.dll)을 등록한다.
  pyhwpx에 들어 있는 dll을 %APPDATA%\\CusPDF로 복사하고, 사용자 레지스트리에 그 경로를 적는다.
- 한글 조종은 엑셀·워드처럼 win32com으로 직접 한다. pyhwpx의 Hwp 객체는 정리될 때 COM 준비를 해제해서
  (CoUninitialize) 다른 스레드의 엑셀·워드 변환을 멈추게 할 수 있어 쓰지 않는다.
- 사용자가 열어 둔 한글에 붙지 않도록 항상 새 한글을 띄우고(DispatchEx), 끝나면 반드시 종료한다.
- 이 함수는 작업 스레드에서 호출되며, 그 스레드에서 pythoncom.CoInitialize()를 먼저 해야 한다.
"""

import os
import shutil
import time
import winreg
from pathlib import Path

import pywintypes
import win32com.client

from app.convert.office import ConvertError, _call, _Blocked, _OfficeApp

MODULE_NAME = "FilePathCheckerModule"
MODULE_KEY = r"SOFTWARE\HNC\HwpAutomation\Modules"
MODULE_DIR = Path(os.environ.get("APPDATA", Path.home())) / "CusPDF"
# 열 때 안내 창이 뜨지 않게: 강제로 열기, 암호 문서는 묻지 않고 실패, 버전 경고 끄기
OPEN_ARGS = "forceopen:true;suspendpassword:true;versionwarning:false"


def ensure_security_module() -> None:
    """보안 모듈이 등록되어 있지 않으면 등록한다 (사용자 레지스트리, 관리자 권한 불필요)."""
    target = MODULE_DIR / f"{MODULE_NAME}.dll"
    if not target.exists():
        # 프로그램 자료 폴더(실행 파일에도 들어감)에 넣어 둔 dll을 먼저, 없으면 설치된 pyhwpx에서 찾는다
        bundled = Path(__file__).resolve().parent.parent / "resources" / "hwp" / f"{MODULE_NAME}.dll"
        if not bundled.exists():
            import importlib.util
            spec = importlib.util.find_spec("pyhwpx")   # dll만 쓰므로 모듈을 불러오지 않고 위치만 찾는다
            bundled = Path(spec.origin).parent / f"{MODULE_NAME}.dll" if spec and spec.origin else None
        if not bundled or not bundled.exists():
            raise ConvertError("한글 보안 모듈 파일을 찾지 못했어요. 프로그램을 다시 설치해주세요.")
        MODULE_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bundled, target)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MODULE_KEY) as key:
            current, _ = winreg.QueryValueEx(key, MODULE_NAME)
            if Path(current).exists():
                return
    except OSError:
        pass
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, MODULE_KEY) as key:
        winreg.SetValueEx(key, MODULE_NAME, 0, winreg.REG_SZ, str(target))


def hwp_to_pdf(src: Path, out: Path) -> None:
    ensure_security_module()
    with _OfficeApp("HWPFrame.HwpObject", "Hwp.exe", "한글") as hwp:
        try:
            _call(lambda: hwp.RegisterModule("FilePathCheckDLL", MODULE_NAME))
            try:
                _call(lambda: setattr(hwp.XHwpWindows.Item(0), "Visible", False))
            except pywintypes.com_error:
                pass  # 창 숨기기에 실패해도 변환은 된다
            try:
                opened = _call(lambda: hwp.Open(str(src), "", OPEN_ARGS))
            except pywintypes.com_error:
                opened = False
            if not opened:
                raise ConvertError(f"{src.name} 파일을 한글에서 열지 못했어요. "
                                   "암호가 걸려 있거나 손상된 파일인지 한글에서 직접 열어 확인해주세요.")
            if not _save_pdf(hwp, out) or not out.exists():
                raise ConvertError(f"{src.name} 파일을 PDF로 만들지 못했어요. 한글에서 직접 PDF로 저장해 넣어주세요.")
            _call(lambda: hwp.Clear(1))  # 저장하지 않고 문서 닫기
        except _Blocked:
            raise ConvertError(f"한글이 안내 창을 띄우고 멈춰서 {src.name} 파일을 변환하지 못했어요. "
                               "한글을 직접 한 번 열어 뜨는 안내 창을 닫은 뒤 다시 넣어주세요.")


BACKUP_DIR = "백업"
FIND_LIMIT = 300   # 같은 글자를 이보다 많이 찾으면 멈춘다 (끝없이 도는 것 방지)


def is_locked(path: Path) -> bool:
    """한글 등 다른 프로그램이 파일을 열고 있는지 (한글은 연 파일을 잠근다)."""
    try:
        os.rename(path, path)
        return False
    except OSError:
        return True


def backup_file(src: Path) -> Path:
    """원본을 고치기 전에 원본 옆 '백업' 폴더에 시각을 붙인 사본을 남긴다."""
    folder = src.parent / BACKUP_DIR
    folder.mkdir(exist_ok=True)
    target = folder / f"{src.stem}_{time.strftime('%Y%m%d-%H%M%S')}{src.suffix}"
    shutil.copy2(src, target)
    return target


def _find_next(hwp, text: str) -> bool:
    pset = hwp.HParameterSet.HFindReplace
    hwp.HAction.GetDefault("RepeatFind", pset.HSet)
    pset.FindString = text
    pset.Direction = 0          # 아래로
    pset.IgnoreMessage = 1      # '문서 끝까지 찾았어요' 같은 안내 창을 띄우지 않음
    pset.FindType = 1
    for name, value in (("FindRegExp", 0), ("UseWildCards", 0), ("WholeWordOnly", 0), ("MatchCase", 1),
                        ("SeveralWords", 0), ("AllWordForms", 0), ("FindJaso", 0)):
        try:   # 사용자가 한글에서 바꿔 둔 찾기 설정(정규식 등)이 끼어들지 않게
            setattr(pset, name, value)
        except Exception:  # noqa: BLE001 — 한글 버전에 없는 설정은 건너뛴다
            pass
    return bool(hwp.HAction.Execute("RepeatFind", pset.HSet))


def _find_pages(hwp, text: str) -> list[int]:
    """문서 처음부터 text를 차례로 찾아 각각 몇 번째 쪽(0부터)에 있는지."""
    hwp.MovePos(2, 0, 0)   # 문서 처음 (값 3개를 모두 넘겨야 연결 방식과 상관없이 동작)
    pages, seen = [], set()
    while len(pages) < FIND_LIMIT and _find_next(hwp, text):
        pos = tuple(hwp.GetPos())
        if pos in seen:      # 끝까지 찾고 처음으로 돌아왔다
            break
        seen.add(pos)
        pages.append(hwp.XHwpDocuments.Active_XHwpDocument.XHwpDocumentInfo.CurrentPage)
    return pages


def edit_hwp(src: Path, old: str, new: str, page: int, ordinal: int, count: int, backup: bool) -> str:
    """원본 hwp에서 page쪽(0부터)에 있는 old 글자를 new로 바꿔 저장한다 (PDF 글자 수정과 함께).
    같은 쪽에 old가 여러 곳이면 PDF에서 찾은 개수(count)와 같을 때만 위에서 ordinal번째를 바꾼다.
    backup이면 고치기 전에 '백업' 폴더에 사본을 남긴다. 바꾸지 못하면 ConvertError (원본은 그대로)."""
    if is_locked(src):
        raise ConvertError(f"{src.name} 파일이 한글(또는 다른 프로그램)에서 열려 있어서 원본은 고치지 못했어요. "
                           "한글에서 직접 고치거나, 파일을 닫은 뒤 다시 고쳐주세요.")
    ensure_security_module()
    with _OfficeApp("HWPFrame.HwpObject", "Hwp.exe", "한글") as hwp:
        try:
            _call(lambda: hwp.RegisterModule("FilePathCheckDLL", MODULE_NAME))
            try:
                _call(lambda: setattr(hwp.XHwpWindows.Item(0), "Visible", False))
            except pywintypes.com_error:
                pass
            if not _call(lambda: hwp.Open(str(src), "", OPEN_ARGS)):
                raise ConvertError(f"{src.name} 파일을 한글에서 열지 못해서 원본은 고치지 못했어요.")
            pages = _call(lambda: _find_pages(hwp, old))
            here = [n for n, p in enumerate(pages) if p == page]
            if not here:
                _call(lambda: hwp.Clear(1))
                where = (f"다른 쪽({', '.join(str(p + 1) for p in sorted(set(pages))[:5])}쪽)에만 있어서"
                         if pages else "찾지 못해서")
                raise ConvertError(f"원본 {src.name}의 {page + 1}쪽에서 '{old}'을(를) {where} 원본은 고치지 못했어요. "
                                   "한글에서 직접 고쳐주세요. (띄어쓰기나 자동 번호가 PDF와 다를 수 있어요)")
            if len(here) > 1 and len(here) != count:
                _call(lambda: hwp.Clear(1))
                raise ConvertError(f"원본 {src.name}의 {page + 1}쪽에 '{old}'이(가) {len(here)}곳 있어서 어느 것인지 "
                                   "정하지 못했어요. 원본은 한글에서 직접 고쳐주세요.")
            target = here[0] if len(here) == 1 else here[ordinal]
            saved = backup_file(src) if backup else None

            def replace() -> bool:
                hwp.MovePos(2, 0, 0)
                for _ in range(target + 1):
                    if not _find_next(hwp, old):
                        return False
                ins = hwp.HParameterSet.HInsertText
                hwp.HAction.GetDefault("InsertText", ins.HSet)
                ins.Text = new
                return bool(hwp.HAction.Execute("InsertText", ins.HSet)) and bool(hwp.Save(True))   # 값을 꼭 넘긴다 (빠지면 '매개 변수의 개수' 오류)
            if not _call(replace):
                _call(lambda: hwp.Clear(1))
                raise ConvertError(f"원본 {src.name}을(를) 고치지 못했어요. 한글에서 직접 고쳐주세요.")
            _call(lambda: hwp.Clear(1))
        except _Blocked:
            raise ConvertError(f"한글이 안내 창을 띄우고 멈춰서 원본 {src.name}은(는) 고치지 못했어요. "
                               "한글을 직접 한 번 열어 뜨는 안내 창을 닫은 뒤 다시 고쳐주세요.")
    return f"원본 {src.name}도 고쳤어요" + (f" (고치기 전 파일: {BACKUP_DIR}\\{saved.name})" if saved else "")


def _save_pdf(hwp, out: Path) -> bool:
    """한글의 '다른 이름으로 저장 → PDF'. 한글에서 인쇄하는 것과 같은 결과이고 그림은 원본 화질 그대로다."""
    def run(action: str, attributes: int) -> bool:
        pset = hwp.HParameterSet.HFileOpenSave
        hwp.HAction.GetDefault(action, pset.HSet)
        pset.filename = str(out)
        pset.Format = "PDF"
        pset.Attributes = attributes
        return bool(hwp.HAction.Execute(action, pset.HSet))
    return _call(lambda: run("FileSaveAs_S", 0)) or _call(lambda: run("FileSaveAsPdf", 16384))
