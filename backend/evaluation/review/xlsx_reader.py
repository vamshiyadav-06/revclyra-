"""Read one sheet of an .xlsx workbook with the standard library (zipfile and ElementTree; openpyxl is not a
dependency). Handles files saved by Excel, LibreOffice, Google Sheets and XlsxWriter: shared strings (rich-text runs
joined, phonetic guides ignored), inline strings, numbers, booleans, formula results and errors, and cells or rows the
file leaves out."""
from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional


def _local(tag: str) -> str:
    """Element or attribute name without its namespace (transitional and strict files use different ones)."""
    return tag.rsplit("}", 1)[-1]


def _text(element: Optional[ET.Element]) -> str:
    """Every <t> under the element, rich-text runs included and phonetic guides (<rPh>) left out."""
    if element is None:
        return ""
    parts: List[str] = []

    def walk(node: ET.Element) -> None:
        for child in node:
            name = _local(child.tag)
            if name == "rPh":
                continue
            if name == "t":
                parts.append(child.text or "")
            else:
                walk(child)

    walk(element)
    return "".join(parts)


def _part(target: str) -> str:
    """A relationship target from xl/_rels/workbook.xml.rels as a path inside the archive."""
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join("xl", target))


def _column(reference: str) -> int:
    """Zero-based column of a cell reference such as AB12."""
    letters = re.match(r"[A-Za-z]+", reference)
    index = 0
    for letter in (letters.group(0).upper() if letters else ""):
        index = index * 26 + (ord(letter) - ord("A") + 1)
    return index - 1


def _child(element: ET.Element, name: str) -> Optional[ET.Element]:
    return next((child for child in element if _local(child.tag) == name), None)


def _value(cell: ET.Element, shared: List[str]) -> str:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        return _text(_child(cell, "is"))
    value = _child(cell, "v")
    raw = value.text if value is not None and value.text is not None else ""
    if kind == "s":
        index = raw.strip()
        return shared[int(index)] if index.isdigit() and int(index) < len(shared) else ""
    if kind == "b":
        return {"1": "TRUE", "0": "FALSE"}.get(raw.strip(), raw)
    return raw   # n (number), str (formula result), e (error such as #N/A), d (ISO date)


def read_sheet(path: Path, sheet_name: str) -> List[List[str]]:
    """The named sheet as rows of cell text, every row as wide as the widest. Cells and rows the file leaves out
    become "" and empty rows; trailing empty rows are dropped. Raises ValueError when there is no such sheet and
    zipfile.BadZipFile when the file is not an .xlsx workbook."""
    with zipfile.ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets: Dict[str, str] = {}
        shared_part = "xl/sharedStrings.xml"
        for relationship in relationships:
            if _local(relationship.tag) != "Relationship":
                continue
            targets[relationship.get("Id", "")] = relationship.get("Target", "")
            if relationship.get("Type", "").endswith("/sharedStrings"):
                shared_part = _part(relationship.get("Target", ""))
        names, relationship_id = [], None
        for sheet in workbook.iter():
            if _local(sheet.tag) != "sheet":
                continue
            names.append(sheet.get("name", ""))
            if sheet.get("name") == sheet_name:
                relationship_id = next((value for key, value in sheet.attrib.items() if key.endswith("}id")), None)
        if relationship_id not in targets:
            raise ValueError(f"{Path(path).name} has no sheet named {sheet_name!r} (sheets: {', '.join(names)})")
        shared: List[str] = []
        if shared_part in archive.namelist():
            shared = [_text(item) for item in ET.fromstring(archive.read(shared_part)) if _local(item.tag) == "si"]
        worksheet = ET.fromstring(archive.read(_part(targets[relationship_id])))

    cells: Dict[int, Dict[int, str]] = {}
    data = _child(worksheet, "sheetData")
    next_row = 0
    for row in (data if data is not None else []):
        if _local(row.tag) != "row":
            continue
        number = row.get("r", "")
        row_index = int(number) - 1 if number.isdigit() else next_row
        next_row, next_column = row_index + 1, 0
        values = cells.setdefault(row_index, {})
        for cell in row:
            if _local(cell.tag) != "c":
                continue
            reference = cell.get("r")
            column = _column(reference) if reference else next_column
            next_column = column + 1
            values[column] = _value(cell, shared)
    if not cells:
        return []
    width = max((max(values) + 1 for values in cells.values() if values), default=0)
    table = [[cells.get(r, {}).get(c, "") for c in range(width)] for r in range(max(cells) + 1)]
    while table and all(value == "" for value in table[-1]):
        table.pop()
    return table
