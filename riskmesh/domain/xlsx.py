"""
Opening workbooks from users. Always use these functions for uploaded files.

A small .xlsx can unpack to a very large one. Its unpacked size is not enough of a limit: when
openpyxl opens a workbook it builds every sheet, as XML elements, in memory, and 44 kB could take
more than 3 GB. So the XML of every part is first read as a stream, which takes almost no memory
and stops at the first limit. openpyxl only gets workbooks that are within all of them.
"""

import io
import posixpath
import zipfile
from typing import Any, Dict, Iterator, Set, Tuple
from xml.parsers import expat

MAX_UNPACKED = 100_000_000      # bytes, all parts together
MAX_OTHER_PART = 30_000_000     # texts, styles ...: read into memory at once, unlike the sheets
MAX_PARTS = 2_000
MAX_ROWS = 100_000              # per sheet
MAX_COLUMNS = 300
MAX_ELEMENTS = 5_000_000        # XML elements in all parts together
MAX_ROW_ELEMENTS = 20_000       # in one row: openpyxl has one row at a time in memory
MAX_OUTSIDE_ROWS = 200_000      # in a sheet, but not in its rows (merged cells, formatting ...)
MAX_TEXT_ELEMENTS = 1_000_000   # in the part with the texts (two for an ordinary text)
MAX_OTHER_ELEMENTS = 50_000     # in any other part: becomes large Python objects (styles)
MAX_DEPTH = 40

SHEETS = "xl/worksheets/"
TEXTS = "xl/sharedstrings.xml"
TOO_MUCH = "the workbook has too much text or formatting"
DUPLICATE = "the workbook uses the same sheet twice"


class _Scan:
    """Reads the XML of the parts as a stream and raises ValueError at the first limit."""

    def __init__(self) -> None:
        self.elements = 0
        self.sheet_ids: Set[Tuple[str, ...]] = set()
        self.sheet_targets: Set[str] = set()

    def part(self, name: str, source: Any) -> None:
        lower = name.lower().lstrip("/")
        folder = posixpath.dirname(posixpath.dirname(name.lstrip("/")))  # what targets in a .rels file start from
        is_sheet = lower.startswith(SHEETS) and lower.endswith(".xml")
        limit = MAX_TEXT_ELEMENTS if lower == TEXTS else MAX_OTHER_ELEMENTS
        count = depth = rows = cells = in_row = 0

        def start(tag: str, attributes: Dict[str, str]) -> None:
            nonlocal count, depth, rows, cells, in_row, is_sheet
            tag = tag.rpartition(" ")[2]
            depth += 1
            self.elements += 1
            if depth > MAX_DEPTH or self.elements > MAX_ELEMENTS:
                raise ValueError(TOO_MUCH)
            if depth == 1 and tag != "worksheet":
                is_sheet = False  # only a real sheet gets the limits of a sheet
            if is_sheet and (tag == "row" or rows):
                if tag == "row":
                    rows, cells, in_row = rows + 1, 0, 0
                    if rows > MAX_ROWS:
                        raise ValueError(f"a sheet has more than {MAX_ROWS:,} rows "
                                         "(delete empty rows that only have formatting)")
                elif tag == "c":
                    cells += 1
                    if cells > MAX_COLUMNS:
                        raise ValueError(f"a sheet has more than {MAX_COLUMNS} columns")
                in_row += 1
                if in_row > MAX_ROW_ELEMENTS:
                    raise ValueError(TOO_MUCH)
                return
            count += 1
            if count > (MAX_OUTSIDE_ROWS if is_sheet else limit):
                raise ValueError(TOO_MUCH)
            if tag == "sheet":  # a small workbook could otherwise have the same large sheet opened many times
                key = tuple(v for k, v in sorted(attributes.items()) if k.rpartition(" ")[2] == "id")
                if key in self.sheet_ids:
                    raise ValueError(DUPLICATE)
                self.sheet_ids.add(key)
            elif tag == "Relationship":
                target = attributes.get("Target", "")
                path = posixpath.normpath(target[1:] if target.startswith("/") else posixpath.join(folder, target))
                if path.lower().startswith(SHEETS):
                    if path in self.sheet_targets:
                        raise ValueError(DUPLICATE)
                    self.sheet_targets.add(path)

        def end(_tag: str) -> None:
            nonlocal depth
            depth -= 1

        def doctype(*_args: Any) -> None:
            raise ValueError("the workbook has a document type definition")  # never in a real one

        parser = expat.ParserCreate(namespace_separator=" ")
        parser.StartElementHandler, parser.EndElementHandler = start, end
        parser.StartDoctypeDeclHandler = doctype
        try:
            while chunk := source.read(65_536):
                parser.Parse(chunk, False)
            parser.Parse(b"", True)
        except expat.ExpatError:
            pass  # not XML (a picture), or damaged: openpyxl's parser is the same one and stops at the same place


def open_workbook(content: bytes) -> Any:
    """An openpyxl workbook (read-only, values only). Raises ValueError if it is not one, or is too large."""
    from openpyxl import load_workbook
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            parts = z.infolist()
            # two parts with one name: the checks below would see both, openpyxl only one of them
            names = [p.filename.lower().lstrip("/") for p in parts]
            if len(set(names)) != len(names):
                raise ValueError("the workbook has two parts with the same name")
            # zipfile never unpacks more of a part than the size stated here
            if len(parts) > MAX_PARTS or sum(p.file_size for p in parts) > MAX_UNPACKED:
                raise ValueError("the workbook is too large when it is unpacked "
                                 f"(at most {MAX_UNPACKED // 1_000_000} MB)")
            if any(p.file_size > MAX_OTHER_PART for p in parts if not p.filename.lower().lstrip("/").startswith(SHEETS)):
                raise ValueError(TOO_MUCH)
            scan = _Scan()
            for p in parts:
                with z.open(p) as source:
                    scan.part(p.filename, source)
        return load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except ValueError:
        raise
    except Exception as e:  # BadZipFile, KeyError, InvalidFileException, XML errors ...
        raise ValueError(f"not a readable Excel workbook: {e}") from e


def rows(sheet: Any) -> Iterator[Tuple[Any, ...]]:
    """The rows of a sheet (values). Raises ValueError if there is anything beyond the limits."""
    try:
        # the numbers in the file also count: an empty sheet can claim to have a million rows
        for number, row in enumerate(sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS + 1,
                                                     max_row=MAX_ROWS + 1), start=1):
            if number > MAX_ROWS:
                raise ValueError(f"the sheet '{sheet.title}' has more than {MAX_ROWS:,} rows "
                                 "(delete empty rows that only have formatting)")
            if len(row) > MAX_COLUMNS and row[MAX_COLUMNS] is not None:
                raise ValueError(f"the sheet '{sheet.title}' has more than {MAX_COLUMNS} columns")
            width = len(row)
            while width and row[width - 1] is None:  # openpyxl fills every row up to the last column
                width -= 1
            yield row[:width]
    except ValueError:
        raise
    except Exception as e:  # damaged XML or zip data is found while reading
        raise ValueError(f"the sheet '{sheet.title}' cannot be read: {e}") from e
