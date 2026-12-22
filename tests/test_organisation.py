"""An organisation that changes: numbers, history, splits and mergers, looking back, and the matrix."""

import copy
from datetime import date, timedelta

import pytest

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain import organisation as org
from riskmesh.domain.errors import ConflictError, NotFoundError, ValidationError
from riskmesh.domain.models import BusinessUnit, NumberSeries, OrgEvent
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import JsonRepository, MemoryRepository

TODAY = date.today().isoformat()
NOBODY = {"risk_owner_id": None, "delegate_ids": []}


def d(days_ago: int) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat()


def names(nodes):
    return {n["name"]: names(n["children"]) for n in nodes}


def add_risk(svc, unit, name, value=100_000):
    return svc.create_risk(unit.id, name, frequency={"type": "poisson", "rate": 1.0},
                           impact={"dist": "fixed", "value": value})


@pytest.fixture
def company(svc):
    """Company > Sales and IT (> Support), as it was 100 days ago."""
    top = svc.create_business_unit("Company", organization_type="COMPANY", effective_date=d(100))
    sales = svc.create_business_unit("Sales", parent_id=top.id, effective_date=d(100))
    it = svc.create_business_unit("IT", parent_id=top.id, code="HR-77", effective_date=d(100))
    support = svc.create_business_unit("Support", parent_id=it.id, effective_date=d(100))
    return {"top": top, "sales": sales, "it": it, "support": support}


# -- numbers ---------------------------------------------------------------------------------

def test_numbers_are_permanent_and_never_reused(svc, company):
    assert [company[k].number for k in ("top", "sales", "it", "support")] == \
        ["BU-0001", "BU-0002", "BU-0003", "BU-0004"]
    it = company["it"]
    svc.update_business_unit(it.id, name="Technology", parent_id=company["sales"].id)
    assert svc.get_business_unit(it.id).number == "BU-0003" and svc.get_business_unit(it.id).code == "HR-77"
    for bad in ({"number": "BU-0099"}, {"number": None}, {"closed_on": TODAY}):
        with pytest.raises(ValidationError):
            svc.update_business_unit(it.id, **bad)
    with pytest.raises(ValidationError):
        svc.create_business_unit("X", number="BU-0050")
    svc.delete_business_unit(company["support"].id)
    assert svc.create_business_unit("New").number == "BU-0005"  # the deleted unit's number is not given again
    assert svc.unit_history("BU-0004")["deleted"] is True
    assert svc.verify_audit()["ok"]


def test_numbers_are_not_reused_after_replacing_everything(svc, company):
    data = svc.export_data()
    svc.delete_business_unit(svc.create_business_unit("Later").id)  # BU-0005, not in the file
    svc.import_data(data)
    assert svc.create_business_unit("After").number == "BU-0006"


def test_number_formats():
    assert org.format_number(12) == "BU-0012" and org.format_number(123456) == "BU-123456"
    assert [org.parse_number(x) for x in ("12", "bu-12", "BU-0012", "BU12", "0", "IT")] == ["BU-0012"] * 4 + [None] * 2
    for bad in ("12", "BU-12", "BU-00012", "BU-0000", ""):
        with pytest.raises(ValueError):
            org.number_value(bad)


# -- history --------------------------------------------------------------------------------------

def test_renames_and_moves_can_be_traced_and_looked_up_by_date(svc, company):
    it, sales = company["it"], company["sales"]
    svc.update_business_unit(it.id, effective_date=d(60), name="Technology")
    svc.update_business_unit(it.id, effective_date=d(30), parent_id=sales.id)
    svc.update_business_unit(it.id, description="Not part of the history")
    h = svc.unit_history("BU-0003")
    assert [e["event_type"] for e in h["events"]] == ["MOVED", "RENAMED", "CREATED"]
    assert h["names"] == ["IT", "Technology"]
    assert h["events"][0]["units"][0]["changes"]["parent_id"] == [company["top"].id, sales.id]
    assert svc.find_unit("it") == svc.find_unit("Technology") == svc.find_unit("3") == it.id  # a former name too
    assert names(svc.organisation_as_of(d(70))["tree"]) == {"Company": {"IT": {"Support": {}}, "Sales": {}}}
    assert names(svc.organisation_as_of(d(60))["tree"]) == {"Company": {"Sales": {}, "Technology": {"Support": {}}}}
    assert names(svc.organisation_as_of(TODAY)["tree"]) == {"Company": {"Sales": {"Technology": {"Support": {}}}}}
    assert svc.organisation_as_of(d(101))["tree"] == [] and svc.organisation_as_of(d(101))["complete"]
    with pytest.raises(NotFoundError):
        svc.find_unit("Never existed")
    with pytest.raises(ValidationError, match="future"):
        svc.organisation_as_of(d(-1))


