"""Draw spoiler-free puzzle diagrams for library thumbnails and social cards."""
from __future__ import annotations

import json
from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

DIAGRAM_TYPES = frozenset({"maze", "minesweeper", "nonogram", "spell_it", "takuzu"})
PAPER = "#f5f4ed"
INK = "#22352f"
LINE = "#82928a"
ACCENT = "#bce5d9"


def rows(value):
    return [row[:40] for row in value[:40] if isinstance(row, (list, str))] if isinstance(value, list) else []


def size(value, default=9):
    return min(value, 40) if type(value) is int and value > 0 else default


def extra_preview(kind, payload):
    """Take only fields that an ordinary player sees before solving."""
    if kind == "maze":
        board = rows(payload.get("grid"))
        walls = [
            ["".join(direction for direction in "nesw" if (
                isinstance(cell, dict) and isinstance(cell.get("walls"), dict)
                and cell["walls"].get(direction) is True
            )) for cell in row]
            for row in board if isinstance(row, list)
        ]
        if any(walls):
            width, height = max(map(len, walls)), len(walls)
            return {"kind": kind, "walls": walls, "meta": f"{width} × {height} maze"}
        return {"kind": kind}
    if kind == "spell_it":
        entries = payload.get("entries")
        entries = entries if isinstance(entries, list) else []
        lengths = [
            len(entry["slots"][:16]) for entry in entries[:4]
            if isinstance(entry, dict) and isinstance(entry.get("slots"), list) and entry["slots"]
        ]
        return {"kind": kind, "lengths": lengths, "meta": f"{len(entries)} words" if entries else "Spelling"}
    width = size(payload.get("width", payload.get("size")))
    height = size(payload.get("height", payload.get("size")))
    preview = {"kind": kind, "width": width, "height": height, "meta": f"{width} × {height}"}
    if kind == "minesweeper":
        count = payload.get("mine_count")
        if type(count) is int and 0 <= count < width * height:
            preview["meta"] += f" · {count} mines"
    if kind == "takuzu":
        givens = payload.get("givens")
        if isinstance(givens, dict):
            preview["givens"] = {
                f"{x},{y}": str(value)
                for y in range(height) for x in range(width)
                if (value := givens.get(f"{x},{y}")) in (0, 1, "0", "1")
            }
    if kind == "nonogram":
        for key in ("row_clues", "column_clues"):
            preview[key] = [
                [value for value in clue[-3:] if type(value) is int and 0 <= value <= 40]
                for clue in rows(payload.get(key)) if isinstance(clue, list)
            ]
    return preview


def diagram(preview: dict) -> bytes:
    # Cache by the visible representation. Private answers never enter this renderer.
    try:
        return _render(json.dumps(preview, sort_keys=True, ensure_ascii=False, default=str))
    except (AttributeError, TypeError, ValueError, ZeroDivisionError):
        return _render('{"kind":"fallback"}')


