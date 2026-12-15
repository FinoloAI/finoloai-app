import os
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["ENCRYPTION_KEY"] = "q2Wx0dJ6m0h3l1nXo4c8YdC1j0yQ6pVb3Jm2sXw4kZQ="
os.environ["DEMO_MODE"] = "true"
os.environ["ENABLE_LSTM"] = "false"
os.environ["RUN_WORKER_IN_API"] = "false"
os.environ["CORS_ORIGINS"] = "http://testserver"
os.environ["PUBLIC_DATA_LAG_DAYS"] = "90"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def auth_client(client):
    r = client.post("/api/auth/signup", json={"email": "a@example.com", "password": "secret123", "full_name": "A"})
    assert r.status_code == 201, r.text
    return client
