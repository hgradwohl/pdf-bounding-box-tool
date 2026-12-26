"""Ground truth boxes: geometry, JSON files, Word import and PNG export."""
from __future__ import annotations

import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

import pymupdf

SCHEMA = "manual-docling-bbox.v2"
TOLERANCE = 0.05  # share of the shorter box side -> same distance on all four edges
TOLERANCE_INFO = {
    "mode": "both",
    "percent": 5,
    "basis": "each_side_relative_to_reference_shorter_side",
    "rule": "candidate_contains_inner_bbox_and_is_within_outer_bbox",
}
COORDINATES = {
    "unit": "pdf_point",
    "coord_origin": "BOTTOMLEFT",
    "page_frame": "visible_page_after_pdf_rotation",
}
KINDS = {"T": "text_line", "B": "layout_block", "G": "image"}
CLASSES = (
    "Caption", "Footnote", "Formula", "List-item", "Page-footer", "Page-header",
    "Picture", "Section-header", "Table", "Text", "Title",  # DocLayNet
    "Checkbox-selected", "Checkbox-unselected", "Code",  # added by Docling
)


@dataclass(frozen=True)
class Box:
    """Rectangle in PDF points, origin top left (as drawn on screen)."""
    x0: float
    y0: float
    x1: float
    y1: float

    @classmethod
    def between(cls, a, b, width, height):  # two corners -> box inside the page
        ax, ay = min(width, max(0, a[0])), min(height, max(0, a[1]))
        bx, by = min(width, max(0, b[0])), min(height, max(0, b[1]))
        return cls(min(ax, bx), min(ay, by), max(ax, bx), max(ay, by))

    @property
    def width(self):
        return self.x1 - self.x0

    @property
    def height(self):
        return self.y1 - self.y0

    def values(self):
        return self.x0, self.y0, self.x1, self.y1

    def moved(self, dx, dy, width, height):  # keeps the size -> stops at the page edge
        dx = min(width - self.x1, max(-self.x0, dx))
        dy = min(height - self.y1, max(-self.y0, dy))
        return Box(self.x0 + dx, self.y0 + dy, self.x1 + dx, self.y1 + dy)

    def tolerance(self, width, height):  # -> outer and inner frame of the 5 % rule
        d = min(self.width, self.height) * TOLERANCE
        outer = Box(max(0, self.x0 - d), max(0, self.y0 - d),
                    min(width, self.x1 + d), min(height, self.y1 + d))
        inner = Box(self.x0 + d, self.y0 + d, self.x1 - d, self.y1 - d)
        return outer, inner

    def to_docling(self, page_height):  # top left -> bottom left origin
        return {"l": round(self.x0, 6), "t": round(page_height - self.y0, 6),
                "r": round(self.x1, 6), "b": round(page_height - self.y1, 6),
                "coord_origin": "BOTTOMLEFT"}

    @classmethod
    def from_docling(cls, value, width, height):  # bottom left -> top left origin
        if value.get("coord_origin") != "BOTTOMLEFT":
            raise ValueError("Es werden BOTTOMLEFT-Koordinaten erwartet.")
        coords = [value.get(key) for key in ("l", "t", "r", "b")]
        if any(type(n) not in (int, float) or not math.isfinite(n) for n in coords):
            raise ValueError("Ein Rahmen enthält ungültige Koordinaten.")
        l, t, r, b = coords
        eps = 1e-5  # rounding only
        if not (-eps <= l < r <= width + eps and -eps <= b < t <= height + eps):
            raise ValueError("Ein Rahmen ist leer oder liegt außerhalb der Seite.")
        return cls(max(0, l), max(0, height - t), min(width, r), min(height, height - b))


@dataclass
class Annotation:
    id: str
    page_no: int
    box: Box
    kind: str = "layout_block"
    label: str | None = None
    text: str = ""


def pdf_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def page_info(document):
    return [{"page_no": number, "width": page.rect.width, "height": page.rect.height,
             "rotation": page.rotation, "mediabox": list(page.mediabox),
             "cropbox": list(page.cropbox)} for number, page in enumerate(document, 1)]


# JSON files

