"""Heavy work, large requests and large files: limited, and never at the cost of the audit chain."""

import asyncio
import io
import json
import pathlib
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import Workbook

from riskmesh.config import Settings
from riskmesh.domain import kri, risk_model, xlsx
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import Person
from riskmesh.presentation import body_limit
from riskmesh.presentation import heavy as heavy_module
from riskmesh.presentation.api import create_app
from riskmesh.presentation.heavy import HeavyWork
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

FIXED = {"dist": "fixed", "value": 10}
PW = "correct horse battery"


def make(auth="none"):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "R", frequency={"type": "poisson", "rate": 1}, impact=FIXED)
    return svc, create_app(svc, Settings(backend="memory", auth_mode=auth))


# -- threads ------------------------------------------------------------------------------------

def test_writes_in_several_threads_keep_one_audit_chain(svc):
    def work(n):
        for i in range(8):
            with svc.context(reason=None):
                svc.create_person(f"P{n}-{i}")
            svc._chain_head()  # a read in between, as a customer report does
            svc.list_persons()
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(work, range(5)))
    assert len(svc.list_persons()) == 40
    result = svc.verify_audit()
    assert result["ok"], result
    assert [e.seq for e in sorted(svc.list_audit(limit=1000), key=lambda e: e.seq)] == list(range(1, result["entries"] + 1))


def test_one_threads_write_never_joins_anothers_transaction(svc):
    """A shared depth made the second write part of the first one's transaction (or none at all)."""
    inside, go_on = threading.Event(), threading.Event()
    original = type(svc)._validate

    def failing():
        def validate(self, e):
            if getattr(e, "name", "") == "Slow":
                inside.set()
                go_on.wait(10)
                raise ValidationError("rolled back")
            return original(self, e)
        svc._validate = validate.__get__(svc)
        with pytest.raises(ValidationError):
            svc.create_person("Slow")

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(failing)
        assert inside.wait(10)
        assert svc._tx_depth == 0  # this thread is not in a write
        second = pool.submit(svc.create_person, "Quick")
        time.sleep(0.2)
        assert not second.done()  # it waits for the lock
        go_on.set()
        first.result(20)
        second.result(40)
    assert [p.name for p in svc.list_persons()] == ["Quick"]
    assert svc.verify_audit()["ok"]


def test_readers_never_see_what_is_rolled_back():
    repo = MemoryRepository()
    saved, go_on, seen = threading.Event(), threading.Event(), []

    def write():
        with pytest.raises(RuntimeError), repo.transaction():
            repo.save(Person(name="Not finished"))
            saved.set()
            go_on.wait(10)
            raise RuntimeError

    writer = threading.Thread(target=write)
    writer.start()
    assert saved.wait(10)
    reader = threading.Thread(target=lambda: seen.append(repo.list(Person)))
    reader.start()
    time.sleep(0.1)
    go_on.set()
    writer.join(10)
    reader.join(10)
    assert seen == [[]]


# -- a run belongs to the data it was calculated from ----------------------------------------------

@pytest.mark.parametrize("changes,stored", [(1, True), (99, False)])
def test_a_run_is_not_stored_for_data_that_changed_meanwhile(monkeypatch, changes, stored):
    svc, _ = make()
    risk = svc.list_risks()[0]
    original, left = svc.simulation_report, [changes]

    def slow(*args, **kwargs):
        report = original(*args, **kwargs)
        if left[0]:
            left[0] -= 1
            svc.update_risk(risk.id, impact={"dist": "fixed", "value": 1000 + left[0]})
        return report

    monkeypatch.setattr(svc, "simulation_report", slow)
    if not stored:
        with pytest.raises(ConflictError):
            svc.run_analysis(mode="single")
        assert svc.list_runs() == []
        return
    report = svc.run_analysis(mode="single")
    assert report["total"]["mean"] == pytest.approx(1000, rel=1e-3)  # the new data, not a mix
    again = svc.run_analysis(mode="single")
    assert again["run"]["cached"] and not again["run"]["stale"] and len(svc.list_runs()) == 1


# -- the pool ---------------------------------------------------------------------------------------

