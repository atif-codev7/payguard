import os
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy import event

# Respect an externally configured database (e.g., PostgreSQL in CI) or fall back to SQLite.
TEST_DATABASE_URL = (
    os.environ.get("TEST_DATABASE_URL")
    or os.environ.get("DATABASE_URL")
    or "sqlite+aiosqlite:///./test_payguard.db"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("USE_MOCK_REDIS", "true")
os.environ.setdefault("DISABLE_RATE_LIMIT", "true")
os.environ.setdefault("PAYGUARD_API_KEY", "test-payguard-api-key")

from app.config import settings
settings.DATABASE_URL = TEST_DATABASE_URL
settings.DISABLE_RATE_LIMIT = os.environ["DISABLE_RATE_LIMIT"].lower() in ("true", "1", "t")
settings.USE_MOCK_REDIS = os.environ["USE_MOCK_REDIS"].lower() in ("true", "1", "t")
settings.API_KEY = os.environ["PAYGUARD_API_KEY"]

from app.main import app
from app.database import Base, get_db
from app.services.account_service import account_service

is_sqlite = TEST_DATABASE_URL.startswith("sqlite")

if is_sqlite:
    test_engine = create_async_engine(
        TEST_DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 60.0},
        poolclass=NullPool,
        echo=False,
    )

    @event.listens_for(test_engine.sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=60000")
        cursor.close()
else:
    # NullPool ensures each async session gets a fresh asyncpg connection on the
    # active pytest-asyncio event loop while exercising real PostgreSQL row locks.
    test_engine = create_async_engine(
        TEST_DATABASE_URL,
        poolclass=NullPool,
        echo=False,
    )

TestAsyncSessionLocal = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


@pytest_asyncio.fixture(scope="session", autouse=True)
async def prepare_database():
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    async with TestAsyncSessionLocal() as session:
        await account_service.seed_demo_accounts(session)

    yield

    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await test_engine.dispose()
    if is_sqlite and os.path.exists("./test_payguard.db"):
        try:
            os.remove("./test_payguard.db")
        except Exception:
            pass


@pytest_asyncio.fixture(autouse=True)
async def reset_rate_limiter_client():
    from app.services.rate_limiter import rate_limiter
    rate_limiter._redis = None
    yield
    if rate_limiter._redis is not None:
        try:
            await rate_limiter._redis.aclose()
        except Exception:
            pass
        rate_limiter._redis = None


@pytest_asyncio.fixture
async def db_session():
    async with TestAsyncSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def client():
    async def override_get_db():
        async with TestAsyncSessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"X-API-Key": settings.API_KEY},
    ) as ac:
        yield ac

    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def unauth_client():
    async def override_get_db():
        async with TestAsyncSessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac

    app.dependency_overrides.clear()
