import hashlib
import hmac
import json

import pytest

from examples.fastapi_uppy.recipes import (
    STORAGE_TARGETS,
    USE_CASE_RECIPES,
    compose_onboarding_steps,
)
from transloadit.async_client import AsyncTransloadit
from transloadit.client import Transloadit


def test_calc_signature_sync_and_async_produce_valid_sha384():
    steps = compose_onboarding_steps(use_case="image", storage="transloadit-storage")
    for client in (Transloadit("test-key", "test-secret"), AsyncTransloadit("test-key", "test-secret")):
        signed = client.calc_signature({"steps": steps})
        assert set(signed.keys()) == {"params", "signature"}
        parsed = json.loads(signed["params"])
        assert parsed["auth"]["key"] == "test-key"
        assert "expires" in parsed["auth"]
        assert parsed["steps"] == steps
        expected_sig = (
            "sha384:"
            + hmac.new(b"test-secret", signed["params"].encode("utf-8"), hashlib.sha384).hexdigest()
        )
        assert signed["signature"] == expected_sig

        with pytest.raises(ValueError, match="params must be a dictionary"):
            client.calc_signature("not-a-dict")  # type: ignore[arg-type]


def test_compose_onboarding_steps_covers_all_20_use_case_x_storage_combinations():
    count = 0
    for use_case_id, recipe in USE_CASE_RECIPES.items():
        for storage_id, target in STORAGE_TARGETS.items():
            steps = compose_onboarding_steps(
                use_case=use_case_id,
                storage=storage_id,
                path_prefix="uploads/user-42",
                credentials_name="MY_CREDS",
            )
            for step_name in recipe["processingSteps"]:
                assert step_name in steps
            stored = steps["stored"]
            assert stored["robot"] == target["robot"]
            assert stored["result"] is True
            assert stored["path"].startswith("uploads/user-42/${file.id}.")
            if storage_id == "transloadit-storage":
                assert stored["conflict_strategy"] == "rename"
                assert "credentials" not in stored
            elif storage_id == "aws-s3":
                assert stored["acl"] == "bucket-default"
                assert stored["credentials"] == "MY_CREDS"
            elif storage_id == "google-cloud-storage":
                assert stored["acl"] is None
                assert stored["credentials"] == "MY_CREDS"
            else:
                assert stored["credentials"] == "MY_CREDS"
            count += 1
    assert count == 20


def test_compose_onboarding_steps_rejects_unknown_inputs():
    with pytest.raises(ValueError, match="Unsupported onboarding use_case"):
        compose_onboarding_steps(use_case="unknown")
    with pytest.raises(ValueError, match="Unsupported onboarding storage"):
        compose_onboarding_steps(use_case="image", storage="unknown")


