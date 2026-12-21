"""Load the portable onboarding recipe catalog exported from API2 and compose Assembly steps."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

CATALOG_PATH = Path(__file__).resolve().parent / "onboarding_recipes.json"
CATALOG: dict[str, Any] = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))

USE_CASE_RECIPES: dict[str, dict[str, Any]] = {
    entry["id"]: entry for entry in CATALOG["useCases"]
}
STORAGE_TARGETS: dict[str, dict[str, Any]] = {
    entry["id"]: entry for entry in CATALOG["storageTargets"]
}

# Python UI presentation copy (kept separate from the portable API2 Robot steps).
UI_PRESENTATION: dict[str, dict[str, str]] = {
    "image": {
        "heading": "Upload an image",
        "note": "PNG, JPEG, or WebP — resized to 640px WebP",
    },
    "video": {
        "heading": "Upload a video",
        "note": "MP4, MOV, or WebM — encoded to 720p web MP4",
    },
    "document": {
        "heading": "Generate PDF page previews",
        "note": "One PDF document — generates up to 6 PNG page previews",
    },
    "audio": {
        "heading": "Encode audio with waveform",
        "note": "One audio file (WAV, MP3, M4A, or OGG) — encodes MP3 + waveform PNG",
    },
    "ai-bgremove": {
        "heading": "Remove image background",
        "note": "PNG, JPEG, or WebP — removes background to transparent PNG with AI",
    },
}


def compose_onboarding_steps(
    use_case: str = "image",
    storage: str = "transloadit-storage",
    path_prefix: str = "uploads/",
    credentials_name: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Compose portable Assembly steps for any (use_case, storage) combination."""
    recipe = USE_CASE_RECIPES.get(use_case)
    if recipe is None:
        raise ValueError(f"Unsupported onboarding use_case: {use_case!r}")
    target = STORAGE_TARGETS.get(storage)
    if target is None:
        raise ValueError(f"Unsupported onboarding storage target: {storage!r}")

    prefix = path_prefix if (not path_prefix or path_prefix.endswith("/")) else f"{path_prefix}/"
    output_steps = recipe["outputSteps"]
    use_value = output_steps[0] if len(output_steps) == 1 else list(output_steps)

    stored_step: dict[str, Any] = {
        "robot": target["robot"],
        "use": use_value,
        "path": f"{prefix}${{file.id}}.{recipe['outputExtension']}",
        **copy.deepcopy(target["storeStepDefaults"]),
        "result": True,
    }
    if target["requiresCredentials"]:
        creds = (credentials_name or "").strip() or target["defaultCredentialsPlaceholder"]
        if creds:
            stored_step["credentials"] = creds

    steps = copy.deepcopy(recipe["processingSteps"])
    steps["stored"] = stored_step
    return steps
