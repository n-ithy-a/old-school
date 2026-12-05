from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import main


def test_health_reports_database_status(monkeypatch):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query):
            return 1

    monkeypatch.setattr(main.engine, "connect", lambda: Connection())
    response = TestClient(main.app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_reports_database_outage(monkeypatch):
    def unavailable():
        raise OperationalError("SELECT 1", {}, Exception("offline"))

    monkeypatch.setattr(main.engine, "connect", unavailable)
    response = TestClient(main.app).get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unavailable"}