def test_other_requests_are_answered_during_a_calculation(monkeypatch):
    svc, app = make()
    started, go_on, users = threading.Event(), threading.Event(), []

    def slow(**kwargs):
        users.append((svc.actor, svc.reason))
        started.set()
        assert go_on.wait(20)
        users.append((svc.actor, svc.reason))
        return {"ok": True}
    monkeypatch.setattr(svc, "run_analysis", slow)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
            job = asyncio.create_task(c.post("/api/simulations", json={},
                                             headers={"X-Change-Reason": "mine"}))
            for _ in range(2000):   # at most 20 s: a refused request must fail the test, not hang it
                if started.is_set() or job.done():
                    break
                await asyncio.sleep(0.01)
            assert started.is_set(), job.done() and (await job).text
            for path in ("/health", "/api/persons", "/api/risks"):  # also a figure: it has other threads
                r = await asyncio.wait_for(c.get(path, headers={"X-Change-Reason": "other"}), 10)
                assert r.status_code == 200
            r = await asyncio.wait_for(c.post("/api/persons", json={"name": "New"}, headers={"X-Change-Reason": "other"}), 10)
            assert r.status_code == 201 and not job.done()
            go_on.set()
            assert (await job).json() == {"ok": True}

    try:
        asyncio.run(scenario())
    finally:
        go_on.set()
    assert users == [("anonymous", "mine")] * 2      # the other requests did not change its context
    assert svc.list_audit()[0].reason == "other"


def test_the_queue_is_limited_in_total_and_per_user(monkeypatch):
    monkeypatch.setattr(heavy_module, "MAX_WAITING", 3)
    monkeypatch.setattr(heavy_module, "MAX_WAITING_PER_USER", 2)
    user, go_on = ["ann"], threading.Event()
    heavy = HeavyWork(lambda: user[0], 1)

    @heavy
    def work(n: int = 0):
        go_on.wait(20)
        if n == 1:
            raise ValidationError("failed")
        return n

    async def scenario():
        jobs = [asyncio.create_task(work(n=0)), asyncio.create_task(work(n=1))]
        await asyncio.sleep(0.05)
        with pytest.raises(HTTPException) as e:
            await work()
        assert e.value.status_code == 503 and e.value.headers["Retry-After"]
        user[0] = "bob"
        jobs.append(asyncio.create_task(work(n=2)))
        await asyncio.sleep(0.05)
        with pytest.raises(HTTPException):
            await work()
        jobs[2].cancel()  # the client went away while it waited: its place is free again
        await asyncio.sleep(0.05)
        jobs.append(asyncio.create_task(work(n=3)))
        await asyncio.sleep(0.05)
        go_on.set()
        results = await asyncio.gather(*jobs, return_exceptions=True)
        assert results[0] == 0 and isinstance(results[1], ValidationError) and results[3] == 3
        await asyncio.sleep(0.05)
        assert heavy._active == {}

    asyncio.run(scenario())
    heavy.close()


def test_endpoints_that_change_data_stay_on_the_event_loop():
    """
    Only reading (and storing a run) may run in threads; see heavy.py. The one job that goes on
    after its request is the heavy calculation of a closing, which writes only its own job and
    (a preparation) its run. It has a thread of its own.
    """
    import inspect
    import re

    from riskmesh.presentation import api
    source = inspect.getsource(api.create_app)
    in_threads = re.findall(r"@(?:api|app)\.(\w+)\(\"([^\"]+)\"[^\n]*\n(?:    @needs[^\n]*\n)?    @(?:analysis|figures)\n", source)
    # 34, the two reading endpoints of reference data, the tail split, the heat map, non-monetary,
    # the loss curves of a risk and of the total, the preview of one event's loss, and the calculation
    # modes (with the dependence), the demo tour, the dependence bounds, the sensitivity and uncertainty of the inputs, the model card, the management report, the overview per role, the coverage of a control framework, the statement of applicability, the residual check, the insurance values, the calibration review list, the impact tolerance, the risk register, the customer report in Word, the value of information, a KRI's outlook, the unusual months, time to close,
    # comparing rates, the best sets, the controls that are not counted, the reverse stress test, the common causes,
    # the weak links, the late vulnerabilities and the controls not concluded effective
    assert len(in_threads) == 73
    assert re.findall(r"@(?:analysis|figures)[^(]*def (_[a-z_]+)[(]", source) == ["_reproduce_ordinary"]
    assert re.findall(r"(?:analysis|figures|closings)[.]start[(].*", source) == [
        "closings.start(lambda: _job(target, target.begin_reproduction(run_id),",
        "closings.start(lambda: _job(target, target.begin_closing(),"]
    assert set(re.findall(r"target[.]([a-z_]+)[(]", source)) == {
        "begin_reproduction", "run_reproduction_job", "begin_closing", "run_closing_job", "abandon_closing_job"}
    assert {path for method, path in in_threads if method != "get"} == {
        "/simulations", "/simulations/compare", "/simulations/tail", "/simulations/bounds", "/simulations/sensitivity",
        "/simulations/uncertainty", "/simulations/value-of-information", "/model-card", "/drivers/what-if",
        "/scenarios/try", "/impact/preview", "/simulations/reverse-stress", "/common-causes"}


