"""페이지 교체: 원본 hwp를 다시 변환한 PDF와 보고서 쪽을 한 쪽씩 비교해 바뀐 쪽을 찾는다.

- 같은 번호 쪽끼리 글자(띄어쓰기 무시)와 작은 그림을 비교한다.
- PDF에서 글자를 고친 쪽은 고친 글자를 되돌려 본 글자로도 비교하고, 그림은 비교하지 않는다
  (고친 자리만 다르게 그려지므로). 원본 hwp에도 똑같이 고쳤다면 '같음'으로 나온다.
- 원본 쪽 수가 바뀌면 그 뒤로는 쪽이 밀려 대부분 '바뀜'으로 나오므로 장 전체 교체를 권한다.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

# 순서 주의: PySide6를 pymupdf보다 먼저 (document.py 설명 참고)
from PySide6.QtCore import QRectF  # isort: skip
from PySide6.QtGui import QColor, QImage, QPainter, QPen  # isort: skip
import pymupdf  # isort: skip

from app.pdf.document import HwpBlock, PdfDocument, Source

SCALE = 0.5              # 비교용 그림 크기 (36dpi): 그림·표·도면이 바뀐 것을 찾기에 충분하다
PIXEL_STEP = 48          # 밝기가 이만큼 넘게 달라야 다른 점으로 센다
NOISE_PIXELS = 3         # 이 정도 점 차이는 같은 쪽으로 본다


@dataclass
class PageDiff:
    row: int                 # 보고서 쪽 (0부터)
    page: int                # 원본 hwp 쪽 (0부터)
    status: str              # changed(바뀜) / same(같음) / gone(새 원본에 그 쪽이 없음)
    edits: tuple = ()        # 이 쪽에서 PDF로 고친 글자 (교체하면 사라진다)
    picked: bool = False     # 사용자가 썸네일에서 고른 쪽


@dataclass
class FileDiff:
    path: Path
    block: HwpBlock
    source: Source           # 다시 변환한 원본
    pages: list[PageDiff] = field(default_factory=list)

    @property
    def changed(self) -> list[PageDiff]:
        return [d for d in self.pages if d.status == "changed"]

    @property
    def count_changed(self) -> bool:
        """원본 쪽 수가 바뀌었는지."""
        return bool(self.block.total) and self.source.doc.page_count != self.block.total


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _text(page: pymupdf.Page) -> str:
    return _norm(page.get_text("text", sort=True))


def _pixels(page: pymupdf.Page) -> tuple[int, int, bytes]:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(SCALE, SCALE), colorspace=pymupdf.csGRAY, alpha=False)
    return pix.width, pix.height, pix.samples


def same_page(old: pymupdf.Page, new: pymupdf.Page, edits: tuple = ()) -> bool:
    old_text, new_text = _text(old), _text(new)
    if edits:
        undone = old_text
        for before, after in reversed(edits):
            undone = undone.replace(_norm(after), _norm(before), 1)
        return new_text in (old_text, undone)
    if old_text != new_text:
        return False
    (w1, h1, a), (w2, h2, b) = _pixels(old), _pixels(new)
    if (w1, h1) != (w2, h2):
        return False
    if a == b:
        return True
    return sum(1 for x, y in zip(a, b) if abs(x - y) > PIXEL_STEP) <= NOISE_PIXELS


def compare_file(document: PdfDocument, path: Path, source: Source, picked: list[int]) -> FileDiff:
    """원본 hwp 하나에서 온 보고서 쪽들을 다시 변환한 source와 같은 번호끼리 비교한다."""
    block = document.hwp_block(path)
    result = FileDiff(path, block, source)
    for row in block.rows:
        ref = document.pages[row]
        k = document.original_page(row)
        if k >= source.doc.page_count:
            status = "gone"
        else:
            status = "same" if same_page(ref.source.doc[ref.index], source.doc[k], ref.edits) else "changed"
        result.pages.append(PageDiff(row, k, status, ref.edits, row in picked))
    return result


def changed_words(old: pymupdf.Page, new: pymupdf.Page) -> list[pymupdf.Rect]:
    """새 쪽에서 예전 쪽에 없던 낱말들의 위치 (비교 창에서 빨간 상자로 표시)."""
    remaining = Counter(w[4] for w in old.get_text("words"))
    marks = []
    for w in new.get_text("words"):
        if remaining[w[4]] > 0:
            remaining[w[4]] -= 1
        else:
            marks.append(pymupdf.Rect(w[:4]))
    return marks


def page_image(source: Source, page: int, height: int, marks: list[pymupdf.Rect] = ()) -> QImage:
    """다시 변환한 원본 쪽의 작은 그림 (비교 창 '바꾼 뒤' 썸네일). marks 자리에 빨간 상자."""
    p = source.doc[page]
    scale = height / p.rect.height
    matrix = pymupdf.Matrix(scale, scale)
    pix = p.get_pixmap(matrix=matrix, alpha=False)
    image = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
    if marks:
        painter = QPainter(image)
        painter.setPen(QPen(QColor("#B3322A"), 2))
        for r in marks:
            box = (r * p.rotation_matrix * matrix).normalize() + (-2, -2, 2, 2)
            painter.drawRect(QRectF(box.x0, box.y0, box.width, box.height))
        painter.end()
    return image