def test_impossible_dates_are_refused_and_nothing_is_saved(svc, company):
    it = company["it"]
    svc.update_business_unit(it.id, effective_date=d(50), name="Technology")
    before, log = svc.export_data(), len(svc.list_audit())
    with pytest.raises(ValidationError, match="future"):
        svc.update_business_unit(it.id, effective_date=d(-1), name="Tomorrow")
    with pytest.raises(ValidationError, match="latest change"):
        svc.update_business_unit(it.id, effective_date=d(51), name="Too early")
    with pytest.raises(ValidationError, match="did not exist"):
        svc.create_business_unit("Older than its parent", parent_id=it.id, effective_date=d(200))
    with pytest.raises(ValidationError):
        svc.update_business_unit(it.id, effective_date="yesterday", name="X")
    assert svc.export_data() == before and len(svc.list_audit()) == log


def test_a_backdated_move_cannot_make_a_loop_in_the_past(svc, company):
    """Fine today, but on the date it is said to take effect both units would be below each other."""
    a = svc.create_business_unit("A", parent_id=company["top"].id, effective_date=d(90))
    b = svc.create_business_unit("B", parent_id=a.id, effective_date=d(90))
    svc.update_business_unit(b.id, effective_date=d(20), parent_id=company["top"].id)
    with pytest.raises(ValidationError, match="below itself"):
        svc.update_business_unit(a.id, effective_date=d(40), parent_id=b.id)
    svc.update_business_unit(a.id, effective_date=d(20), parent_id=b.id)


# -- closing --------------------------------------------------------------------------------------------

def test_closing_keeps_the_unit_and_needs_it_to_be_empty(svc, company):
    support, it = company["support"], company["it"]
    risk = add_risk(svc, support, "Wrong answer")
    with pytest.raises(ConflictError, match="Wrong answer"):
        svc.close_business_unit(support.id)
    with pytest.raises(ConflictError, match="Support"):
        svc.close_business_unit(it.id)  # a unit below it
    svc.update_risk(risk.id, business_unit_id=it.id)
    svc.close_business_unit(support.id, effective_date=d(10), note="Moved to IT")
    assert svc.get_business_unit(support.id).closed_on == d(10)
    assert "Support" not in {u.name for u in svc.list_business_units()}
    assert "Support" in {u.name for u in svc.list_business_units(include_closed=True)}
    assert "Support" in str(svc.organisation_as_of(d(11))["tree"])
    assert "Support" not in str(svc.organisation_as_of(d(10))["tree"])
    assert "Support" not in {u["name"] for u in svc.simulation_report()["business_units"]}
    for refused in (lambda: add_risk(svc, support, "New risk"),
                    lambda: svc.update_risk(risk.id, business_unit_id=support.id),
                    lambda: svc.create_business_unit("Below", parent_id=support.id)):
        with pytest.raises(ValidationError, match="closed"):
            refused()
    with pytest.raises(ConflictError, match="reopen"):
        svc.update_business_unit(support.id, name="Help desk")
    assert svc.create_business_unit("Support").number == "BU-0005"  # the name is free, the number is not
    with pytest.raises(ConflictError, match="already exists"):
        svc.reopen_business_unit(support.id)
    assert svc.verify_audit()["ok"]


def test_reopening(svc, company):
    svc.close_business_unit(company["support"].id, effective_date=d(20))
    svc.reopen_business_unit(company["support"].id, effective_date=d(5))
    assert [e["event_type"] for e in svc.unit_history("4")["events"]] == ["REOPENED", "CLOSED", "CREATED"]
    assert "Support" not in str(svc.organisation_as_of(d(6))["tree"])
    assert "Support" in str(svc.organisation_as_of(d(5))["tree"])


