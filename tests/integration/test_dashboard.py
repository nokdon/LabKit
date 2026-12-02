import http.client
import json
import threading
from contextlib import contextmanager
from urllib.parse import urlencode

import pytest

from labkit import config, dashboard, execution


@pytest.fixture
def project(tmp_path):
    (tmp_path / "demo.py").write_text(
        "from labkit import Experiment\n"
        "with Experiment.from_environment() as e:\n"
        "    e.log(metrics={'value': e.seed + e.config['x']})\n"
        "    e.save_artifact('value.txt', str(e.seed))\n"
        "    e.status('finished loop')\n"
        "    print('hello from seed', e.seed)\n"
    )
    plan = config.plan(
        dict(
            name="model <test>",
            description="a < b & b > c",
            tags=["sample"],
            entrypoint="demo.py",
            seeds=[1, 2],
            sweep={"x": [10, 20]},
        ),
        tmp_path,
    )
    batch = execution.submit(tmp_path, plan.runs())
    return tmp_path, batch


@contextmanager
def connection(project):
    with dashboard.server(project, port=0) as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            yield http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        finally:
            srv.shutdown()
            thread.join(5)


def request(conn, method, path, headers=None):
    conn.request(method, path, headers=headers or {})
    response = conn.getresponse()
    return response, response.read()


def test_read_only_server_and_assets(project):
    path, _ = project
    with connection(path) as conn:
        for route in ["/", "/style.css", "/app.js"]:
            response, data = request(conn, "GET", route)
            assert response.status == 200 and data
            assert b"model <test>" not in data
            assert response.getheader("X-Content-Type-Options") == "nosniff"
            assert "frame-ancestors 'none'" in response.getheader(
                "Content-Security-Policy"
            )
        response, data = request(conn, "GET", "/api/overview")
        assert response.getheader("Content-Type") == "application/json"
        assert json.loads(data)["runs"][0]["name"] == "model <test>"
        for method in ["POST", "DELETE", "PATCH", "PUT"]:
            assert request(conn, method, "/api/run")[0].status == 405
        for route in [
            "/api/run?run=a&run=b",
            "/api/overview?unknown=x",
            "/api/run",
            "/api/run?run=absent",
        ]:
            assert request(conn, "GET", route)[0].status == 400
        assert request(conn, "GET", "/.labkit/queue.sqlite3")[0].status == 404
        assert (
            request(conn, "GET", "/", {"Host": "localhost-fake.invalid"})[0].status
            == 403
        )
        assert request(conn, "HEAD", "/api/overview")[1] == b""
    assert all(r["state"] == "QUEUED" for r in execution.list_runs(path))


def test_dashboard_evidence_matches_attempts_and_reports(project):
    path, batch = project
    execution.drain(path, batch_id=batch, jobs=2)
    rows = execution.list_runs(path, batch)
    assert all(r["state"] == "SUCCEEDED" for r in rows), rows
    run_id = rows[0]["id"]
    details = dashboard.run_detail(path, run_id)
    assert details["outputs"][0]["present"]
    assert details["outputs"][0]["size_matches"]
    assert details["environment"]["resources"]["gpus"] == 0
    assert details["progress"]["message"] == "finished loop"
    assert details["metrics"][0]["metrics"]["value"] == 11
    assert details["stdout"]["text"] == "hello from seed 1\n"
    with connection(path) as conn:
        args = {"batch": batch, "metric": "value", "step": "0", "method": "mean"}
        response, raw = request(conn, "GET", "/api/stats?" + urlencode(args))
        assert response.status == 200, raw
        stats = json.loads(raw)
        assert [g["statistics"]["results"]["mean"] for g in stats["groups"]] == [
            11.5,
            21.5,
        ]
        args.update(left=run_id, right=rows[2]["id"], method="mean_difference")
        response, raw = request(conn, "GET", "/api/pairs?" + urlencode(args))
        assert response.status == 200, raw
        assert json.loads(raw)["comparison"]["results"]["mean_difference"] == -10
        args = {"left": run_id, "right": rows[2]["id"]}
        response, raw = request(conn, "GET", "/api/compare?" + urlencode(args))
        assert json.loads(raw)["configuration_diff"]["/parameters/x"] == {
            "left": 10,
            "right": 20,
        }
        assert request(conn, "GET", f"/api/run?run={run_id}&attempt=9")[0].status == 400
    folder = path / details["folder"]
    (folder / "progress.json").write_text('{"message":"changed"}')
    with pytest.raises(ValueError, match="checksum"):
        dashboard.run_detail(path, run_id)


def test_browser_never_rounds_exact_integer_parameter(tmp_path):
    (tmp_path / "demo.py").write_text("pass")
    exact = 2**53 + 1
    design = config.plan(
        {"name": "exact", "entrypoint": "demo.py", "parameters": {"x": [exact]}},
        tmp_path,
    )
    batch = execution.submit(tmp_path, design.runs())
    (run,) = execution.list_runs(tmp_path, batch)
    with connection(tmp_path) as conn:
        result, body = request(conn, "GET", "/api/run?run=" + run["id"])
        assert result.status == 400
        assert "exact integer range" in json.loads(body)["error"]
    assert execution.inspect_run(tmp_path, run["id"])["config"]["parameters"]["x"] == [
        exact
    ]
