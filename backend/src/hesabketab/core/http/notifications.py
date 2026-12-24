"""مسیرهای اعلان (۰۲ §۶): صندوق، خواندن، ترجیح و متن قالب. خبر بی‌درنگ از `/events/stream?topics=notification` است."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, status
from pydantic import AwareDatetime

from hesabketab.core.api.notifications import (
    MANAGE_TEMPLATES,
    SELF,
    Channel,
    NotificationMarkIn,
    NotificationMarkOut,
    NotificationOut,
    NotificationPreferencesIn,
    NotificationPreferencesOut,
    NotificationService,
    NotificationTemplateIn,
    NotificationTemplateOut,
    NotificationTemplateService,
)
from hesabketab.core.http.settings import VersionBefore
from hesabketab.core.infra.notifications_runtime import service_lifespan
from hesabketab.core.infra.tables_notifications import NOTIFICATION, NOTIFICATION_TEMPLATE_DEF
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"], lifespan=service_lifespan)
_service = NotificationService()
_templates = NotificationTemplateService()
_N = NOTIFICATION.c
_D = NOTIFICATION_TEMPLATE_DEF.c

Code = Annotated[str, Path(max_length=120, pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")]
Locale = Annotated[Literal["fa-IR", "en-US"], Path()]

INBOX = KeysetQuery(
    SortSpec({"created_at": _N.created_at}, id=_N.id, default="-created_at"),
    FilterSpec(
        {
            "category": choice(_N.category, str),
            "read_at": ranged(_N.read_at, AwareDatetime, nullable=True),
            "created_at": ranged(_N.created_at, AwareDatetime),
        }
    ),
)
TEMPLATES = KeysetQuery(
    SortSpec({"code": _D.code}, id=_D.id, default="code"),
    FilterSpec(
        {
            "category": choice(_D.category, str),
            "channel": choice(_D.channel, Channel),
            "locale": choice(_D.locale, str),
            "overridable": choice(_D.tenant_overridable, bool),
        }
    ),
)


@router.get("/core/notifications", operation_id="core_notification_list")
@hk_route(permission=SELF, tx=TxMode.READ)
async def list_notifications(uow: Uow, req: Annotated[ListRequest, Depends(INBOX.request)]) -> Page[NotificationOut]:
    """Your own inbox, newest first. Unread ones: `read_at__isnull=true`."""
    return await INBOX.page(uow, _service.inbox(uow), req, NotificationOut.from_row)


@router.post("/core/notifications/read", operation_id="core_notification_mark_read")
@hk_route(permission=SELF, tx=TxMode.WRITE)
async def mark_read(uow: Uow, body: NotificationMarkIn) -> NotificationMarkOut:
    """Mark your notifications as read: some of them, or all."""
    return NotificationMarkOut(marked=await _service.mark_read(uow, "all" if body.all else body.ids))


@router.get("/core/notification-preferences", operation_id="core_notification_preference_list")
@hk_route(permission=SELF, tx=TxMode.READ)
async def list_preferences(uow: Uow) -> NotificationPreferencesOut:
    """Which channels each category uses for you. Mandatory categories, like security, have fixed channels."""
    return await _service.preferences(uow)


@router.put("/core/notification-preferences", operation_id="core_notification_preference_update")
@hk_route(permission=SELF, tx=TxMode.WRITE)
async def put_preferences(uow: Uow, body: NotificationPreferencesIn) -> NotificationPreferencesOut:
    """Change the listed channels; the others keep their value. Sending the list you read changes nothing."""
    return await _service.prefer(uow, body)


@router.get("/core/notification-templates", operation_id="core_notification_template_list")
@hk_route(permission=MANAGE_TEMPLATES, tx=TxMode.READ)
async def list_templates(
    uow: Uow, req: Annotated[ListRequest, Depends(TEMPLATES.request)]
) -> Page[NotificationTemplateOut]:
    """Built-in texts, their variables and the text of this workspace."""
    return await TEMPLATES.page(uow, _templates.list_templates(), req, NotificationTemplateOut.from_row)


@router.get("/core/notification-templates/{code}/{channel}/{locale}", operation_id="core_notification_template_get")
@hk_route(permission=MANAGE_TEMPLATES, tx=TxMode.READ)
async def get_template(uow: Uow, code: Code, channel: Channel, locale: Locale) -> NotificationTemplateOut:
    """One text."""
    return await _templates.get(uow, code, channel, locale)


@router.put("/core/notification-templates/{code}/{channel}/{locale}", operation_id="core_notification_template_update")
@hk_route(permission=MANAGE_TEMPLATES, tx=TxMode.WRITE)
async def put_template(
    uow: Uow,
    code: Code,
    channel: Channel,
    locale: Locale,
    body: NotificationTemplateIn,
    expected_version: VersionBefore,
) -> NotificationTemplateOut:
    """Write the text of this workspace. Only `{variable}` names of the template are replaced; there is no logic."""
    return await _templates.put(uow, code, channel, locale, body, expected_version)


@router.delete(
    "/core/notification-templates/{code}/{channel}/{locale}",
    operation_id="core_notification_template_reset",
    status_code=status.HTTP_204_NO_CONTENT,
)
@hk_route(permission=MANAGE_TEMPLATES, tx=TxMode.WRITE)
async def reset_template(uow: Uow, code: Code, channel: Channel, locale: Locale, expected_version: IfMatch) -> None:
    """Return to the built-in text."""
    await _templates.reset(uow, code, channel, locale, expected_version)