# -- the size of a simulation ----------------------------------------------------------------------------

@pytest.mark.parametrize("rate,n_risks,n_trials", [(1e9, 1, 1_000), (1, 1, 50_000_000), (1e300, 1, 100)])
def test_a_simulation_that_is_too_large_is_refused_before_it_starts(monkeypatch, rate, n_risks, n_trials):
    monkeypatch.setattr(risk_model, "simulate_annual_loss", lambda *a: pytest.fail("it was started"))
    risks = {str(i): {"name": f"R{i}", "frequency": {"type": "poisson", "rate": rate}, "impact": FIXED}
             for i in range(n_risks)}
    with pytest.raises(ValidationError, match="fewer trials"):
        risk_model.run_simulation(risks, {}, n_trials, seed=1)


def test_the_size_counts_all_risks_and_what_is_used():
    few = {"frequency": {"type": "bernoulli", "p": 0.1}, "impact": FIXED}
    risk_model.check_simulation_size({str(i): few for i in range(100)}, 1_000_000, True)
    with pytest.raises(ValidationError):
        risk_model.check_simulation_size({str(i): few for i in range(101)}, 1_000_000, True)
    many = {"frequency": {"type": "poisson", "rate": 1e6}, "residual_frequency": {"type": "poisson", "rate": 1},
            "impact": FIXED}
    risk_model.check_simulation_size({"a": many}, 10_000, True)
    with pytest.raises(ValidationError):
        risk_model.check_simulation_size({"a": many}, 10_000, False)


def test_the_api_says_why_a_simulation_is_refused():
    svc, app = make()
    svc.update_risk(svc.list_risks()[0].id, frequency={"type": "poisson", "rate": 1e6})
    r = TestClient(app).post("/api/simulations", json={"engine": "monte_carlo", "n_trials": 100_000})
    assert r.status_code == 422 and "fewer trials" in r.json()["detail"]


# -- large requests -------------------------------------------------------------------------------------------

def chunks(size, step=100_000):
    return (b" " * min(step, size - i) for i in range(0, size, step))


@pytest.mark.parametrize("root_path", ["", "/risk"])
@pytest.mark.parametrize("streamed", [False, True])
def test_a_request_that_is_too_large_is_refused(streamed, root_path):
    _, app = make()
    c = TestClient(app, root_path=root_path)
    for path, size in (("/api/persons", 2_000_001), ("/api/auth/login", 2_000_001), ("/api/no-such-page", 2_000_001),
                       ("/api/import.xlsx", 20_000_001), ("/api/findings/import", 20_000_001),
                       ("/api/vulnerabilities/import", 20_000_001)):
        r = c.post(path, content=chunks(size) if streamed else b" " * size)
        # a page that does not exist never receives the body
        assert r.status_code == 413 or (streamed and path.endswith("page") and r.status_code == 404), (path, r.text)
    assert c.post("/api/persons", json={"name": "x", "title": "y" * 1_000_000}).status_code == 201
    assert c.post("/api/import.xlsx", content=b"x" * 3_000_000).status_code == 422  # read, but not a workbook


def test_the_limit_never_gets_larger_for_an_unknown_path():
    limit = body_limit.BodyLimitMiddleware(None, {"/api/import": 5}).limit_for
    assert limit("/api/import") == limit("/risk/api/import") == 5
    for path in ("/api/import/x", "/api/importx", "/api/findings/import", "/", ""):
        assert limit(path) == body_limit.DEFAULT_BYTES


