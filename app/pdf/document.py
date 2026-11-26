"""편집 중인 보고서 한 건을 다룬다. 화면 코드는 pymupdf를 직접 쓰지 않고 이 파일을 거친다.

구조: 보고서 = 쪽 목록(PageRef). 각 쪽은 '어느 원본 PDF의 몇 번째 쪽을, 몇 도 더 돌려서' 쓰는지만 기억한다.
회전·삭제·순서 바꾸기·되돌리기는 이 목록만 바꾸므로 빠르고, 원본 파일은 절대 바뀌지 않는다.
실제 PDF는 저장할 때 한 번에 만든다 (CLAUDE.md 7-6 규칙 적용).
"""

import hashlib
import itertools
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

# 순서 주의: PySide6를 pymupdf보다 먼저 불러온다.
# pymupdf가 먼저 오면 윈도우의 오래된 C++ 런타임(msvcp140.dll)이 먼저 올라가
# PySide6가 그 위에서 실행되다 프로그램이 강제 종료된다.
from PySide6.QtCore import QRectF  # isort: skip
from PySide6.QtGui import QImage  # isort: skip
import pymupdf  # isort: skip

from app.pdf import text_edit  # noqa: E402
from app.pdf.generate import PageNumbers, stamp_page_numbers  # noqa: E402

A4 = (595.28, 841.89)  # pt

# 용지 크기 (세로 기준, pt = 1/72인치). B4·B5는 우리나라에서 쓰는 JIS 규격
PAPERS = {
    "A4": (595.28, 841.89),
    "A3": (841.89, 1190.55),
    "B4": (728.50, 1031.81),
    "B5": (515.91, 728.50),
    "Letter": (612.0, 792.0),
    "Legal": (612.0, 1008.0),
}


def paper_name(width: float, height: float) -> str:
    """크기로 용지 이름 찾기 (2% 안쪽이면 같은 용지로 본다)."""
    short, long_ = sorted((width, height))
    direction = "가로" if width > height else "세로"
    for name, (w, h) in PAPERS.items():
        if abs(short - w) / w < 0.02 and abs(long_ - h) / h < 0.02:
            return f"{name} {direction}"
    return f"{round(width / 72 * 25.4)}×{round(height / 72 * 25.4)}mm"


def _qrect(r: pymupdf.Rect) -> tuple[float, float, float, float]:
    r = r.normalize()
    return r.x0, r.y0, r.width, r.height


def _to_image(pix: pymupdf.Pixmap) -> QImage:
    return QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
_uid = itertools.count(1)


class OpenError(Exception):
    """PDF를 열 수 없을 때. 메시지는 사용자에게 그대로 보여줄 문장이다."""


@dataclass(eq=False)
class Source:
    """쪽을 가져오는 원본 PDF 하나 (메모리에 읽어 둔 복사본)."""
    doc: pymupdf.Document
    name: str               # 파일 이름 (예: 01_표지.hwp)
    kind: str               # 파일 종류 꼬리표: 본문/hwp/xlsx/docx/pdf/jpg/간지/사진대지
    path: Path | None = None  # 원래 파일 위치 (변환한 파일이면 변환 전 파일)
    origin_pages: list[int] | None = None  # 복사본 쪽 → 원래 파일의 몇 번째 쪽 (페이지 교체용)
    fingerprint: dict | None = None  # 변환할 때 원본 파일의 크기·수정 시각·지문 (바뀐 원본 찾기용, hwp만)
    total_pages: int | None = None   # 변환할 때 원본 파일 전체 쪽 수 (hwp만)

    def derived(self, doc: pymupdf.Document, origin_pages: list[int]) -> "Source":
        """이 원본에서 나온 복사본 (글자 수정·용지 크기 등). 원본 정보는 그대로 물려받는다."""
        return Source(doc, self.name, self.kind, self.path, origin_pages, self.fingerprint, self.total_pages)


def file_fingerprint(path: Path) -> dict | None:
    """원본 파일이 바뀌었는지 알아보기 위한 크기·수정 시각·지문(sha256)."""
    try:
        stat = path.stat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    return {"size": stat.st_size, "mtime": stat.st_mtime, "sha256": digest}


def is_hwp(source: "Source | None") -> bool:
    """hwp에서 변환해 온 쪽인지 (바뀐 원본 다시 넣기 대상)."""
    return bool(source and source.kind == "hwp" and source.path
                and source.path.suffix.lower() in (".hwp", ".hwpx"))


def _page_text(page: pymupdf.Page) -> str:
    """쪽 글자 (띄어쓰기·줄바꿈 무시) — 다시 넣을 때 같은 쪽 찾기용."""
    return "".join(page.get_text("text").split())