# -- splits and mergers -------------------------------------------------------------------------------------

def test_a_split_asks_where_everything_goes(svc, company):
    it, top, support = company["it"], company["top"], company["support"]
    owner = svc.create_person("Olga")
    r1, r2 = add_risk(svc, it, "Outage"), add_risk(svc, it, "Breach")
    asset = svc.create_asset(it.id, "Server", "physical")
    control = svc.create_control(it.id, "Backup", risk_ids=[r1.id])
    plan = svc.plan_reorganisation([it.id])
    assert {x["name"] for x in plan["items"]} == {"Outage", "Breach", "Server", "Backup", "Support"}
    parts = [{"key": "ops", "name": "Operations", "parent_id": top.id, "risk_owner_id": owner.id, "delegate_ids": []},
             {"key": "sec", "name": "Security", "parent_id": top.id, **NOBODY}]
    where = {r1.id: "ops", r2.id: "sec", asset.id: "ops", control.id: "ops"}
    before, log = svc.export_data(), len(svc.list_audit())
    series = svc.repo.get(NumberSeries, "business_unit").last_number
    with pytest.raises(ValidationError, match="Support"):  # the unit below it was forgotten
        svc.reorganise([it.id], parts, where)
    with pytest.raises(ValidationError, match="not one of the successors"):
        svc.reorganise([it.id], parts, {**where, support.id: "other"})
    with pytest.raises(ValidationError, match="owns the risk"):
        svc.reorganise([it.id], [parts[0], {"key": "sec", "name": "Security", "parent_id": top.id}], where, "ops")
    with pytest.raises(ValidationError, match="do not belong"):
        svc.reorganise([it.id], parts, {**where, support.id: "ops", "gone": "ops"})
    with pytest.raises(ConflictError, match="already exists"):  # fails after writing has begun
        svc.reorganise([it.id], [parts[0], {**parts[1], "name": "Sales"}], where, "ops")
    assert svc.export_data() == before and len(svc.list_audit()) == log  # all or nothing
    assert svc.repo.get(NumberSeries, "business_unit").last_number == series

    result = svc.reorganise([it.id], parts, {**where, support.id: "ops"}, effective_date=d(30), note="Focus")
    ops, sec = (svc.get_business_unit(i) for i in result["created"])
    assert (ops.number, sec.number, ops.risk_owner_id) == ("BU-0005", "BU-0006", owner.id)
    assert svc.get_business_unit(it.id).closed_on == d(30)
    assert svc.get_risk(r1.id).business_unit_id == ops.id and svc.get_risk(r2.id).business_unit_id == sec.id
    assert svc.get_business_unit(support.id).parent_id == ops.id and svc.unit_contents(it.id) == []
    assert [u["name"] for u in svc.unit_history("BU-0003")["became"]] == ["Operations", "Security"]
    assert [u["name"] for u in svc.unit_history("Security")["came_from"]] == ["IT"]
    assert svc.current_unit_id(it.id) is None  # split: which of them cannot be decided
    assert names(svc.organisation_as_of(d(31))["tree"]) == {"Company": {"IT": {"Support": {}}, "Sales": {}}}
    assert names(svc.organisation_as_of(d(30))["tree"]) == \
        {"Company": {"Operations": {"Support": {}}, "Sales": {}, "Security": {}}}
    assert len(svc.organisation_history()) == 5  # one event for the whole split
    moved = next(e for e in svc.list_audit() if e.entity_id == r1.id and e.action == "UPDATE")
    assert "split" in moved.reason and "BU-0003" in moved.reason
    assert svc.verify_audit()["ok"]


def test_a_merger_into_a_unit_that_continues(svc, company):
    it, sales = company["it"], company["sales"]
    risk, own = add_risk(svc, sales, "Lost deal"), add_risk(svc, it, "Outage")
    result = svc.reorganise([sales.id], [{"id": it.id, **NOBODY}], default=it.id, effective_date=d(10))
    assert result["event"]["event_type"] == "MERGED" and result["closed"] == [sales.id]
    assert [m["name"] for m in result["moved"]] == ["Lost deal"]
    assert svc.get_risk(risk.id).business_unit_id == svc.get_risk(own.id).business_unit_id == it.id
    assert svc.get_business_unit(it.id).number == "BU-0003"
    assert svc.current_unit_id(sales.id) == it.id
    assert [u["name"] for u in svc.unit_history("IT")["came_from"]] == ["Sales"]
    with pytest.raises(ValidationError, match="not a split or a merger"):
        svc.reorganise([it.id], [{"key": "x", "name": "X", "parent_id": None, **NOBODY}], default="x")


