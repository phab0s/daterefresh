import io
import json
import urllib.error
import urllib.request
from email.message import Message

import pytest

from tenant_backup.cli import main
from tenant_backup.collect import Backup, safe_name
from tenant_backup.graph import BASE, GraphClient, GraphError, _SafeRedirect


class Response(io.BytesIO):
    def __init__(self, body=b"", length=None):
        super().__init__(body)
        self.headers = {"Content-Length": str(len(body) if length is None else length)}


def http_error(status, code="x", retry_after=None):
    headers = Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    body = json.dumps({"error": {"code": code, "message": "m"}}).encode()
    return urllib.error.HTTPError("u", status, "m", headers, io.BytesIO(body))


class Opener:
    """Simula Graph: URL -> respuesta, o lista de respuestas sucesivas."""

    def __init__(self, routes):
        self.routes = {k if k.startswith("https") else BASE + k: v for k, v in routes.items()}
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        answer = self.routes.get(request.full_url, http_error(404, "notFound"))
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, Response) else Response(json.dumps(answer).encode())


def client(routes):
    opener = Opener(routes)
    sleeps = []
    c = GraphClient(lambda: "tok", opener, sleeps.append)
    c.opener, c.sleeps = opener, sleeps
    return c


def test_pages_follows_next_link():
    c = client({"/users": {"value": [1], "@odata.nextLink": f"{BASE}/users?p=2"},
                "/users?p=2": {"value": [2]}})
    assert list(c.pages("/users")) == [1, 2]
    assert {r.get_method() for r in c.opener.requests} == {"GET"}


def test_retry_honours_retry_after():
    c = client({"/users": [http_error(429, retry_after="7"), {"value": []}]})
    assert c.get("/users") == {"value": []}
    assert c.sleeps == [7]


def test_forbidden_is_not_retried():
    c = client({"/users": http_error(403, "Authorization_RequestDenied")})
    with pytest.raises(GraphError) as error:
        c.get("/users")
    assert error.value.status == 403
    assert c.sleeps == []


def test_token_only_goes_to_graph():
    with pytest.raises(ValueError):
        client({}).get("https://example.com/x")
    request = urllib.request.Request(f"{BASE}/x", headers={"Authorization": "Bearer tok"})
    new = _SafeRedirect().redirect_request(
        request, None, 302, "", {}, "https://t.sharepoint.com/f")
    assert not new.has_header("Authorization")


def test_truncated_download_is_retried_and_leaves_no_partial(tmp_path):
    c = client({"/f": [Response(b"ab", length=5), Response(b"abcde")]})
    assert c.download("/f", tmp_path / "f.txt") == 5
    assert (tmp_path / "f.txt").read_bytes() == b"abcde"
    c = client({"/f": [Response(b"ab", length=5) for _ in range(5)]})
    with pytest.raises(GraphError):
        c.download("/f", tmp_path / "g.txt")
    assert [p.name for p in tmp_path.iterdir()] == ["f.txt"]


@pytest.mark.parametrize("name,expected", [
    ("../../etc", ".._.._etc"), ("..", "_"), ("a:b?.txt", "a_b_.txt"),
    ("CON.txt", "_CON.txt"), ("fin. ", "fin"), ("", "_")])
def test_safe_name(name, expected):
    assert safe_name(name) == expected


def test_names_that_collide_are_kept_apart(tmp_path):
    b = Backup(None, tmp_path)
    assert b._path("x", "a?.txt") != b._path("x", "a*.txt")


TENANT = {
    "/users?$top=999": {"value": [{"id": "u1", "userPrincipalName": "ana@x"},
                                  {"id": "u2", "userPrincipalName": "sin@x"}]},
    "/users/u1/drive": {"id": "d1"},
    "/drives/d1/root/children": {"value": [
        {"id": "f", "name": "Docs", "folder": {}},
        {"id": "n", "name": "Libreta", "package": {"type": "oneNote"}}]},
    "/drives/d1/items/f/children": {"value": [
        {"id": "i", "name": "nota.txt", "file": {}, "size": 4}]},
    "/drives/d1/items/i/content": Response(b"hola"),
    "/sites/getAllSites": {"value": []},
}


def routes(**extra):
    return {**TENANT, "/drives/d1/items/i/content": Response(b"hola"), **extra}


def test_files_end_to_end(tmp_path):
    out = tmp_path / "out"
    assert main(["--out", str(out), "--only", "files"], client(routes())) == 0
    assert (out / "files/users/ana@x/Docs/nota.txt").read_bytes() == b"hola"
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["counts"] == {"files": 1, "bytes": 4}
    assert {s["item"] for s in report["skipped"]} == {"sin@x", "files/users/ana@x/Libreta"}


def test_denied_section_fails_and_hides_names(tmp_path, capsys):
    c = client(routes(**{"/users/u1/drive": http_error(403, "accessDenied")}))
    assert main(["--check", "--only", "files"], c) == 1
    output = capsys.readouterr().out
    assert "files: HTTP 403 accessDenied (x1)" in output
    assert "ana@x" not in output


def test_check_never_downloads(tmp_path):
    c = client(routes())
    assert main(["--check", "--only", "files"], c) == 0
    assert not any(r.full_url.endswith("/content") for r in c.opener.requests)


def test_refuses_non_empty_folder(tmp_path):
    (tmp_path / "x").touch()
    with pytest.raises(SystemExit):
        main(["--out", str(tmp_path)], client({}))


def test_all_sections_save_data(tmp_path):
    out = tmp_path / "out"
    c = client(routes(**{
        "/organization": {"value": [{"id": "o"}]}, "/domains": {"value": [{"id": "x.co"}]},
        "/groups?$top=999": {"value": [{"id": "g"}]},
        "/groups/g/members": {"value": [{"id": "u1"}]}, "/groups/g/owners": {"value": []},
        "/applications?$top=999": {"value": [{"id": "a"}]},
        "/applications/a/federatedIdentityCredentials": {"value": [{"subject": "s"}]},
        "/sites/getAllSites": {"value": [{"id": "h,12345678-a,b", "displayName": "Equipo"},
                                         {"id": "p", "isPersonalSite": True}]},
        "/sites/h,12345678-a,b/lists": {"value": [{"id": "l", "displayName": "Tareas"}]},
        "/sites/h,12345678-a,b/lists/l/columns": {"value": []},
        "/sites/h,12345678-a,b/lists/l/items?$expand=fields": {"value": [{"fields": {"T": 1}}]},
        "/sites/h,12345678-a,b/drives": {"value": []},
        "/users/u1/calendars": {"value": [{"id": "c", "name": "Cal"}]},
        "/users/u1/calendars/c/events?$top=100": {"value": [{"subject": "e"}]},
    }))
    assert main(["--out", str(out)], c) == 0

    def load(path):
        return json.loads((out / path).read_text(encoding="utf-8"))

    assert load("groups.json")[0]["members"] == [{"id": "u1"}]
    assert load("applications.json")[0]["federatedIdentityCredentials"] == [{"subject": "s"}]
    assert load("sites/h,12345678-a,b/Tareas.json")["items"] == [{"fields": {"T": 1}}]
    assert load("calendars/ana@x/Cal.json")["events"] == [{"subject": "e"}]
    assert load("report.json")["counts"]["sites"] == 1