def _similarity(a: str, b: str) -> float:
    """두 쪽 글자가 얼마나 비슷한지 (0~1). 4글자씩 끊은 조각이 얼마나 겹치는지로 잰다."""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    pa = {a[i:i + 4] for i in range(max(1, len(a) - 3))}
    pb = {b[i:i + 4] for i in range(max(1, len(b) - 3))}
    return len(pa & pb) / len(pa | pb)


def _align(old: list[str], new: list[str], least: float = 0.3) -> dict[int, int]:
    """예전 쪽들과 새 쪽들을 순서를 지키며 짝짓는다 (비슷한 정도의 합이 가장 크게).
    least보다 덜 비슷하면 짝으로 보지 않는다. 돌려주는 값: 예전 쪽 위치 → 새 쪽 위치."""
    n, m = len(old), len(new)
    sim = [[_similarity(old[i], new[j]) for j in range(m)] for i in range(n)]
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            pair = sim[i][j] + best[i + 1][j + 1] if sim[i][j] >= least else -1.0
            best[i][j] = max(pair, best[i + 1][j], best[i][j + 1])
    result: dict[int, int] = {}
    i = j = 0
    while i < n and j < m:
        if sim[i][j] >= least and best[i][j] == sim[i][j] + best[i + 1][j + 1]:
            result[i] = j
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return result


@dataclass(frozen=True)
class PageRef:
    source: Source | None   # None이면 빈 쪽
    index: int = 0          # 원본에서 몇 번째 쪽인지 (0부터)
    rotation: int = 0       # 이 프로그램에서 더 돌린 각도 (0, 90, 180, 270)
    blank_size: tuple[float, float] = A4
    uid: int = field(default_factory=lambda: next(_uid))  # 같은 쪽을 두 번 넣어도 구별
    marks: tuple[tuple[float, float, float, float], ...] = ()  # 글자 수정한 곳 (회전 전 좌표, 화면 표시용)
    edits: tuple[tuple[str, str], ...] = ()  # 글자 수정 내역 (고치기 전, 고친 뒤)


@dataclass
class HwpBlock:
    """보고서 안에서 원본 hwp 하나에서 온 쪽들."""
    path: Path
    name: str
    rows: list[int]                 # 보고서 쪽 번호들 (0부터)
    full: bool                      # 원본의 모든 쪽이 들어 있는지 → 장 전체 교체
    total: int | None               # 변환할 때 원본 쪽 수
    originals: list[int]            # 들어 있는 원본 쪽 번호들 (0부터)
    scattered: bool                 # 보고서 안에서 쪽들이 떨어져 있는지
    edits: list[tuple[int, str, str]]  # (보고서 쪽, 고치기 전, 고친 뒤) — 교체하면 사라진다
    fingerprint: dict | None        # 가장 최근 변환 때의 원본 지문

    def changed(self) -> bool | None:
        """원본이 바뀌었으면 True, 그대로면 False, 파일이 없거나 비교할 수 없으면 None."""
        known = self.fingerprint
        try:
            stat = self.path.stat()
        except OSError:
            return None
        if not known:
            return None
        if stat.st_size == known["size"] and abs(stat.st_mtime - known["mtime"]) < 0.01:
            return False
        now = file_fingerprint(self.path)   # 시각만 바뀐 경우를 걸러내려 내용 지문까지 비교
        return now is not None and now["sha256"] != known["sha256"]


def load_source(path: str | Path, kind: str, name: str | None = None,
                original: Path | None = None) -> Source:
    """PDF 파일을 메모리로 읽어 Source로 만든다. 원본 파일은 잠기지도, 바뀌지도 않는다."""
    path = Path(path)
    shown = name or path.name
    try:
        doc = pymupdf.open(stream=path.read_bytes(), filetype="pdf")
    except FileNotFoundError:
        raise OpenError(f"{shown} 파일을 찾을 수 없어요. 옮기거나 지웠는지 확인해주세요.")
    except PermissionError:
        raise OpenError(f"{shown} 파일을 읽을 수 없어요. 다른 프로그램에서 쓰고 있다면 닫고 다시 열어주세요.")
    except Exception:
        raise OpenError(f"{shown} 파일은 열 수 없는 PDF예요. 파일이 손상되었을 수 있어요. 원본에서 PDF를 다시 만들어주세요.")
    if doc.needs_pass:
        doc.close()
        raise OpenError(f"{shown} 파일은 암호가 걸린 PDF예요. 암호를 푼 PDF로 다시 열어주세요.")
    if doc.page_count == 0:
        doc.close()
        raise OpenError(f"{shown} 파일에는 쪽이 하나도 없어요.")
    source = Source(doc, shown, kind, original or path)
    if is_hwp(source):
        source.fingerprint = file_fingerprint(source.path)
        source.total_pages = doc.page_count
    return source