def test_a_split_where_the_unit_continues_leaves_the_rest_alone(svc, company):
    it = company["it"]
    stays, goes = add_risk(svc, it, "Stays"), add_risk(svc, it, "Goes")
    r = svc.reorganise([it.id], [{"id": it.id, **NOBODY},
                                 {"key": "n", "name": "Cloud", "parent_id": it.id, **NOBODY}], {goes.id: "n"})
    assert r["closed"] == [] and r["event"]["event_type"] == "SPLIT"
    assert svc.get_risk(stays.id).business_unit_id == it.id
    assert svc.get_risk(goes.id).business_unit_id == r["created"][0]
    assert svc.current_unit_id(it.id) == it.id  # it still exists


def test_merging_a_unit_with_the_one_above_it(svc, company):
    """The unit that continues was below the one that closes, so its new parent must be chosen."""
    it, support, top = company["it"], company["support"], company["top"]
    risk = add_risk(svc, it, "Outage")
    with pytest.raises(ValidationError, match="new parent"):
        svc.reorganise([it.id, support.id], [{"id": support.id, **NOBODY}], default=support.id)
    with pytest.raises(ValidationError, match="closes"):
        svc.reorganise([it.id, support.id], [{"id": support.id, "parent_id": it.id, **NOBODY}], default=support.id)
    svc.reorganise([it.id, support.id], [{"id": support.id, "parent_id": top.id, **NOBODY}], default=support.id)
    assert names(svc.organisation_tree()) == {"Company": {"Sales": {}, "Support": {}}}
    assert svc.get_risk(risk.id).business_unit_id == support.id and svc.verify_audit()["ok"]


def test_a_unit_below_cannot_become_the_parent_of_its_own_successor(svc, company):
    it, support = company["it"], company["support"]
    before = svc.export_data()
    with pytest.raises(ValidationError, match="below itself"):
        svc.reorganise([it.id], [{"key": "a", "name": "A", "parent_id": support.id, **NOBODY},
                                 {"key": "b", "name": "B", "parent_id": company["top"].id, **NOBODY}], default="a")
    assert svc.export_data() == before


def event(day, seq, preds, succs):
    return OrgEvent(event_type="REORGANISED", effective_date=day, seq=seq, predecessor_ids=preds,
                    successor_ids=succs, states={u: {"name": u} for u in (*preds, *succs)})


def test_lineage_follows_time():
    """B takes over A, after D was split off from B: D did not come from A, but E, split off later, did."""
    events = [event("2026-01-01", 1, ["B"], ["B", "D"]), event("2026-02-01", 2, ["A", "B"], ["B"]),
              event("2026-03-01", 3, ["B"], ["B", "E"])]
    assert org.lineage(events, "D", forwards=False) == ["B"]
    assert org.lineage(events, "E", forwards=False) == ["B", "A"]
    assert org.lineage(events, "A", forwards=True) == ["B", "E"]


# -- import, Excel, upgrade -------------------------------------------------------------------------------------

def test_history_follows_the_data_and_cannot_be_rewritten(svc, company):
    svc.update_business_unit(company["it"].id, effective_date=d(40), name="Technology")
    data = svc.export_data()
    n = len(data["org_events"])
    svc.import_data(copy.deepcopy(data))
    assert len(svc.organisation_history()) == n  # nothing changed, nothing recorded
    other = RiskService(MemoryRepository())
    other.import_data(copy.deepcopy(data))
    assert other.unit_history("BU-0003")["names"] == ["IT", "Technology"]
    assert other.create_business_unit("Next").number == "BU-0005"

    forged = copy.deepcopy(data)
    forged["org_events"][0]["effective_date"] = d(99)
    for replace in (True, False):
        with pytest.raises(ConflictError, match="recorded history"):
            svc.import_data(copy.deepcopy(forged), replace=replace)
    swapped = copy.deepcopy(data)
    a, b = swapped["business_units"][:2]
    a["number"], b["number"] = b["number"], a["number"]
    with pytest.raises(ConflictError, match="permanent number"):
        svc.import_data(swapped)


