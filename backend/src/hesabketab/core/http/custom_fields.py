"""مسیرهای فیلد سفارشی (۰۲ §۷): تعریف‌ها و طرح JSON هر منبع."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from hesabketab.core.api.custom_fields import (
    CustomFieldDefIn,
    CustomFieldDefOut,
    CustomFieldDefPatch,
    CustomFieldSchemaOut,
    CustomFieldService,
    DataType,
    EntityType,
)
from hesabketab.core.infra.tables_custom_fields import CUSTOM_FIELD_DEF
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_fields = CustomFieldService()
_D = CUSTOM_FIELD_DEF.c

FIELDS = KeysetQuery(
    SortSpec({"position": _D.position, "code": _D.code}, id=_D.id, default="position"),
    FilterSpec(
        {
            "entity_type": choice(_D.entity_type, str),
            "data_type": choice(_D.data_type, DataType),
            "status": choice(_D.status, Literal["active", "deprecated"]),
            "is_indexed": choice(_D.is_indexed, bool),
        }
    ),
)


@router.get("/core/custom-fields", operation_id="core_custom_field_list")
@hk_route(permission="core.custom_field.manage", tx=TxMode.READ)
async def list_fields(uow: Uow, req: Annotated[ListRequest, Depends(FIELDS.request)]) -> Page[CustomFieldDefOut]:
    """Custom field definitions, retired ones included."""
    return await FIELDS.page(uow, _fields.list_fields(), req, CustomFieldDefOut.from_row)


@router.post("/core/custom-fields", operation_id="core_custom_field_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.custom_field.manage", tx=TxMode.WRITE)
async def create_field(uow: Uow, body: CustomFieldDefIn, response: Response) -> CustomFieldDefOut:
    """Add a field to a record type. Its code and type can never change."""
    created = await _fields.define(uow, body)
    response.headers["Location"] = f"/api/v1/core/custom-fields/{created.id}"
    return created


@router.get("/core/custom-fields/schema", operation_id="core_custom_field_schema")
@hk_route(permission="core.custom_field.read", tx=TxMode.READ)
async def get_schema(uow: Uow, entity_type: Annotated[EntityType, Query()]) -> CustomFieldSchemaOut:
    """JSON Schema of the `custom` object of a record type, with only the fields you may see."""
    return CustomFieldSchemaOut(entity_type=entity_type, json_schema=await _fields.schema(uow, entity_type))


@router.get("/core/custom-fields/{id}", operation_id="core_custom_field_get")
@hk_route(permission="core.custom_field.manage", tx=TxMode.READ)
async def get_field(uow: Uow, id: UUID) -> CustomFieldDefOut:
    """One custom field definition."""
    return await _fields.get(uow, id)


@router.patch("/core/custom-fields/{id}", operation_id="core_custom_field_update")
@hk_route(permission="core.custom_field.manage", tx=TxMode.WRITE)
async def update_field(uow: Uow, id: UUID, body: CustomFieldDefPatch, expected_version: IfMatch) -> CustomFieldDefOut:
    """Change a definition. Options can be added, renamed or turned off, never removed."""
    return await _fields.update(uow, id, body, expected_version)
