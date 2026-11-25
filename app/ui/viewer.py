"""PDF 뷰어(가운데): 회색 바탕 + 아래 고정 줄 (5-3).

- 아래 고정 줄 오른쪽: 보기 막대 [보기 방식 ▾] | [−] 100% [+] | [쪽 맞춤]
- 아래 고정 줄 왼쪽: 선택 막대 (쪽을 골랐을 때만). 종이를 가리지 않게 따로 자리를 둔다 (2026-11-12 요청)
- 종이 영역 왼쪽 아래(떠 있음): 변환 진행 카드 (파일 넣는 중에만)
"""

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QStackedLayout, QToolButton, QVBoxLayout, QWidget

from app.pdf.document import PdfDocument
from app.ui.icons import icon
from app.ui.overlays import EditPreview, ProgressCard, SelectionBar
from app.ui.page_view import FIT_PAGE, FIT_WIDTH, LAYOUTS, ZOOM_MAX, ZOOM_MIN, PageView
from app.ui.theme import COLOR, FILE_TAG_COLOR, SIZE
from app.ui.widgets import icon_button, vline


class ViewBar(QWidget):
    """[현재 보기 방식 ▾] | [−] 100% [+] | [쪽 맞춤]"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("viewBar")
        self.setAttribute(Qt.WA_StyledBackground)
        s = SIZE["space"]

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self.layout_button = QToolButton()
        self.layout_button.setProperty("role", "flat")
        self.layout_button.setIconSize(QSize(SIZE["icon"], SIZE["icon"]))
        self.layout_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.layout_button.setToolTip("보기 방식 바꾸기")
        self.layout_button.setCursor(Qt.PointingHandCursor)
        self.set_layout_name("vertical")

        self.zoom_out_button = icon_button("minus", "축소 (Ctrl + 마우스 휠)", flat=True)
        self.zoom_label = QLabel("100%")
        self.zoom_label.setAlignment(Qt.AlignCenter)
        self.zoom_label.setFixedWidth(5 * s + 4)
        self.zoom_in_button = icon_button("plus", "확대 (Ctrl + 마우스 휠)", flat=True)

        self.fit_page_button = QToolButton()
        self.fit_page_button.setProperty("role", "flat")
        self.fit_page_button.setText("쪽 맞춤")
        self.fit_page_button.setToolTip("쪽 맞춤 (Ctrl+0)")
        self.fit_page_button.setCursor(Qt.PointingHandCursor)
        self.fit_page_button.setCheckable(True)  # 쪽 맞춤 상태일 때 '켜짐' 모양

        layout.addWidget(self.layout_button)
        layout.addWidget(vline())
        layout.addWidget(self.zoom_out_button)
        layout.addWidget(self.zoom_label)
        layout.addWidget(self.zoom_in_button)
        layout.addWidget(vline())
        layout.addWidget(self.fit_page_button)
        self.set_active(False)

    def set_layout_name(self, key: str) -> None:
        self.layout_button.setText(f"{LAYOUTS[key]} ▾")
        self.layout_button.setIcon(icon(f"layout_{key}"))
        self.adjustSize()

    def set_active(self, active: bool) -> None:
        """문서가 열려 있을 때만 쓸 수 있다."""
        for w in (self.layout_button, self.zoom_out_button, self.zoom_in_button, self.fit_page_button):
            w.setEnabled(active)
        self.zoom_label.setProperty("text_role", None if active else "sub")
        self.zoom_label.style().polish(self.zoom_label)

    def show_zoom(self, zoom: float, fit_page: bool) -> None:
        self.zoom_label.setText(f"{round(zoom * 100)}%")
        self.zoom_out_button.setEnabled(zoom > ZOOM_MIN + 0.001)
        self.zoom_in_button.setEnabled(zoom < ZOOM_MAX - 0.001)
        self.fit_page_button.setChecked(fit_page)


class DropZone(QWidget):
    """빈 화면 가운데의 '여기에 놓으세요' 자리: 점선 테두리, 넣을 수 있는 파일 종류 꼬리표.
    파일을 창 위로 끌고 오면 연한 파랑 바탕과 파란 점선으로 바뀐다."""
    KINDS = [("hwp", "hwp"), ("엑셀", "xlsx"), ("워드", "docx"), ("PDF", "pdf"), ("사진", "jpg")]

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.active = False
        self.setFixedSize(480, 280)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(32, 32, 32, 32)
        lay.setSpacing(SIZE["space"])
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignCenter)
        self.title = QLabel("여기에 파일을 놓으세요")
        self.title.setProperty("text_role", "title")
        self.hint = QLabel("파일 이름 앞 번호 순서대로 PDF로 바꿔 합쳐요.\n"
                           "위쪽 [열기]로 PDF·편집 기록을, 왼쪽 [파일 넣기]로 파일을 골라도 돼요.")
        self.hint.setProperty("text_role", "sub")
        for label in (self.title, self.hint):
            label.setAlignment(Qt.AlignCenter)
        tags = QHBoxLayout()
        tags.setSpacing(6)
        tags.addStretch(1)
        for text, kind in self.KINDS:
            tag = QLabel(text)
            tag.setAlignment(Qt.AlignCenter)
            tag.setStyleSheet(f"background: {FILE_TAG_COLOR[kind]}; color: white; border-radius: 4px;"
                              "padding: 2px 8px; font-size: 12px; font-weight: 500;")
            tags.addWidget(tag)
        tags.addStretch(1)
        lay.addStretch(1)
        lay.addWidget(self.icon)
        lay.addSpacing(4)
        lay.addWidget(self.title)
        lay.addWidget(self.hint)
        lay.addSpacing(8)
        lay.addLayout(tags)
        lay.addStretch(1)
        self.set_active(False)

    def set_active(self, active: bool) -> None:
        self.active = active
        self.icon.setPixmap(icon("import_pages", COLOR["primary"] if active else COLOR["text_sub"], 32).pixmap(32, 32))
        self.title.setText("놓으면 바로 넣어요" if active else "여기에 파일을 놓으세요")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        color = QColor(COLOR["primary"] if self.active else COLOR["text_sub"])
        if not self.active:
            color.setAlphaF(0.45)
        pen = QPen(color, 1.5, Qt.CustomDashLine)
        pen.setDashPattern([6, 4])
        p.setPen(pen)
        p.setBrush(QColor(COLOR["primary_soft"] if self.active else COLOR["white"]))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), SIZE["radius_float"], SIZE["radius_float"])


class Viewer(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("viewer")
        self.setAttribute(Qt.WA_StyledBackground)

        # 문서가 없을 때: 파일을 놓을 자리 (끌어 오면 파랗게 바뀐다)
        empty = QWidget()
        self.drop_zone = DropZone()
        empty_layout = QVBoxLayout(empty)
        empty_layout.setContentsMargins(4 * SIZE["space"], 4 * SIZE["space"], 4 * SIZE["space"], 4 * SIZE["space"])
        empty_layout.addStretch(1)
        empty_layout.addWidget(self.drop_zone, 0, Qt.AlignHCenter)
        empty_layout.addStretch(1)

        self.page_view = PageView()
        pages = QWidget()
        self._stack = QStackedLayout(pages)
        self._stack.addWidget(empty)
        self._stack.addWidget(self.page_view)

        # 아래 고정 줄: 선택 막대(왼쪽)와 보기 막대(오른쪽)가 종이를 가리지 않게 따로 자리를 둔다
        footer = QWidget()
        footer.setObjectName("viewerFooter")
        footer.setAttribute(Qt.WA_StyledBackground)
        footer.setFixedHeight(SIZE["viewer_footer"])
        self.view_bar = ViewBar()
        self.selection_bar = SelectionBar()
        # 폭이 좁아 한 줄에 다 안 들어가면 선택 막대를 윗줄, 보기 막대를 아랫줄로 (_arrange_footer)
        foot = QGridLayout(footer)
        foot.setContentsMargins(2 * SIZE["space"], 0, 2 * SIZE["space"], 0)
        foot.setSpacing(0)
        foot.setColumnStretch(1, 1)
        self._footer, self._foot, self._stacked = footer, foot, None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(pages, 1)
        outer.addWidget(footer)
        self._pages = pages

        self._arrange_footer()   # 막대들을 바로 고정 줄에 넣는다 (부모 없는 창으로 뜨지 않게)
        self.progress_card = ProgressCard(self)
        self.edit_preview = EditPreview(self)

        bar, view = self.view_bar, self.page_view
        bar.zoom_in_button.clicked.connect(lambda: view.zoom_in())
        bar.zoom_out_button.clicked.connect(lambda: view.zoom_out())
        bar.fit_page_button.clicked.connect(lambda: view.fit_page())
        view.zoom_changed.connect(lambda zoom: bar.show_zoom(zoom, view.fit_mode == FIT_PAGE))

    def set_document(self, document: PdfDocument | None) -> None:
        view = self.page_view
        view.set_document(document)
        has_pages = bool(document and document.page_count)
        self._stack.setCurrentWidget(view if has_pages else self._stack.widget(0))
        self.view_bar.set_active(has_pages)
        if has_pages:  # 새 문서도 쓰던 맞춤 방식·배율 그대로
            if view.fit_mode == FIT_WIDTH:
                view.fit_width()
            elif view.fit_mode == FIT_PAGE:
                view.fit_page()
            else:
                view.set_zoom(view.zoom)
        self.place_overlays()

    def refresh(self) -> None:
        """쪽을 고친 뒤 다시 그린다."""
        view = self.page_view
        has_pages = bool(view.canvas.document and view.canvas.document.page_count)
        self._stack.setCurrentWidget(view if has_pages else self._stack.widget(0))
        self.view_bar.set_active(has_pages)
        view.refresh()
        self.place_overlays()

    def _arrange_footer(self) -> None:
        sel, bar = self.selection_bar, self.view_bar
        need = (sel.sizeHint().width() + bar.sizeHint().width() + 5 * SIZE["space"]
                if sel.isVisibleTo(self) else 0)
        stacked = need > self.width()
        if stacked == self._stacked:
            return
        self._stacked = stacked
        foot = self._foot
        foot.removeWidget(sel)
        foot.removeWidget(bar)
        if stacked:
            foot.addWidget(sel, 0, 0, 1, 3, Qt.AlignLeft | Qt.AlignVCenter)
            foot.addWidget(bar, 1, 0, 1, 3, Qt.AlignRight | Qt.AlignVCenter)
        else:
            foot.addWidget(sel, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
            foot.addWidget(bar, 0, 2, Qt.AlignRight | Qt.AlignVCenter)
        self._footer.setFixedHeight(SIZE["viewer_footer"] * (2 if stacked else 1) - (8 if stacked else 0))

    def place_overlays(self) -> None:
        """떠 있는 진행 카드만 종이 영역 왼쪽 아래에 놓는다 (선택·보기 막대는 아래 고정 줄에 있음)."""
        self._arrange_footer()
        margin = 2 * SIZE["space"]
        card = self.progress_card
        card.adjustSize()
        card.move(margin, self._pages.height() - card.height() - margin)
        card.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.place_overlays()
