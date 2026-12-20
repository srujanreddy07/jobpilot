import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from jobpilot import paths
from jobpilot.cli import main
from jobpilot.db import DB, now
from jobpilot.models import Job
from jobpilot.web import server


@pytest.fixture
def srv():
    main(["init"])
    db = DB()
    jid, _ = db.upsert_job(Job(url="https://jobs.lever.co/acme/1", title="Backend <script>alert(1)</script>",
                               company="Acme", source="t", location="Austin, TX"))
    secret = paths.data_home() / "secret.txt"
    secret.write_text("TOP SECRET")
    d = paths.out_dir() / "x"
    d.mkdir(parents=True)
    (d / "resume.md").write_text("# resume")
    db.conn.execute("INSERT INTO documents(job_id,kind,path,created_at) VALUES(?,?,?,?)",
                    (jid, "resume_md", str(d / "resume.md"), now()))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    server.Handler.allowed_hosts = {f"127.0.0.1:{port}"}
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield port, jid
    httpd.shutdown()


def req(port, method, path, body=None, host=None, token=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Host": host or f"127.0.0.1:{port}", "Content-Type": "application/json"}
    if token:
        h["X-JobPilot-Token"] = token
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
    r = c.getresponse()
    return r.status, r.read()


def test_index_and_jobs(srv):
    port, jid = srv
    st, body = req(port, "GET", "/")
    assert st == 200 and server.TOKEN.encode() in body
    st, body = req(port, "GET", "/api/jobs?status=active")
    assert st == 200 and json.loads(body)["jobs"][0]["id"] == jid
    st, body = req(port, "GET", f"/api/job/{jid}")
    assert st == 200


def test_dns_rebinding_blocked(srv):
    port, _ = srv
    assert req(port, "GET", "/api/jobs", host="evil.example:80")[0] == 403


def test_post_requires_token(srv):
    port, jid = srv
    assert req(port, "POST", f"/api/job/{jid}/status", {"status": "applied"})[0] == 403
    assert req(port, "POST", f"/api/job/{jid}/status", {"status": "applied"}, token="wrong")[0] == 403
    assert req(port, "POST", f"/api/job/{jid}/status", {"status": "applied"}, token=server.TOKEN)[0] == 200
    assert DB().get_job(jid)["status"] == "applied"
    assert req(port, "POST", f"/api/job/{jid}/status", {"status": "hacked"}, token=server.TOKEN)[0] == 400


def test_files_only_registered_and_inside_data_dir(srv):
    port, jid = srv
    st, body = req(port, "GET", f"/files/{jid}/resume.md")
    assert st == 200 and body == b"# resume"
    assert req(port, "GET", f"/files/{jid}/secret.txt")[0] == 404
    assert req(port, "GET", f"/files/{jid}/..%2F..%2Fsecret.txt")[0] == 404