def test_importing_older_files_gives_numbers_and_records_the_changes(svc, company):
    data = svc.export_data()
    del data["org_events"]
    for u in data["business_units"]:
        for f in ("number", "closed_on", "dimension_node_ids"):
            u.pop(f)
        if u["name"] == "IT":
            u["name"] = "Technology"
    data["business_units"] = [u for u in data["business_units"] if u["name"] != "Support"]
    svc.import_data(data)
    assert svc.find_unit("BU-0003") == svc.find_unit("Technology")
    assert svc.organisation_history()[0]["effective_date"] == TODAY
    assert {e["event_type"] for e in svc.organisation_history()[:2]} == {"RENAMED", "DELETED"}
    fresh = RiskService(MemoryRepository())
    for u in data["business_units"]:
        u["number"] = None
    fresh.import_data(data)
    assert sorted(str(u.number) for u in fresh.list_business_units()) == ["BU-0001", "BU-0002", "BU-0003"]


def test_import_cannot_put_anything_in_a_closed_unit(svc, company):
    risk = add_risk(svc, company["it"], "Outage")
    svc.close_business_unit(company["support"].id)
    with pytest.raises(ValidationError, match="closed"):
        svc.import_data({"risks": [{**risk.to_dict(), "business_unit_id": company["support"].id}]}, replace=False)
    unit = svc.get_business_unit(company["it"].id).to_dict()
    with pytest.raises(ValidationError, match="closed"):  # closing a unit that still has a risk
        svc.import_data({"business_units": [{**unit, "closed_on": TODAY}]}, replace=False)


def test_a_file_without_the_new_fields_does_not_reopen_or_unassign_units(svc, company):
    node = svc.create_org_node(svc.create_org_dimension("Geography").id, "Denmark")
    svc.update_business_unit(company["it"].id, dimension_node_ids=[node.id])
    svc.close_business_unit(company["support"].id)
    n = len(svc.organisation_history())
    rows = []
    for u in svc.list_business_units(include_closed=True):
        rows.append({f: v for f, v in u.to_dict().items()
                     if f not in ("number", "closed_on", "dimension_node_ids")})
    svc.import_data({"business_units": rows}, replace=False)
    assert svc.get_business_unit(company["support"].id).closed_on == TODAY
    assert svc.get_business_unit(company["it"].id).dimension_node_ids == [node.id]
    assert len(svc.organisation_history()) == n
    svc.import_data({"business_units": [{"name": "Added by hand"}]}, replace=False)  # without an id
    assert svc.find_unit("Added by hand")


def old_data(path):
    """A JSON file as written before numbers and history existed."""
    svc = RiskService(JsonRepository(path))
    with svc.repo.transaction():
        for name in ("First", "Second"):
            svc._create(BusinessUnit, name=name)
    return svc


def test_older_data_is_registered_once_when_it_is_opened(tmp_path):
    path = str(tmp_path / "old.json")
    old_data(path).repo.close()
    settings = Settings(backend="json", json_path=path)
    with make_service(settings).repo:
        pass
    svc = make_service(settings)
    with svc.repo:
        assert sorted(str(u.number) for u in svc.list_business_units()) == ["BU-0001", "BU-0002"]
        assert [e["event_type"] for e in svc.organisation_history()] == ["REGISTERED"]
        assert svc.organisation_as_of(TODAY)["complete"]
        before = svc.organisation_as_of(d(1))  # not known, which is not the same as empty
        assert before["complete"] is False and before["known_since"] == TODAY
        assert svc.verify_audit()["ok"]


def test_the_upgrade_does_not_hide_tampering(tmp_path):
    path = str(tmp_path / "old.json")
    old = old_data(path)
    unit = next(u for u in old.repo.list(BusinessUnit) if u.name == "Second")
    unit.name = "Changed outside RiskMesh"
    with old.repo.transaction():
        old.repo.save(unit)
    old.repo.close()
    svc = make_service(Settings(backend="json", json_path=path))
    with svc.repo:
        assert {u.name: u.number for u in svc.list_business_units()} == \
            {"First": "BU-0001", "Changed outside RiskMesh": None}
        assert svc.verify_audit()["ok"] is False
        svc.create_business_unit("Below", parent_id=unit.id)  # still usable
        assert svc.verify_audit()["ok"] is False


