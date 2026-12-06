import os
os.environ.setdefault("MYSQL_DATABASE_URL", "sqlite://")
import app.main  # noqa: F401  (loads every model)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.deps import get_current_user
from app.models.user import User
from app.routers import auth


def test_mark_shows_for_five_logins_and_can_be_dismissed():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine)
    db = S()
    u = User(name="V", email="v@x.in", password_hash="x", role="vendor", login_count=5)
    db.add(u)
    db.commit()
    app = FastAPI()
    app.include_router(auth.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: u
    c = TestClient(app)
    assert c.get("/api/auth/feature-marks").json()["show"] == ["expense_approval"]
    c.post("/api/auth/feature-marks/expense_approval/dismiss")
    assert c.get("/api/auth/feature-marks").json()["show"] == []
    u.login_count = 6
    db.commit()
    assert c.get("/api/auth/feature-marks").json()["show"] == []
    assert c.post("/api/auth/feature-marks/nope/dismiss").status_code == 404
