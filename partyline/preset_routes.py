"""REST routes for attach presets."""

from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from . import preset_import
from .contracts import OkResponse
from .preset_contracts import (
    ImportPreview, ImportResult, PresetExport, PresetImport, PresetIn, PresetResponse, PresetStatus,
)
from .preset_store import InvalidPresetFile
from .preset_toml import check_fields, check_id
from .preset_traits import TRAIT_DEFAULTS, requested_traits


@contextmanager
def _file_errors():
    try:
        yield
    except InvalidPresetFile as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _values(body, stored, adapters):
    # Editing a preset keeps knobs the form didn't send.
    supplied = body.model_dump(exclude_unset=True)
    values = {**body.model_dump(), **stored, **supplied}
    values.pop("id", None)
    values.pop("created_at", None)
    try:
        check_fields(body.title, body.name, values["adapter"], adapters)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    flags = {key: supplied[key] for key in TRAIT_DEFAULTS if key in supplied}
    base = stored if stored.get("adapter") != "raw" else None
    values.update(requested_traits(values["adapter"], flags, base=base))
    return {**values, "title": body.title.strip(), "command": values["command"].strip()}


def presets_router(runtime, adapters) -> APIRouter:
    router = APIRouter()
    store = runtime.db.preset_store
    store.adapters = adapters

    @router.get("/api/presets", response_model=list[PresetResponse])
    def presets():
        return store.list()

    @router.post("/api/presets", response_model=PresetResponse)
    def create_preset(body: PresetIn):
        with _file_errors(), store.edit() as rows:
            return store.put(rows, None, _values(body, {}, adapters))

    @router.get("/api/presets/status", response_model=PresetStatus)
    def status():
        return store.status()

    @router.get("/api/presets/export", response_model=PresetExport)
    def export(ids: Annotated[list[str] | None, Query()] = None):
        selected = None if ids is None else {key.strip() for group in ids for key in group.split(",")}
        with _file_errors():
            return store.export(selected)

    @router.post("/api/presets/import/preview", response_model=ImportPreview)
    def preview(body: PresetImport):
        return preset_import.preview(store, body, adapters)

    @router.post("/api/presets/import", response_model=ImportResult)
    def apply(body: PresetImport):
        with _file_errors():
            return preset_import.apply(store, body, adapters)

    @router.put("/api/presets/{preset_id}", response_model=PresetResponse)
    def update_preset(preset_id: str, body: PresetIn):
        with _file_errors(), store.edit() as rows:
            check_id(preset_id)
            if preset_id not in rows:
                raise HTTPException(404)
            return store.put(rows, preset_id, _values(body, rows[preset_id], adapters))

    @router.delete("/api/presets/{preset_id}", response_model=OkResponse)
    def delete_preset(preset_id: str):
        with _file_errors():
            store.delete(preset_id)
        return {"ok": True}

    return router