def test_period_facts_have_the_fields_their_hash_was_made_from():
    """
    The frozen figures are hashed field by field, so the period facts must not get new fields; except
    `superseded` (which closing of a reopened period they belong to) and the four figures after insurance, which
    the hash leaves out where there are none.
    """
    from riskmesh.domain.models import PeriodFact
    assert "number" not in PeriodFact.field_names() and len(PeriodFact.field_names()) == 34
    # test_closing_service checks that the hash of earlier periods is the same


# -- trends ---------------------------------------------------------------------------------------------------------

def test_trend_as_reported_or_on_todays_organisation(svc, company):
    it, sales, top = company["it"], company["sales"], company["top"]
    r1, r2 = add_risk(svc, it, "Outage", 100_000), add_risk(svc, it, "Breach", 300_000)
    gone = add_risk(svc, it, "Deleted later", 50_000)
    add_risk(svc, sales, "Lost deal", 10_000)
    last_month = (date.today().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    period = svc.close_period(last_month)
    r = svc.reorganise([it.id], [{"key": "a", "name": "Operations", "parent_id": top.id, **NOBODY},
                                 {"key": "b", "name": "Security", "parent_id": top.id, **NOBODY}],
                       {r2.id: "b"}, default="a")
    ops, sec = r["created"]
    svc.delete_risk(gone.id)

    def value(unit, **kw):
        rows = svc.trend("eal_residual", "unit", unit, **kw)
        return [round(x["value"]) for x in rows]

    assert value(it.id) == [450_000] and value(ops) == []  # as it was reported
    assert value(ops, structure="current") == [100_000] and value(sec, structure="current") == [300_000]
    assert value(top.id, structure="current") == [410_000]
    row = svc.trend("eal_residual", "unit", top.id, structure="current")[0]
    assert round(row["unallocated"]) == 50_000  # its unit was split, so it is not guessed
    assert svc.get_risk(r1.id).business_unit_id == ops
    for bad in ({"metric": "p90", "level": "unit", "entity_id": ops}, {"level": "total"},
                {"level": "unit", "entity_id": it.id}):
        with pytest.raises(ValidationError):
            svc.trend(**bad, structure="current")
    assert svc.get_period(period.key).status == "closed" and svc.verify_audit()["ok"]


# -- matrix -------------------------------------------------------------------------------------------------------------

def test_a_risk_counts_once_in_every_total(svc, company):
    it, sales, support = company["it"], company["sales"], company["support"]
    add_risk(svc, it, "Outage", 100_000)
    add_risk(svc, support, "Wrong answer", 20_000)
    add_risk(svc, sales, "Lost deal", 5_000)
    geo = svc.create_org_dimension("Geography")
    nordic = svc.create_org_node(geo.id, "Nordics")
    dk = svc.create_org_node(geo.id, "Denmark", parent_id=nordic.id)
    se = svc.create_org_node(geo.id, "Sweden", parent_id=nordic.id)
    product = svc.create_org_dimension("Product")
    cloud = svc.create_org_node(product.id, "Cloud")
    svc.update_business_unit(it.id, dimension_node_ids=[dk.id, se.id, cloud.id])

    o = svc.dimension_overview(geo.id)
    row = {n["name"]: n for n in o["nodes"]}
    assert row["Denmark"]["own"]["mean"] == pytest.approx(120_000, rel=1e-3)  # with Support, which inherits
    assert row["Sweden"]["own"]["mean"] == pytest.approx(120_000, rel=1e-3)
    assert row["Nordics"]["own"]["risk_count"] == 0
    assert row["Nordics"]["rolled_up"]["mean"] == pytest.approx(120_000, rel=1e-3)  # not 240,000
    assert row["Nordics"]["rolled_up"]["risk_count"] == 2 and o["shared_risks"] == 2
    assert o["total"]["mean"] == pytest.approx(125_000, rel=1e-3)
    assert o["unassigned"]["mean"] == pytest.approx(5_000, rel=1e-3)
    assert {u["name"]: u["inherited"] for u in row["Denmark"]["units"]} == {"IT": False, "Support": True}
    assert {u["name"] for u in o["unassigned_units"]} == {"Company", "Sales"}

    svc.update_business_unit(support.id, dimension_node_ids=[se.id])  # its own membership wins ...
    row = {n["name"]: n for n in svc.dimension_overview(geo.id)["nodes"]}
    assert row["Denmark"]["own"]["mean"] == pytest.approx(100_000, rel=1e-3)
    row = {n["name"]: n for n in svc.dimension_overview(product.id)["nodes"]}
    assert row["Cloud"]["own"]["risk_count"] == 2  # ... in that dimension only

    with pytest.raises(ConflictError, match="below it"):
        svc.delete_org_node(nordic.id)
    with pytest.raises(ConflictError, match="values"):
        svc.delete_org_dimension(geo.id)
    svc.delete_org_node(se.id)
    assert svc.get_business_unit(support.id).dimension_node_ids == []
    assert svc.unit_history(support.id)["events"][0]["note"] == "'Sweden' was deleted"
    assert svc.verify_audit()["ok"]


def test_a_split_or_merger_does_not_quietly_leave_the_matrix(svc, company):
    it, sales, top = company["it"], company["sales"], company["top"]
    risk = add_risk(svc, it, "Outage", 100_000)
    dim = svc.create_org_dimension("Product")
    cloud = svc.create_org_node(dim.id, "Cloud")
    svc.update_business_unit(it.id, dimension_node_ids=[cloud.id])
    assert svc.plan_reorganisation([it.id])["units"][0]["dimension_node_ids"] == [cloud.id]

    def cloud_risks():
        return svc.dimension_overview(dim.id)["nodes"][0]["own"]["risk_count"]

    parts = [{"key": k, "name": k.upper(), "parent_id": top.id, **NOBODY} for k in "ab"]
    with pytest.raises(ValidationError, match="matrix"):
        svc.reorganise([it.id], parts, default="a")
    with pytest.raises(ValidationError, match="matrix"):  # merged into a unit that is not in it
        svc.reorganise([it.id], [{"id": sales.id, **NOBODY}], default=sales.id)
    assert cloud_risks() == 1
    r = svc.reorganise([it.id], [{**parts[0], "dimension_node_ids": [cloud.id]},
                                 {**parts[1], "dimension_node_ids": []}], default="a")
    assert cloud_risks() == 1 and svc.get_risk(risk.id).business_unit_id == r["created"][0]
    svc.reorganise([r["created"][0]], [{"id": sales.id, **NOBODY, "dimension_node_ids": [cloud.id]}],
                   default=sales.id)
    assert cloud_risks() == 1 and svc.verify_audit()["ok"]


def test_dimension_values_are_checked(svc):
    geo, product = svc.create_org_dimension("Geography"), svc.create_org_dimension("Product")
    a = svc.create_org_node(geo.id, "A")
    b = svc.create_org_node(geo.id, "B", parent_id=a.id)
    other = svc.create_org_node(product.id, "A")  # the same name is fine in another dimension
    for bad in (lambda: svc.update_org_node(a.id, parent_id=b.id),
                lambda: svc.update_org_node(a.id, parent_id=other.id),
                lambda: svc.update_org_node(a.id, dimension_id=product.id)):
        with pytest.raises(ValidationError):
            bad()
    with pytest.raises(ConflictError):
        svc.create_org_node(geo.id, "b")
    with pytest.raises(ConflictError):
        svc.create_org_dimension("geography")
    with pytest.raises(NotFoundError):
        svc.create_business_unit("X", dimension_node_ids=["nope"])


# -- together with the rest -------------------------------------------------------------------------------------------------

def test_splitting_a_unit_of_the_demo_keeps_every_figure(svc):
    """The organisation's total does not change because a unit is split."""
    seed_demo(svc)
    before = svc.simulation_report()["total"]
    unit = max(svc.list_business_units(), key=lambda u: len([x for x in svc.unit_contents(u.id) if x["kind"] == "risk"]))
    svc.reorganise([unit.id], [{"key": k, "name": f"{unit.name} {k}", "parent_id": unit.parent_id, **NOBODY,
                                "dimension_node_ids": unit.dimension_node_ids} for k in "ab"], default="a")
    assert svc.unit_contents(unit.id) == []
    after = svc.simulation_report()["total"]
    assert all(after[f] == pytest.approx(before[f]) for f in ("mean", "p50", "p80", "p99"))
    svc.rebuild_vulnerabilities()
    assert svc.verify_audit()["ok"]


def test_api_and_cli(tmp_path, capsys):
    import json

    from fastapi.testclient import TestClient

    from riskmesh.presentation.api import create_app
    from riskmesh.presentation.cli import main

    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    c = TestClient(create_app(svc, Settings(backend="json")))
    top = c.post("/api/business-units", json={"name": "Company", "effective_date": d(30)}).json()
    it = c.post("/api/business-units", json={"name": "IT", "parent_id": top["id"], "effective_date": d(30)}).json()
    assert (top["number"], it["number"]) == ("BU-0001", "BU-0002")
    assert c.patch(f"/api/business-units/{it['id']}", json={"number": "BU-0009"}).status_code == 422
    r = c.patch(f"/api/business-units/{it['id']}", json={"name": "Technology", "effective_date": d(20)})
    assert r.json()["name"] == "Technology"
    risk = add_risk(svc, svc.get_business_unit(it["id"]), "Outage")
    assert names(c.get(f"/api/organisation?date={d(25)}").json()["tree"]) == {"Company": {"IT": {}}}
    assert c.get("/api/organisation/history/IT").json()["id"] == it["id"]
    assert c.post(f"/api/business-units/{it['id']}/close", json={}).status_code == 409
    plan = c.get("/api/organisation/plan", params={"unit_id": [it["id"]]}).json()
    assert [x["id"] for x in plan["items"]] == [risk.id]
    successors = [{"key": k, "name": n, "parent_id": top["id"]} for k, n in (("a", "Operations"), ("b", "Security"))]
    body = {"predecessor_ids": [it["id"]], "successors": successors, "default": "a"}
    r = c.post("/api/organisation/reorganise", json=body)
    assert r.status_code == 422 and "owns the risk" in r.json()["detail"]  # not given is not the same as nobody
    for x in successors:
        x.update(NOBODY)
    r = c.post("/api/organisation/reorganise", json={**body, "effective_date": d(10)})
    assert r.status_code == 200 and r.json()["event"]["event_type"] == "SPLIT"
    geo = c.post("/api/org-dimensions", json={"name": "Geography"}).json()
    dk = c.post("/api/org-nodes", json={"dimension_id": geo["id"], "name": "Denmark"}).json()
    ops = r.json()["created"][0]
    c.patch(f"/api/business-units/{ops}", json={"dimension_node_ids": [dk["id"]]})
    assert c.get(f"/api/org-dimensions/{geo['id']}/overview").json()["nodes"][0]["own"]["risk_count"] == 1
    assert len(c.get("/api/business-units").json()) == 3
    assert len(c.get("/api/business-units?include_closed=true").json()) == 4
    svc.repo.close()

    def run(*args):
        code = main(["--config", str(cfg), *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    assert "Technology" in run("org", "show", d(15))[1] and "Operations" in run("org", "show", d(10))[1]
    code, out = run("org", "history", "BU-0002")
    assert code == 0 and "closed" in out and "Became: BU-0003 Operations, BU-0004 Security" in out
    assert "IT -> Technology" in out
    assert "Denmark" in run("org", "matrix")[1]
    plan_file = tmp_path / "plan.json"
    assert run("org", "plan", "Operations", "4", "--out", str(plan_file))[0] == 0
    filled = json.loads(plan_file.read_text(encoding="utf-8"))
    filled["successors"] = [{"id": ops, **NOBODY, "dimension_node_ids": [dk["id"]]}]
    plan_file.write_text(json.dumps(filled), encoding="utf-8")
    code, out = run("org", "reorganise", str(plan_file))
    assert code == 0 and "merged" in out and "BU-0004 Security" in out
    assert "closed" in run("org", "history", "Security")[1]
    assert run("org", "close", "Operations")[0] == 1  # it still has the risk
