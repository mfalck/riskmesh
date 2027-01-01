"""Untidy sheets: what is read, what goes to quarantine and why. No row disappears."""
import sqlite3
from datetime import date, datetime

import pytest
from eval_makers import AS_OF, SCOPE, book, read, reasons

from mesh_erm_eval.contracts import CUSTOMER, Dataset, Scope, ScopeError
from mesh_erm_eval.ingest import values
from mesh_erm_eval.ingest.excel_loader import Options, load
from mesh_erm_eval.ingest.mesh_reader import add_folder
from mesh_erm_eval.ingest.schema import SCHEMAS, bare, check_mapping
from riskmesh.domain.errors import ValidationError

HEAD = ["Enhed", "Dato", "Beløb", "Valuta"]


@pytest.mark.parametrize("text, decimal, expected", [
    ("1.234.567,89", None, 1234567.89), ("1,234,567.89", None, 1234567.89), ("1234,5", None, 1234.5),
    ("0,125", None, 0.125), ("1.234.567", None, 1234567), ("1 234,50", None, 1234.5), ("(500)", None, -500),
    ("1.234", ",", 1234), ("1.234", ".", 1.234), ("1234.567", None, 1234.567), ("\u2212 5", None, -5), (7, None, 7),
])
def test_numbers_as_people_write_them(text, decimal, expected):
    assert values.number(text, decimal) == (pytest.approx(expected), None)


@pytest.mark.parametrize("text, decimal", [
    ("1.234", None), ("1,234", None), ("12.34.567", None), ("1.234,567.8", None), ("ca. 5", None), ("", None), ("5-7", None),
    ("12.5", ","), ("1.234.567", "."), (True, None), (float("nan"), None), ("1e9", None),
])
def test_a_number_that_is_not_certain_is_not_guessed(text, decimal):
    n, why = values.number(text, decimal)
    assert n is None and why


@pytest.mark.parametrize("text, expected", [
    ("kr. 1.234,50", (1234.5, "DKK")), ("1,5 mio. kr.", (1.5e6, "DKK")), ("250 t.kr.", (250e3, "DKK")),
    ("3 TDKK", (3000, "DKK")), ("€ 12,50", (12.5, "EUR")), ("500,-", (500, None)), ("2 mia. SEK", (2e9, "SEK")),
])
def test_amounts_with_units(text, expected):
    n, currency, why = values.amount(text, None, "DKK")
    assert (n, currency, why) == (pytest.approx(expected[0]), expected[1], None)


@pytest.mark.parametrize("text", ["$ 500", "500 æbler", "5 kr EUR", "-", "mange penge"])
def test_amounts_that_are_refused(text):
    assert values.amount(text, None, "DKK")[2]


def test_kroner_without_a_country_is_not_guessed():
    assert values.amount("500 kr", None, None)[2]


@pytest.mark.parametrize("value, first, expected", [
    ("2026-03-04", None, date(2026, 3, 4)), ("4.3.2026", None, date(2026, 3, 4)), ("25/03/2026", None, date(2026, 3, 25)),
    ("03/25/2026", None, date(2026, 3, 25)), ("03/04/2026", True, date(2026, 4, 3)), ("03/04/2026", False, date(2026, 3, 4)),
    ("2026-03-04T10:22:00Z", None, date(2026, 3, 4)), (datetime(2026, 3, 4, 10, 22), None, date(2026, 3, 4)),
    ("04.03.2026 10:22", None, date(2026, 3, 4)), ("05/05/2026", None, date(2026, 5, 5)),
])
def test_dates(value, first, expected):
    assert values.day(value, first) == (expected, None)


@pytest.mark.parametrize("value", ["03/04/2026", "31.02.2026", "4.3.26", "i går", 45500, "1900-01-01", "2026-13-01"])
def test_dates_that_are_refused(value):
    found, why = values.day(value)
    assert found is None and why


