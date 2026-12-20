"""FastAPI + Vanilla HTML Uppy Dashboard onboarding example for Transloadit.

Supports any portable (use_case, storage) pair loaded from ``onboarding_recipes.json``
(exported from API2's canonical ``onboardingRecipes`` catalog):
- Zero-config default: ``TRANSLOADIT_STORAGE=transloadit-storage`` (``/transloadit/store``
  with private owner-bound signed Smart CDN 307 redirects).
- External buckets: ``TRANSLOADIT_STORAGE=aws-s3`` (``/s3/store``), ``cloudflare-r2``
  (``/cloudflare/store``), or ``google-cloud-storage`` (``/google/store``) using
  ``TRANSLOADIT_STORAGE_CREDENTIALS`` (returns verified export metadata without assuming
  public bucket read access).

Run locally:

    TRANSLOADIT_KEY=xxx TRANSLOADIT_SECRET=yyy TRANSLOADIT_WORKSPACE=my-workspace \
      TRANSLOADIT_DEMO_USER_ID=demo-user \
      uvicorn examples.fastapi_uppy.app:app --reload
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel

from transloadit.client import Transloadit

from .recipes import STORAGE_TARGETS, UI_PRESENTATION, USE_CASE_RECIPES, compose_onboarding_steps

STATIC_DIR = Path(__file__).resolve().parent / "static"
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
STORAGE_SERVE_TEMPLATE = "builtin/storage-serve@0.0.3"

# Local single-process receipt store for development only.
# Persist receipts in a database (Postgres, SQLite, etc.) before deploying to multiple workers.
_RECEIPTS: dict[tuple[str, str, str], dict[str, Any]] = {}


def get_session_user_id(request: Request) -> str | None:
    """Authenticate the current user strictly on the server.

    Replace this helper with your real session check (signed cookies, OAuth, JWT, etc.).
    Never trust caller-supplied user-ID headers. Set ``TRANSLOADIT_DEMO_USER_ID`` only
    for local standalone demos.
    """
    _ = request
    demo_user = os.getenv("TRANSLOADIT_DEMO_USER_ID", "").strip()
    if demo_user and SAFE_ID_RE.fullmatch(demo_user):
        return demo_user
    return None


def user_upload_prefix(user_id: str) -> str:
    if not SAFE_ID_RE.fullmatch(user_id):
        raise ValueError("Invalid owner ID.")
    return f"uploads/{user_id}/"


def get_active_settings() -> dict[str, Any]:
    use_case = os.getenv("TRANSLOADIT_RECIPE", "image").strip() or "image"
    storage = os.getenv("TRANSLOADIT_STORAGE", "transloadit-storage").strip() or "transloadit-storage"
    if use_case not in USE_CASE_RECIPES:
        raise HTTPException(status_code=500, detail=f"Unknown TRANSLOADIT_RECIPE: {use_case}")
    if storage not in STORAGE_TARGETS:
        raise HTTPException(status_code=500, detail=f"Unknown TRANSLOADIT_STORAGE: {storage}")
    return {
        "use_case": use_case,
        "storage": storage,
        "recipe": USE_CASE_RECIPES[use_case],
        "target": STORAGE_TARGETS[storage],
        "credentials_name": os.getenv("TRANSLOADIT_STORAGE_CREDENTIALS", "").strip() or None,
    }


def get_client() -> tuple[Transloadit, str]:
    key = os.getenv("TRANSLOADIT_KEY", "").strip()
    secret = os.getenv("TRANSLOADIT_SECRET", "").strip()
    workspace = os.getenv("TRANSLOADIT_WORKSPACE", "").strip()
    if not key or not secret:
        raise HTTPException(
            status_code=500,
            detail="Set TRANSLOADIT_KEY and TRANSLOADIT_SECRET on the server.",
        )
    return Transloadit(key, secret), workspace


def _extract_output_items(data: dict[str, Any], output_steps: list[str]) -> list[dict[str, Any]]:
    """Collect result files emitted by the recipe's producing step(s).

    Transloadit store Robots attach storage metadata (such as ``asset_id``, ``version_id``,
    ``workspace``, ``path``, and ``ssl_url``) onto the producing step's result items.
    """
    results = data.get("results")
    if not isinstance(results, dict):
        return []
    items: list[dict[str, Any]] = []
    for step_name in output_steps:
        step_files = results.get(step_name)
        if isinstance(step_files, list):
            items.extend(item for item in step_files if isinstance(item, dict))
    return items


def _parse_assembly_steps(data: dict[str, Any]) -> dict[str, Any]:
    raw_params = data.get("params")
    if isinstance(raw_params, str):
        try:
            parsed = json.loads(raw_params)
        except ValueError:
            return {}
    elif isinstance(raw_params, dict):
        parsed = raw_params
    else:
        return {}
    steps = parsed.get("steps")
    return steps if isinstance(steps, dict) else {}


class ReceiptRequest(BaseModel):
    assemblyId: str


app = FastAPI(title="Transloadit FastAPI + Uppy Onboarding Example")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/transloadit/config")
def get_config() -> dict[str, Any]:
    settings = get_active_settings()
    recipe = settings["recipe"]
    target = settings["target"]
    ui = UI_PRESENTATION[recipe["id"]]
    return {
        "useCase": recipe["id"],
        "storage": target["id"],
        "storageTitle": target["title"],
        "title": ui["heading"],
        "summary": recipe["summary"],
        "acceptedFileTypes": recipe["acceptedFileTypes"],
        "note": ui["note"],
        "zeroConfig": target["zeroConfig"],
    }


@app.post("/api/transloadit/assembly-options")
def create_assembly_options(request: Request) -> dict[str, str]:
    user_id = get_session_user_id(request)
    if not user_id:
        raise HTTPException(status_code=401, detail="Unauthorized.")

    client, workspace = get_client()
    settings = get_active_settings()
    target = settings["target"]

    if settings["storage"] == "transloadit-storage" and not workspace:
        raise HTTPException(
            status_code=500,
            detail="Set TRANSLOADIT_WORKSPACE to use Transloadit Storage.",
        )
    if target["requiresCredentials"] and not settings["credentials_name"]:
        raise HTTPException(
            status_code=500,
            detail=f"Set TRANSLOADIT_STORAGE_CREDENTIALS to use {target['title']}.",
        )

    steps = compose_onboarding_steps(
        use_case=settings["use_case"],
        storage=settings["storage"],
        path_prefix=user_upload_prefix(user_id),
        credentials_name=settings["credentials_name"],
    )
    return client.calc_signature({"steps": steps})


@app.post("/api/transloadit/receipts")
def verify_receipts(payload: ReceiptRequest, request: Request) -> dict[str, Any]:
    user_id = get_session_user_id(request)
    if not user_id:
        raise HTTPException(status_code=401, detail="Unauthorized.")
    if not SAFE_ID_RE.fullmatch(payload.assemblyId):
        raise HTTPException(status_code=400, detail="Invalid assemblyId.")

    client, workspace = get_client()
    settings = get_active_settings()
    recipe = settings["recipe"]
    target = settings["target"]
    response = client.get_assembly(assembly_id=payload.assemblyId)
    data = response.data
    if data.get("assembly_id") != payload.assemblyId or data.get("ok") != "ASSEMBLY_COMPLETED":
        raise HTTPException(status_code=400, detail="Assembly did not complete.")

    result_files = _extract_output_items(data, recipe["outputSteps"])
    if not result_files:
        raise HTTPException(status_code=400, detail="Assembly produced no stored outputs.")

    expected_prefix = user_upload_prefix(user_id)

    if settings["storage"] == "transloadit-storage":
        if not workspace:
            raise HTTPException(
                status_code=500,
                detail="Set TRANSLOADIT_WORKSPACE to verify Transloadit Storage receipts.",
            )
        # Validate every result atomically before writing any receipt into _RECEIPTS.
        pending: list[tuple[tuple[str, str, str], dict[str, Any]]] = []
        for item in result_files:
            asset_id = item.get("asset_id")
            version_id = item.get("version_id")
            path = item.get("path") or ""
            item_workspace = item.get("workspace")
            if not (asset_id and version_id and item_workspace == workspace):
                raise HTTPException(status_code=403, detail="Invalid or cross-workspace asset.")
            if not path.startswith(expected_prefix):
                raise HTTPException(status_code=403, detail="Assembly does not belong to user.")

            receipt = {
                "asset_id": asset_id,
                "version_id": version_id,
                "workspace": workspace,
                "path": path,
                "mime": item.get("mime") or "",
                "href": f"/api/transloadit/media/{asset_id}?v={version_id}",
                "exportOnly": False,
            }
            pending.append(((user_id, asset_id, version_id), receipt))

        for key, receipt in pending:
            _RECEIPTS[key] = receipt
        return {"assets": [receipt for _, receipt in pending]}

    # External buckets (/s3/store, /cloudflare/store, /google/store):
    # Verify the Assembly's own signed store step matches this user's prefix and destination.
    assembly_steps = _parse_assembly_steps(data)
    stored_step = assembly_steps.get("stored")
    if not isinstance(stored_step, dict):
        raise HTTPException(status_code=403, detail="Assembly did not include a store step.")
    stored_robot = stored_step.get("robot")
    stored_path = stored_step.get("path") or ""
    if stored_robot != target["robot"] or not str(stored_path).startswith(expected_prefix):
        raise HTTPException(status_code=403, detail="Assembly destination does not belong to user.")

    # Private external buckets require provider-specific presigned GET URLs for browser previews.
    # Return verified export metadata (exportOnly: True) rather than assuming public read access.
    verified_exports: list[dict[str, Any]] = []
    for item in result_files:
        name = item.get("name") or item.get("basename") or "output"
        verified_exports.append(
            {
                "path": f"{expected_prefix}{name}",
                "mime": item.get("mime") or "",
                "href": item.get("signed_ssl_url") or None,
                "exportOnly": not bool(item.get("signed_ssl_url")),
            },
        )
    return {"assets": verified_exports}


@app.get("/api/transloadit/media/{asset_id}")
def serve_private_media(asset_id: str, v: str, request: Request) -> RedirectResponse:
    user_id = get_session_user_id(request)
    if not user_id:
        raise HTTPException(status_code=404, detail="Not found.")

    receipt = _RECEIPTS.get((user_id, asset_id, v))
    if receipt is None:
        raise HTTPException(status_code=404, detail="Not found.")

    client, _workspace = get_client()
    expires_at_ms = int((time.time() + 300) * 1000)
    signed_url = client.get_signed_smart_cdn_url(
        workspace=receipt["workspace"],
        template=STORAGE_SERVE_TEMPLATE,
        input=receipt["asset_id"],
        url_params={"v": receipt["version_id"]},
        expires_at_ms=expires_at_ms,
    )
    return RedirectResponse(url=signed_url, status_code=307)