@pytest.mark.parametrize("path", ["/api/import", "/api/import.xlsx", "/api/findings/import", "/api/vulnerabilities/import"])
def test_nothing_large_is_received_before_the_user_is_known(path):
    _, app = make("local")
    received = []

    async def scenario():
        async def receive():
            received.append(1)
            return {"type": "http.request", "body": b" " * 1000, "more_body": True}

        async def send(message):
            if message["type"] == "http.response.start":
                assert message["status"] == 401
        await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": path,
                   "raw_path": path.encode(), "query_string": b"", "headers": [], "scheme": "http",
                   "client": ("127.0.0.1", 1), "server": ("test", 80), "root_path": ""}, receive, send)
    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert not received


@pytest.mark.parametrize("body", [b"", b"[]", b"1", b"{", b"\xff", b"[" * 200_000])
def test_json_that_cannot_be_used_is_refused(body):
    _, app = make()
    assert TestClient(app).post("/api/import?replace=false", content=body).status_code == 422


# -- large workbooks and CSV files --------------------------------------------------------------------------------

def book(rows=((1, 2),)):
    wb = Workbook()
    for row in rows:
        wb.active.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def with_part(content, name, data):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for part in src.namelist():
            if part != name:
                z.writestr(part, src.read(part))
        z.writestr(name, data)
    return out.getvalue()


def sheet(data):
    return ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{data}</sheetData></worksheet>")


SHEET1 = "xl/worksheets/sheet1.xml"


def test_a_workbook_that_grows_when_it_is_unpacked_is_refused_unread(monkeypatch):
    import openpyxl
    large = [with_part(book(), "xl/media/x.bin", b"\0" * 31_000_000),
             with_part(with_part(book(), SHEET1, b" " * 60_000_000), "xl/worksheets/sheet2.xml", b" " * 60_000_000)]
    assert all(len(b) < 1_000_000 for b in large)
    svc, _ = make()
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **k: pytest.fail("it was opened"))
    for content in large:
        with pytest.raises(ValueError, match="too"):
            xlsx.open_workbook(content)
        with pytest.raises(ValidationError):
            svc.import_excel(content, dry_run=True)
        with pytest.raises(ValidationError):
            svc.import_findings(content, "f.xlsx")



def test_a_workbook_with_two_parts_of_one_name_is_refused(monkeypatch):
    import warnings

    import openpyxl
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(book())) as src, zipfile.ZipFile(out, "w") as z:
        for part in src.namelist():
            z.writestr(part, src.read(part))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # zipfile warns about the duplicate name
            z.writestr("/" + SHEET1.upper(), sheet("<row/>"))
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **k: pytest.fail("it was opened"))
    with pytest.raises(ValueError, match="same name"):
        xlsx.open_workbook(out.getvalue())
    svc, _ = make()
    with pytest.raises(ValidationError):
        svc.import_excel(out.getvalue(), dry_run=True)

