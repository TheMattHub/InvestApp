"""The licence is stated consistently, ships with the app, and the app links to its source."""
import tomllib

from fastapi.testclient import TestClient

from investapp.app import app
from investapp.auth import AuthMiddleware
from investapp.config import PROJECT_ROOT, SOURCE_URL


def test_package_and_licence_file_agree():
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "AGPL-3.0-only"
    text = (PROJECT_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in text
    assert "13. Remote Network Interaction" in text


def test_licence_files_reach_the_docker_image():
    dockerfile = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    ignored = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        assert name in dockerfile
        assert f"!{name}" in ignored


def test_pages_link_to_the_source_code():
    page = TestClient(app).get("/").text
    link = f'href="{SOURCE_URL}"'
    assert page.count(link) == 2  # sidebar and phone "More" sheet
    login = AuthMiddleware(app, "someone", "a-password")._login_page().body.decode()
    assert link in login
