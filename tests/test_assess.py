"""A local FAIR analysis of a sheet with three-point estimates (all data invented)."""
import io
import json

import pytest

from riskmesh.domain import risk_model
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService, assess
from riskmesh.storage import JsonRepository

openpyxl = pytest.importorskip("openpyxl")

HEADER = ["Scenario ID", "Domain", "Scenario", "Description", "Applicability", "Occ. min", "Occ. likely",
          "Occ. max", "Impact min", "Impact likely", "Impact max", "Confidence (1-5)", "Assumptions"]
ROWS = [
    ["T-01", "ACC", "Stolen admin login", "Someone uses an admin account", "Applicable", 0, 0.1, 1,
     10_000, 500_000, 5_000_000, 2, "Invented"],
    ["T-02", "OPS", "Small outage", "A service is down for an hour", "Applicable", 2, 6, 12, 1_000, 5_000, 20_000,
     3, ""],
    ["T-03", "OPS", "Fixed loss", "", "Applicable", 1, 1, 1, 50_000, 50_000, 50_000, 4, ""],
    ["T-04", "ACC", "Not for us", "", "Not applicable", 1, 2, 3, 1, 2, 3, 1, ""],
    ["T-05", "OPS", "Never happens", "", "Applicable", 0, 0, 0, 0, 0, 0, 1, ""],
    [None, None, None, None, None, None, None, None, None, None, None, None, None],
]


