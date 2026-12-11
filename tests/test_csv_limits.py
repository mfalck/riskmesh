"""CSV files and files read from disk: limited before they take memory, not after."""

import pytest

from riskmesh.domain import files, kri
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.services import kris as kris_service
from riskmesh.storage import MemoryRepository

HEADER = b"host,title,severity\n"


def wide(cells: int) -> bytes:
    return b",".join(b"c%d" % i for i in range(cells)) + b"\n"


# -- columns and cells ------------------------------------------------------------------------------

def test_a_row_may_have_as_many_columns_as_a_sheet():
    assert len(kri.read_table(HEADER + wide(kri.MAX_CSV_COLUMNS))[1]) == kri.MAX_CSV_COLUMNS
    with pytest.raises(ValueError, match="columns"):
        kri.read_table(HEADER + wide(kri.MAX_CSV_COLUMNS + 1))


@pytest.mark.parametrize("before", [0, 60])  # also after the lines that are read to find the delimiter
def test_a_very_wide_row_is_refused_before_it_is_read(before):
    with pytest.raises(ValueError, match="columns"):
        kri.read_table(HEADER + b"h,t,high\n" * before + wide(1_000_000))


def test_a_row_spread_over_many_lines_is_counted_as_one():
    """A quoted line break does not end a row: 20,000 cells of one row on 20,000 lines."""
    with pytest.raises(ValueError, match="columns"):
        kri.read_table(HEADER + b'h,t,high' + b',"\n"' * 20_000 + b"\n")


def test_the_cells_of_all_rows_are_limited(monkeypatch):
    monkeypatch.setattr(kri, "MAX_CSV_CELLS", 1_000)
    assert len(kri.read_table(HEADER + b"a,b,c,d,e,f,g,h,i,j\n" * 99)) == 100
    with pytest.raises(ValueError, match="cells"):
        kri.read_table(HEADER + b"a,b,c,d,e,f,g,h,i,j\n" * 100)


def test_ordinary_files_are_read_as_before():
    rows = kri.read_table(HEADER + b'10.0.0.1,"Title, with a comma\nand a line break",high\n')
    assert rows == [["host", "title", "severity"], ["10.0.0.1", "Title, with a comma\nand a line break", "high"]]
    assert kri.read_table(b"host;title;severity\nh;t;low\n")[1] == ["h", "t", "low"]


# -- the size is checked before the file is read --------------------------------------------------------

@pytest.mark.parametrize("method, parser", [("import_scan", "parse_scan"), ("import_findings", "parse_findings")])
def test_a_file_that_is_too_large_is_never_parsed(monkeypatch, method, parser):
    def never(*_a, **_k):
        raise AssertionError("parsed before the size was checked")
    monkeypatch.setattr(kri, parser, never)
    svc = RiskService(MemoryRepository())
    with pytest.raises(ValidationError, match="larger than 20 MB"):
        getattr(svc, method)(b"x" * (kris_service.MAX_FILE_BYTES + 1), "big.csv")
    with pytest.raises(ValidationError, match="empty"):
        getattr(svc, method)(b"", "empty.csv")


def test_a_file_on_disk_is_read_only_up_to_its_limit(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"x" * 1_000)
    assert files.read_at_most(str(path), 1_000) == b"x" * 1_000
    with pytest.raises(ValidationError, match="larger than"):
        files.read_at_most(str(path), 999)


@pytest.mark.parametrize("command", [["findings", "import"], ["vulns", "import"]])
def test_the_command_line_stops_at_the_limit(tmp_path, capsys, monkeypatch, command):
    monkeypatch.setattr(files, "MAX_UPLOAD_BYTES", 100)
    monkeypatch.setattr(kri, "parse_findings", lambda *_a, **_k: pytest.fail("parsed"))
    monkeypatch.setattr(kri, "parse_scan", lambda *_a, **_k: pytest.fail("parsed"))
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "memory"\n', encoding="utf-8")
    path = tmp_path / "big.csv"
    path.write_bytes(HEADER + b"h,t,high\n" * 20)
    assert main(["--config", str(cfg), *command, str(path)]) == 1
    assert "larger than" in capsys.readouterr().err
