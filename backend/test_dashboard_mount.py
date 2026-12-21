"""One address for the phone: the backend can serve the exported dashboard
next to the API, so the page, the API and the WebSockets share an origin."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import main


def _site(tmp_path):
    (tmp_path / "phone").mkdir(parents=True)
    (tmp_path / "index.html").write_text("<h1>dashboard</h1>", encoding="utf-8")
    (tmp_path / "phone" / "index.html").write_text("<h1>phone</h1>", encoding="utf-8")
    return tmp_path


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/v1/ping")
    def ping() -> dict:
        return {"pong": True}

    return app


def test_pages_and_api_share_one_server(tmp_path) -> None:
    app = _app()
    assert main.mount_dashboard(app, _site(tmp_path))
    client = TestClient(app)
    assert "dashboard" in client.get("/").text
    assert "phone" in client.get("/phone/").text
    assert client.get("/v1/ping").json() == {"pong": True}


def test_a_missing_folder_mounts_nothing(tmp_path) -> None:
    app = _app()
    assert not main.mount_dashboard(app, tmp_path / "nope")
    assert TestClient(app).get("/").status_code == 404


def test_files_outside_the_folder_are_not_served(tmp_path) -> None:
    site = _site(tmp_path / "site")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    app = _app()
    main.mount_dashboard(app, site)
    res = TestClient(app).get("/..%2Fsecret.txt")
    assert "secret" not in res.text
