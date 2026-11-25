"""작은 설정 창들."""

import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QRadioButton,
                               QScrollArea, QVBoxLayout, QWidget)

from app.pdf.compare import FileDiff, PageDiff, changed_words, page_image
from app.pdf.document import PAPERS, HwpBlock, PdfDocument
from app.ui.widgets import button


def _pages_text(numbers: list[int], limit: int = 8) -> str:
    """[0, 1, 4] → '1·2·5쪽' (많으면 줄인다)."""
    shown = "·".join(str(n + 1) for n in numbers[:limit])
    return f"{shown}{' 외' if len(numbers) > limit else ''}쪽"


def _dialog_buttons(dialog: QDialog, ok: str, cancel: str) -> QDialogButtonBox:
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.button(QDialogButtonBox.Ok).setText(ok)
    buttons.button(QDialogButtonBox.Cancel).setText(cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    return buttons


def _scroll_rows() -> tuple[QScrollArea, QVBoxLayout]:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    holder = QWidget()
    rows = QVBoxLayout(holder)
    rows.setContentsMargins(0, 0, 0, 0)
    rows.setSpacing(12)
    scroll.setWidget(holder)
    return scroll, rows


class RelinkDialog(QDialog):
    """편집 기록을 열었는데 원본 hwp를 찾지 못했을 때: 파일별로 새 위치를 골라 다시 연결한다.
    하나를 연결하면 같은 폴더에 있는 나머지 파일도 이름으로 찾아 함께 연결한다."""

    def __init__(self, missing: list[tuple[Path, str, int]], start_folder: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("원본 파일 다시 연결")
        self.setMinimumSize(520, 300)
        self.links: dict[Path, Path] = {}
        self._start = start_folder
        self._labels: dict[Path, QLabel] = {}
        self._names = {old: name for old, name, _ in missing}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        lead = QLabel(f"원본 hwp {len(missing)}개를 찾지 못했어요. 옮기거나 이름을 바꿨다면 [찾기]로 새 위치를 골라주세요.\n"
                      "연결하지 않아도 보고서는 그대로 쓸 수 있고, 그 파일의 '바뀐 원본 다시 넣기'만 안 돼요.")
        lead.setProperty("text_role", "sub")
        lead.setWordWrap(True)
        scroll, rows = _scroll_rows()
        for old, name, count in missing:
            row = QHBoxLayout()
            texts = QVBoxLayout()
            texts.setSpacing(2)
            title = QLabel(f"{name}  ({count}쪽)")
            title.setStyleSheet("font-weight: 600;")
            where = QLabel(f"찾을 수 없어요: {old}")
            where.setProperty("text_role", "sub")
            where.setWordWrap(True)
            self._labels[old] = where
            texts.addWidget(title)
            texts.addWidget(where)
            find = button("찾기", "open")
            find.setProperty("size", "panel")
            find.clicked.connect(lambda _=False, o=old: self._choose(o))
            row.addLayout(texts, 1)
            row.addWidget(find)
            rows.addLayout(row)
        rows.addStretch(1)
        layout.addWidget(lead)
        layout.addWidget(scroll, 1)
        layout.addWidget(_dialog_buttons(self, "연결하기", "나중에 하기"))

    def _choose(self, old: Path) -> None:
        path, _ = QFileDialog.getOpenFileName(self, f"{self._names[old]}의 새 위치 고르기", self._start,
                                              "한글 파일 (*.hwp *.hwpx)")
        if not path:
            return
        new = Path(path)
        self._set(old, new)
        self._start = str(new.parent)
        for other, name in self._names.items():   # 같은 폴더로 같이 옮긴 파일들
            guess = new.parent / name
            if other not in self.links and guess.exists():
                self._set(other, guess)

    def _set(self, old: Path, new: Path) -> None:
        self.links[old] = new
        self._labels[old].setText(f"연결했어요: {new}")


class RefreshDialog(QDialog):
    """원본 hwp가 바뀐 파일 목록. 고른 파일만 다시 변환해 갈아끼운다."""

    def __init__(self, blocks: list[HwpBlock], parent=None):
        super().__init__(parent)
        self.setWindowTitle("바뀐 원본 다시 넣기")
        self.setMinimumSize(560, 340)
        self._checks: list[tuple[QCheckBox, Path]] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        lead = QLabel(f"보고서를 만든 뒤 원본이 바뀐 hwp 파일이 {len(blocks)}개 있어요. "
                      "다시 넣을 파일을 골라주세요. 되돌리기(Ctrl+Z)로 돌릴 수 있어요.")
        lead.setProperty("text_role", "sub")
        lead.setWordWrap(True)
        scroll, rows = _scroll_rows()
        for block in blocks:
            box = QVBoxLayout()
            box.setSpacing(2)
            try:
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(block.path.stat().st_mtime))
            except OSError:
                when = "?"
            check = QCheckBox(f"{block.name}   (고친 시각 {when})")
            check.setChecked(True)
            check.setStyleSheet("font-weight: 600;")
            self._checks.append((check, block.path))
            box.addWidget(check)
            if block.full:
                how = f"보고서에 원본 {block.total}쪽이 모두 들어 있어요 → 장 전체를 새로 바꿔요 (쪽 수가 바뀌어도 괜찮아요)"
                if block.scattered:
                    how += f"\n쪽들이 여러 곳에 흩어져 있어서 첫 쪽 자리({block.rows[0] + 1}쪽)에 모아 넣어요"
            else:
                total = f"{block.total}쪽 중 " if block.total else ""
                how = (f"보고서에 원본 {total}{_pages_text(block.originals)}만 들어 있어요 → 같은 번호 쪽만 바꿔요\n"
                       "원본 쪽 수가 바뀌었다면 다른 쪽이 들어갈 수 있으니 바꾼 뒤 확인해주세요")
            note = QLabel(how)
            note.setProperty("text_role", "sub")
            note.setWordWrap(True)
            note.setContentsMargins(24, 0, 0, 0)
            box.addWidget(note)
            if block.edits:
                shown = ", ".join(f"'{old}' → '{new}' ({row + 1}쪽)" for row, old, new in block.edits[:5])
                more = f" 외 {len(block.edits) - 5}곳" if len(block.edits) > 5 else ""
                warn = QLabel(f"PDF에서 고친 글자 {len(block.edits)}곳이 사라져요: {shown}{more}\n"
                              "원본 hwp에도 똑같이 고쳤는지 확인하고 넣어주세요.")
                warn.setObjectName("warningText")
                warn.setWordWrap(True)
                warn.setContentsMargins(24, 0, 0, 0)
                box.addWidget(warn)
            rows.addLayout(box)
        rows.addStretch(1)
        layout.addWidget(lead)
        layout.addWidget(scroll, 1)
        layout.addWidget(_dialog_buttons(self, "고른 파일 다시 넣기", "나중에 하기"))

    def chosen(self) -> list[Path]:
        return [path for check, path in self._checks if check.isChecked()]


class ReplaceDialog(QDialog):
    """페이지 교체: 원본 hwp를 다시 변환해 비교한 결과. 바뀐 쪽을 전/후 그림으로 보여주고 체크한 쪽만 바꾼다."""
    THUMB = 170

    def __init__(self, files: list[FileDiff], document: PdfDocument, parent=None):
        super().__init__(parent)
        self.setWindowTitle("페이지 교체 — 바뀐 쪽 확인")
        self.setMinimumSize(620, 520)
        self._files = files
        self._checks: dict[int, list[tuple[QCheckBox, PageDiff]]] = {}
        self._whole: dict[int, QRadioButton] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        found = sum(len(f.changed) for f in files)
        if found or any(f.count_changed for f in files):
            text = ("원본 hwp를 다시 변환해 보고서와 한 쪽씩 비교했어요. 바뀐 쪽을 체크해 두었어요.\n"
                    "체크한 쪽만 바꾸고, 나머지 쪽(PDF에서 글자 고친 쪽 포함)은 그대로 둬요. 되돌리기(Ctrl+Z)로 돌릴 수 있어요.")
        else:
            text = ("원본 hwp를 다시 변환해 비교했지만 바뀐 쪽을 찾지 못했어요. 한글에서 고친 뒤 저장했는지 확인해주세요.\n"
                    "그래도 바꾸려면 고른 쪽을 체크하세요.")
        lead = QLabel(text)
        lead.setProperty("text_role", "sub")
        lead.setWordWrap(True)
        scroll, rows = _scroll_rows()
        for n, diff in enumerate(files):
            rows.addLayout(self._file_section(n, diff, document))
        rows.addStretch(1)
        layout.addWidget(lead)
        layout.addWidget(scroll, 1)
        layout.addWidget(_dialog_buttons(self, "체크한 쪽 바꾸기", "취소"))

    def _file_section(self, n: int, diff: FileDiff, document: PdfDocument) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(6)
        changed = diff.changed
        total = len(diff.pages)
        head = QLabel(f"{diff.block.name}: 보고서에 든 {total}쪽 중 {len(changed)}쪽이 바뀌었어요"
                      + (f" (원본 {_pages_text([d.page for d in changed])})" if changed else ""))
        head.setStyleSheet("font-weight: 600;")
        head.setWordWrap(True)
        box.addWidget(head)
        if diff.count_changed:
            warn = QLabel(f"원본 쪽 수가 {diff.block.total}쪽 → {diff.source.doc.page_count}쪽으로 바뀌었어요. "
                          "중간에 쪽이 늘거나 줄면 그 뒤 쪽들이 밀려서, 같은 번호끼리 비교하면 맞지 않아요.")
            warn.setObjectName("warningText")
            warn.setWordWrap(True)
            box.addWidget(warn)
            if diff.block.full:
                group = QButtonGroup(self)
                whole = QRadioButton(f"장 전체 바꾸기 (권장) — {diff.source.doc.page_count}쪽을 통째로 새로 넣어요")
                pages = QRadioButton("아래에서 체크한 쪽만 바꾸기")
                whole.setChecked(True)
                for radio in (whole, pages):
                    group.addButton(radio)
                    box.addWidget(radio)
                self._whole[n] = whole
                whole.toggled.connect(lambda on, k=n: self._enable_pages(k, not on))
            else:
                note = QLabel("일부 쪽만 넣은 파일이라 같은 번호 쪽만 바꿀 수 있어요. 바꾼 뒤 꼭 확인해주세요.")
                note.setProperty("text_role", "sub")
                note.setWordWrap(True)
                box.addWidget(note)
        self._checks[n] = []
        shown = [d for d in diff.pages if d.status == "changed" or d.picked]
        for d in shown:
            box.addWidget(self._page_row(n, d, diff, document))
        if not shown:
            none = QLabel("바뀐 쪽이 없어요.")
            none.setProperty("text_role", "sub")
            box.addWidget(none)
        self._enable_pages(n, n not in self._whole)
        return box

    def _page_row(self, n: int, d: PageDiff, diff: FileDiff, document: PdfDocument) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(12)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        check = QCheckBox(f"보고서 {d.row + 1}쪽 (원본 {d.page + 1}쪽)")
        check.setChecked(d.status == "changed")
        status = {"changed": "바뀌었어요", "same": "바뀐 곳이 없어요 (고른 쪽)",
                  "gone": "새 원본에는 이 쪽이 없어요"}[d.status]
        info = QLabel(status)
        info.setProperty("text_role", "sub")
        texts.addWidget(check)
        texts.addWidget(info)
        if d.edits:
            shown = ", ".join(f"'{old}' → '{new}'" for old, new in d.edits[:3])
            warn = QLabel(f"바꾸면 PDF에서 고친 글자가 사라져요: {shown}")
            warn.setObjectName("warningText")
            warn.setWordWrap(True)
            texts.addWidget(warn)
        texts.addStretch(1)
        lay.addLayout(texts, 1)
        before = document.render(d.row, self.THUMB / document.page_size(d.row)[1])
        lay.addWidget(self._thumb(QPixmap.fromImage(before), "지금"))
        if d.status == "gone":
            check.setChecked(False)
            check.setEnabled(False)
        else:
            marks = []
            if d.status == "changed":   # 바뀐 낱말 자리를 빨간 상자로
                ref = document.pages[d.row]
                marks = changed_words(ref.source.doc[ref.index], diff.source.doc[d.page])
            after = page_image(diff.source, d.page, self.THUMB, marks)
            lay.addWidget(self._thumb(QPixmap.fromImage(after), "바꾼 뒤"))
        self._checks[n].append((check, d))
        return row

    def _thumb(self, pixmap: QPixmap, caption: str) -> QWidget:
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        image = QLabel()
        image.setPixmap(pixmap.scaledToHeight(self.THUMB, Qt.SmoothTransformation))
        image.setStyleSheet("border: 1px solid #DDE2E8; background: white;")
        label = QLabel(caption)
        label.setProperty("text_role", "sub")
        label.setAlignment(Qt.AlignCenter)
        lay.addWidget(image)
        lay.addWidget(label)
        return holder

    def _enable_pages(self, n: int, on: bool) -> None:
        for check, d in self._checks.get(n, []):
            check.setEnabled(on and d.status != "gone")

    def plan(self) -> list[tuple[FileDiff, str, list[PageDiff]]]:
        """[(파일, 'whole' 장 전체 / 'pages' 쪽만, 바꿀 쪽들)]. 바꿀 것이 없는 파일은 빠진다."""
        result = []
        for n, diff in enumerate(self._files):
            if n in self._whole and self._whole[n].isChecked():
                result.append((diff, "whole", []))
                continue
            chosen = [d for check, d in self._checks[n] if check.isChecked() and check.isEnabled()]
            if chosen:
                result.append((diff, "pages", chosen))
        return result


class PaperDialog(QDialog):
    """용지 크기 맞추기: 모든 쪽 또는 선택한 쪽을 A4·A3 등으로. 내용은 비율을 지키며 새 용지에 맞춘다."""

    def __init__(self, summary_all: dict[str, int], summary_selected: dict[str, int], parent=None):
        super().__init__(parent)
        self.setWindowTitle("용지 크기 맞추기")
        self.setMinimumWidth(420)
        self._summaries = {"all": summary_all, "selected": summary_selected}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(8)

        def heading(text: str) -> QLabel:
            label = QLabel(text)
            label.setProperty("text_role", "section")
            return label

        self.target = QButtonGroup(self)
        all_count, sel_count = sum(summary_all.values()), sum(summary_selected.values())
        self.all_radio = QRadioButton(f"모든 쪽 ({all_count}쪽)")
        self.sel_radio = QRadioButton(f"선택한 쪽 ({sel_count}쪽)")
        self.sel_radio.setEnabled(sel_count > 0)
        (self.sel_radio if sel_count else self.all_radio).setChecked(True)
        for radio in (self.all_radio, self.sel_radio):
            self.target.addButton(radio)
        self.current = QLabel("")
        self.current.setProperty("text_role", "sub")
        self.current.setWordWrap(True)

        self.paper = QComboBox()
        for name, (w, h) in PAPERS.items():
            self.paper.addItem(f"{name}  ({round(w / 72 * 25.4)}×{round(h / 72 * 25.4)}mm)", name)

        self.orientation = QButtonGroup(self)
        options = (("keep", "쪽마다 지금 방향 그대로 (세로는 세로, 가로는 가로)"),
                   ("portrait", "모두 세로"), ("landscape", "모두 가로"))
        radios = []
        for key, text in options:
            radio = QRadioButton(text)
            radio.setProperty("key", key)
            radio.setChecked(key == "keep")
            self.orientation.addButton(radio)
            radios.append(radio)

        note = QLabel("내용은 비율을 지키며 새 용지에 맞춰 줄이거나 키워요. 이미 그 크기인 쪽은 그대로 둬요.\n"
                      "원본 파일은 바뀌지 않고, 되돌리기(Ctrl+Z)로 돌릴 수 있어요.")
        note.setProperty("text_role", "sub")
        note.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("바꾸기")
        buttons.button(QDialogButtonBox.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout.addWidget(heading("대상"))
        layout.addWidget(self.all_radio)
        layout.addWidget(self.sel_radio)
        layout.addWidget(self.current)
        layout.addSpacing(4)
        layout.addWidget(heading("용지"))
        layout.addWidget(self.paper)
        layout.addSpacing(4)
        layout.addWidget(heading("방향"))
        for radio in radios:
            layout.addWidget(radio)
        layout.addSpacing(4)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self.target.buttonToggled.connect(lambda *_: self._show_current())
        self._show_current()

    def _show_current(self) -> None:
        summary = self._summaries["selected" if self.sel_radio.isChecked() else "all"]
        text = " · ".join(f"{name} {count}쪽" for name, count in sorted(summary.items(), key=lambda x: -x[1]))
        self.current.setText(f"지금 용지: {text}" if text else "")

    def choice(self) -> tuple[bool, str, str]:
        """(선택한 쪽만인지, 용지 이름, 방향)"""
        return (self.sel_radio.isChecked(), self.paper.currentData(),
                self.orientation.checkedButton().property("key"))


class FontMapDialog(QDialog):
    """글꼴 연결표: PDF 안 글꼴 이름 → PC 글꼴 파일. 글자 수정에서 '다음에도 자동 연결'로 쌓인다."""

    def __init__(self, font_map: dict[str, str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("글꼴 연결표")
        self.setMinimumSize(460, 360)
        self.font_map = dict(font_map)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(8)
        lead = QLabel("글자 수정에서 PDF 글꼴을 PC에서 찾지 못해 직접 고른 글꼴이 여기에 저장돼요.\n"
                      "이름이 같은 글꼴은 자동으로 찾으므로 여기에 없어도 돼요.")
        lead.setProperty("text_role", "sub")
        lead.setWordWrap(True)
        self.list = QListWidget()
        self.list.setObjectName("orderList")
        for pdf_font, path in sorted(self.font_map.items()):
            item = QListWidgetItem(f"{pdf_font}  →  {Path(path).stem}")
            item.setData(256, pdf_font)
            item.setToolTip(path)
            self.list.addItem(item)
        if not self.font_map:
            self.list.addItem("아직 저장한 연결이 없어요")
        remove = button("고른 연결 지우기", "trash")
        remove.setProperty("size", "panel")
        remove.clicked.connect(self._remove)
        remove.setEnabled(bool(self.font_map))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("확인")
        buttons.button(QDialogButtonBox.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(remove)
        row.addStretch(1)
        layout.addWidget(lead)
        layout.addWidget(self.list, 1)
        layout.addLayout(row)
        layout.addWidget(buttons)

    def _remove(self) -> None:
        item = self.list.currentItem()
        key = item.data(256) if item else None
        if key:
            self.font_map.pop(key, None)
            self.list.takeItem(self.list.row(item))
