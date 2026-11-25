"""편집 기록(.cuspdf) 저장·열기 (CLAUDE.md 4단계).

.cuspdf 는 zip 묶음이다.
  manifest.json   쪽 목록(어느 원본의 몇 번째 쪽, 회전, 글자 수정 내역), 원본 파일 위치·지문, 쪽번호·마무리 상태
  sources/N.pdf   쪽을 가져오는 PDF들 (변환해 둔 PDF 그대로. 쓰는 쪽만 남긴다)
원본 hwp·엑셀을 옮기거나 지워도 열린다. 되돌리기 기록은 담지 않는다 (저장한 순간의 상태만).
"""

import json
import os
import time
import zipfile
from dataclasses import asdict
from pathlib import Path

from app.pdf.document import OpenError, PageRef, PdfDocument, Source, pymupdf
from app.pdf.generate import PageNumbers

SUFFIX = ".cuspdf"
FORMAT = "cuspdf"
VERSION = 1


def _relative(path: Path | None, base: Path) -> str | None:
    if not path:
        return None
    try:
        return os.path.relpath(path, base)
    except ValueError:      # 다른 드라이브 (C: ↔ D:)
        return None


def _find(path: str | None, rel: str | None, base: Path) -> Path | None:
    """기록된 위치에 없으면 .cuspdf 기준 같은 상대 위치에서 찾는다 (보고서 폴더를 통째로 옮긴 경우)."""
    if not path:
        return None
    recorded = Path(path)
    if recorded.exists() or not rel:
        return recorded
    moved = (base / rel).resolve()
    return moved if moved.exists() else recorded


def save_project(document: PdfDocument, path: str | Path) -> None:
    """지금 보고서 상태를 .cuspdf 파일로 저장한다. 같은 폴더에 임시 이름으로 다 쓴 뒤 바꿔 단다."""
    path = Path(path)
    base = path.parent
    used: dict[int, tuple[Source, list[int]]] = {}
    for ref in document.pages:
        if ref.source:
            used.setdefault(id(ref.source), (ref.source, []))[1].append(ref.index)
    edited = {id(ref.source) for ref in document.pages if ref.edits}

    entries, new_index = [], {}
    temp = path.with_name(f".{path.stem}.saving{SUFFIX}")
    try:
        with zipfile.ZipFile(temp, "w") as zf:
            for n, (key, (source, indices)) in enumerate(used.items()):
                keep = sorted(set(indices))
                part = pymupdf.open(stream=source.doc.tobytes(), filetype="pdf")
                if keep != list(range(source.doc.page_count)):
                    part.select(keep)              # 쓰는 쪽만 남겨 파일을 작게
                if key in edited:
                    try:
                        part.subset_fonts()        # 글자 수정으로 넣은 글꼴은 쓴 글자만
                    except Exception:  # noqa: BLE001
                        pass
                zf.writestr(f"sources/{n}.pdf", part.tobytes(garbage=3, deflate=True), zipfile.ZIP_STORED)
                part.close()
                origin = [source.origin_pages[i] if source.origin_pages else i for i in keep]
                for k, i in enumerate(keep):
                    new_index[(key, i)] = (n, k)
                entries.append({
                    "file": f"sources/{n}.pdf",
                    "name": source.name,
                    "kind": source.kind,
                    "path": str(source.path) if source.path else None,
                    "rel": _relative(source.path, base),
                    "origin_pages": origin,
                    "fingerprint": source.fingerprint,
                    "total_pages": source.total_pages,
                })
            pages = []
            for ref in document.pages:
                item = {"rotation": ref.rotation}
                if ref.source:
                    item["source"], item["index"] = new_index[(id(ref.source), ref.index)]
                else:
                    item["source"], item["blank_size"] = None, list(ref.blank_size)
                if ref.marks:
                    item["marks"] = [list(m) for m in ref.marks]
                if ref.edits:
                    item["edits"] = [list(e) for e in ref.edits]
                pages.append(item)
            manifest = {
                "format": FORMAT,
                "version": VERSION,
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "name": document.name,
                "path": str(document.path) if document.path else None,
                "rel": _relative(document.path, base),
                "sources": entries,
                "pages": pages,
                "page_numbers": asdict(document.page_numbers) if document.page_numbers else None,
                "finish_done": sorted(document.finish_done),
                "finish_notes": document.finish_notes,
            }
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1),
                        zipfile.ZIP_DEFLATED)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()
    document.project_path = path


def load_project(path: str | Path) -> PdfDocument:
    """.cuspdf 파일을 열어 저장했던 상태 그대로의 보고서를 만든다."""
    path = Path(path)
    shown = path.name
    try:
        with zipfile.ZipFile(path) as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            if manifest.get("format") != FORMAT:
                raise OpenError(f"{shown} 파일은 이 프로그램의 편집 기록이 아니에요.")
            if int(manifest.get("version", 0)) > VERSION:
                raise OpenError(f"{shown} 파일은 더 새로운 프로그램에서 만든 편집 기록이에요. "
                                "프로그램을 새 버전으로 바꾼 뒤 열어주세요.")
            base = path.parent
            sources = []
            for entry in manifest["sources"]:
                doc = pymupdf.open(stream=zf.read(entry["file"]), filetype="pdf")
                sources.append(Source(
                    doc, entry["name"], entry["kind"], _find(entry.get("path"), entry.get("rel"), base),
                    entry.get("origin_pages"), entry.get("fingerprint"), entry.get("total_pages")))
    except FileNotFoundError:
        raise OpenError(f"{shown} 파일을 찾을 수 없어요. 옮기거나 지웠는지 확인해주세요.")
    except PermissionError:
        raise OpenError(f"{shown} 파일을 읽을 수 없어요. 다른 프로그램에서 쓰고 있다면 닫고 다시 열어주세요.")
    except OpenError:
        raise
    except Exception:  # noqa: BLE001  zip이 깨졌거나 내용이 빠진 경우
        raise OpenError(f"{shown} 파일이 손상되어 열 수 없어요. 같은 이름의 PDF가 있다면 그 PDF를 열어 작업해주세요.")

    document = PdfDocument(shown, _find(manifest.get("path"), manifest.get("rel"), path.parent))
    document.sources = sources
    for item in manifest["pages"]:
        common = {"rotation": int(item.get("rotation", 0)),
                  "marks": tuple(tuple(m) for m in item.get("marks", [])),
                  "edits": tuple(tuple(e) for e in item.get("edits", []))}
        if item.get("source") is None:
            document.pages.append(PageRef(None, blank_size=tuple(item.get("blank_size", (595.28, 841.89))),
                                          **common))
        else:
            document.pages.append(PageRef(sources[item["source"]], int(item["index"]), **common))
    numbers = manifest.get("page_numbers")
    document.page_numbers = PageNumbers(**numbers) if numbers else None
    document.finish_done = set(manifest.get("finish_done", []))
    document.finish_notes = dict(manifest.get("finish_notes", {}))
    document.project_path = path
    return document