def test_an_untidy_sheet_adds_up():
    data = read({"Historiske tab": [
        ["Tab i driften, udtræk"], [],
        ["Dato", "ENHED ", "Beløb (t.kr.)", "Bemærkning"],
        ["04.03.2026", "Kundedrift", "1.250,5", "nedbrud"],
        [datetime(2026, 5, 1), "Kundedrift", 40, None],
        ["03/04/2026", "Kundedrift", "10", None],
        ["2026-06-01", None, "x", None],
        [], ["2027-01-01", "Kundedrift", 5, None],
        ["2026-07-01", "Kundedrift", -5, None],
        ["2026-07-01", "Kundedrift", "5 EUR", None],
        ["I alt", None, 1290.5, None],
    ]})
    sheet = data.sheets[0]
    assert (sheet.kind, sheet.read, sheet.accepted, sheet.quarantined) == ("losses", 8, 2, 6)
    assert [e.amount for e in data.records["losses"]] == [1_250_500, 40_000]
    assert data.records["losses"][0].source.row == 4
    assert sheet.unused == ["Bemærkning"] and "row 1" in sheet.notes[0]
    why = reasons(data)
    assert "swapped" in why[(6, "Dato")] and "missing" in why[(7, "ENHED")] and "not an amount" in why[(7, "Beløb (t.kr.)")]
    assert "after the day" in why[(9, "Dato")] and "negative" in why[(10, "Beløb (t.kr.)")]
    assert "two currencies" in why[(11, "Beløb (t.kr.)")]
    assert {q.raw_value for q in data.quarantine if q.row == 12} >= {"I alt"}


def test_currencies_need_a_rate_and_are_never_assumed():
    rows = {"Tab": [HEAD, ["A", "2026-01-01", 100, "EUR"], ["A", "2026-01-02", 100, "USD"], ["A", "2026-01-03", 100, None]]}
    data = read(rows, rates={"EUR": 7.5})
    loss, = data.records["losses"]
    assert (loss.amount, loss.original_amount, loss.original_currency) == (750, 100, "EUR")
    assert "no rate from USD" in reasons(data)[(3, "Beløb")] and "no currency" in reasons(data)[(4, "Beløb")]
    assert len(read(rows, rates={"EUR": 7.5, "USD": 7}, assume_currency=True).records["losses"]) == 3


def test_the_currency_that_only_the_format_shows_counts():
    def euro(wb):
        wb["Tab"]["C2"].number_format = '#,##0.00 [$€-1]'
    data = read({"Tab": [HEAD, ["A", "2026-01-01", 100, "DKK"]]}, euro)
    assert "DKK, EUR" in reasons(data)[(2, "Beløb")]


def test_merged_cells_repeat_a_name_but_never_an_amount():
    def merge(wb):
        wb["Tab"].merge_cells("A2:A4")
        wb["Tab"].merge_cells("C3:C4")
    data = read({"Tab": [HEAD, ["Drift", "2026-01-01", 10, "DKK"], [None, "2026-01-02", 20, "DKK"],
                         [None, "2026-01-03", None, "DKK"]]}, merge)
    assert [(e.unit, e.amount) for e in data.records["losses"]] == [("Drift", 10)]
    assert {k[0] for k, why in reasons(data).items() if "merged" in why} == {3, 4}


def test_huge_merged_ranges_are_refused():
    with pytest.raises(ValidationError, match="merge"):
        content = book({"Tab": [HEAD]}, lambda wb: wb["Tab"].merged_cells.add("A1:XFD1048576"))
        load([("big.xlsx", content)], SCOPE, AS_OF)


def test_missing_columns_put_every_row_in_quarantine():
    data = read({"Tab": [["Enhed", "Dato"], ["A", "2026-01-01"], ["B", "2026-01-02"]]})
    assert not data.records["losses"] and data.sheets[0].quarantined == 2
    assert {q.reason for q in data.quarantine} == {"the column is missing"}


