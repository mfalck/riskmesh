"""An external auditor's findings list as a workbook (invented data, laid out like such lists often are)."""
import io

import pytest

from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

openpyxl = pytest.importorskip("openpyxl")
from openpyxl.styles import Color, PatternFill  # noqa: E402

HEADERS = ["Finding ID", "Report reference", "Title", "Description", "Risk", "Recommendation", "Comment",
           "Status", "Acme Responsible", "Audit Firm Contact"]


def workbook(rows, title="ISAE 3402 Payroll Portal for Town A 2025", grey=(), theme_grey=()):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([None, title])                      # the title above the column headers, as a merged band
    ws.append(HEADERS)
    for i, r in enumerate(rows, start=3):
        ws.append(r)
        if i - 3 in grey:
            for c in ws[i]:
                c.fill = PatternFill("solid", fgColor="D9D9D9")
        if i - 3 in theme_grey:                   # "white, darker 15%" from the theme
            for c in ws[i]:
                c.fill = PatternFill("solid", fgColor=Color(theme=0, tint=-0.1499))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


ROWS = [
    ["F-01", "A.8.8", "Patches late", "Servers patched after 60 days", "High", "Patch within 30 days",
     "Agreed, new process", "Open", "Kim", "Pat"],
    ["F-02", "A.5.18", "Leavers keep access", "Two leavers had access", "Medium", "Remove access on the day",
     None, "Closed", "Kim", "Pat"],
    ["F-03", "A.12.6.1", "No scan of the DMZ", None, "Low", "Scan monthly", None, "Open", "Lee", "Pat"],
    ["F-04", "A.8.15", "Logs kept 30 days", "Too short", "Medium", None, None, "Partly remediated", "Lee", "Pat"],
]


@pytest.fixture
def svc():
    s = RiskService(MemoryRepository())
    unit = s.create_business_unit("IT")
    portal = s.create_service(unit.id, "Payroll Portal")
    s.create_service(unit.id, "Portal")                 # also in the title, but shorter
    s.create_customer("Town A", service_ids=[portal.id])
    s.create_person("Kim")
    return s


def test_the_preview_reads_the_report_from_the_title_and_the_grey_rows(svc):
    content = workbook(ROWS, grey={1, 2})
    p = svc.preview_findings(content, "list.xlsx", report_date="2026-03-31")
    assert p["title"] == "ISAE 3402 Payroll Portal for Town A 2025" and p["report_year"] == 2025
    assert svc.get_service(p["service_id"]).name == "Payroll Portal"
    assert svc.get_customer(p["customer_id"]).name == "Town A"
    assert p["rows"] == 4 and p["closed"] == 2 and p["closed_by_colour"] == 1
    warned = " ".join(p["warnings"])
    assert "F-03" not in warned and "No scan of the DMZ" in warned and "grey" in warned
    assert "Partly remediated" in warned
    assert [f["iso_control"] for f in p["findings"]] == ["A.8.8", "A.5.18", "A.12.6.1", "A.8.15"]


def test_the_import_keeps_the_report_the_texts_and_who_is_responsible(svc):
    result = svc.import_findings(workbook(ROWS, grey={1, 2}), "list.xlsx", report_date="2026-03-31")
    assert (result["created"], result["report_year"]) == (4, 2025)
    found = {f.reference: f for f in svc.list_findings()}
    one = found["F-01"]
    assert one.description == ("Servers patched after 60 days\n\nRecommendation: Patch within 30 days\n\n"
                               "Comment: Agreed, new process")
    assert svc.get_person(one.owner_id).name == "Kim" and one.auditor_contact == "Pat"
    assert (one.report_name, one.report_year) == ("ISAE 3402 Payroll Portal for Town A 2025", 2025)
    assert svc.get_service(one.service_id).name == "Payroll Portal"
    lee = found["F-03"]
    assert lee.owner_id is None and "Responsible: Lee" in lee.description
    assert (found["F-02"].status, found["F-03"].status) == ("CLOSED", "CLOSED")
    assert found["F-03"].closed_at == "2026-03-31" and found["F-04"].status == "OPEN"


def test_what_is_given_wins_over_the_title_and_next_years_list_is_new(svc):
    town = svc.list_customers()[0]
    svc.import_findings(workbook(ROWS[:1]), "list.xlsx", report_date="2025-03-31")
    svc.import_findings(workbook(ROWS[:1], title="ISAE 3402 Payroll Portal for Town A 2026"), "list.xlsx",
                        report_date="2026-03-31")
    assert sorted(f.report_year for f in svc.list_findings()) == [2025, 2026]
    r = svc.import_findings(workbook(ROWS[:1], title="Findings"), "list.xlsx", report_date="2026-04-30",
                            report_name="Own name", report_year=2024, customer_id=town.id, default_status="IN_PROGRESS")
    f = next(f for f in svc.list_findings() if f.report_year == 2024)
    assert (r["created"], f.report_name, f.customer_id, f.service_id) == (1, "Own name", town.id, None)


def test_a_chosen_colour_and_theme_greys_close_a_row(svc):
    p = svc.preview_findings(workbook(ROWS, theme_grey={0}), "list.xlsx", report_date="2026-03-31")
    assert p["closed_by_colour"] == 1
    p = svc.preview_findings(workbook(ROWS, grey={0}), "list.xlsx", report_date="2026-03-31", closed_fill="#00FF00")
    assert p["closed_by_colour"] == 0


def test_a_csv_has_no_colours_and_still_reads(svc):
    text = ",".join(HEADERS) + "\n" + ",".join(str(x or "") for x in ROWS[1]) + "\n"
    p = svc.preview_findings(text.encode(), "list.csv", report_date="2026-03-31")
    assert (p["rows"], p["closed"], p["closed_by_colour"], p["title"]) == (1, 1, 0, None)
