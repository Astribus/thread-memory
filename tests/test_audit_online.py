"""Regression tests for the audit's home-screen and deployment fixes. Synthetic data only."""

import io
import subprocess
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from thread import lifecycle
from thread.auth import AuthStore
from thread.server import build_online_app
from thread.workspace import Workspaces

PUBLIC = "https://thread-test.fly.dev"
H = {"origin": PUBLIC}
SAM, PASSWORD = "sam@example.edu", "correct horse battery staple"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def online(tmp_path):
    store = AuthStore(tmp_path / "accounts.json")
    workspaces = Workspaces(tmp_path / "data")
    store.create_user(SAM, PASSWORD)
    app = build_online_app(store, PUBLIC, workspaces)
    with TestClient(app, base_url=PUBLIC) as client:
        client.post("/signin", data={"email": SAM, "password": PASSWORD})
        client.store, client.workspaces, client.app_ = store, workspaces, app
        yield client


def upload(online, key, chat_id="abcdef12", text="hello"):
    body = {"source": "chatgpt", "chat_id": chat_id, "title": "Plan",
            "messages": [{"id": "m1", "role": "user", "text": text}]}
    return TestClient(online.app_, base_url=PUBLIC).post(
        "/backup/chat", json=body, headers={"authorization": f"Bearer {key}"})


def test_a_stale_home_screen_edit_gets_409_and_keeps_both_versions(online):
    note_id = online.post("/api/note", json={"folder": "inbox", "title": "Plan"}, headers=H).json()["id"]
    version = online.get(f"/api/note?id={note_id}").json()["version"]
    assert online.put("/api/note", json={"id": note_id, "text": "# Plan\n\nfirst", "version": version},
                      headers=H).status_code == 200
    r = online.put("/api/note", json={"id": note_id, "text": "# Plan\n\nstale", "version": version}, headers=H)
    assert r.status_code == 409
    assert "first" in online.get(f"/api/note?id={note_id}").json()["text"]


def test_deleting_a_backed_up_chat_keeps_it_out(online):
    key = online.post("/api/backup-key", json={}, headers=H).json()["key"]
    assert upload(online, key).json()["messages"] == 1
    assert online.request("DELETE", "/api/chats/chatgpt-abcdef12", json={}, headers=H).status_code == 200
    assert upload(online, key).json().get("excluded") is True
    assert online.get("/api/chats").json()["chats"] == []


def test_turning_off_backup_revokes_the_key(online):
    key = online.post("/api/backup-key", json={}, headers=H).json()["key"]
    assert online.request("DELETE", "/api/backup-key", json={}, headers=H).json()["revoked"] is True
    assert upload(online, key).status_code == 401


def test_a_full_backup_answers_413(online, monkeypatch):
    monkeypatch.setattr(lifecycle, "CHAT_BACKUP_MAX_BYTES", 600)
    key = online.post("/api/backup-key", json={}, headers=H).json()["key"]
    assert upload(online, key, text="x" * 100).status_code == 200
    r = upload(online, key, chat_id="abcdef13", text="y" * 1000)
    assert r.status_code == 413 and "full" in r.json()["error"]


def test_the_download_has_notes_chats_and_settings_and_is_not_cached(online):
    key = online.post("/api/backup-key", json={}, headers=H).json()["key"]
    upload(online, key, text="my backed up chat")
    online.post("/api/note", json={"folder": "inbox", "title": "Plan"}, headers=H)
    r = online.get("/api/export")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "thread-memory/settings.json" in names
    assert "thread-memory/chat-backups/chatgpt-abcdef12.md" in names
    assert any(n.startswith("thread-memory/inbox/") for n in names)
    assert not any("/.trash/" in n or "/.thread/" in n for n in names)


def test_empty_trash_now(online):
    note_id = online.post("/api/note", json={"folder": "inbox", "title": "Old"}, headers=H).json()["id"]
    online.post("/api/delete", json={"id": note_id}, headers=H)
    assert online.post("/api/trash/empty", json={}, headers=H).status_code == 200
    assert online.workspaces.get(online.store.user_id(SAM)).brain.trash_count() == 0


# ---------- deployment files ----------
def test_dockerfile_copies_the_license_the_package_build_needs():
    text = (ROOT / "Dockerfile").read_text()
    assert "LICENSE" in text and "THIRD_PARTY_NOTICES.md" in text
    ignore = (ROOT / ".dockerignore").read_text().splitlines()
    assert "!THIRD_PARTY_NOTICES.md" in ignore and "LICENSE" not in ignore


def test_preview_script_sets_an_encryption_key():
    assert "THREAD_SECRET_KEY" in (ROOT / "scripts" / "preview-online.sh").read_text()


@pytest.mark.parametrize("path", [".env", "accounts.json", "thread-brain/x.md", "users/abc/brain/x.md",
                                  "backups/thread.tgz", "google-token.json", ".claude/settings.json"])
def test_private_files_are_git_ignored(path):
    r = subprocess.run(["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT)
    assert r.returncode == 0, path


def test_extension_asks_only_for_the_chat_sites_up_front():
    import json
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text())
    assert not any("fly.dev" in h for h in manifest["host_permissions"])
