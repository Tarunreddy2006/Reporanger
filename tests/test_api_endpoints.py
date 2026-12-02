"""Integration tests for FastAPI REST & SSE routes backed by persisted database state."""

from pathlib import Path


def test_full_api_workflow_and_persistence(api_client, sample_repo: Path, test_settings) -> None:
    # 1. Home UI renders separated HTML template
    home = api_client.get("/")
    assert home.status_code == 200
    assert "Repo-Ranger Pro" in home.text

    # 2. Health check verifies DB connection
    health = api_client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["database"] == "connected"

    # 3. Create, list, rename session
    created = api_client.post("/api/sessions", json={"session_id": "sess_api_01", "title": "Init"})
    assert created.status_code == 200
    renamed = api_client.patch("/api/sessions/sess_api_01", json={"title": "Demo Audit"})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Demo Audit"

    # 4. Ingest local sample repo
    ing = api_client.post(
        "/api/ingest",
        json={"session_id": "sess_api_01", "data": str(sample_repo)},
    )
    assert ing.status_code == 200
    assert ing.json()["file_count"] == 3

    # 5. Analyze + Refactor
    ana = api_client.post("/api/analyze", json={"session_id": "sess_api_01"})
    assert ana.status_code == 200
    assert ana.json()["target_file_path"] == "legacy_worker.py"

    ref = api_client.post("/api/refactor", json={"session_id": "sess_api_01"})
    assert ref.status_code == 200
    artifact = ref.json()["artifact"]
    assert artifact["verification_passed"] is True

    # 6. Full-text chunk search
    search = api_client.get("/api/search/sess_api_01?q=process_items")
    assert search.status_code == 200
    assert search.json()["count"] >= 1

    # 7. Context-aware chat
    chat = api_client.post(
        "/api/chat",
        json={"session_id": "sess_api_01", "data": "Explain process_items debt"},
    )
    assert chat.status_code == 200
    assert "legacy_worker.py" in chat.json()["reply"]
    assert len(chat.json()["retrieved_chunks"]) >= 1

    # 8. Full session hydration survives reload
    hist = api_client.get("/api/history/sess_api_01")
    assert hist.status_code == 200
    body = hist.json()
    assert body["repository"]["repo_name"] == "sample_repo"
    assert body["analysis"]["health_score"] == 62
    assert len(body["artifacts"]) == 1
    assert len(body["traces"]) >= 3
    assert len(body["history"]) >= 4

    # 9. Download works both from disk and from PostgreSQL fallback when disk file removed
    dl_disk = api_client.get("/download/legacy_worker.py")
    assert dl_disk.status_code == 200
    assert "def process_items" in dl_disk.text

    (test_settings.output_dir / "legacy_worker.py").unlink()
    dl_db = api_client.get("/download/legacy_worker.py")
    assert dl_db.status_code == 200
    assert "def process_items" in dl_db.text

    dl_id = api_client.get(f"/api/artifacts/{artifact['id']}/download")
    assert dl_id.status_code == 200


def test_sse_streaming_pipeline_endpoint(api_client, sample_repo: Path) -> None:
    api_client.post("/api/sessions", json={"session_id": "sess_sse_01", "title": "SSE"})
    resp = api_client.post(
        "/api/pipeline/stream",
        json={"session_id": "sess_sse_01", "data": str(sample_repo)},
    )
    assert resp.status_code == 200
    assert "ingest_complete" in resp.text
    assert "analyst_complete" in resp.text
    assert "refactor_complete" in resp.text
    assert "pipeline_done" in resp.text