def to_json(pdf_name, checksum, pages, annotations):
    records = []
    for ann in annotations:
        width, height = (pages[ann.page_no - 1][key] for key in ("width", "height"))
        outer, inner = ann.box.tolerance(width, height)
        records.append({"id": ann.id, "kind": ann.kind, "label": ann.label, "text": ann.text,
                        "page_no": ann.page_no, "bbox": ann.box.to_docling(height),
                        "outer_bbox": outer.to_docling(height),
                        "inner_bbox": inner.to_docling(height)})
    return {"schema": SCHEMA,
            "source": {"pdf_name": pdf_name, "sha256": checksum},
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "coordinate_system": COORDINATES,
            "pages": pages,
            "tolerance": TOLERANCE_INFO,
            "annotations": records}


def from_json(data, checksum, pages):  # checks the whole file -> only then returns boxes
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"Die Datei hat nicht das Format {SCHEMA}.")
    if data["source"]["sha256"] != checksum:
        raise ValueError("Die Rahmen gehören zu einer anderen PDF-Datei (SHA-256 stimmt nicht).")
    if data["coordinate_system"] != COORDINATES or data["tolerance"] != TOLERANCE_INFO:
        raise ValueError("Koordinatensystem oder Toleranzregel stimmen nicht überein.")
    if len(data["pages"]) != len(pages) or any(
            saved["rotation"] != page["rotation"]
            or abs(saved["width"] - page["width"]) > 1e-4
            or abs(saved["height"] - page["height"]) > 1e-4
            for saved, page in zip(data["pages"], pages)):
        raise ValueError("Seitenzahl, Seitenmaße oder Drehung stimmen nicht überein.")
    annotations, ids = [], set()
    for record in data["annotations"]:
        name, number = record["id"], record["page_no"]
        kind, label = record["kind"], record.get("label")
        if not isinstance(name, str) or not name.strip() or name in ids:
            raise ValueError("Kennungen müssen eindeutig und nicht leer sein.")
        if type(number) is not int or not 1 <= number <= len(pages):
            raise ValueError(f"Ungültige Seite bei {name}.")
        if kind not in KINDS.values() or (label is not None and label not in CLASSES):
            raise ValueError(f"Unbekannte Art oder Klasse bei {name}.")
        page = pages[number - 1]
        box = Box.from_docling(record["bbox"], page["width"], page["height"])
        annotations.append(Annotation(name, number, box, kind, label, record.get("text", "")))
        ids.add(name)
    return annotations


# Word import

def from_docx(path, pages):  # table "Innen / Außen" -> reference boxes
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))

    def text(element):
        return "".join(part.text or "" for part in element.findall(".//w:t", ns))

    tables = [table for table in root.findall(".//w:tbl", ns) if "Innen / Außen" in text(table)]
    if len(tables) != 1:
        raise ValueError("Genau eine Tabelle mit der Spalte 'Innen / Außen' wird erwartet.")
    annotations, ids = [], set()
    for row in tables[0].findall("w:tr", ns)[1:]:
        cells = [text(cell).strip() for cell in row.findall("w:tc", ns)]
        if len(cells) != 3:
            raise ValueError("Die Tabelle muss die Spalten Objekt, Seite und Innen / Außen haben.")
        name, number, frames = cells
        if not re.fullmatch(r"[TBG]\d+", name) or name in ids:
            raise ValueError(f"Ungültige oder doppelte Kennung: {name}")
        if not number.isdigit() or not 1 <= int(number) <= len(pages):
            raise ValueError(f"Ungültige Seite bei {name}: {number}")
        page = pages[int(number) - 1]
        inner = _frame(frames, "Innen", name, page)
        outer = _frame(frames, "Außen", name, page)
        box = _reference(inner, outer, name, page)
        kind = KINDS[name[0]]
        annotations.append(Annotation(name, int(number), box, kind,
                                      "Picture" if kind == "image" else None))
        ids.add(name)
    if not annotations:
        raise ValueError("Die Tabelle enthält keine Rahmen.")
    return annotations


def _frame(value, title, name, page):  # "Innen: (l; t; r; b)" -> box
    match = re.search(title + r":\s*\(([^)]+)\)", value)
    coords = [float(number) for number in match.group(1).split(";")] if match else []
    if len(coords) != 4:
        raise ValueError(f"{title}: Vier Koordinaten werden bei {name} erwartet.")
    record = dict(zip("ltrb", coords), coord_origin="BOTTOMLEFT")
    return Box.from_docling(record, page["width"], page["height"])


