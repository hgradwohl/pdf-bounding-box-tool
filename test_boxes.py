"""Checks without a display: python -m unittest"""
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import pymupdf

import boxes
from boxes import Annotation, Box

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class GeometryTest(unittest.TestCase):
    def test_docling_coordinates(self):
        value = {"l": 41.4, "t": 497.92, "r": 510.60472, "b": 464.32, "coord_origin": "BOTTOMLEFT"}
        box = Box.from_docling(value, 595.32, 841.92)
        self.assertAlmostEqual(box.y0, 344)
        self.assertEqual(box.to_docling(841.92), value)

    def test_tolerance_uses_shorter_side(self):  # 5 % of 60 -> 3 points on every edge
        outer, inner = Box(100, 200, 400, 260).tolerance(600, 800)
        self.assertEqual(outer, Box(97, 197, 403, 263))
        self.assertEqual(inner, Box(103, 203, 397, 257))

    def test_page_edges(self):
        self.assertEqual(Box(0, 0, 300, 60).tolerance(600, 800)[0], Box(0, 0, 303, 63))
        self.assertEqual(Box.between((650, 900), (-20, 10), 600, 800), Box(0, 10, 600, 800))
        self.assertEqual(Box(100, 200, 400, 260).moved(999, -999, 600, 800), Box(300, 0, 600, 60))

    def test_invalid_boxes(self):
        for change in ({"r": float("nan")}, {"l": -5}, {"t": 900}, {"coord_origin": "TOPLEFT"}):
            value = Box(100, 200, 400, 260).to_docling(800) | change
            with self.subTest(change), self.assertRaises(ValueError):
                Box.from_docling(value, 600, 800)


class FileTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.document = pymupdf.open()
        self.addCleanup(self.document.close)
        for _ in range(2):
            self.document.new_page(width=200, height=300)
        self.pages = boxes.page_info(self.document)
        self.annotations = [Annotation("B1", 1, Box(20, 40, 180, 60), label="Text", text="Notiz ä"),
                            Annotation("G1", 2, Box(0, 40, 180, 100), "image", "Picture")]

    def write_docx(self, box, shift=0):
        outer, inner = box.tolerance(200, 300)
        outer = Box(outer.x0 + shift, outer.y0, outer.x1, outer.y1)
        texts = ["; ".join(str(shape.to_docling(300)[key]) for key in "ltrb") for shape in (inner, outer)]
        rows = (("Objekt", "Seite", "Innen / Außen"), ("B1", "1", "Innen: ({}) Außen: ({})".format(*texts)))
        cell = "<w:tc><w:p><w:r><w:t>{}</w:t></w:r></w:p></w:tc>".format
        table = "".join(f"<w:tr>{''.join(map(cell, row))}</w:tr>" for row in rows)
        with ZipFile(self.folder / "gt.docx", "w") as archive:
            archive.writestr("word/document.xml",
                             f'<w:document xmlns:w="{W}"><w:tbl>{table}</w:tbl></w:document>')
        return self.folder / "gt.docx"

    def test_json_round_trip(self):
        path = self.folder / "boxes.json"
        boxes.save(path, "blatt.pdf", "hash", self.pages, self.annotations)
        self.assertEqual(boxes.load(path, "hash", self.pages), self.annotations)
        with self.assertRaises(ValueError):  # other PDF
            boxes.load(path, "other", self.pages)

    def test_damaged_json(self):
        for change in ({"id": "B1"}, {"page_no": 3}, {"kind": "other"}, {"bbox": None}):
            data = boxes.to_json("blatt.pdf", "hash", self.pages, self.annotations)
            data["annotations"][1].update(change)
            path = self.folder / "boxes.json"
            path.write_text(boxes.json.dumps(data), encoding="utf-8")
            with self.subTest(change), self.assertRaises(ValueError):
                boxes.load(path, "hash", self.pages)

    def test_docx_gives_reference_box(self):
        for box in (Box(20, 40, 180, 60), Box(0, 40, 180, 60)):  # second one -> cut at the page edge
            self.assertEqual(boxes.load(self.write_docx(box), "", self.pages)[0].box, box)
        with self.assertRaises(ValueError):  # frames do not fit together
            boxes.load(self.write_docx(Box(20, 40, 180, 60), shift=1), "", self.pages)

    def test_overview(self):
        paths = boxes.export_overview(self.document, self.annotations, self.folder / "blatt.png", dpi=144)
        self.assertEqual([path.name for path in paths], ["blatt_Seite_01.png", "blatt_Seite_02.png"])
        red, _, blue = pymupdf.Pixmap(str(paths[0])).pixel(40, 100)  # left edge of B1
        self.assertLess(red, blue)
        self.assertEqual(pymupdf.Pixmap(str(paths[1])).pixel(200, 400), (255, 255, 255))
        self.assertEqual(self.document[0].get_drawings(), [])  # PDF unchanged


if __name__ == "__main__":
    unittest.main()