class PdfDocument:
    def __init__(self, name: str = "새 보고서", path: Path | None = None):
        self.name = name
        self.path = path            # 처음 연 PDF (새 보고서면 None)
        self.project_path: Path | None = None  # 편집 기록(.cuspdf) 파일 (열었거나 저장했을 때)
        self.pages: list[PageRef] = []
        self.sources: list[Source] = []
        self.modified = False
        self._undo: list[tuple[list[PageRef], str, bool]] = []
        self._redo: list[tuple[list[PageRef], str, bool]] = []
        self._group_depth = 0
        self._group_recorded = False
        self.page_numbers: PageNumbers | None = None   # 쪽번호 (기본은 꺼짐)
        self.finish_done: set[str] = set()             # 마무리 사이드바에서 끝낸 단계
        self.finish_notes: dict[str, str] = {}         # 끝낸 단계에서 한 일 (사이드바에 보여줌)

    def finish(self, key: str, note: str) -> None:
        """마무리 단계를 끝냈다고 기록한다. note는 사이드바에 '한 일'로 보인다."""
        self.finish_done.add(key)
        self.finish_notes[key] = note

    @classmethod
    def open(cls, path: str | Path) -> "PdfDocument":
        path = Path(path)
        source = load_source(path, "본문")
        document = cls(path.name, path)
        document.sources.append(source)
        document.pages = [PageRef(source, i) for i in range(source.doc.page_count)]
        return document

    # ---------- 쪽 정보 ----------
    @property
    def page_count(self) -> int:
        return len(self.pages)

    def kind(self, index: int) -> str:
        ref = self.pages[index]
        return ref.source.kind if ref.source else "빈 쪽"

    def source_name(self, index: int) -> str:
        ref = self.pages[index]
        return ref.source.name if ref.source else "빈 쪽"

    def page_key(self, index: int, view_rotation: int = 0) -> tuple:
        """그림 기억(캐시)용 이름. 같은 쪽·같은 방향이면 다시 그리지 않는다."""
        ref = self.pages[index]
        return ref.uid, ref.rotation, view_rotation

    def page_size(self, index: int, view_rotation: int = 0) -> tuple[float, float]:
        """보이는 방향 기준 쪽 크기 (pt, 1pt = 1/72인치)."""
        ref = self.pages[index]
        if ref.source:
            rect = ref.source.doc[ref.index].rect  # 원본의 회전이 이미 반영된 크기
            w, h = rect.width, rect.height
        else:
            w, h = ref.blank_size
        if (ref.rotation + view_rotation) % 180:
            w, h = h, w
        return w, h

    def render(self, index: int, scale: float, view_rotation: int = 0) -> QImage:
        """쪽을 그림으로 만든다. scale=1이면 1pt가 1픽셀."""
        ref = self.pages[index]
        if not ref.source:
            w, h = self.page_size(index, view_rotation)
            image = QImage(max(1, round(w * scale)), max(1, round(h * scale)), QImage.Format_RGB888)
            image.fill(0xFFFFFF)
            return image
        page = ref.source.doc[ref.index]
        matrix = pymupdf.Matrix(scale, scale).prerotate((ref.rotation + view_rotation) % 360)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        image = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888)
        return image.copy()  # pix가 사라져도 그림이 남도록 복사

    def to_visible(self, index: int, view_rotation: int = 0) -> pymupdf.Matrix:
        """'회전 전' 쪽 좌표 → 화면에 보이는 방향의 좌표 (pt)."""
        ref = self.pages[index]
        page = ref.source.doc[ref.index]
        extra = pymupdf.Matrix((ref.rotation + view_rotation) % 360)
        box = page.rect * extra
        return page.rotation_matrix * extra * pymupdf.Matrix(1, 0, 0, 1, -box.x0, -box.y0)

    def search(self, text: str, view_rotation: int = 0) -> list[tuple[int, QRectF]]:
        """글자를 찾아 (쪽 번호, 보이는 방향 기준 위치 pt) 목록을 돌려준다."""
        results = []
        for i, ref in enumerate(self.pages):
            if not ref.source:
                continue
            hits = ref.source.doc[ref.index].search_for(text)
            if not hits:
                continue
            matrix = self.to_visible(i, view_rotation)  # 찾은 위치는 '회전 전' 기준
            for hit in hits:
                r = (hit * matrix).normalize()
                results.append((i, QRectF(r.x0, r.y0, r.width, r.height)))
        return results

    def edit_marks(self, index: int, view_rotation: int = 0) -> list[QRectF]:
        """글자 수정한 곳 (보이는 방향 기준 pt)."""
        ref = self.pages[index]
        if not ref.marks or not ref.source:
            return []
        matrix = self.to_visible(index, view_rotation)
        return [QRectF(*_qrect(pymupdf.Rect(m) * matrix)) for m in ref.marks]

    def original_page(self, index: int) -> int:
        """원래 파일에서 몇 번째 쪽인지 (페이지 교체용)."""
        ref = self.pages[index]
        if ref.source and ref.source.origin_pages:
            return ref.source.origin_pages[ref.index]
        return ref.index

    # ---------- 글자 수정 (2단계) ----------
    def pick_text(self, index: int, area: QRectF, view_rotation: int = 0):
        """화면에서 감싼 영역(보이는 방향 pt) 안의 글자를 고른다."""
        ref = self.pages[index]
        if not ref.source:
            return None
        back = ~self.to_visible(index, view_rotation)
        rect = pymupdf.Rect(area.left(), area.top(), area.right(), area.bottom()) * back
        return text_edit.pick(ref.source.doc[ref.index], rect.normalize())

    def _page_copy(self, index: int) -> Source:
        """쪽 하나를 새 문서로 복사한다. 고칠 때는 원본이 아니라 이 복사본을 고친다."""
        ref = self.pages[index]
        copy = pymupdf.open()
        copy.insert_pdf(ref.source.doc, from_page=ref.index, to_page=ref.index)
        return ref.source.derived(copy, [self.original_page(index)])

    def visible_rect(self, index: int, rect, view_rotation: int = 0) -> QRectF:
        """'회전 전' 좌표의 영역 → 보이는 방향 pt."""
        return QRectF(*_qrect(pymupdf.Rect(rect) * self.to_visible(index, view_rotation)))

    def preview_text_edit(self, index: int, selection, new_text: str, font_path: str,
                          scale: float = 3.0) -> tuple[QImage, QImage | None, str]:
        """수정 전/후 미리보기 그림 (고른 글자 주변만)과, 적용할 수 없으면 그 이유."""
        ref = self.pages[index]
        target = pymupdf.Rect(selection.rect)
        clip = target + (-40, -8, 40, 8)
        # 양 끝에 걸친 낱말은 통째로 넣어 글자가 반쯤 잘려 보이지 않게 (같은 줄의 낱말만)
        for w in ref.source.doc[ref.index].get_text("words"):   # clip을 주면 걸친 낱말이 잘려 나온다
            word = pymupdf.Rect(w[:4])
            if word.intersects(clip) and word.y1 > target.y0 and word.y0 < target.y1:
                clip.x0, clip.x1 = min(clip.x0, word.x0 - 2), max(clip.x1, word.x1 + 2)
        matrix = pymupdf.Matrix(scale, scale)
        before = _to_image(ref.source.doc[ref.index].get_pixmap(matrix=matrix, clip=clip, alpha=False))
        copy = self._page_copy(index)
        try:
            text_edit.apply(copy.doc[0], selection, new_text, font_path)
        except text_edit.EditError as error:
            return before, None, str(error)
        return before, _to_image(copy.doc[0].get_pixmap(matrix=matrix, clip=clip, alpha=False)), ""

    def occurrence(self, index: int, selection) -> tuple[int, int]:
        """고른 글자가 이 쪽에서 위에서부터 몇 번째로 나오는지와 모두 몇 곳인지 (원본 hwp에서 같은 자리 찾기용)."""
        ref = self.pages[index]
        hits = ref.source.doc[ref.index].search_for(selection.text)
        if not hits:
            return 0, 0
        hits.sort(key=lambda r: (round(r.y0), r.x0))
        target = pymupdf.Rect(selection.rect)
        nearest = min(range(len(hits)), key=lambda i: abs(hits[i].x0 - target.x0) + abs(hits[i].y0 - target.y0))
        return nearest, len(hits)

    def apply_text_edit(self, index: int, selection, new_text: str, font_path: str) -> None:
        """글자를 고친다. 실패하면 EditError (보고서는 바뀌지 않음)."""
        ref = self.pages[index]
        copy = self._page_copy(index)
        text_edit.apply(copy.doc[0], selection, new_text, font_path)
        self._record(f"{index + 1}쪽 글자 수정")
        self.sources.append(copy)
        mark = tuple(selection.rect)
        self.pages[index] = PageRef(copy, 0, ref.rotation, marks=ref.marks + (mark,),
                                    edits=ref.edits + ((selection.text, new_text),))

    # ---------- 마무리 (3단계) ----------
    def replace_page(self, index: int, source: Source, page: int, label: str = "페이지 교체") -> None:
        ref = self.pages[index]
        self._record(label)
        if source not in self.sources:
            self.sources.append(source)
        self.pages[index] = PageRef(source, page, ref.rotation)

    def insert_generated(self, doc: pymupdf.Document, kind: str, name: str, at: int) -> list[int]:
        source = Source(doc, name, kind)
        return self.insert_source(source, at)

    def replace_with(self, indices: list[int], doc: pymupdf.Document, kind: str, name: str,
                     label: str) -> list[int]:
        """indices 쪽들을 지우고 그 첫 자리에 새로 만든 쪽들을 넣는다 (예: 사진 대지)."""
        indices = sorted(indices)
        self._record(label)
        source = Source(doc, name, kind)
        self.sources.append(source)
        first = indices[0]
        drop = set(indices)
        kept = [p for i, p in enumerate(self.pages) if i not in drop]
        at = sum(1 for i in range(first) if i not in drop)
        new = [PageRef(source, i) for i in range(doc.page_count)]
        self.pages = kept[:at] + new + kept[at:]
        return list(range(at, at + len(new)))

    def reorder(self, pages: list[PageRef], label: str) -> None:
        if pages == self.pages:
            return
        self._record(label)
        self.pages = list(pages)

    def resize_pages(self, indices: list[int], paper: tuple[float, float], orientation: str = "keep",
                     label: str = "용지 크기 바꾸기") -> list[int]:
        """쪽들을 정한 용지 크기(세로 기준 pt)로 바꾼다. 내용은 비율을 지키며 새 용지 가운데에 맞춘다.
        orientation: keep(쪽마다 지금 방향 그대로) / portrait(세로) / landscape(가로).
        이미 그 크기인 쪽은 그대로 두고, 바꾼 쪽 번호들을 돌려준다."""
        short, long_ = sorted(paper)
        out = pymupdf.open()
        made: list[tuple[int, int]] = []           # (보고서 쪽 번호, 새 문서 쪽 번호)
        blanks: dict[int, tuple[float, float]] = {}
        for i in sorted(set(indices)):
            vis_w, vis_h = self.page_size(i)
            landscape = vis_w > vis_h if orientation == "keep" else orientation == "landscape"
            target_w, target_h = (long_, short) if landscape else (short, long_)
            if abs(vis_w - target_w) < 1 and abs(vis_h - target_h) < 1:
                continue
            ref = self.pages[i]
            if ref.source is None:                # 빈 쪽은 크기만 바꾼다
                blanks[i] = (target_w, target_h)
                continue
            src_page = ref.source.doc[ref.index]
            total = (src_page.rotation + ref.rotation) % 360
            # 회전 전 방향으로 새 쪽을 만들고, 내용을 회전 없이 맞춰 넣은 뒤 쪽 회전값만 원본과 같게
            raw_w, raw_h = (target_h, target_w) if total in (90, 270) else (target_w, target_h)
            page = out.new_page(width=raw_w, height=raw_h)
            page.show_pdf_page(page.rect, ref.source.doc, ref.index, keep_proportion=True)
            page.set_rotation(total)
            made.append((i, out.page_count - 1))
        changed = sorted([i for i, _ in made] + list(blanks))
        if not changed:
            return []
        self._record(label)
        # 원래 파일마다 따로 복사본을 만들어 이름·종류·원본 정보가 섞이지 않게 한다
        by_parent: dict[int, list[tuple[int, int]]] = {}
        for i, k in made:
            by_parent.setdefault(id(self.pages[i].source), []).append((i, k))
        for group in by_parent.values():
            parent = self.pages[group[0][0]].source
            part = pymupdf.open()
            for _, k in group:
                part.insert_pdf(out, from_page=k, to_page=k)
            source = parent.derived(part, [self.original_page(i) for i, _ in group])
            self.sources.append(source)
            for n, (i, _) in enumerate(group):
                ref = self.pages[i]
                self.pages[i] = PageRef(source, n, edits=ref.edits)  # 수정 표시 위치는 크기가 바뀌어 버린다
        for i, size in blanks.items():
            self.pages[i] = replace(self.pages[i], blank_size=size, rotation=0)
        return changed

    def paper_summary(self, indices: list[int] | None = None) -> dict[str, int]:
        """용지 크기별 쪽 수 (예: {'A4 세로': 20, 'A3 가로': 3})."""
        result: dict[str, int] = {}
        for i in (indices if indices is not None else range(self.page_count)):
            name = paper_name(*self.page_size(i))
            result[name] = result.get(name, 0) + 1
        return result

    # ---------- 바뀐 원본 다시 넣기 (4단계) ----------
    def hwp_paths(self) -> list[Path]:
        """보고서에 쪽이 들어 있는 hwp 원본 파일들 (처음 나오는 순서)."""
        seen: dict[Path, None] = {}
        for ref in self.pages:
            if is_hwp(ref.source):
                seen.setdefault(ref.source.path, None)
        return list(seen)

    def hwp_block(self, path: Path) -> "HwpBlock":
        """원본 hwp 하나에서 온 쪽들의 상태: 모든 쪽이 들어 있는지, 흩어졌는지, 글자 수정이 있는지."""
        rows = [i for i, ref in enumerate(self.pages) if is_hwp(ref.source) and ref.source.path == path]
        sources = [self.pages[i].source for i in rows]
        totals = [s.total_pages for s in sources if s.total_pages]
        total = max(totals) if totals else None
        prints = [s.fingerprint for s in sources if s.fingerprint]
        fingerprint = max(prints, key=lambda f: f["mtime"]) if prints else None
        originals = {self.original_page(i) for i in rows}
        full = bool(total) and originals >= set(range(total))
        scattered = bool(rows) and rows[-1] - rows[0] + 1 != len(rows)
        edits = [(i, old, new) for i in rows for old, new in self.pages[i].edits]
        return HwpBlock(path, sources[0].name if sources else path.name, rows, full, total,
                        sorted(originals), scattered, edits, fingerprint)

    def refresh_hwp(self, path: Path, source: Source) -> tuple[list[int], list[str]]:
        """원본 hwp를 다시 변환한 source로 그 hwp에서 온 쪽들을 바꿔 끼운다.
        모든 쪽이 들어 있으면 장 전체를 통째로(쪽 수가 바뀌어도 됨), 일부만 있으면 같은 번호 쪽만.
        바꾼 쪽 번호들과 사용자에게 알릴 문장들을 돌려준다."""
        block = self.hwp_block(path)
        if not block.rows:
            return [], []
        name, new_total = block.name, source.doc.page_count
        notes: list[str] = []
        rotation = {self.original_page(i): self.pages[i].rotation for i in block.rows}
        self._record(f"{name} 다시 넣기")
        self.sources.append(source)
        if block.full and block.scattered:
            placed = self._refresh_keep_inserts(block, source, rotation)
            if placed is not None:
                return placed
        if block.full:
            drop = set(block.rows)
            at = block.rows[0]
            kept = [p for i, p in enumerate(self.pages) if i not in drop]
            new = [PageRef(source, k, rotation.get(k, 0)) for k in range(new_total)]
            self.pages = kept[:at] + new + kept[at:]
            fresh = list(range(at, at + new_total))
            if block.scattered:
                notes.append(f"{name}: 쪽들이 여러 곳에 흩어져 있어서 {at + 1}쪽 자리에 모아 넣었어요.")
            if block.total and new_total != block.total:
                notes.append(f"{name}: {block.total}쪽 → {new_total}쪽으로 바뀌었어요.")
            return fresh, notes
        fresh = []
        for i in block.rows:
            k = self.original_page(i)
            if k >= new_total:
                notes.append(f"{name}에는 이제 {k + 1}쪽이 없어서 {i + 1}쪽은 바꾸지 못했어요.")
                continue
            self.pages[i] = PageRef(source, k, self.pages[i].rotation)
            fresh.append(i)
        if block.total and new_total != block.total:
            notes.append(f"{name}의 쪽 수가 {block.total}쪽 → {new_total}쪽으로 바뀌었어요. "
                         "일부 쪽만 넣은 파일이라 같은 번호 쪽으로 바꿨는데, 내용이 밀렸을 수 있으니 확인해주세요.")
        return fresh, notes

    def _refresh_keep_inserts(self, block: "HwpBlock", source: Source,
                              rotation: dict[int, int]) -> tuple[list[int], list[str]] | None:
        """장 사이사이에 첨부 등을 끼워 넣은 장을 다시 넣는다 (2026-11-26 사용자 요청).
        끼워 넣은 자료는 '바로 앞에 있던 장의 쪽'을 기억했다가, 새 원본에서 그 쪽과 글자 내용이 가장 비슷한 쪽을
        찾아 그 뒤에 둔다. 그래서 원본 중간에 쪽이 늘거나 줄어도 자료가 내용을 따라간다.
        장의 쪽 순서를 바꿔 둔 경우처럼 따라갈 수 없으면 None (같은 번호끼리 바꾸는 방식으로)."""
        rows = block.rows
        olds = [self.original_page(i) for i in rows]
        if olds != sorted(set(olds)):
            return None
        name, new_total = block.name, source.doc.page_count
        # 보고서를 [장 앞쪽 내용] + 장의 쪽마다 [그 뒤에 끼워 둔 쪽들] + [장 뒤쪽 내용]으로 나눈다
        prefix = self.pages[:rows[0]]
        suffix = self.pages[rows[-1] + 1:]
        inserts: dict[int, list[PageRef]] = {}
        for n, i in enumerate(rows[:-1]):
            between = self.pages[i + 1:rows[n + 1]]
            if between:
                inserts[olds[n]] = between
        old_texts = [_page_text(self.pages[i].source.doc[self.pages[i].index]) for i in rows]
        new_texts = [_page_text(source.doc[j]) for j in range(new_total)]
        match = _align(old_texts, new_texts)   # 예전 쪽 번호 위치 n → 새 쪽 j
        to_new = {olds[n]: j for n, j in match.items()}
        # 끼워 둔 자료가 붙을 새 쪽: 짝이 있으면 그 쪽, 없으면(지워졌거나 많이 바뀜) 앞쪽에서 가장 가까운 짝
        after: dict[int, list[PageRef]] = {}
        lost: list[int] = []
        for k, pages in inserts.items():
            j = to_new.get(k)
            if j is None:
                lost.append(k)
                earlier = [to_new[x] for x in to_new if x < k]
                j = max(earlier) if earlier else 0
            after.setdefault(min(j, new_total - 1), []).extend(pages)
        new_rotation = {j: rotation.get(olds[n], 0) for n, j in match.items()}
        pages: list[PageRef] = list(prefix)
        fresh = []
        for j in range(new_total):
            fresh.append(len(pages))
            pages.append(PageRef(source, j, new_rotation.get(j, 0)))
            pages.extend(after.get(j, []))
        if new_total == 0:  # 새 원본이 비었으면 끼워 둔 자료만 남긴다
            for k in sorted(inserts):
                pages.extend(inserts[k])
        pages.extend(suffix)
        self.pages = pages
        notes: list[str] = []
        if block.total and new_total != block.total:
            notes.append(f"{name}: {block.total}쪽 → {new_total}쪽으로 바뀌었어요. "
                         "사이에 끼워 넣은 자료는 내용이 같은 쪽을 찾아 그 뒤에 두었으니, 자리가 맞는지 확인해주세요.")
        if lost:
            shown = ", ".join(f"{k + 1}쪽" for k in sorted(lost))
            notes.append(f"{name}: 원본 {shown}과(와) 같은 쪽을 새 원본에서 찾지 못했어요 (지워졌거나 많이 바뀜). "
                         "그 뒤에 있던 자료는 바로 앞쪽 뒤에 두었으니 확인해주세요.")
        return fresh, notes

    def relink(self, old: Path, new: Path) -> None:
        """옮겨진 원본 파일을 새 위치로 다시 연결한다 (되돌리기 기록 안의 쪽들도 같이)."""
        all_pages = [self.pages] + [pages for pages, *_ in self._undo + self._redo]
        for source in {id(r.source): r.source for pages in all_pages for r in pages if r.source}.values():
            if source.path == old:
                source.path = new
        for source in self.sources:
            if source.path == old:
                source.path = new
        self.modified = True

    def update_fingerprint(self, path: Path) -> None:
        """이 프로그램이 원본 hwp를 직접 고친 뒤(글자 수정 연동): PDF와 원본이 같으므로 '바뀐 원본'으로 보지 않게."""
        now = file_fingerprint(path)
        if not now:
            return
        all_pages = [self.pages] + [pages for pages, *_ in self._undo + self._redo]
        found = {id(r.source): r.source for pages in all_pages for r in pages if r.source}
        for source in [*found.values(), *self.sources]:
            if is_hwp(source) and source.path == path:
                source.fingerprint = now
        self.modified = True

    def set_page_numbers(self, numbers: "PageNumbers | None") -> None:
        self.page_numbers = numbers
        self.modified = True

    def kinds(self) -> list[str]:
        return [self.kind(i) for i in range(self.page_count)]

    # ---------- 되돌리기 ----------
    def _record(self, label: str) -> None:
        """바꾸기 직전 상태를 되돌리기 목록에 넣는다."""
        if self._group_depth and self._group_recorded:
            return
        self._undo.append((list(self.pages), label, self.modified))
        self._redo.clear()
        self._group_recorded = bool(self._group_depth)
        self.modified = True

    def begin_group(self) -> None:
        """여러 번 바꾼 것을 되돌리기 한 번으로 묶는다 (예: 파일 여러 개 넣기)."""
        self._group_depth += 1

    def end_group(self) -> None:
        self._group_depth = max(0, self._group_depth - 1)
        if not self._group_depth:
            self._group_recorded = False

    def rename_last_undo(self, label: str) -> None:
        if self._undo:
            pages, _, modified = self._undo[-1]
            self._undo[-1] = (pages, label, modified)

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> str:
        pages, label, modified = self._undo.pop()
        self._redo.append((self.pages, label, self.modified))
        self.pages, self.modified = pages, modified
        return label

    def redo(self) -> str:
        pages, label, modified = self._redo.pop()
        self._undo.append((self.pages, label, self.modified))
        self.pages, self.modified = pages, modified
        return label

    # ---------- 편집 ----------
    def rotate(self, indices: list[int], angle: int = 90) -> None:
        self._record(f"{len(indices)}쪽 회전")
        for i in indices:
            ref = self.pages[i]
            self.pages[i] = replace(ref, rotation=(ref.rotation + angle) % 360)

    def delete(self, indices: list[int]) -> None:
        self._record(f"{len(indices)}쪽 삭제")
        drop = set(indices)
        self.pages = [p for i, p in enumerate(self.pages) if i not in drop]

    def move(self, indices: list[int], to: int) -> list[int]:
        """indices 쪽들을 to 위치(0~쪽 수, 그 쪽 앞)로 옮기고 옮긴 뒤 번호를 돌려준다."""
        indices = sorted(set(indices))
        moving = [self.pages[i] for i in indices]
        rest = [p for i, p in enumerate(self.pages) if i not in set(indices)]
        to -= sum(1 for i in indices if i < to)
        new_pages = rest[:to] + moving + rest[to:]
        if new_pages == self.pages:
            return indices
        self._record(f"{len(indices)}쪽 순서 변경")
        self.pages = new_pages
        return list(range(to, to + len(moving)))

    def insert_blank(self, at: int, size: tuple[float, float] = A4) -> int:
        self._record("빈 페이지 추가")
        self.pages.insert(at, PageRef(None, blank_size=size))
        return at

    def insert_source(self, source: Source, at: int, page_indices: list[int] | None = None) -> list[int]:
        """원본 PDF의 쪽들(기본: 전부)을 at 위치에 넣고 새 쪽 번호들을 돌려준다."""
        if page_indices is None:
            page_indices = list(range(source.doc.page_count))
        self._record(f"{source.name} {len(page_indices)}쪽 넣기")
        if source not in self.sources:
            self.sources.append(source)
        refs = [PageRef(source, i) for i in page_indices]
        self.pages[at:at] = refs
        return list(range(at, at + len(refs)))

    # ---------- 저장 ----------
    def original_paths(self) -> set[Path]:
        """이 보고서에 쓰인 원본 파일들. 이 이름으로는 저장하지 않는다."""
        paths = {s.path.resolve() for s in self.sources if s.path}
        if self.path:
            paths.add(self.path.resolve())
        return paths

    def save(self, path: str | Path) -> None:
        """새 PDF 파일로 저장한다 (CLAUDE.md 7-6). 원본 덮어쓰기·증분 저장은 하지 않는다."""
        path = Path(path)
        out = pymupdf.open()
        # 같은 원본에서 이어지는 쪽은 한 번에 복사해 빠르게
        for (source, _), run in itertools.groupby(
                enumerate(self.pages), key=lambda item: (item[1].source, item[0] - item[1].index)):
            run = [ref for _, ref in run]
            start = out.page_count
            if source is None:
                for ref in run:
                    w, h = ref.blank_size
                    out.new_page(width=w, height=h)
            else:
                out.insert_pdf(source.doc, from_page=run[0].index, to_page=run[-1].index)
            for offset, ref in enumerate(run):
                if ref.rotation:
                    page = out[start + offset]
                    page.set_rotation((page.rotation + ref.rotation) % 360)
        if self.page_numbers:
            stamp_page_numbers(out, self.page_numbers, self.kinds())
        try:
            out.subset_fonts()  # 새로 넣은 글자의 글꼴만 필요한 글자로 줄인다
        except Exception:
            pass
        # 같은 폴더에 임시 이름으로 다 쓴 뒤 바꿔 달아, 저장 중 문제가 생겨도 반쪽 파일이 남지 않게
        temp = path.with_name(f".{path.stem}.saving.pdf")
        try:
            out.save(temp, garbage=4, deflate=True, clean=True)
            out.close()
            os.replace(temp, path)
        finally:
            if temp.exists():
                temp.unlink()
        self.mark_saved()

    def mark_saved(self) -> None:
        """PDF나 편집 기록을 저장한 뒤: '저장하지 않은 변경' 표시를 끈다."""
        self.modified = False
        # 저장한 상태에서 되돌리기를 하면 다시 '변경 있음'이 되도록
        self._undo = [(p, label, True) for p, label, _ in self._undo]
        self._redo = [(p, label, True) for p, label, _ in self._redo]

    def close(self) -> None:
        """연결만 끊는다. 원본 PDF는 옆 창 등에서 같이 쓸 수 있어 직접 닫지 않고,
        아무도 쓰지 않게 되면 파이썬이 알아서 메모리를 정리한다."""
        self.pages = []
        self.sources = []
        self._undo.clear()
        self._redo.clear()
