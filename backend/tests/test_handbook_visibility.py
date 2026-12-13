"""A saved passage URL has the same visibility as the project's current handbook index."""

import pytest
import test_handbook_api
from sqlalchemy import text

draft = test_handbook_api.draft
decoder = test_handbook_api.decoder
indexed = test_handbook_api.indexed


@pytest.mark.parametrize("reason", ["superseded", "failed_index", "failed_import"])
def test_hidden_handbook_passages_cannot_be_read_by_id_or_listed(client, draft, indexed, reason):
    from app.db import engine

    root, _, _ = draft
    collection = f"{root}/document-versions/{indexed}/evidence"
    records = client.get(collection).json()["items"]
    assert len(records) > 1
    target = records[0]["id"]
    detail = f"{root}/evidence/{target}"
    assert client.get(detail).status_code == 200
    assert client.get(detail + "/image").status_code == 200
    with engine.begin() as db:
        params = {"version": indexed, "target": target}
        if reason == "superseded":
            db.execute(
                text("""
                INSERT INTO search_documents(project_id,document_version_id,revision,state)
                SELECT project_id,document_version_id,'obsolete','ready' FROM search_documents
                WHERE document_version_id=:version
                """),
                params,
            )
            db.execute(
                text("""
                UPDATE search_fragments SET revision='obsolete'
                WHERE document_version_id=:version AND evidence_id=:target
                """),
                params,
            )
        elif reason == "failed_index":
            db.execute(
                text(
                    "UPDATE search_documents SET state='failed' WHERE document_version_id=:version"
                ),
                params,
            )
        else:
            db.execute(text("UPDATE jobs SET status='failed' WHERE version_id=:version"), params)

    assert client.get(detail).status_code == 404
    assert client.get(detail + "/image").status_code == 404
    result = client.get(collection)
    if reason == "failed_import":
        assert result.status_code == 409
    else:
        assert result.status_code == 200
        assert result.json()["items"] == (records[1:] if reason == "superseded" else [])
