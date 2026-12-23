"""قراردادهای مشترک بین ماژول‌ها و بین صفحه‌ها (۰۱ D-01، §۵-۱): بستهٔ برگ و فقط Pydantic.

هیچ چیزی از `hesabketab` (حتی kernel) و هیچ کتابخانهٔ زیرساختی (SQLAlchemy، FastAPI، psycopg، …) را import نمی‌کند
(قراردادهای backend/.importlinter). `dto.Dto` پایهٔ همهٔ DTOهاست. زیربسته‌ها:

- `events`: پاکت رویداد (`EventEnvelope`) و پایهٔ payload (`DomainEvent`) — فاز ۰؛ `events/<module>.py` با هر ماژول.
- `control`: DTOهای کانال کنترل، `TenantDesiredState` (`hkstate/1`) و `RoutingSnapshot` — فاز ۱ (حداقلی) و ۸.
- `uplink`: دسته‌های uplink (مصرف، سلامت، فهرست ورود) — فاز ۱ و ۸.
- `sync`: پیام‌های همگام‌سازی صندوق آفلاین — فاز ۴.
- `ports`: درگاه‌های بی‌حالت، مثل `ports.llm.LlmCompletionPort` (R-AI) — فاز ۹.
"""
