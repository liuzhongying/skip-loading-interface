"""Run from the repository with python -B UAT/verify_pack.py. No server needed."""
import io
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

PACK = Path(__file__).resolve().parent
DAY = date(2026, 12, 29)


def fixture(name):
    path, = PACK.glob(f"*/{name}.xlsx")
    return path.read_bytes()


def rows(name):
    workbook = load_workbook(io.BytesIO(fixture(name)), data_only=True)
    return list(workbook.active.values)[1:]


def rejected(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError(f"Expected rejection from {fn.__name__}")


def review(app, name, count, errors=0, decision="approve"):
    importer = app.import_dag_excel if name.startswith("DAG_") else app.import_tasks_excel
    result = importer(fixture(name), review=("M", "C"))
    assert (result["imported_count"], result["failed_count"]) == (count, errors), result
    for key in result["imported_ids"]:
        app.decide_config_change(key, dict(checker="C", decision=decision, reject_reason="UAT"))
    return result


def query(app, names):
    return app.check_running_status({"py_names": names})["results"]


def check_group(app, group, names):
    expected = [r for r in rows("Expected_Running_Status") if r[3] == group]
    assert names == [r[0] for r in expected]
    actual = query(app, names)
    assert len(actual) == len(expected)
    for (name, status, code, _, _), result in zip(expected, actual):
        assert (result["py_name"], result["status"]) == (name, status), name
        details = [result, *result["mc_entries"], *result["tasks"]]
        run_reason = result.get("run_reason") or ""
        assert run_reason.startswith(code + ":") or any(
            item["status"] == code or item["reason"].startswith(code + ":")
            for item in details
        ), (name, code, result)
    print(group, len(actual), "status and detail checks passed")


def table(app, sql):
    with app.connect() as conn:
        return [tuple(r) for r in conn.execute(sql)]


def check_valid(app, inputs):
    for kind in ["DAG", "TASKS"]:
        review(app, kind + "_Valid", 8)
        assert review(app, kind + "_Valid", 0)["skipped_unchanged"] == 8
    mc = app.import_mc_excel
    assert mc(fixture("MC_Valid"))["imported_count"] == 9
    app.import_history_excel(fixture("History_Valid"))
    names = [r[0] for r in inputs if r[0]]
    check_group(app, "A", names)
    output = app.running_status_excel({"results": query(app, names[:8])})
    book = load_workbook(io.BytesIO(output))
    assert [s.max_row - 1 for s in book] == [1, 6, 1]
    assert {r[0]: r[3] for s in book for r in list(s.values)[1:]} == {
        r["py_name"]: r["status"] for r in query(app, names[:8])
    }
    payload = json.loads(Path(app.export_database_json()["file"]).read_text(encoding="utf-8"))
    assert list(payload["data"]) == ["990005"] and len(payload["task_only_data"]) == 7
    bulk = [r[2] for r in inputs]
    assert len(bulk) == 500
    assert [x["py_name"] for x in query(app, bulk)] == bulk
    rejected(query, app, bulk + [inputs[0][3]])
    assert len(query(app, [names[0]] * 2)) == 1
    assert query(app, [names[0].lower()])[0]["status"] == "RUNNING"

    review(app, "DAG_Updated", 1, decision="reject")
    assert review(app, "DAG_Valid", 0)["skipped_unchanged"] == 8
    review(app, "DAG_Updated", 1)
    review(app, "TASKS_Updated", 1)
    assert query(app, names[:1])[0]["status"] == "NOT_RUNNING"
    review(app, "TASKS_Valid", 1)
    assert query(app, names[:1])[0]["status"] == "RUNNING"
    review(app, "TASKS_Cross_DAG", 1)
    review(app, "DAG_Missing_Required", 1, 1)
    review(app, "TASKS_Invalid", 1, 1)
    review(app, "DAG_Optional_Blank", 1)
    review(app, "TASKS_Optional_Blank", 1)

    sql = "SELECT * FROM mc_entries ORDER BY id"
    before = table(app, sql)
    for name in ["Duplicate_BSGroup", "Invalid_Header", "Multiple_Sheets", "No_Data"]:
        rejected(mc, fixture("MC_" + name))
        assert table(app, sql) == before
    assert not mc(fixture("MC_Missing_BSGroup"))["bs_group_found"]
    for name, size in [("Blank_Fields", 2), ("Duplicate_pyName", 2), ("Updated", 1)]:
        mc(fixture("MC_" + name))
        assert len(table(app, sql)) == size
    print("Import variants, rollback, Excel, JSON and 500/501 checks passed")


def check_boundary(app, inputs):
    review(app, "DAG_Date_Boundary", 13)
    review(app, "TASKS_Boundary", 15)
    app.import_mc_excel(fixture("MC_Date_Boundary"))
    app.import_history_excel(fixture("History_Leading_Zero"))
    check_group(app, "B", [r[1] for r in inputs if r[1]])
    app.import_history_excel(fixture("History_Date_Boundary"))
    assert table(app, "SELECT action FROM requests WHERE run_num LIKE '993%' ORDER BY run_num") == [
        ("RESUME",), ("RESUME",), ("STOP",)]
    for _ in range(2):
        app.import_history_excel(fixture("History_Duplicate"))
    assert table(app, "SELECT action FROM requests WHERE run_num='990005'") == [("RESUME",)] * 2


def check_requests(app):
    payload = dict(run_num="994001", maker="M", checker="C", pod="UAT", remark="Test")
    stop = dict(payload, action="STOP", idempotency_key="a" * 32)
    resume = dict(payload, action="RESUME")
    rejected(app.create_request, resume)
    first = app.create_request(stop)["id"]
    assert app.create_request(stop)["id"] == first
    try:
        app.create_request(dict(stop, remark="Changed"))
    except app.SubmissionKeyConflict:
        pass
    else:
        raise AssertionError("Submission key conflict was not detected")
    approve = dict(checker="C", decision="approve")
    rejected(app.decide_request, first, dict(approve, checker="D"))
    app.decide_request(first, approve)
    rejected(app.decide_request, first, approve)
    second = app.create_request(resume)["id"]
    assert app.summary()["current_stop"] == 1
    app.decide_request(second, approve)
    assert app.summary()["current_resume"] == 1
    duplicates = app.import_tasks_excel(fixture("TASKS_Duplicate"), review=("M", "C"))
    one, two = duplicates["imported_ids"]
    app.decide_config_change(one, approve)
    rejected(app.decide_config_change, two, approve)
    print("Request lifecycle, submission keys and stale task checks passed")


def main():
    if not __debug__ or "app" in sys.modules:
        raise RuntimeError("Use a fresh, non-optimized interpreter")
    sys.path.insert(0, str(PACK.parent))
    with tempfile.TemporaryDirectory(prefix="uat-v2-") as tmp, patch.dict(os.environ):
        root = Path(tmp).resolve()
        os.environ.update(SKIP_LOADING_DB_PATH=str(root / "A.db"),
                          SKIP_LOADING_EXPORT_DIR=str(root / "exports"),
                          SKIP_LOADING_OMNIBASE_DATASET="")
        import app
        if app.OMNIBASE_DATASET or app.DB_PATH != root / "A.db" or app.EXPORT_DIR != root / "exports":
            raise RuntimeError("Isolation check failed")
        app.EXPORT_DIR.mkdir(exist_ok=True)
        inputs = rows("Running_Status_Test_Input")
        with patch.object(app, "today", return_value=DAY):
            for group, test in [("A", check_valid), ("B", check_boundary), ("SL", check_requests)]:
                with patch.object(app, "DB_PATH", root / (group + ".db")):
                    app.init_db()
                    if group == "SL":
                        test(app)
                    else:
                        test(app, inputs)
    print("Isolated backend checks complete. VM, UI and access controls require separate UAT.")


if __name__ == "__main__":
    main()
