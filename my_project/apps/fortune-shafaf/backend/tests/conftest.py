import os
import tempfile

import pytest

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/shafaf_test.db")
# در تست‌ها همیشه توکن معلوم باشد؛ مقدار CI یا شل نباید نتیجه را تغییر دهد
os.environ["ADMIN_TOKEN"] = "test-admin"


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c
