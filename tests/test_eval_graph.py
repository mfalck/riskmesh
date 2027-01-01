"""What depends on what: single points of failure, alternatives, loops, and how far a failure reaches."""
import numpy as np
import pytest
from eval_makers import read

from mesh_erm_eval.erm import graph_contagion as gc

HEAD = ["Fra", "Til", "Fra type", "Til type", "En af", "Sandsynlighed"]


def data(links, **more):
    return read({"Links": [HEAD, *([*x, *[None] * (6 - len(x))] for x in links)], **more})


def points(links):
    return {p["target"]: p for p in gc.analyse(data(links))["single_points"]}


def test_a_supplier_alone_and_two_that_can_replace_each_other():
    found = points([["Strøm", "Drift", "leverandør", "enhed"], ["Net A", "Drift", "leverandør", "enhed", "net"],
                    ["Net B", "Drift", "leverandør", "enhed", "net"]])["Drift"]
    assert found["single"] == ["Strøm"] and found["together"] == [["Net A", "Net B"]] and found["fewest"] == 1


def test_a_shared_subcontractor_undoes_the_redundancy():
    found = points([["Net A", "Drift", "leverandør", "enhed", "net"], ["Net B", "Drift", "leverandør", "enhed", "net"],
                    ["Fiber", "Net A", "underleverandør"], ["Fiber", "Net B", "underleverandør"]])["Drift"]
    assert found["single"] == ["Fiber"]


def test_the_sets_are_the_same_as_by_trying_every_one():
    from itertools import combinations
    rng = np.random.default_rng(8)
    for _ in range(20):
        links = {(int(a), int(b)) for a, b in rng.integers(0, 8, (14, 2)) if a < b}
        g = gc.Graph()
        ids = [g.add(f"n{i}") for i in range(8)]
        for a, b in sorted(links):
            g.link(ids[a], ids[b], "x" if (a + b) % 2 else None)
        found = gc.cut_sets(g, 7)
        have = {frozenset(s) for s in [[x] for x in found["single"]] + found["together"]}

        def fails(s, g=g):
            out = set(s)
            while True:
                more = set(out)
                for b in range(8):
                    into = [e for e in g.edges if e.b == b]
                    alone = any(e.a in out for e in into if not e.one_of)
                    group = [e.a in out for e in into if e.one_of]
                    if alone or (group and all(group)):
                        more.add(b)
                if more == out:
                    return 7 in out
                out = more
        want = [set(s) for n in (1, 2, 3) for s in combinations(range(7), n) if fails(s)]
        want = {frozenset(f"n{i}" for i in s) for s in want if not any(t < s for t in want)}
        assert have == want


def test_loops_end():
    found = points([["A", "B"], ["B", "A"], ["B", "Drift", None, "enhed"]])["Drift"]
    assert found["single"] == ["A", "B"]


def test_the_cascade_follows_the_chances_stated():
    g = gc.build(data([["A", "B", None, None, None, 0.5], ["B", "C", None, None, None, "50%"]]))
    out = gc.cascade(g, [g.at["a"]], seed=1, trials=40_000)
    assert out["chances"]["B"] == pytest.approx(0.5, abs=.01) and out["chances"]["C"] == pytest.approx(0.25, abs=.01)
    assert out["touched"]["none"] == pytest.approx(0.5, abs=.01) and out == gc.cascade(g, [g.at["a"]], seed=1, trials=40_000)


def test_without_a_chance_there_is_only_how_far_it_can_reach():
    g = gc.build(data([["A", "B", None, None, None, 0.5], ["B", "C"], ["X", "Y"]]))
    out = gc.cascade(g, [g.at["a"]], seed=1)
    assert out["chances"] is None and out["links_without_a_chance"] == ["B -> C"]
    assert [x["name"] for x in out["furthest"]] == ["B", "C"]


def test_findings_expiry_and_broken_service_levels_start_it():
    d = data([["Klippe Backup", "Fjordby Drift", "underleverandør", "leverandør"], ["Fjordby Drift", "Kundedrift", "leverandør", "enhed"]],
             Fund=[["ID", "Vedrører", "Type", "Status"], ["F-1", "Klippe Backup", "SLA-brud", "åben"], ["F-2", "Kundedrift", "fund", "lukket"],
                   ["F-3", "Ukendt", "fund", "åben"]],
             Erklæringer=[["Leverandør", "Titel", "Udløber", "Ikke omfattet"], ["Fjordby Drift", "ISAE 3402", "2026-01-31", "Backup"]])
    out = gc.analyse(d)
    assert {t["name"]: t["why"] for t in out["triggers"]} == {
        "Klippe Backup": ["service level broken: F-1"], "Fjordby Drift": ["ISAE 3402 ran out 2026-01-31"], "Ukendt": ["open finding (medium): F-3"]}
    assert [x["name"] for x in out["cascade"]["furthest"]] == ["Kundedrift"]
    assert "linked to nothing" in out["notes"][0]
    assert [(c["name"], c["touches"]) for c in out["criticality"][:2]] == [("Fjordby Drift", ["Kundedrift"]), ("Klippe Backup", ["Kundedrift"])]
    assert not any(k["kind"] in gc.DERIVED for k in out["criticality"])
    g = gc.build(d)
    assert any("Left out of" in g.names[i] for i in g.behind("Kundedrift"))


def test_an_empty_graph():
    out = gc.analyse(read({"Tom": []}))
    assert out["items"] == 0 and out["cascade"] is None