def test_an_unknown_sheet_goes_to_quarantine_whole():
    data = read({"Noter": [["Husk mælk"], ["og brød"]], "Tom": []})
    assert len(data.quarantine) == 2 and data.sheets[0].read == 2 and data.sheets[1].notes == ["empty"]


def test_two_columns_for_one_field_are_not_chosen_between():
    data = read({"Tab": [["Enhed", "Dato", "Beløb", "Tab"], ["A", "2026-01-01", 1, 2]]})
    assert "several columns" in data.quarantine[0].reason
    mapped = read({"Tab": [["Enhed", "Dato", "Beløb", "Tab"], ["A", "2026-01-01", 1, 2]]}, assume_currency=True,
                  mapping={"losses": {"Tab": "amount"}})
    assert mapped.records["losses"][0].amount == 2


def test_a_mapping_that_does_not_fit_is_refused():
    for wrong in ({"tab": {}}, {"losses": {"X": "price"}}, {"losses": 3}):
        with pytest.raises(ValidationError):
            check_mapping(wrong)


def test_the_same_id_twice_and_the_same_file_twice():
    head = ["ID", *HEAD]
    data = read({"Tab": [head, ["1", "A", "2026-01-01", 10, "DKK"], [1, "A", "2026-01-01", 10, "DKK"]]})
    assert len(data.records["losses"]) == 1 and "already said in test.xlsx, Tab, row 2" in data.quarantine[0].reason
    content = book({"Tab": [HEAD]})
    with pytest.raises(ValidationError, match="twice"):
        load([("a.xlsx", content), ("b.xlsx", content)], SCOPE, AS_OF)


def test_ratings_need_a_range():
    head = ["Risiko", "Ekspert", "Mål", "Lav", "Sandsynlig", "Høj", "Valuta"]
    data = read({"SME": [head, ["R1", "Ane", "frekvens", 0.1, 0.5, 2, None], ["R1", "Ane", "tab", 1, 2, 9, "DKK"],
                         ["R1", "Bo", "frekvens", None, 0.5, None, None], ["R1", "Bo", "tab", 5, 4, 9, "DKK"],
                         ["R1", "Bo", "score", None, 7, None, None], ["R1", "Cy", "score", None, 2, None, None]]})
    assert [(r.expert, r.measure) for r in data.records["ratings"]] == [("Ane", "frequency"), ("Ane", "loss"), ("Cy", "score")]
    assert {q.row for q in data.quarantine} == {4, 5, 6}


def test_another_tenant_stops_the_run():
    rows = {"Tab": [["Tenant ID", *HEAD], ["fjordby", "A", "2026-01-01", 1, "DKK"], ["klippeby", "A", "2026-01-01", 1, "DKK"]]}
    with pytest.raises(ScopeError, match="row 3"):
        read(rows)
    rows["Tab"][2][0] = None
    assert "no tenant" in read(rows).quarantine[0].reason


@pytest.mark.parametrize("name", ["", "../x", "A", "a b", "con", "a/b", "a.b"])
def test_unsafe_names_are_refused(name):
    with pytest.raises(ValidationError):
        Scope(name, "drift", CUSTOMER)


def test_csv_files():
    text = "Enhed;Dato;Beløb;Valuta\nDrift;04.03.2026;1.250,50;DKK\nDrift;04.03.2026;1.250;DKK\n"
    for content in (text.encode("utf-8-sig"), text.encode("cp1252")):
        data = load([("tab.csv", content)], SCOPE, AS_OF, Options())
        assert [e.amount for e in data.records["losses"]] == [1250.5] and "can be both" in data.quarantine[0].reason
    assert len(load([("tab.csv", text.encode())], SCOPE, AS_OF, Options(decimal=",")).records["losses"]) == 2


