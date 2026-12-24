from clients import local_client
from pydantic import BaseModel

from pebbo import __version__
from pebbo.app import create_app


def test_health_reports_status_and_version() -> None:
    client = local_client(create_app())

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_api_docs_that_load_cdn_assets_are_disabled() -> None:
    client = local_client(create_app())

    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404


# A synthetic stand-in for a code, a token or something a person wrote.
MARKER = "synthetic-content-7c3d"


class Entry(BaseModel):
    code: int


def test_errors_do_not_repeat_what_was_submitted_or_what_went_wrong() -> None:
    app = create_app()

    @app.post("/api/entry")
    def entry(entry: Entry) -> dict[str, int]:
        return {"code": entry.code}

    @app.get("/api/broken")
    def broken() -> None:
        raise RuntimeError(f"cannot handle {MARKER}")

    client = local_client(app, raise_server_exceptions=False)

    assert client.post("/api/entry", json={"code": 7}).json() == {"code": 7}
    wrong = client.post("/api/entry", json={"code": MARKER})
    assert wrong.status_code == 422 and MARKER not in wrong.text
    assert wrong.json()["detail"][0]["loc"] == ["body", "code"]
    missing = client.post("/api/entry", json={"note": MARKER})
    assert missing.status_code == 422 and MARKER not in missing.text
    unreadable = client.post(
        "/api/entry", content=f'{{"code": {MARKER}', headers={"content-type": "application/json"}
    )
    assert unreadable.status_code == 422 and MARKER not in unreadable.text

    failed = client.get("/api/broken")
    assert failed.status_code == 500 and MARKER not in failed.text
