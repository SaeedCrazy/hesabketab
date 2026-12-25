"""نوع و مقدار بُعد (تفصیلی): مرکز هزینه، پروژه، و آنچه ماژول‌های دیگر می‌آورند (۰۳ §۵-۳؛ INV-LED-15، INV-LED-39).

شخص، حساب بانکی و دارایی در ماژول خودشان ویرایش می‌شوند و این‌جا فقط رونوشت کد و نامشان هست. مجوز را فراخوان سنجیده است.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.ledger import DimensionValueMerged
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.access import audited, changed_values, refused, same_version
from hesabketab.ledger.domain.fields import DimensionCode, Identifier, Name
from hesabketab.ledger.infra.company import base_currency_of
from hesabketab.ledger.infra.dimensions import DimensionRepository
from hesabketab.ledger.infra.mapping import MappingRepository

__all__ = [
    "DimensionMergeIn",
    "DimensionService",
    "DimensionTypeIn",
    "DimensionTypeOut",
    "DimensionTypePatch",
    "DimensionValueCreate",
    "DimensionValueIn",
    "DimensionValueOut",
    "DimensionValuePatch",
]

_OWN = "ledger"  # مرکز هزینه، پروژه و نوع‌های کاربر را خود دفتر کل نگه می‌دارد


class DimensionTypeIn(Dto):
    code: Identifier
    name: Name
    slot: Annotated[StrictInt, Field(ge=1, le=6)] = Field(description="Place in the journal line; cannot change later.")
    is_hierarchical: StrictBool = False
    sort_order: Annotated[StrictInt, Field(ge=0, le=10_000)] = 1000


class DimensionTypePatch(Dto):
    name: Name | None = None
    is_active: StrictBool | None = None


class DimensionTypeOut(Dto):
    id: UUID
    code: str
    name: str
    slot: int
    kind: Literal["system", "user"]
    owner_module: str
    is_hierarchical: bool
    is_active: bool
    sort_order: int
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class DimensionValueIn(Dto):
    code: DimensionCode
    name: Name
    company_id: UUID | None = Field(default=None, description="null: every company of the business uses it.")
    parent_id: UUID | None = Field(default=None, description="A group value of the same hierarchical type.")
    is_group: StrictBool = Field(default=False, description="A group collects other values and takes no postings.")


class DimensionValueCreate(DimensionValueIn):
    type_id: UUID


class DimensionValuePatch(Dto):
    code: DimensionCode | None = None
    name: Name | None = None
    parent_id: UUID | None = None
    is_active: StrictBool | None = None


class DimensionMergeIn(Dto):
    winner_id: UUID


class DimensionValueOut(Dto):
    id: UUID
    dimension_type_id: UUID
    code: str
    name: str
    company_id: UUID | None
    parent_id: UUID | None
    is_group: bool
    is_active: bool
    source_module: str
    source_entity_id: UUID | None
    merged_into_id: UUID | None = Field(description="Reports show this value under the one it was merged into.")
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class DimensionService:
    def __init__(self) -> None:
        self._dimensions = DimensionRepository()
        self._mapping = MappingRepository()

    # ------------------------------------------------------------ نوع

    async def get_type(self, uow: UnitOfWork, type_id: UUID) -> DimensionTypeOut:
        return DimensionTypeOut.from_row(await self._type(uow, type_id))

    async def create_type(self, uow: UnitOfWork, cmd: DimensionTypeIn) -> DimensionTypeOut:
        row = await self._dimensions.insert_type(uow, cmd.model_dump() | {"kind": "user", "owner_module": _OWN})
        audited(uow, "ledger.dimension_type.created", row["id"], None, code=row["code"], slot=row["slot"])
        return DimensionTypeOut.from_row(row)

    async def update_type(
        self, uow: UnitOfWork, type_id: UUID, cmd: DimensionTypePatch, row_version: int
    ) -> DimensionTypeOut:
        """نام هر نوع عوض می‌شود («مرکز هزینه» یا «شعبهٔ فروش»)؛ خاموش کردن نوع ماژول دیگر کار همان ماژول است."""
        before = await self._dimensions.type(uow, type_id, lock=True)
        if before is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        same_version(before, row_version)
        values = cmd.model_dump(exclude_unset=True)
        if cleared := sorted(name for name, value in values.items() if value is None):
            raise refused(f"/{cleared[0]}", ErrorCode.VALIDATION_MISSING)
        changed = changed_values(before, values)
        if not changed:
            return DimensionTypeOut.from_row(before)
        if "is_active" in changed and before["owner_module"] != _OWN:
            raise self._elsewhere(before["owner_module"])
        if changed.get("is_active") is False and (count := await self._dimensions.accounts_requiring(uow, type_id)):
            raise ProblemError(ErrorCode.LEDGER_DIMENSION_TYPE_REQUIRED, params={"accounts": count})
        row = await self._dimensions.update_type(uow, type_id, changed, row_version)
        audited(uow, "ledger.dimension_type.updated", type_id, None, changes={n: (before[n], row[n]) for n in changed})
        return DimensionTypeOut.from_row(row)

    # ------------------------------------------------------------ مقدار

    async def get_value(self, uow: UnitOfWork, value_id: UUID) -> DimensionValueOut:
        return DimensionValueOut.from_row(await self._value(uow, value_id))

    async def find_value(self, uow: UnitOfWork, value_id: UUID) -> DimensionValueOut | None:
        row = await self._dimensions.value(uow, value_id)
        return None if row is None else DimensionValueOut.from_row(row)

    async def ensure_value(
        self,
        uow: UnitOfWork,
        *,
        type_code: str,
        source_module: str,
        entity_id: UUID,
        code: str,
        name: str,
        company_id: UUID | None = None,
    ) -> UUID:
        """مقدار بُعد یک رکورد ماژول دیگر؛ بار دوم همان را برمی‌گرداند. رکوردی که ادغام شده مقدار برنده را می‌دهد."""
        kind = await self._dimensions.type_by_code(uow, type_code)
        if kind is None:
            raise LookupError(f"dimension type {type_code!r} is not provisioned for this tenant")
        if kind["owner_module"] != source_module:
            raise ValueError(f"dimension type {type_code!r} belongs to {kind['owner_module']}, not {source_module}")
        row = await self._dimensions.of_entity(uow, kind["id"], source_module, entity_id)
        if row is None:
            values = {
                "dimension_type_id": kind["id"],
                "code": code,
                "name": name,
                "company_id": company_id,
                "source_module": source_module,
                "source_entity_id": entity_id,
            }
            await self._dimensions.insert_entity_value(uow, values)
            row = await self._dimensions.of_entity(uow, kind["id"], source_module, entity_id)
            if row is None:
                raise LookupError(f"dimension value of {source_module} {entity_id} is not visible after the insert")
        effective: UUID = row["merged_into_id"] or row["id"]
        return effective

    async def create_value(self, uow: UnitOfWork, cmd: DimensionValueCreate) -> UUID:
        """مرکز هزینه، پروژه یا مقدار نوع کاربر."""
        kind = await self._type(uow, cmd.type_id)
        if kind["owner_module"] != _OWN:
            raise self._elsewhere(kind["owner_module"])
        if not kind["is_active"]:
            raise ProblemError(ErrorCode.LEDGER_DIMENSION_INVALID)
        if not kind["is_hierarchical"] and (cmd.is_group or cmd.parent_id is not None):
            raise refused("/is_group" if cmd.is_group else "/parent_id", ErrorCode.LEDGER_DIMENSION_INVALID)
        if cmd.company_id is not None and await base_currency_of(uow, cmd.company_id) is None:
            raise refused("/company_id", ErrorCode.REFERENCE_NOT_FOUND)
        if cmd.parent_id is not None:
            await self._dimensions.lock_tree(uow, cmd.type_id)  # والد در همین لحظه ادغام یا خاموش نشود
            await self._check_parent(uow, cmd.type_id, cmd.parent_id, cmd.company_id)
        values = cmd.model_dump(exclude={"type_id"}) | {
            "dimension_type_id": cmd.type_id,
            "source_module": _OWN,
        }
        row = await self._dimensions.insert_value(uow, values)
        audited(
            uow, "ledger.dimension_value.created", row["id"], row["company_id"], type=kind["code"], code=row["code"]
        )
        value_id: UUID = row["id"]
        return value_id

    async def update_value(
        self, uow: UnitOfWork, value_id: UUID, cmd: DimensionValuePatch, row_version: int
    ) -> DimensionValueOut:
        before = await self._own_value(uow, value_id)
        await self._dimensions.lock_tree(uow, before["dimension_type_id"])
        before = await self._own_value(uow, value_id)
        same_version(before, row_version)
        values = cmd.model_dump(exclude_unset=True)
        if cleared := sorted(name for name, value in values.items() if value is None and name != "parent_id"):
            raise refused(f"/{cleared[0]}", ErrorCode.VALIDATION_MISSING)
        changed = changed_values(before, values)
        if not changed:
            return DimensionValueOut.from_row(before)
        if changed.get("is_active") and before["merged_into_id"] is not None:  # ادغام برگشت ندارد
            raise refused("/is_active", ErrorCode.LEDGER_DIMENSION_INVALID)
        if changed.get("is_active") is False:
            await self._not_a_default(uow, value_id)
            if children := await self._dimensions.active_children(uow, value_id):
                raise ProblemError(ErrorCode.LEDGER_DIMENSION_HAS_CHILDREN, params={"children": children})
        parent_id = changed.get("parent_id", before["parent_id"])
        if parent_id is not None and ("parent_id" in changed or changed.get("is_active")):
            pointer = "/parent_id" if "parent_id" in changed else "/is_active"
            await self._check_parent(uow, before["dimension_type_id"], parent_id, before["company_id"], pointer)
            if await self._dimensions.is_below(uow, parent_id, value_id):
                raise refused("/parent_id", ErrorCode.LEDGER_DIMENSION_INVALID)
        row = await self._dimensions.update_value(uow, value_id, changed, row_version)
        changes = {name: (before[name], row[name]) for name in changed}
        audited(uow, "ledger.dimension_value.updated", value_id, row["company_id"], changes=changes)
        return DimensionValueOut.from_row(row)

    async def rename(self, uow: UnitOfWork, value_id: UUID, name: str, *, code: str | None = None) -> None:
        """نام (و کد) تازهٔ رکورد ماژول صاحب. تحویل دوبارهٔ همان رویداد چیزی عوض نمی‌کند."""
        row = await self._value(uow, value_id)
        values = {"name": name} | ({} if code is None else {"code": code})
        if changed := changed_values(row, values):
            await self._dimensions.set_value(uow, value_id, changed)

    async def merge(self, uow: UnitOfWork, loser_id: UUID, winner_id: UUID) -> None:
        """بازنده و هرچه پیش‌تر در آن ادغام شده زیر برنده می‌روند؛ سندها دست نمی‌خورند و گزارش هر دو را یکی می‌بیند.

        برنده اگر خودش ادغام شده باشد، مقصد نهایی‌اش برنده است. تکرار همان ادغام بی‌اثر است؛ ادغام دو مقدار از دو نوع،
        در خود یا روی مقدار شرکت دیگر رد می‌شود. قاعده‌ای که فقط برای بازنده بود دیگر به هیچ سندی نمی‌خورد؛ کلیدهایش در
        ممیزی می‌آید (`rule_keys`).
        """
        loser = await self._value(uow, loser_id)
        await self._dimensions.lock_tree(uow, loser["dimension_type_id"])
        rows = await self._dimensions.lock_values(uow, loser_id, winner_id)
        if winner_id not in rows:
            raise refused("/winner_id", ErrorCode.REFERENCE_NOT_FOUND)
        loser, winner = rows[loser_id], rows[winner_id]
        if winner["merged_into_id"] is not None:
            target = await self._value(uow, winner["merged_into_id"])
            if target["id"] == loser_id:  # B در A ادغام شده و حالا A در B خواسته‌اند: حلقه
                raise refused("/winner_id", ErrorCode.LEDGER_DIMENSION_MERGE_CHAIN)
            winner = target
        if loser["merged_into_id"] == winner["id"]:
            return
        if loser["merged_into_id"] is not None:
            raise ProblemError(ErrorCode.LEDGER_DIMENSION_MERGE_CHAIN)
        same = winner["dimension_type_id"] == loser["dimension_type_id"] and winner["is_group"] == loser["is_group"]
        shared = winner["company_id"] in {None, loser["company_id"]}
        if loser_id == winner["id"] or not same or not shared:
            raise refused("/winner_id", ErrorCode.LEDGER_DIMENSION_INVALID)
        if loser["is_group"] and await self._dimensions.is_below(uow, winner["id"], loser_id):
            raise refused("/winner_id", ErrorCode.LEDGER_DIMENSION_INVALID)
        if not winner["is_active"]:  # پیش‌فرض قاعده با برنده در سند می‌نشیند، پس برندهٔ خاموش سند بعدی را رد می‌کرد
            await self._not_a_default(uow, loser_id)
        await self._dimensions.adopt_children(uow, loser_id, winner["id"])
        await self._dimensions.merge(uow, loser_id, winner["id"])
        uow.record_event(
            DimensionValueMerged(loser_id=loser_id, winner_id=winner["id"]),
            aggregate_type="ledger.dimension_value",
            aggregate_id=loser_id,
            company_id=loser["company_id"],
        )
        details: dict[str, Any] = {"winner_id": winner["id"]}
        if orphaned := await self._mapping.keys_conditioned_on(uow, loser_id):
            details["rule_keys"] = orphaned
        audited(uow, "ledger.dimension_value.merged", loser_id, loser["company_id"], **details)

    async def merge_own(self, uow: UnitOfWork, loser_id: UUID, winner_id: UUID) -> DimensionValueOut:
        """ادغام به خواست کاربر: فقط مقدارهای خود دفتر کل؛ دو شخص تکراری در بخش اشخاص ادغام می‌شوند.

        قاعدهٔ نگاشتی که فقط برای بازنده است اول باید عوض شود؛ وگرنه سندهای بعدی بی‌صدا به حساب پیش‌فرض می‌رفتند.
        """
        loser = await self._own_value(uow, loser_id)
        await self._dimensions.lock_tree(uow, loser["dimension_type_id"])
        if loser["merged_into_id"] is None and (keys := await self._mapping.keys_conditioned_on(uow, loser_id)):
            raise ProblemError(ErrorCode.LEDGER_DIMENSION_MAPPED, params={"keys": keys})
        winner = await self._dimensions.value(uow, winner_id)
        if winner is not None and winner["merged_into_id"] is None and not winner["is_active"]:
            raise refused("/winner_id", ErrorCode.LEDGER_DIMENSION_INVALID)
        await self.merge(uow, loser_id, winner_id)
        return await self.get_value(uow, loser_id)

    # ------------------------------------------------------------ درون سرویس

    async def _type(self, uow: UnitOfWork, type_id: UUID) -> RowMapping:
        row = await self._dimensions.type(uow, type_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _value(self, uow: UnitOfWork, value_id: UUID) -> RowMapping:
        row = await self._dimensions.value(uow, value_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _own_value(self, uow: UnitOfWork, value_id: UUID) -> RowMapping:
        row = await self._value(uow, value_id)
        if row["source_module"] != _OWN:
            raise self._elsewhere(row["source_module"])
        return row

    async def _check_parent(
        self, uow: UnitOfWork, type_id: UUID, parent_id: UUID, company_id: UUID | None, pointer: str = "/parent_id"
    ) -> None:
        """والد، گروه فعال همان نوع است و هر شرکتی که فرزند را می‌بیند آن را هم می‌بیند."""
        parent = await self._dimensions.value(uow, parent_id)
        if parent is None or parent["dimension_type_id"] != type_id:
            raise refused(pointer, ErrorCode.REFERENCE_NOT_FOUND)
        if not parent["is_group"] or not parent["is_active"] or parent["company_id"] not in {None, company_id}:
            raise refused(pointer, ErrorCode.LEDGER_DIMENSION_INVALID)

    async def _not_a_default(self, uow: UnitOfWork, value_id: UUID) -> None:
        """مقداری که قاعدهٔ نگاشتی آن را پیش‌فرض می‌گذارد خاموش نمی‌شود؛ وگرنه سند بعدی آن قاعده رد می‌شد."""
        if keys := await self._mapping.keys_defaulting_to(uow, value_id):
            raise ProblemError(ErrorCode.LEDGER_DIMENSION_MAPPED, params={"keys": keys})

    @staticmethod
    def _elsewhere(module: str) -> ProblemError:
        return ProblemError(ErrorCode.LEDGER_DIMENSION_MANAGED_ELSEWHERE, params={"module": module})
