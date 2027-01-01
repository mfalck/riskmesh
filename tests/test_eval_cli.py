"""The whole way, from files to report: the trail, what belongs together, and tenants kept apart."""
import csv
import io
import json

import pytest
from eval_makers import book
from test_eval_ingest import mesh

from mesh_erm_eval import cli, report
from mesh_erm_eval.audit import trail

SHEETS = {
    "Risici": [["ID", "Navn", "Enhed"], ["R1", "Driftsstop", "Kundedrift"], ["R2", "-cmd()|<b>x</b>", "Kundedrift"]],
    "SME": [["Risiko", "Ekspert", "Mål", "Lav", "Sandsynlig", "Høj", "Valuta", "Dato"],
            ["R1", "Ane", "score", None, 2, None, None, "2026-11-01"],
            ["R1", "Ane", "frekvens", .1, .5, 2, None, "2026-11-01"], ["R1", "Ane", "tab", 1e4, 1e5, 1e6, "DKK", "2026-11-01"],
            ["R2", "Bo", "frekvens", .1, .2, 1, None, "2026-11-01"], ["R2", "Bo", "tab", 1e4, 2e5, 1e6, "DKK", "2026-11-01"]],
    "Tab": [["Enhed", "Dato", "Beløb", "Valuta"], ["Kundedrift", "2026-01-01", 1000, "DKK"], ["Kundedrift", "3/4/2026", 1, "DKK"]],
    "Links": [["Fra", "Til", "Fra type"], ["DRI-01", "R1", "kontrol"]],
}


def start(tmp_path, *more, sheets=SHEETS, tenant="fjordby", scope="drift", kind="exercise", name="data.xlsx"):
    (tmp_path / name).write_bytes(book(sheets))
    code = cli.main(["ingest", str(tmp_path / name), "--out", str(tmp_path / "out"), "--tenant", tenant, "--scope", scope,
                     "--kind", kind, "--as-of", "2026-12-31", *more])
    return code, tmp_path / "out" / tenant / scope


def test_from_files_to_report(tmp_path, capsys):
    (tmp_path / "mesh").mkdir()
    mesh(tmp_path / "mesh")
    code, folder = start(tmp_path, "--mesh", str(tmp_path / "mesh"))
    assert code == 0 and "1 in quarantine" in capsys.readouterr().out
    assert cli.main(["evaluate", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "R1: LOW_DESPITE_FINDING" in out and "F-1 on DRI-01" in out and "R1: LOW_DESPITE_CARVE_OUT" in out
    assert cli.main(["simulate", str(folder), "--years", "20000"]) == 0 and "(provisional)" in capsys.readouterr().out
    assert cli.main(["report", str(folder)]) == 0
    text = (folder / "report.md").read_text(encoding="utf-8")
    assert "Invented data" in text and "# ERM evaluation: Kundedrift" in text and "**Provisional:**" in text
    assert "<b>" not in text and r"-cmd()\|&lt;b&gt;" in text
    assert "1 rows with losses are in quarantine" in text
    assert text.index("A person must look at") < text.index("The year's losses")
    full = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert full["simulation"]["input_snapshot_hash"] == full["evaluation"]["input_snapshot_hash"]
    rows = {r["risk"]: r for r in csv.DictReader(io.StringIO((folder / "risks.csv").read_text(encoding="utf-8-sig")))}
    assert rows["R2"]["name"].startswith("'-") and float(rows["R1"]["cvar99"]) > 0
    quarantine, = csv.DictReader(io.StringIO((folder / "quarantine.csv").read_text(encoding="utf-8-sig")))
    assert (quarantine["sheet"], quarantine["row"], quarantine["column"], quarantine["raw_value"]) == ("Tab", "3", "Dato", "3/4/2026")
    steps = [e["step"] for e in trail.read(folder)]
    assert steps[:2] == ["ingest", "evaluate"] and steps[-2:] == ["simulate", "report"] and "flag" in steps


def test_the_same_run_twice(tmp_path):
    _, folder = start(tmp_path)
    found = []
    for _ in range(2):
        assert cli.main(["evaluate", str(folder)]) == cli.main(["simulate", str(folder), "--years", "10000", "--seed", "5"]) == 0
        found.append((folder / "simulation.json").read_bytes())
    assert found[0] == found[1]


def test_changed_data_or_trail_stops_the_next_step(tmp_path, capsys):
    _, folder = start(tmp_path)
    good = (folder / "data.json").read_text(encoding="utf-8")
    (folder / "data.json").write_text(good.replace("Driftsstop", "Andet"), encoding="utf-8")
    assert cli.main(["evaluate", str(folder)]) == 1 and "has been changed" in capsys.readouterr().err
    (folder / "data.json").write_text(good, encoding="utf-8")
    assert cli.main(["evaluate", str(folder)]) == 0
    lines = (folder / "trail.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
    for wrong in (lines[1:], [lines[0].replace("fjordby", "x"), *lines[1:]],
                  [lines[1], lines[0]], [*lines, "{broken\n"]):
        (folder / "trail.jsonl").write_text("".join(wrong), encoding="utf-8")
        assert cli.main(["report", str(folder)]) == 1 and "line" in capsys.readouterr().err


def test_parts_from_other_data_are_not_put_together(tmp_path, capsys):
    _, folder = start(tmp_path)
    assert cli.main(["report", str(folder)]) == 1 and "Run evaluate first" in capsys.readouterr().err
    cli.main(["evaluate", str(folder)])
    cli.main(["simulate", str(folder), "--years", "10000"])
    start(tmp_path, sheets={**SHEETS, "Tab": SHEETS["Tab"][:2]})
    capsys.readouterr()
    assert cli.main(["report", str(folder)]) == 1 and "other data" in capsys.readouterr().err
    cli.main(["evaluate", str(folder), "--method", "huber"])
    assert cli.main(["report", str(folder)]) == 1
    cli.main(["simulate", str(folder), "--years", "10000"])
    assert cli.main(["report", str(folder)]) == 0


def test_tenants_and_kinds_are_kept_apart(tmp_path, capsys):
    assert start(tmp_path)[0] == 0
    for other in ({"tenant": "klippeby"}, {"scope": "andet", "kind": "customer"}, {"kind": "customer"}):
        assert start(tmp_path, name="copy.xlsx", **other)[0] == 1
        assert "Nothing was stored" in (err := capsys.readouterr().err) or "Use another scope" in err
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["fjordby"]
    assert start(tmp_path, scope="andet")[0] == 0          # the same tenant may use it again


def test_wrong_options_are_said_plainly(tmp_path, capsys):
    for more in (["--rate", "XXX=1"], ["--rate", "EUR=-1"], ["--currency", "abc"]):
        assert start(tmp_path, *more)[0] == 1 and capsys.readouterr().err.startswith("error: ")
    assert cli.main(["evaluate", str(tmp_path / "nowhere")]) == 1
    assert cli.main(["ingest", "--out", "x", "--tenant", "a", "--scope", "b", "--kind", "exercise"]) == 1
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize("x, text", [(4_312_345, "4,300,000"), (0, "0"), (None, "-"), (12.3, "12"), (0.123, "0.12"), (96, "96")])
def test_amounts_have_two_digits(x, text):
    assert report.money(x) == text
