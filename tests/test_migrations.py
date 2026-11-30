import sqlalchemy as sa
from alembic.config import Config

from alembic import command
from app.database import Base


def test_alembic_upgrade_creates_exactly_the_model_schema(tmp_path):
    url = f"sqlite:///{tmp_path / 'mig.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    insp = sa.inspect(sa.create_engine(url))
    tables = set(insp.get_table_names()) - {"alembic_version"}
    assert tables == set(Base.metadata.tables)
    for t in Base.metadata.tables.values():
        assert {c["name"] for c in insp.get_columns(t.name)} == {c.name for c in t.columns}, t.name
    command.downgrade(cfg, "base")
    assert set(sa.inspect(sa.create_engine(url)).get_table_names()) == {"alembic_version"}


def test_upgrade_from_v1_keeps_every_row_and_ignores_legacy_placeholders(tmp_path):
    """A v1 database (revision 0001, with data and unconfirmed opening rows) upgrades without losing anything."""
    import datetime as dt

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from app.database import get_db, make_engine
    from app.main import app
    from app.security import require_auth

    url = f"sqlite:///{tmp_path / 'v1.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "0001")
    eng = sa.create_engine(url)
    now = dt.datetime(2026, 11, 24, 6, 0)
    with eng.begin() as c:
        c.execute(sa.text("insert into fish(id,name,is_active) values (1,'Rohu',1),(2,'Katla',1)"))
        c.execute(sa.text("insert into supplier(id,name,is_active) values (1,'S1',1)"))
        c.execute(sa.text("insert into hotel(id,name,is_active) values (1,'H1',1)"))
        c.execute(sa.text("insert into hotel_rate(hotel_id,fish_id,rate) values (1,1,240)"))
        c.execute(sa.text("insert into journal(id,business_date,status,cash_amount,upi_amount,created_at,closed_at) values "
                          "(1,'2026-11-24','closed',500,100,:n,:n),(2,'2026-11-25','open',null,null,:n,null)"), {"n": now})
        c.execute(sa.text("insert into opening_stock(journal_id,fish_id,quantity,confirmed) values "
                          "(1,1,20,1),(1,2,0,1),(2,1,null,0),(2,2,null,0)"))
        c.execute(sa.text("insert into closing_stock(journal_id,fish_id,quantity) values (1,1,5),(1,2,0)"))
        c.execute(sa.text("insert into purchase(journal_id,supplier_id,fish_id,quantity,rate,amount,paid_now,payment_mode,due_created)"
                          " values (1,1,1,10,100,1000,400,'cash',600)"))
        c.execute(sa.text("insert into supplier_payment(supplier_id,journal_id,purchase_id,amount,payment_mode,payment_date,created_at)"
                          " values (1,1,1,400,'cash','2026-11-24',:n)"), {"n": now})
        c.execute(sa.text("insert into hotel_sale(journal_id,hotel_id,fish_id,quantity,rate,rate_overridden,amount) values (1,1,1,5,240,0,1200)"))
    command.upgrade(cfg, "head")
    with eng.connect() as c:
        for table, n in (("fish", 2), ("journal", 2), ("opening_stock", 4), ("closing_stock", 2), ("purchase", 1),
                         ("supplier_payment", 1), ("hotel_sale", 1)):
            assert c.execute(sa.text(f"select count(*) from {table}")).scalar() == n, table

    engine = make_engine(url)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _db():
        with Session() as db:
            yield db

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_auth] = lambda: None
    try:
        c = TestClient(app)
        d1 = c.get("/api/v1/journals/1").json()
        assert d1["status"] == "closed" and d1["purchases"]["totals"]["total_paid_now"] == 400
        assert d1["stock"]["rows"][1]["fish_name"] == "Rohu" and d1["money"]["total"] == 600
        d2 = c.get("/api/v1/journals/2").json()
        assert d2["stock"]["rows"] == []  # legacy unconfirmed placeholders are not stock
        assert c.get("/api/v1/accounts/suppliers").json()[0]["outstanding"] == 600
        assert c.get("/api/v1/accounts/hotels").json()[0]["outstanding"] == 1200
        assert c.post("/api/v1/journals", json={"business_date": "2026-11-26"}).json()["code"] == "older_open_journal"
        assert c.get("/api/v1/journals/open").json()["open_journals"][0]["id"] == 2
    finally:
        app.dependency_overrides.clear()


def test_models_and_migrations_have_no_drift(tmp_path):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    url = f"sqlite:///{tmp_path / 'drift.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    with sa.create_engine(url).connect() as c:
        assert compare_metadata(MigrationContext.configure(c), Base.metadata) == []