def _reference(inner, outer, name, page):  # inner frame -> reference box, checked with outer
    width, height = page["width"], page["height"]
    d = min(inner.width, inner.height) * TOLERANCE / (1 - 2 * TOLERANCE)
    box = Box(inner.x0 - d, inner.y0 - d, inner.x1 + d, inner.y1 + d)
    box = Box.from_docling(box.to_docling(height), width, height)
    for saved, expected in zip((outer, inner), box.tolerance(width, height)):
        if any(abs(a - b) > 1e-5 for a, b in zip(saved.values(), expected.values())):
            raise ValueError(f"Die Rahmen von {name} entsprechen nicht der 5-%-Regel.")
    return box


def load(path, checksum, pages):  # .json or .docx
    path = Path(path)
    if path.suffix.lower() == ".docx":
        return from_docx(path, pages)
    try:
        return from_json(json.loads(path.read_text(encoding="utf-8")), checksum, pages)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"Die Datei ist unvollständig oder beschädigt: {error}") from error


def save(path, pdf_name, checksum, pages, annotations):
    path = Path(path)
    if path.suffix.lower() != ".json":
        raise ValueError("Bitte eine Datei mit der Endung .json wählen.")
    data = to_json(pdf_name, checksum, pages, annotations)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# PNG export

COLORS = {"text_line": (.48, .32, .64), "layout_block": (.02, .34, .78), "image": (0, .48, .30)}
ORDER = {"layout_block": 0, "image": 1, "text_line": 2}


@dataclass(frozen=True)
class Style:
    font_size: float
    tag_height: float
    baseline: float
    line: float  # blocks and images
    text_line: float


NORMAL = Style(5.5, 7.5, 5.7, .65, .35)
LARGE = Style(7.5, 7.6, 6.6, .9, .6)  # used for figure 3.1 of the thesis


def draw_overview(document, page_index, annotations, dpi=200, style=NORMAL):
    source = document[page_index]
    image = source.get_pixmap(dpi=dpi, alpha=False)
    with pymupdf.open() as overlay:  # drawn on a copy -> the PDF stays unchanged
        page = overlay.new_page(width=source.rect.width, height=source.rect.height)
        page.insert_image(page.rect, pixmap=image)
        groups = {}  # identical boxes share one label, e.g. B2/T4
        for ann in annotations:
            if ann.page_no == page_index + 1:
                key = tuple(round(value, 4) for value in ann.box.values())
                groups.setdefault(key, []).append(ann)
        labels = []
        for group in groups.values():
            group.sort(key=lambda ann: (ORDER[ann.kind], ann.id))
            first = group[0]
            rect = pymupdf.Rect(*first.box.values())
            width = style.text_line if first.kind == "text_line" else style.line
            page.draw_rect(rect, color=COLORS[first.kind], width=width)
            labels.append((rect, "/".join(ann.id for ann in group), COLORS[first.kind]))
        frames, tags = [rect for rect, _, _ in labels], []
        for rect, label, color in labels:
            tag = _place_label(rect, label, page.rect, frames, tags, style)
            tags.append(tag)
            page.draw_rect(tag, color=None, fill=(1, 1, 1), fill_opacity=.88)
            page.insert_text((tag.x0 + 1.5, tag.y0 + style.baseline), label,
                             fontname="hebo", fontsize=style.font_size, color=color)
        return page.get_pixmap(dpi=dpi, alpha=False)


def _place_label(rect, label, page, frames, tags, style):  # corner with the least overlap
    width = pymupdf.get_text_length(label, fontname="hebo", fontsize=style.font_size) + 3
    height = style.tag_height
    candidates = []
    for x in (rect.x0, rect.x1 - width):
        for y in (rect.y0 - height, rect.y1, rect.y0):
            x = max(0, min(page.width - width, x))
            y = max(0, min(page.height - height, y))
            candidates.append(pymupdf.Rect(x, y, x + width, y + height))

    def overlap(tag):
        return (100 * sum((tag & other).get_area() for other in tags)
                + sum((tag & other).get_area() for other in frames))

    return min(candidates, key=overlap)


def export_overview(document, annotations, path, dpi=200, style=NORMAL):  # one PNG per page
    path = Path(path)
    if path.suffix.lower() != ".png":
        raise ValueError("Bitte eine Datei mit der Endung .png wählen.")
    paths = [path] if len(document) == 1 else [
        path.with_name(f"{path.stem}_Seite_{number:02d}.png")
        for number in range(1, len(document) + 1)]
    for index, target in enumerate(paths):
        draw_overview(document, index, annotations, dpi, style).save(target)
    return paths
