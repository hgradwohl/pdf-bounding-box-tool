#!/usr/bin/env python3
"""Rahmen der Ground Truth in einer PDF-Datei zeichnen, prüfen und exportieren."""
from __future__ import annotations

import argparse
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import pymupdf

import boxes
from boxes import Annotation, Box

KIND_NAMES = {"Textzeile": "T", "Block": "B", "Bildregion": "G"}
NO_CLASS = "(keine)"
MIN_ZOOM, MAX_ZOOM = 0.25, 5
HANDLE = 8  # screen pixels around a corner


class App:
    def __init__(self, root):
        self.root = root
        self.document = self.pdf_path = self.checksum = self.save_path = None
        self.pages, self.annotations = [], []
        self.page_index, self.zoom = 0, 1.0
        self.selected = self.drag = self.draft = None
        self.dirty = False
        self.mode = tk.StringVar(value="Zeichnen")
        self.kind = tk.StringVar(value="Block")
        self.label = tk.StringVar(value="Text")
        self.name, self.note = tk.StringVar(), tk.StringVar()
        self.page_status, self.status = tk.StringVar(), tk.StringVar(value="Bitte eine PDF öffnen.")
        root.title("Bounding-Box-Werkzeug")
        root.geometry("1300x900")
        self.build_ui()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Control-o>", lambda event: self.open_pdf())
        root.bind("<Control-l>", lambda event: self.load())
        root.bind("<Control-s>", lambda event: self.save())
        root.bind("<Escape>", lambda event: self.cancel_drag())

    # Layout

    def build_ui(self):
        bar = ttk.Frame(self.root, padding=6)
        bar.pack(fill="x")
        for text, command in (("PDF öffnen…", self.open_pdf), ("Rahmen laden…", self.load),
                              ("Speichern", self.save), ("Speichern als…", self.save_as),
                              ("Übersicht exportieren…", self.export),
                              ("◀", lambda: self.change_page(-1)), ("▶", lambda: self.change_page(1)),
                              ("−", lambda: self.set_zoom(self.zoom / 1.25)),
                              ("+", lambda: self.set_zoom(self.zoom * 1.25)),
                              ("Einpassen", self.fit)):
            width = 3 if len(text) == 1 else None
            ttk.Button(bar, text=text, command=command, width=width).pack(side="left", padx=2)
        ttk.Label(bar, textvariable=self.page_status).pack(side="left", padx=10)

        tools = ttk.Frame(self.root, padding=6)
        tools.pack(fill="x")
        for mode in ("Zeichnen", "Bearbeiten"):
            ttk.Radiobutton(tools, text=mode, value=mode, variable=self.mode,
                            command=self.redraw).pack(side="left", padx=4)
        ttk.Label(tools, text="Art:").pack(side="left", padx=(12, 4))
        kinds = ttk.Combobox(tools, textvariable=self.kind, values=list(KIND_NAMES),
                             state="readonly", width=12)
        kinds.pack(side="left")
        kinds.bind("<<ComboboxSelected>>", self.kind_changed)
        ttk.Label(tools, text="Klasse:").pack(side="left", padx=(12, 4))
        ttk.Combobox(tools, textvariable=self.label, values=(NO_CLASS, *boxes.CLASSES),
                     state="readonly", width=20).pack(side="left")
        ttk.Label(tools, text="Blau: Referenz   Orange: außen   Grün: innen").pack(side="left", padx=20)
        ttk.Label(self.root, textvariable=self.status, padding=6).pack(side="bottom", fill="x")

        side = ttk.Frame(self.root, padding=6)
        side.pack(side="right", fill="y")
        self.tree = ttk.Treeview(side, columns=("page", "label"), selectmode="browse")
        for column, title, width in (("#0", "Kennung", 90), ("page", "Seite", 50), ("label", "Klasse", 140)):
            self.tree.heading(column, text=title)
            self.tree.column(column, width=width)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.tree_selected)
        self.tree.bind("<Delete>", lambda event: self.delete())
        for title, variable in (("Kennung", self.name), ("Notiz", self.note)):
            ttk.Label(side, text=title).pack(anchor="w", pady=(6, 0))
            ttk.Entry(side, textvariable=variable).pack(fill="x")
        ttk.Button(side, text="Übernehmen", command=self.apply).pack(fill="x", pady=(6, 2))
        ttk.Button(side, text="Rahmen löschen", command=self.delete).pack(fill="x")
        ttk.Label(side, text="Koordinaten (l; t; r; b) in PDF-Punkten").pack(anchor="w", pady=(8, 2))
        self.coordinates = tk.Text(side, height=6, width=42, state="disabled")
        self.coordinates.pack(fill="x")

        frame = ttk.Frame(self.root)
        frame.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(frame, background="#484b50", highlightthickness=0)
        vertical = ttk.Scrollbar(frame, orient="vertical", command=self.canvas.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side="right", fill="y")
        horizontal.pack(side="bottom", fill="x")
        self.canvas.pack(fill="both", expand=True)
        for event, handler in (("<ButtonPress-1>", self.mouse_down), ("<B1-Motion>", self.mouse_move),
                               ("<ButtonRelease-1>", self.mouse_up),
                               ("<ButtonPress-3>", lambda e: self.canvas.scan_mark(e.x, e.y)),
                               ("<B3-Motion>", lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1)),
                               ("<Button-4>", lambda e: self.wheel(e, -1)),  # Linux
                               ("<Button-5>", lambda e: self.wheel(e, 1)),
                               ("<MouseWheel>", lambda e: self.wheel(e, -1 if e.delta > 0 else 1)),
                               ("<Delete>", lambda e: self.delete())):
            self.canvas.bind(event, handler)

    # Files

    def open_pdf(self, path=None):
        path = path or (self.may_discard() and filedialog.askopenfilename(
            title="PDF öffnen", filetypes=[("PDF", "*.pdf")]))
        if not path:
            return False
        try:
            document = pymupdf.open(path)
            if not document.is_pdf or document.needs_pass or not len(document):
                raise ValueError("Bitte eine PDF-Datei ohne Passwortschutz wählen.")
        except Exception as error:
            return self.show_error("PDF kann nicht geöffnet werden", error)
        if self.document:
            self.document.close()
        self.document, self.pdf_path, self.save_path = document, Path(path), None
        self.pages, self.checksum = boxes.page_info(document), boxes.pdf_sha256(path)
        self.page_index = 0
        self.set_annotations([])
        self.root.update_idletasks()
        self.fit()
        return True

    def load(self, path=None):  # JSON of this tool or Word ground truth
        if not self.document:
            return self.show_error("Keine PDF geöffnet", "Bitte zuerst die passende PDF öffnen.")
        path = path or (self.may_discard() and filedialog.askopenfilename(
            title="Rahmen laden", filetypes=[("Rahmen oder Ground Truth", "*.json *.docx")]))
        if not path:
            return False
        try:
            annotations = boxes.load(path, self.checksum, self.pages)
        except Exception as error:
            return self.show_error("Rahmen können nicht geladen werden", error)
        self.save_path = Path(path) if Path(path).suffix.lower() == ".json" else None
        self.set_annotations(annotations)
        return True

    def save_as(self):
        return self.save(ask=True)

    def save(self, ask=False):
        self.cancel_drag()
        if not self.document or not self.apply():
            return False
        path = self.save_path
        if ask or not path:
            path = filedialog.asksaveasfilename(
                title="Rahmen speichern", defaultextension=".json", filetypes=[("JSON", "*.json")],
                initialfile=f"{self.pdf_path.stem}_bbox_ground_truth.json")
        if not path:
            return False
        try:
            boxes.save(path, self.pdf_path.name, self.checksum, self.pages, self.annotations)
        except Exception as error:
            return self.show_error("Speichern fehlgeschlagen", error)
        self.save_path, self.dirty = Path(path), False
        self.redraw()
        return True

    def export(self):
        if not self.annotations or not self.apply():
            return
        path = filedialog.asksaveasfilename(
            title="Übersicht exportieren", defaultextension=".png", filetypes=[("PNG", "*.png")],
            initialfile=f"{self.pdf_path.stem}_bbox_uebersicht.png")
        if path:
            try:
                count = len(boxes.export_overview(self.document, self.annotations, path))
                self.status.set(f"Übersicht exportiert: {count} Seite(n)")
            except Exception as error:
                self.show_error("Export fehlgeschlagen", error)

    def show_error(self, title, error):
        messagebox.showerror(title, str(error), parent=self.root)
        return False

    def may_discard(self):  # unsaved changes -> ask first
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel("Ungespeicherte Änderungen", "Änderungen speichern?")
        return False if answer is None else self.save() if answer else True

    def close(self):
        if self.may_discard():
            self.root.destroy()

    # View

    @property
    def size(self):  # width and height of the current page
        page = self.pages[self.page_index]
        return page["width"], page["height"]

    def change_page(self, step):
        target = self.page_index + step
        if self.document and not self.drag and 0 <= target < len(self.pages):
            self.page_index = target
            self.select(None)
            self.show_page()

    def fit(self):
        if self.document:
            width, height = self.size
            self.set_zoom(min(self.canvas.winfo_width() / width, self.canvas.winfo_height() / height))

    def set_zoom(self, zoom):  # keeps the centre of the view
        if not self.document or self.drag:
            return
        half_width, half_height = self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2
        x = self.canvas.canvasx(half_width) / self.zoom
        y = self.canvas.canvasy(half_height) / self.zoom
        self.zoom = min(MAX_ZOOM, max(MIN_ZOOM, zoom))
        self.show_page()
        width, height = self.size
        self.canvas.xview_moveto((x * self.zoom - half_width) / (width * self.zoom))
        self.canvas.yview_moveto((y * self.zoom - half_height) / (height * self.zoom))

    def wheel(self, event, direction):  # Ctrl + wheel -> zoom, wheel -> scroll
        if event.state & 0x4:
            self.set_zoom(self.zoom * (1.25 if direction < 0 else 0.8))
        else:
            self.canvas.yview_scroll(direction * 3, "units")

    def show_page(self):
        matrix = pymupdf.Matrix(self.zoom, self.zoom)
        pixmap = self.document[self.page_index].get_pixmap(matrix=matrix, alpha=False)
        self.photo = tk.PhotoImage(master=self.root, data=pixmap.tobytes("ppm"))
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        self.canvas.configure(scrollregion=(0, 0, pixmap.width, pixmap.height))
        self.page_status.set(f"Seite {self.page_index + 1}/{len(self.pages)} · {self.zoom:.0%}")
        self.redraw()

    def redraw(self):
        self.canvas.delete("overlay")
        if not self.document:
            return
        labels = {}  # same corner -> one label, e.g. B12/T14
        for ann in self.annotations:
            if ann.page_no == self.page_index + 1:
                self.draw_box(ann.box, ann is self.selected)
                labels.setdefault((round(ann.box.x0), round(ann.box.y0)), []).append(ann.id)
        for (x, y), names in labels.items():
            self.canvas.create_text(x * self.zoom + 3, max(14, y * self.zoom - 2), text="/".join(sorted(names)),
                                    anchor="sw", fill="#064da0", font=("sans", 10, "bold"), tags="overlay")
        if self.draft:
            self.draw_box(self.draft, True)
        self.show_coordinates(self.draft or (self.selected and self.selected.box))
        self.status.set(f"{self.pdf_path.name} · {len(self.annotations)} Rahmen"
                        f"{' · ungespeichert' if self.dirty else ''}")

    def draw_box(self, box, active):
        def rectangle(shape, color, width, dash=()):
            self.canvas.create_rectangle(*(value * self.zoom for value in shape.values()),
                                         outline=color, width=width, dash=dash, tags="overlay")
        if active:
            outer, inner = box.tolerance(*self.size)
            rectangle(outer, "#e88b15", 2, (6, 4))
            rectangle(inner, "#209452", 2, (4, 3))
        rectangle(box, "#0573e6" if active else "#3283bf", 3 if active else 1)
        if active and self.mode.get() == "Bearbeiten":
            for x, y in ((box.x0, box.y0), (box.x1, box.y0), (box.x0, box.y1), (box.x1, box.y1)):
                x, y = x * self.zoom, y * self.zoom
                self.canvas.create_rectangle(x - 4, y - 4, x + 4, y + 4, fill="white",
                                             outline="#0573e6", tags="overlay")

    def show_coordinates(self, box):
        lines = []
        if box:
            for title, shape in zip(("Referenz", "Außen", "Innen"), (box, *box.tolerance(*self.size))):
                values = shape.to_docling(self.size[1])
                lines.append(f"{title}:\n  " + "; ".join(f"{values[key]:.2f}" for key in "ltrb"))
        self.coordinates.configure(state="normal")
        self.coordinates.delete("1.0", "end")
        self.coordinates.insert("1.0", "\n".join(lines))
        self.coordinates.configure(state="disabled")

    # Boxes

    def set_annotations(self, annotations):
        self.annotations, self.dirty = annotations, False
        self.select(None)

    def select(self, ann):
        self.selected = ann
        self.name.set(ann.id if ann else "")
        self.note.set(ann.text if ann else "")
        if ann:
            self.kind.set(next(name for name, key in KIND_NAMES.items() if boxes.KINDS[key] == ann.kind))
            self.label.set(ann.label or NO_CLASS)
        self.refresh_tree()
        if ann and ann.page_no != self.page_index + 1:
            self.page_index = ann.page_no - 1
            self.show_page()
        else:
            self.redraw()

    def refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        for ann in self.annotations:
            self.tree.insert("", "end", iid=ann.id, text=ann.id, values=(ann.page_no, ann.label or "–"))
        if self.selected:
            self.tree.selection_set(self.selected.id)
            self.tree.see(self.selected.id)

    def tree_selected(self, event):
        names = self.tree.selection()
        if names and not self.drag and (not self.selected or names[0] != self.selected.id):
            self.select(next(ann for ann in self.annotations if ann.id == names[0]))

    def kind_changed(self, event):
        self.label.set({"Textzeile": NO_CLASS, "Block": "Text", "Bildregion": "Picture"}[self.kind.get()])

    def next_id(self, prefix):
        used, number = {ann.id for ann in self.annotations}, 1
        while f"{prefix}{number}" in used:
            number += 1
        return f"{prefix}{number}"

    def apply(self):  # fields of the sidebar -> selected box
        ann = self.selected
        if not ann:
            return True
        name = self.name.get().strip()
        if not name or any(other.id == name for other in self.annotations if other is not ann):
            return self.show_error("Ungültige Kennung", "Die Kennung muss eindeutig und nicht leer sein.")
        label = None if self.label.get() == NO_CLASS else self.label.get()
        values = (name, boxes.KINDS[KIND_NAMES[self.kind.get()]], label, self.note.get())
        if values != (ann.id, ann.kind, ann.label, ann.text):
            ann.id, ann.kind, ann.label, ann.text = values
            self.dirty = True
            self.select(ann)
        return True

    def delete(self):
        if self.selected and not self.drag:
            self.annotations.remove(self.selected)
            self.dirty = True
            self.select(None)

    # Mouse

    def point(self, event):  # screen position -> PDF points
        return self.canvas.canvasx(event.x) / self.zoom, self.canvas.canvasy(event.y) / self.zoom

    def mouse_down(self, event):
        if not self.document:
            return
        self.canvas.focus_set()
        x, y = point = self.point(event)
        if not (0 <= x <= self.size[0] and 0 <= y <= self.size[1]):
            return
        if self.mode.get() == "Zeichnen":
            self.select(None)
            self.drag = ("new", point, None)
            return
        if self.selected and self.selected.page_no == self.page_index + 1:
            box = self.selected.box
            for cx, ox in ((box.x0, box.x1), (box.x1, box.x0)):  # corner and opposite corner
                for cy, oy in ((box.y0, box.y1), (box.y1, box.y0)):
                    if max(abs(x - cx), abs(y - cy)) * self.zoom <= HANDLE:
                        self.drag = ("resize", (ox, oy), box)
                        return
        hits = [ann for ann in self.annotations if ann.page_no == self.page_index + 1
                and ann.box.x0 <= x <= ann.box.x1 and ann.box.y0 <= y <= ann.box.y1]
        if hits:
            smallest = min(hits, key=lambda ann: (ann.box.width * ann.box.height, ann is not self.selected))
            self.select(smallest)
            self.drag = ("move", point, smallest.box)

    def mouse_move(self, event):
        if not self.drag:
            return
        action, start, original = self.drag
        point = self.point(event)
        if action == "new":
            self.draft = Box.between(start, point, *self.size)
        elif action == "move":
            self.selected.box = original.moved(point[0] - start[0], point[1] - start[1], *self.size)
        else:
            box = Box.between(start, point, *self.size)
            if box.width and box.height:
                self.selected.box = box
        self.redraw()

    def mouse_up(self, event):
        if not self.drag:
            return
        self.mouse_move(event)
        (action, _, original), draft = self.drag, self.draft
        self.drag = self.draft = None
        if action == "new" and min(draft.width, draft.height) * self.zoom >= 3:
            prefix = KIND_NAMES[self.kind.get()]
            label = None if self.label.get() == NO_CLASS else self.label.get()
            ann = Annotation(self.next_id(prefix), self.page_index + 1, draft, boxes.KINDS[prefix], label)
            self.annotations.append(ann)
            self.dirty = True
            self.select(ann)
        elif action != "new" and self.selected.box != original:
            self.dirty = True
        self.redraw()

    def cancel_drag(self):  # Esc -> restores the box
        if self.drag:
            action, _, original = self.drag
            if action != "new":
                self.selected.box = original
            self.drag = self.draft = None
            self.redraw()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", nargs="?", help="PDF-Datei")
    parser.add_argument("--annotations", metavar="DATEI", help="Rahmen als .json oder Ground Truth als .docx")
    parser.add_argument("--export-overview", metavar="PNG", help="Übersicht ohne Oberfläche exportieren")
    parser.add_argument("--dpi", type=int, default=200, help="Auflösung der Übersicht (Standard: 200)")
    parser.add_argument("--large-labels", action="store_true", help="größere Kennungen in der Übersicht")
    args = parser.parse_args()
    if args.export_overview:
        if not args.pdf or not args.annotations:
            parser.error("--export-overview braucht eine PDF-Datei und --annotations.")
        try:
            with pymupdf.open(args.pdf) as document:
                pages = boxes.page_info(document)
                annotations = boxes.load(args.annotations, boxes.pdf_sha256(args.pdf), pages)
                style = boxes.LARGE if args.large_labels else boxes.NORMAL
                for path in boxes.export_overview(document, annotations, args.export_overview,
                                                  args.dpi, style):
                    print(path)
        except Exception as error:
            sys.exit(f"Export fehlgeschlagen: {error}")
        return
    root = tk.Tk()
    app = App(root)
    root.update()
    if args.pdf and app.open_pdf(args.pdf) and args.annotations:
        app.load(args.annotations)
    root.mainloop()


if __name__ == "__main__":
    main()