def workbook(rows=ROWS, header=HEADER, before=None, sheets=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Input"
    for r in before or [["Assessment sheet"], [], ["Yellow cells only"]]:
        ws.append(r)
    ws.append(header)
    for r in rows:
        ws.append(r)
    for title, content in (sheets or {}).items():
        extra = wb.create_sheet(title)
        for r in content:
            extra.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_reads_the_sheet_and_leaves_out_what_is_not_a_risk():
    s = assess.read_sheet(workbook())
    assert (s.name, s.header_row) == ("Input", 4)
    assert [r.values["id"] for r in s.rows] == ["T-01", "T-02", "T-03"]
    assert [(x["id"], x["reason"]) for x in s.skipped] == [
        ("T-04", "not applicable"), ("T-05", "no events or no loss (assessed as no risk)")]
    assert s.rows[0].values["confidence"] == 2 and s.rows[0].number == 5


def test_an_example_on_another_sheet_is_not_taken():
    example = [["How to fill in"], HEADER, ROWS[0]]
    s = assess.read_sheet(workbook(sheets={"Example": example}))
    assert s.name == "Input" and len(s.rows) == 3
    assert assess.read_sheet(workbook(sheets={"Example": example}), sheet="Example").rows[0].values["id"] == "T-01"


@pytest.mark.parametrize("row, message", [
    (["X", "A", "x", "", "", 3, 2, 1, 1, 2, 3, 1, ""], "events per year: min <= likely <= max"),
    (["X", "A", "x", "", "", 1, 2, 3, 1, 2, "lots", 1, ""], "is not a number"),
    (["X", "A", "x", "", "", 1, 2, 3, -1, 2, 3, 1, ""], "negative"),
    (["X", "A", "x", "", "", 1, 2, 3, 1, 2, 3, 7, ""], "confidence must be 1-5"),
    (["X", "A", "x", "", "", 1, None, 3, 1, 2, 3, 1, ""], "no value in Occ. likely"),
    ([None, "A", None, "", "", 1, 2, 3, 1, 2, 3, 1, ""], "no ID or name"),
])
def test_bad_rows_are_refused_with_row_and_reason(row, message):
    with pytest.raises(ValidationError, match=message) as e:
        assess.read_sheet(workbook([ROWS[0], row]))
    assert "row 6" in str(e.value)


def test_duplicate_ids_and_numbers_written_as_text():
    with pytest.raises(ValidationError, match="also in row 5"):
        assess.read_sheet(workbook([ROWS[0], ROWS[0]]))
    row = ["T-09", "A", "Danish numbers", "", "", "0,5", "1", "2", "1.000", "2.500,5", "10.000", "", ""]
    v = assess.read_sheet(workbook([row])).rows[0].values
    assert (v["freq_min"], v["impact_likely"], v["impact_max"]) == (0.5, 2500.5, 10_000)


def test_no_usable_sheet_and_named_columns():
    other = ["Ref", "Title", "Hyppighed min", "Hyppighed sandsynlig", "Hyppighed max", "Tab min", "Tab sandsynlig",
             "Tab max"]
    content = workbook([["A", "x", 1, 2, 3, 10, 20, 30]], header=other)
    with pytest.raises(ValidationError, match="No sheet has a header row"):
        assess.read_sheet(content)
    names = {"id": "Ref", "freq_min": "Hyppighed min", "freq_likely": "Hyppighed sandsynlig",
             "freq_max": "Hyppighed max", "impact_min": "Tab min", "impact_likely": "Tab sandsynlig",
             "impact_max": "Tab max"}
    s = assess.read_sheet(content, columns=names)
    assert s.rows[0].values["id"] == "A" and s.rows[0].values["impact_max"] == 30
    with pytest.raises(ValidationError, match="Unknown field"):
        assess.read_sheet(content, columns={"nonsense": "x"})
    with pytest.raises(ValidationError, match="no sheet called"):
        assess.read_sheet(content, sheet="Missing")
    with pytest.raises(ValidationError, match="could not be used"):
        assess.read_sheet(b"not a workbook")


def test_fair_inputs_with_and_without_tef_and_vulnerability():
    s = assess.read_sheet(workbook())
    inputs = assess.fair_inputs(s.rows[0])
    assert inputs["vulnerability"] == {"min": 1, "mode": 1, "max": 1}
    assert inputs["tef"] == {"min": 0, "mode": 0.1, "max": 1}
    header = ["ID", "Name", "TEF min", "TEF likely", "TEF max", "Vulnerability min", "Vulnerability likely",
              "Vulnerability max", "Primary loss min", "Primary loss likely", "Primary loss max",
              "Secondary probability", "Secondary loss min", "Secondary loss likely", "Secondary loss max"]
    row = ["F-1", "Phishing", 10, 20, 40, 0.05, 0.1, 0.2, 1000, 5000, 20000, 0.2, 10_000, 50_000, 200_000]
    v = assess.read_sheet(workbook([row], header=header)).rows[0]
    inputs = assess.fair_inputs(v)
    assert inputs["vulnerability"] == {"min": 0.05, "mode": 0.1, "max": 0.2}
    assert inputs["secondary_probability"] == 0.2 and inputs["secondary_loss"]["max"] == 200_000
    half = list(row[:12]) + [None, None, None]
    with pytest.raises(ValidationError, match="secondary loss needs all"):
        assess.read_sheet(workbook([half], header=header))
    share = list(row)
    share[7] = 2
    with pytest.raises(ValidationError, match="share, from 0 to 1"):
        assess.read_sheet(workbook([share], header=header))


def test_the_analysis(tmp_path):
    out = tmp_path / "a.json"
    # the classic PERT, so the means below are the PERT means (without a shape a FAIR loss has a tail)
    result = assess.assess(workbook(), "risks.xlsx", str(out), n_trials=20_000, seed=3, level=95,
                           shapes=[4, 4, 4, 4, 4])
    assert result["source"]["sheet"] == "Input" and len(result["source"]["sha256"]) == 64
    rows = {r["id"]: r for r in result["risks"]}
    assert set(rows) == {"T-01", "T-02", "T-03"} and len(result["skipped"]) == 2
    # T-03 has fixed figures: one event a year on average, 50,000 each
    assert rows["T-03"]["mean"] == pytest.approx(50_000, rel=0.05)  # 20,000 years: a standard error of 0.7%
    assert rows["T-03"]["frequency"] == {"type": "poisson", "rate": 1.0}
    # T-02: PERT means 6.33 events and 6,833 a year -> about 43,000
    assert rows["T-02"]["frequency"]["type"] == "negbin"
    assert rows["T-02"]["mean"] == pytest.approx(19 / 3 * 41_000 / 6, rel=0.05)
    assert sum(r["tail_share"] for r in result["risks"]) == pytest.approx(1)
    assert result["total"]["tvar95"] == pytest.approx(sum(r["tail_contribution"] for r in result["risks"]))
    # the workspace holds the risks as FAIR assessments, and opens on its own
    svc = RiskService(JsonRepository(str(out)))
    risks = {r.name: r for r in svc.list_risks()}
    assert set(risks) == {"T-01 Stolen admin login", "T-02 Small outage", "T-03 Fixed loss"}
    first = risks["T-01 Stolen admin login"]
    assert first.method == "fair" and first.category == "ACC" and "row 5, confidence 2" in first.description
    assert svc.verify_audit()["ok"]
    again = svc.simulate(20_000, 3)
    assert risk_model.sample_percentile(again.total_losses(), 95) == pytest.approx(result["total"]["p95"])
    svc.repo.close()
    with pytest.raises(ValidationError, match="already exists"):
        assess.assess(workbook(), "risks.xlsx", str(out), n_trials=1_000)
    assert len(assess.assess(workbook(), "r.xlsx", str(out), n_trials=1_000, replace=True)["risks"]) == 3
    for kw in ({"n_trials": 10}, {"level": 99.99}):
        with pytest.raises(ValidationError):
            assess.assess(workbook(), "r.xlsx", str(tmp_path / "b.json"), **kw)


def test_the_command_line(tmp_path, capsys, monkeypatch):
    from riskmesh.presentation.cli import main
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "risks.xlsx"
    rows = [*ROWS[:3], ["T-06", "OPS", "+HYPERLINK(1)", "", "", 1, 1, 1, 10, 10, 10, 1, ""]]
    source.write_bytes(workbook(rows))
    assert main(["assess", str(source), "--trials", "2000"]) == 0
    text = capsys.readouterr().out
    assert "Local FAIR analysis: risks" in text and "4 risks, 0 rows left out" in text
    result = tmp_path / "risks-analysis.xlsx"
    wb = openpyxl.load_workbook(result)
    assert wb.sheetnames == ["Summary", "Risks", "Categories", "Left out"]
    cell = next(c for c in wb["Risks"]["C"] if str(c.value).startswith("+HYPERLINK"))
    assert cell.data_type == "s" and cell.quotePrefix  # stays text, also when edited
    config = tmp_path / "risks-analysis.toml"
    assert json.loads(json.dumps(config.read_text(encoding="utf-8"))).count("risks-analysis.json") == 1
    assert main(["--config", str(config), "tail", "--trials", "2000"]) == 0
    assert "T-01 Stolen admin login" in capsys.readouterr().out
    # nothing is overwritten without --replace, and bad options are refused
    assert main(["assess", str(source), "--trials", "2000"]) == 1
    assert "already exist" in capsys.readouterr().err
    assert main(["assess", str(source), "--trials", "2000", "--replace"]) == 0
    capsys.readouterr()
    assert main(["assess", str(source), "--column", "nofield"]) == 1
    assert main(["assess", str(source), "--out", "x.csv"]) == 1
    assert main(["assess", str(source), "--out", str(tmp_path / "missing" / "x.xlsx")]) == 1
    assert main(["assess", str(tmp_path / "nothing.xlsx")]) == 1
    assert main(["assess", str(source), "--sheet", "Nope", "--out", "y.xlsx"]) == 1
    assert "no sheet called" in capsys.readouterr().err


def test_confidence_sets_the_pert_shape(tmp_path):
    assert assess.parse_shapes(None) is None and assess.parse_shapes("2,3,4,5,6") == [2, 3, 4, 5, 6]
    for bad in ("2,3,4", "2,3,x,5,6", "0.1,3,4,5,6", "2,3,4,5,600"):
        with pytest.raises(ValidationError, match="five numbers"):
            assess.parse_shapes(bad)
    s = assess.read_sheet(workbook())
    assert "pert_shape" not in assess.fair_inputs(s.rows[0])
    assert assess.fair_inputs(s.rows[0], [2, 3, 4, 5, 6])["pert_shape"] == 3  # confidence 2
    no_confidence = s.rows[0].values | {"confidence": None}
    assert "pert_shape" not in assess.fair_inputs(assess.Row(s.rows[0].number, no_confidence), [2, 3, 4, 5, 6])
    # a right-skewed loss with low confidence: a flatter PERT moves the mean towards the max
    # (the classic PERT shape for all: without a shape, a FAIR loss has a lognormal tail)
    classic = assess.assess(workbook(), "r.xlsx", str(tmp_path / "a.json"), n_trials=20_000, seed=1,
                            shapes=[4, 4, 4, 4, 4])
    flat = assess.assess(workbook(), "r.xlsx", str(tmp_path / "b.json"), n_trials=20_000, seed=1,
                         shapes=[2, 3, 4, 5, 6])
    mean = {r["id"]: r["mean"] for r in classic["risks"]}
    mean_flat = {r["id"]: r["mean"] for r in flat["risks"]}
    assert mean_flat["T-01"] > 1.1 * mean["T-01"]  # shape 3 instead of 4: about 1.24 times the mean
    assert mean_flat["T-03"] == pytest.approx(mean["T-03"], rel=0.05)  # fixed figures have no shape
    assert flat["settings"]["pert_shapes_by_confidence"] == [2, 3, 4, 5, 6]
    assert classic["settings"]["pert_shapes_by_confidence"] == [4, 4, 4, 4, 4]
    risk = next(r for r in RiskService(JsonRepository(str(tmp_path / "b.json"))).list_risks()
                if r.name.startswith("T-01"))
    assert risk.method_inputs["pert_shape"] == 3 and risk.impact["lambda"] == 3


def test_fair_pert_shape_needs_version_2():
    from riskmesh.domain import methods
    fair = methods.get("fair")
    base = {"tef": {"min": 1, "mode": 2, "max": 3}, "vulnerability": {"min": 1, "mode": 1, "max": 1},
            "primary_loss": {"min": 10, "mode": 20, "max": 100}}
    assert fair.to_specs(fair.validate(base), 1)["impact"].get("lambda") is None
    assert fair.to_specs(fair.validate(base | {"pert_shape": 2}), 1)["impact"]["lambda"] == 2
    with pytest.raises(ValueError, match="version 2"):
        fair.validate(base | {"pert_shape": 2, "method_version": "1"})
    with pytest.raises(ValueError):
        fair.validate(base | {"pert_shape": 0.1})


def test_the_command_line_with_shapes(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from riskmesh.presentation.cli import main
    source = tmp_path / "risks.xlsx"
    source.write_bytes(workbook())
    assert main(["assess", str(source), "--trials", "2000", "--shapes", "2,3,4,5,6"]) == 0
    assert "PERT shape by confidence 1-5: 2, 3, 4, 5, 6" in capsys.readouterr().out
    summary = openpyxl.load_workbook(tmp_path / "risks-analysis.xlsx")["Summary"]
    assert any(r[0] == "PERT shape by confidence 1-5" and r[1] == "2, 3, 4, 5, 6"
               for r in summary.iter_rows(values_only=True))
    assert main(["assess", str(source), "--shapes", "1,2", "--replace"]) == 1
    assert "five numbers" in capsys.readouterr().err