def test_fastapi_uppy_routes_owner_binding_atomicity_and_s3_switch(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from examples.fastapi_uppy import app as fastapi_app_module

    fastapi_app_module._RECEIPTS.clear()
    monkeypatch.delenv("TRANSLOADIT_DEMO_USER_ID", raising=False)
    monkeypatch.setenv("TRANSLOADIT_KEY", "py-key")
    monkeypatch.setenv("TRANSLOADIT_SECRET", "py-secret")
    monkeypatch.setenv("TRANSLOADIT_WORKSPACE", "demo-ws")
    monkeypatch.setenv("TRANSLOADIT_RECIPE", "image")
    monkeypatch.setenv("TRANSLOADIT_STORAGE", "transloadit-storage")

    client = TestClient(fastapi_app_module.app)

    # Unauthenticated requests fail closed even if caller sends spoofed headers.
    assert (
        client.post(
            "/api/transloadit/assembly-options",
            headers={"x-demo-user-id": "spoofed"},
        ).status_code
        == 401
    )
    assert (
        client.post("/api/transloadit/receipts", json={"assemblyId": "asm_123"}).status_code == 401
    )

    current_user = {"id": "user-a"}
    monkeypatch.setattr(fastapi_app_module, "get_session_user_id", lambda _req: current_user["id"])

    # Upfront config checks reject missing workspace for transloadit-storage.
    monkeypatch.delenv("TRANSLOADIT_WORKSPACE", raising=False)
    assert client.post("/api/transloadit/assembly-options").status_code == 500
    monkeypatch.setenv("TRANSLOADIT_WORKSPACE", "demo-ws")

    # Authenticated user-a signs /transloadit/store options.
    res = client.post("/api/transloadit/assembly-options")
    assert res.status_code == 200
    body = res.json()
    assert body["signature"].startswith("sha384:")
    parsed = json.loads(body["params"])
    assert parsed["steps"]["stored"]["robot"] == "/transloadit/store"
    assert parsed["steps"]["stored"]["path"] == "uploads/user-a/${file.id}.webp"

    # Switching to aws-s3 requires TRANSLOADIT_STORAGE_CREDENTIALS upfront.
    monkeypatch.setenv("TRANSLOADIT_STORAGE", "aws-s3")
    monkeypatch.delenv("TRANSLOADIT_STORAGE_CREDENTIALS", raising=False)
    assert client.post("/api/transloadit/assembly-options").status_code == 500

    monkeypatch.setenv("TRANSLOADIT_STORAGE_CREDENTIALS", "PROD_S3_CREDS")
    s3_res = client.post("/api/transloadit/assembly-options")
    assert s3_res.status_code == 200
    s3_steps = json.loads(s3_res.json()["params"])["steps"]
    assert s3_steps["stored"] == {
        "robot": "/s3/store",
        "use": "resized",
        "path": "uploads/user-a/${file.id}.webp",
        "acl": "bucket-default",
        "credentials": "PROD_S3_CREDS",
        "result": True,
    }

    # External S3 receipt verification enforces destination prefix & returns exportOnly metadata.
    class FakeS3Response:
        data = {
            "assembly_id": "asm_s3",
            "ok": "ASSEMBLY_COMPLETED",
            "params": json.dumps({"steps": s3_steps}),
            "results": {
                "resized": [{"name": "photo.webp", "mime": "image/webp"}],
            },
        }

    monkeypatch.setattr(Transloadit, "get_assembly", lambda self, assembly_id: FakeS3Response())
    current_user["id"] = "user-b"
    assert client.post("/api/transloadit/receipts", json={"assemblyId": "asm_s3"}).status_code == 403
    current_user["id"] = "user-a"
    s3_receipt = client.post("/api/transloadit/receipts", json={"assemblyId": "asm_s3"})
    assert s3_receipt.status_code == 200
    assert s3_receipt.json()["assets"] == [
        {
            "path": "uploads/user-a/photo.webp",
            "mime": "image/webp",
            "href": None,
            "exportOnly": True,
        },
    ]

    # Native /transloadit/store atomic verification: one bad item prevents all items from saving.
    monkeypatch.setenv("TRANSLOADIT_STORAGE", "transloadit-storage")

    class FakePartialBadResponse:
        data = {
            "assembly_id": "asm_bad",
            "ok": "ASSEMBLY_COMPLETED",
            "results": {
                "resized": [
                    {
                        "asset_id": "G" * 22,
                        "version_id": "H" * 22,
                        "workspace": "demo-ws",
                        "path": "uploads/user-a/good.webp",
                        "mime": "image/webp",
                    },
                    {
                        "asset_id": "X" * 22,
                        "version_id": "Y" * 22,
                        "workspace": "demo-ws",
                        "path": "uploads/user-b/stolen.webp",
                        "mime": "image/webp",
                    },
                ],
            },
        }

    monkeypatch.setattr(
        Transloadit, "get_assembly", lambda self, assembly_id: FakePartialBadResponse()
    )
    assert client.post("/api/transloadit/receipts", json={"assemblyId": "asm_bad"}).status_code == 403
    assert len(fastapi_app_module._RECEIPTS) == 0

    # Valid owner-bound receipt succeeds, returns 307 Smart CDN redirect, isolates user-b (404).
    class FakeGoodResponse:
        data = {
            "assembly_id": "asm_123",
            "ok": "ASSEMBLY_COMPLETED",
            "results": {
                "resized": [
                    {
                        "asset_id": "A" * 22,
                        "version_id": "B" * 22,
                        "workspace": "demo-ws",
                        "path": "uploads/user-a/photo.webp",
                        "mime": "image/webp",
                    },
                ],
            },
        }

    monkeypatch.setattr(Transloadit, "get_assembly", lambda self, assembly_id: FakeGoodResponse())
    current_user["id"] = "user-b"
    assert client.post("/api/transloadit/receipts", json={"assemblyId": "asm_123"}).status_code == 403

    current_user["id"] = "user-a"
    ok_receipt = client.post("/api/transloadit/receipts", json={"assemblyId": "asm_123"})
    assert ok_receipt.status_code == 200
    href = ok_receipt.json()["assets"][0]["href"]

    redirect = client.get(href, follow_redirects=False)
    assert redirect.status_code == 307
    assert "sig=" in redirect.headers["location"]
    assert "demo-ws" in redirect.headers["location"]

    current_user["id"] = "user-b"
    assert client.get(href, follow_redirects=False).status_code == 404
