# Bounding-Box-Werkzeug

Mit diesem Werkzeug wurden die Rahmen (Bounding Boxes) der Ground Truth für die
Bachelorarbeit „Technische Evaluation der Vorverarbeitung von Arbeitsblättern im
KI-gestützten Assistenzsystem SRLly“ (TU Graz) geprüft und angepasst.

## Start

Benötigt werden Python ab Version 3.9 und Tkinter (`python3-tk` oder `tk`).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python bbox_tool.py arbeitsblatt.pdf
```

## Lizenz

[AGPL-3.0](LICENSE)