def repeated(unit, size=3_000_000):
    return unit * (size // len(unit))


NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
COMPACT = {  # small files that would become very many XML elements in memory
    "rows": (SHEET1, lambda: sheet(repeated("<row/>"))),
    "cells": (SHEET1, lambda: sheet("<row>" + repeated("<c/>") + "</row>")),
    "in a cell": (SHEET1, lambda: sheet("<row><c>" + repeated("<x/>") + "</c></row>")),
    "before the rows": (SHEET1, lambda: f"<worksheet {NS}>" + repeated("<x/>") + "<sheetData/></worksheet>"),
    "after the rows": (SHEET1, lambda: f"<worksheet {NS}><sheetData><row/></sheetData>" + repeated("<x/>") + "</worksheet>"),
    "not a real sheet": (SHEET1, lambda: f"<other {NS}>" + repeated("<row/>", 1_000_000) + "</other>"),
    "deep": (SHEET1, lambda: sheet("<row>" + "<x>" * 100 + "</x>" * 100 + "</row>")),
    "texts": ("xl/sharedStrings.xml", lambda: f"<sst {NS}>" + repeated("<si/>", 6_000_000) + "</sst>"),
    "styles": ("xl/styles.xml", lambda: f"<styleSheet {NS}><cellXfs>" + repeated("<xf/>") + "</cellXfs></styleSheet>"),
    "workbook": ("xl/workbook.xml", lambda: f"<workbook {NS}><sheets>" + repeated("<x/>") + "</sheets></workbook>"),
    "another place": ("custom/any.bin", lambda: "<a>" + repeated("<b/>") + "</a>"),
    "other encoding": (SHEET1, lambda: sheet(repeated("<row/>")).replace('"1.0"', '"1.0" encoding="UTF-16"', 1).encode("utf-16")),
    "dtd": (SHEET1, lambda: '<!DOCTYPE worksheet [<!ENTITY a "x">]>' + f"<worksheet {NS}><sheetData/></worksheet>"),
}


@pytest.mark.parametrize("name", COMPACT)
def test_a_compact_workbook_is_refused_before_openpyxl_gets_it(name, monkeypatch):
    """openpyxl builds every sheet in memory when it opens a workbook: 44 kB could take 3 GB."""
    import openpyxl
    part, data = COMPACT[name]
    content = with_part(book(), part, data())
    assert len(content) < 100_000
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **k: pytest.fail("openpyxl got it"))
    started = time.time()
    with pytest.raises(ValueError):
        xlsx.open_workbook(content)
    assert time.time() - started < 5
    with pytest.raises(ValueError):
        kri.read_table(content, "f.xlsx")


def test_the_elements_of_all_parts_count_together(monkeypatch):
    monkeypatch.setattr(xlsx, "MAX_ELEMENTS", 5_000)
    content = book()
    for i in range(2, 8):
        content = with_part(content, f"xl/worksheets/sheet{i}.xml", sheet("<row/>" * 900))
    with pytest.raises(ValueError, match="too much"):
        xlsx.open_workbook(content)


def test_the_same_sheet_cannot_be_opened_many_times():
    src = zipfile.ZipFile(io.BytesIO(book()))
    workbook, rels = src.read("xl/workbook.xml").decode(), src.read("xl/_rels/workbook.xml.rels").decode()
    first = workbook[workbook.index("<sheet "):workbook.index("</sheets>")]
    many = with_part(book(), "xl/workbook.xml", workbook.replace(first, first + first.replace("Sheet", "Other")))
    relation = next("<Relationship " + r.split("/>")[0] + "/>" for r in rels.split("<Relationship ")[1:] if "sheet1.xml" in r)
    target = relation.split('Target="')[1].split('"')[0]
    variants = [target, "/xl/worksheets/sheet1.xml", "worksheets/sheet1.xml", "./worksheets/../worksheets/sheet1.xml"]
    books = [with_part(book(), "xl/_rels/workbook.xml.rels", rels.replace(
        relation, relation + relation.replace(target, other).replace('Id="', 'Id="x'))) for other in variants]
    for content in (many, *books):
        with pytest.raises(ValueError, match="same sheet twice"):
            xlsx.open_workbook(content)


def test_real_workbooks_are_within_the_limits():
    """Many sheets, texts, styles, merged cells, pictures and our own export with the demo data."""
    from openpyxl.styles import Font

    from riskmesh.services.demo import seed_demo
    wb = Workbook()
    for s in range(30):
        ws = wb.create_sheet(f"S{s}")
        for r in range(1, 120):
            ws.append([f"text {s} {r}", r, None, r / 7])
            ws.cell(r, 1).font = Font(size=8 + r % 40, bold=bool(s % 2))
            ws.merge_cells(start_row=r, start_column=5, end_row=r, end_column=6)
    buf = io.BytesIO()
    wb.save(buf)
    opened = xlsx.open_workbook(with_part(buf.getvalue(), "xl/media/image1.png", b"\x89PNG" + bytes(range(256)) * 50))
    assert len(opened.sheetnames) == 31
    assert list(xlsx.rows(opened["S29"]))[5] == ("text 29 6", 6, None, pytest.approx(6 / 7))
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    preview = svc.import_excel(svc.export_excel(), dry_run=True)["changes"]
    assert not any(c["created"] or c["updated"] or c["removed"] for c in preview.values())


