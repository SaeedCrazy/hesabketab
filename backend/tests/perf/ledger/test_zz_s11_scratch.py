from datetime import timedelta
from tests.support.closing import bulk_vouchers
from tests.support.ledger import NOWRUZ_1405
from tests.support.database import clone_database, drop_database
import pytest, psycopg
pytestmark = [pytest.mark.db, pytest.mark.serial]
async def test_measure(books, db_router):
    for m in range(6):
        bulk_vouchers(books,8000,NOWRUZ_1405+timedelta(days=31*m),31)
    await db_router.dispose()
    drop_database("s11_scratch")
    with psycopg.connect("postgresql://postgres:postgres@localhost:5433/postgres",autocommit=True) as c:
        c.execute("select pg_terminate_backend(pid) from pg_stat_activity where datname=%s",(books.db.name,))
    clone_database(books.db.name,"s11_scratch")