@lru_cache(maxsize=128)
def _render(serialized: str) -> bytes:
    preview = json.loads(serialized)
    kind = preview["kind"]
    image = Image.new("RGB", (440, 372), PAPER)
    draw = ImageDraw.Draw(image)
    grid = rows(preview.get("grid", preview.get("cells")))
    givens = preview.get("givens")
    givens = givens if isinstance(givens, dict) else {}
    walls = preview.get("walls", [])
    if kind == "maze" and walls:
        width, height = max(map(len, walls)), len(walls)
        step = min(384 / width, 316 / height)
        x0, y0 = (440 - width * step) / 2, (372 - height * step) / 2
        for y, row in enumerate(walls):
            for x, cell in enumerate(row):
                x1, y1 = x0 + x * step, y0 + y * step
                x2, y2 = x1 + step, y1 + step
                for direction, line in zip("nesw", [(x1, y1, x2, y1), (x2, y1, x2, y2),
                                                    (x1, y2, x2, y2), (x1, y1, x1, y2)]):
                    if direction in cell:
                        draw.line(line, fill=INK, width=max(1, min(3, int(step / 5))))
    elif kind in {"word_pyramid", "spell_it"}:
        if kind == "word_pyramid":
            lengths = [size(row.get("length"), 3) for row in preview.get("rows", [])[:8] if isinstance(row, dict)]
        else:
            lengths = preview.get("lengths", [])
        lengths = lengths or [3, 5, 7]
        step = min(44, 384 / max(lengths))
        y0 = (372 - len(lengths) * (step + 6)) / 2
        for y, length in enumerate(lengths):
            x0 = (440 - length * step) / 2
            for x in range(length):
                left, top = x0 + x * step, y0 + y * (step + 6)
                draw.rectangle((left, top, left + step - 3, top + step - 3), fill="white", outline=LINE, width=2)
    elif kind == "color":
        for box, color in zip(
            [(73, 84, 201, 212), (173, 55, 301, 183), (232, 154, 360, 282), (120, 193, 248, 321)],
            ["#f3c782", "#bdc7e7", "#f0a394", "#8acdb7"],
        ):
            draw.ellipse(box, fill=color, outline=INK, width=3)
    else:
        width = max(map(len, grid), default=0) or size(preview.get("width", preview.get("columns")), 8)
        height = len(grid) or size(preview.get("height", preview.get("rows")), 8)
        margin = 44 if kind == "nonogram" else 0
        step = min((384 - margin) / width, (316 - margin) / height)
        x0, y0 = (440 - width * step + margin) / 2, (372 - height * step + margin) / 2
        font = ImageFont.load_default(size=max(8, min(28, int(step * .56))))
        clue_font = ImageFont.load_default(size=max(6, min(12, int(step * .48))))
        for y in range(height):
            for x in range(width):
                cell = grid[y][x] if y < len(grid) and x < len(grid[y]) else None
                text = ""
                fill = "#ffffff"
                if kind == "crossword" and not (isinstance(cell, dict) and cell.get("open") is True):
                    fill = INK
                if kind == "word_search" and isinstance(cell, str) and len(cell) == 1 and cell.isalpha():
                    text = cell
                if kind in {"sudoku", "takuzu"}:
                    value = str(givens.get(f"{x},{y}", ""))
                    if value.isdecimal() and len(value) <= 2:
                        text, fill = value, ACCENT
                if kind == "cross_equations" and isinstance(cell, dict):
                    value = str(cell.get("value", ""))
                    if cell.get("type") == "symbol" and value in {"+", "-", "/", "*", "=", "−", "×", "÷"}:
                        text, fill = value, PAPER
                    elif cell.get("type") == "number" and cell.get("given") is True and len(value) <= 3 and value.lstrip("-").isdecimal():
                        text, fill = value, ACCENT
                    elif cell.get("type") != "number":
                        fill = PAPER
                if kind in {"jigsaw", "minesweeper", "fallback"}:
                    fill = (ACCENT if (x + y) % 2 else "#e6eee9")
                left, top = x0 + x * step, y0 + y * step
                draw.rectangle((left, top, left + step, top + step), fill=fill, outline=LINE)
                if text:
                    draw.text((left + step / 2, top + step / 2), text, fill=INK, font=font, anchor="mm")
        if kind == "nonogram":
            for y, clue in enumerate(preview.get("row_clues", [])[:height]):
                draw.text((x0 - 5, y0 + (y + .5) * step), " ".join(map(str, clue)), fill=INK, font=clue_font, anchor="rm")
            for x, clue in enumerate(preview.get("column_clues", [])[:width]):
                for index, number in enumerate(reversed(clue), 1):
                    draw.text((x0 + (x + .5) * step, y0 - index * 12 + 4), str(number), fill=INK, font=clue_font, anchor="mm")
    output = BytesIO()
    image.save(output, "WEBP", quality=86)
    return output.getvalue()