@pytest.mark.parametrize("name", ["rows", "cells", "texts"])
def test_the_real_memory_use_is_small(name, tmp_path):
    """Measured by the operating system: tracemalloc does not see the memory of XML elements."""
    import subprocess
    import sys
    part, data = COMPACT[name]
    file = tmp_path / "book.xlsx"
    file.write_bytes(with_part(book(), part, data() if name == "texts" else data().replace(
        "</sheetData>", repeated("<row/>" if name == "rows" else "<c/>", 20_000_000) + "</sheetData>", 1)))
    code = """
import sys
def peak():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        class C(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("f", wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in "abcdefgh"]
        c = C(); c.cb = ctypes.sizeof(c)
        ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(-1), ctypes.byref(c), c.cb)
        return c.a / 1e6
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)
import openpyxl
from riskmesh.domain import xlsx
content = open(sys.argv[1], "rb").read()
before = peak()
try:
    xlsx.open_workbook(content)
    print("accepted")
except ValueError:
    print(peak() - before)
"""
    out = subprocess.run([sys.executable, "-c", code, str(file)], capture_output=True, text=True, timeout=120,
                         cwd=str(pathlib.Path(__file__).parent.parent))
    assert out.returncode == 0, out.stderr
    assert float(out.stdout) < 60  # MB


def test_empty_rows_and_columns_that_are_only_claimed_are_not_made():
    far = [sheet('<row r="1"><c r="A1"><v>1</v></c></row><row r="1048576"><c r="A1048576"><v>1</v></c></row>'),
           sheet('<row r="1"><c r="KO1"><v>1</v></c></row>')]  # KO = column 301
    for data in far:
        started = time.time()
        with pytest.raises(ValueError, match="more than"):
            for row in xlsx.rows(xlsx.open_workbook(with_part(book(), SHEET1, data)).worksheets[0]):
                assert len(row) <= xlsx.MAX_COLUMNS
        assert time.time() - started < 20
    wide = with_part(book(), SHEET1, sheet('<row r="1"><c r="A1"><v>1</v></c><c r="XFD1"/></row>' +
                                           "".join(f'<row r="{i}"/>' for i in range(2, 500))))
    rows = list(xlsx.rows(xlsx.open_workbook(wide).worksheets[0]))
    assert rows[0] == (1,) and all(row == () for row in rows[1:])


def test_ordinary_workbooks_and_damaged_ones():
    assert list(xlsx.rows(xlsx.open_workbook(book(((1, None, "x", None), (None, None), ("y",)))).worksheets[0])) == [
        (1, None, "x"), (), ("y",)]
    for content in (b"", b"junk", book()[:500], with_part(book(), SHEET1, "<broken"), with_part(book(), "xl/workbook.xml", "")):
        with pytest.raises(ValueError):
            list(xlsx.rows(xlsx.open_workbook(content).worksheets[0]))
        svc, app = make()
        r = TestClient(app).post("/api/import.xlsx", content=content)
        assert r.status_code == 422, r.text


def test_csv_files_have_a_limit_and_a_clear_error(monkeypatch):
    monkeypatch.setattr(kri, "MAX_CSV_ROWS", 100)
    assert len(kri.read_table(b"a,b\n" * 100)) == 100
    with pytest.raises(ValueError, match="more than 100 rows"):
        kri.read_table(b"a,b\n" * 101)
    with pytest.raises(ValueError, match="CSV"):
        kri.read_table(b"a," + b"x" * 200_000)  # longer than Python's csv module allows


def test_many_rows_do_not_take_quadratic_time():
    svc, _ = make()
    wb = Workbook()
    ws = wb.active
    ws.title = "People"
    ws.append(["ID", "Name"])
    for i in range(20_000):
        ws.append([f"id-{i}", f"Person {i}"])
    ws.append(["id-5", "Again"])
    buf = io.BytesIO()
    wb.save(buf)
    started = time.time()
    with pytest.raises(ValidationError, match="the same ID appears twice"):
        svc.import_excel(buf.getvalue(), dry_run=True)
    assert time.time() - started < 15


def test_the_json_import_still_works():
    svc, app = make()
    data = json.dumps(svc.export_data())
    r = TestClient(app).post("/api/import?replace=false", content=data)
    assert r.status_code == 200 and "requestBody" in app.openapi()["paths"]["/api/import"]["post"]
