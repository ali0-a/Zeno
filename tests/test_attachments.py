import base64
import io
import time
import zipfile

from fastapi.testclient import TestClient
from helpers import FakeDesktop, ScriptProvider, finished
from PIL import Image

from zeno.app import create_app
from zeno.config import Settings
from zeno.trash import RETENTION_SECONDS


def upload(name, raw):
    return {"name": name, "data": base64.b64encode(raw).decode()}


def wait_for_task(client, task_id):
    for _ in range(100):
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] == "completed":
            return task
        time.sleep(0.01)
    raise AssertionError("Task did not complete")


def test_upload_model_context_restore_download_and_purge(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="test-key", access_token="test-session")
    provider = ScriptProvider(finished("Reviewed."), finished("Follow-up."))
    image = io.BytesIO()
    Image.new("RGB", (80, 50), "blue").save(image, "PNG")
    document = io.BytesIO()
    with zipfile.ZipFile(document, "w") as archive:
        archive.writestr(
            "word/document.xml",
            (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Document marker 23</w:t></w:r></w:p></w:body></w:document>"
            ),
        )
    app = create_app(settings, FakeDesktop(), provider)
    with TestClient(app) as client:
        client.headers["x-zeno-token"] = settings.access_token
        result = client.post(
            "/api/tasks",
            json={
                "prompt": "Review",
                "attachments": [
                    upload("notes.txt", b"Text marker 17"),
                    upload("photo.png", image.getvalue()),
                    upload("notes.docx", document.getvalue()),
                ],
            },
        )
        assert result.status_code == 201, result.text
        task = result.json()
        task_id, chat_id = task["id"], task["chat_id"]
        task = wait_for_task(client, task_id)
        files = task["attachments"]
        assert [file["kind"] for file in files] == ["text", "image", "text"]
        assert all("data" not in file for file in files)
        parts = next(
            message["content"] for message in provider.requests[0] if isinstance(message["content"], list)
        )
        assert any("Text marker 17" in part.get("text", "") for part in parts)
        assert any("Document marker 23" in part.get("text", "") for part in parts)
        assert any(part["type"] == "image_url" for part in parts)
        path = f"/api/tasks/{task_id}/attachments/{files[1]['id']}"
        assert client.get(path).content == image.getvalue()
        assert client.get(path + "?preview=true").headers["content-type"] == "image/jpeg"
        followup = client.post("/api/tasks", json={"prompt": "What was in the document?", "chat_id": chat_id})
        assert followup.status_code == 201
        wait_for_task(client, followup.json()["id"])
        assert "Document marker 23" in str(provider.requests[1])
    with TestClient(create_app(settings, FakeDesktop(), ScriptProvider())) as client:
        client.headers["x-zeno-token"] = settings.access_token
        assert client.get(path).status_code == 200
        assert client.delete(f"/api/chats/{chat_id}").status_code == 200
        assert client.get(path).status_code == 404
        assert client.post(f"/api/chats/{chat_id}/restore").status_code == 200
        assert client.get(path).status_code == 200
        assert client.delete(f"/api/chats/{chat_id}").status_code == 200
        client.app.state.engine.purge_deleted(time.time() + RETENTION_SECONDS + 1)
        assert not (tmp_path / "artifacts" / task_id).exists()


def test_empty_prompt_with_attachment_and_invalid_files(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="test-key", access_token="test-session")
    provider = ScriptProvider(finished())
    with TestClient(create_app(settings, FakeDesktop(), provider)) as client:
        client.headers["x-zeno-token"] = settings.access_token
        invalid = client.post("/api/tasks", json={"attachments": [upload("../secret.txt", b"bad")]})
        assert invalid.status_code == 409
        invalid = client.post("/api/tasks", json={"attachments": [upload("broken.pdf", b"bad")]})
        assert invalid.status_code == 409
        assert not client.get("/api/state").json()["chats"]
        valid = client.post("/api/tasks", json={"attachments": [upload("sample.txt", b"hello")]})
        assert valid.status_code == 201
        assert valid.json()["prompt"] == "Review the attached files."