def test_spreadsheet_errors_and_formulas_never_calculated():
    data = read({"Tab": [HEAD, ["A", "2026-01-01", "#REF!", "DKK"], ["A", "2026-01-01", "=1+1", "DKK"]]})
    assert "error in the spreadsheet" in reasons(data)[(2, "Beløb")] and "missing" in reasons(data)[(3, "Beløb")]


def test_the_snapshot_survives_being_stored_and_its_hash_follows_the_content():
    rows = [HEAD, ["A", "2026-01-01", 10, "DKK"], ["A", "x", 10, "DKK"]]
    data = read({"Tab": rows})
    assert Dataset.from_dict(data.to_dict()) == data
    assert data.hash() == Dataset.from_dict(data.to_dict()).hash()
    assert read({"Tab": rows}).hash() == data.hash()
    rows[1][2] = 11
    assert read({"Tab": rows}).hash() != data.hash()


def test_the_known_headings_are_not_ambiguous():
    for columns in SCHEMAS.values():
        names = [bare(n) for f, c in columns.items() for n in dict.fromkeys(map(bare, c.names))]
        assert len(names) == len(set(names))


def mesh(folder, extra=""):
    base = sqlite3.connect(folder / "assurancemesh.db")
    base.executescript("""
        CREATE TABLE controls (id, key);
        CREATE TABLE findings (id, key, title, severity, state, control_id, report_id, found_on, due);
        CREATE TABLE assurance_reports (id, title, subject, expires, bridge_until, period_end, carve_outs,
                                        user_entity_controls, control_ids);
        INSERT INTO controls VALUES ('c1', 'DRI-01');
        INSERT INTO findings VALUES ('f1', 'F-1', 'Backup fejler', 'HIGH', 'IN_REMEDIATION', 'c1', NULL, '2026-11-01', NULL);
        INSERT INTO findings VALUES ('f2', 'F-2', 'Lukket', 'LOW', 'CLOSED', 'c1', NULL, '2026-11-01', NULL);
        INSERT INTO assurance_reports VALUES ('r1', 'ISAE 3402', '{"label": "Klippe Drift"}', '2026-06-30', NULL,
            '2025-12-31', 'Backup er ikke omfattet', '["Kunden gennemgår adgange"]', '["c1"]');
    """ + extra)
    base.commit()
    base.close()
    (folder / "start_mesh.json").write_text('{"unit": "Kundedrift"}', encoding="utf-8")


def test_the_mesh_folder_is_read_and_not_changed(tmp_path):
    mesh(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    data = Dataset(SCOPE, AS_OF, "DKK")
    add_folder(data, tmp_path)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert data.settings["unit"] == "Kundedrift"
    assert [(f.id, f.subject, f.state) for f in data.records["findings"]] == [("F-1", "DRI-01", "OPEN"), ("F-2", "DRI-01", "CLOSED")]
    report, = data.records["attestations"]
    assert report.supplier == "Klippe Drift" and report.carve_outs and report.cuecs and report.cuecs_followed_up is None
    link, = data.records["links"]
    assert (link.from_id, link.to_id) == ("Klippe Drift", "DRI-01")
    assert Dataset.from_dict(data.to_dict()) == data


def test_a_mesh_folder_that_is_open_or_too_old(tmp_path):
    mesh(tmp_path)
    (tmp_path / "assurancemesh.db-wal").write_bytes(b"x")
    with pytest.raises(ValidationError, match="Close AssuranceMesh"):
        add_folder(Dataset(SCOPE, AS_OF, "DKK"), tmp_path)
    (tmp_path / "assurancemesh.db-wal").unlink()
    base = sqlite3.connect(tmp_path / "assurancemesh.db")
    base.execute("ALTER TABLE findings DROP COLUMN severity")
    base.commit()
    base.close()
    with pytest.raises(ValidationError, match="another version"):
        add_folder(Dataset(SCOPE, AS_OF, "DKK"), tmp_path)
