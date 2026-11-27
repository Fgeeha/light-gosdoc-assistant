"""Подключение к БД и модели."""

from collections.abc import Iterator
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, String, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.config import get_settings

_url = get_settings().database_url
engine = create_engine(
    _url,
    pool_pre_ping=True,
    connect_args={"check_same_thread": False} if _url.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(100))
    is_admin: Mapped[bool] = mapped_column(default=False)
    # Юрист ведёт справочник актов, но не управляет учётными записями.
    is_lawyer: Mapped[bool] = mapped_column(default=False)
    # Заявка со страницы входа, по которой администратор ещё не принял решение.
    is_pending: Mapped[bool] = mapped_column(default=False)
    is_active: Mapped[bool] = mapped_column(default=True)
    # Увеличивается при смене пароля и выходе — старые сессии перестают действовать.
    token_version: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class Norm(Base):
    """Запись справочника актов. Вся запись хранится в JSON-поле data (см. docs/NORMS.md)."""

    __tablename__ = "norms"

    norm_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)


class NormChange(Base):
    """Журнал правок справочника: кто, когда и что изменил. Записи только добавляются."""

    __tablename__ = "norm_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    norm_id: Mapped[str] = mapped_column(String(64), index=True)
    # Логин, а не ссылка на users: история не должна пропадать вместе с учётной записью.
    changed_by: Mapped[str] = mapped_column(String(64))
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    before: Mapped[dict] = mapped_column(JSON)
    after: Mapped[dict] = mapped_column(JSON)


def get_db() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session


def init_db() -> None:
    # ponytail: create_all вместо миграций; подключить Alembic при первом изменении схемы.
    Base.metadata.create_all(engine)
    # ponytail: признаки, добавленные после первого релиза, дописываются в старую БД вручную;
    # правка сложнее новой булевой колонки — повод подключить Alembic.
    existing = {c["name"] for c in inspect(engine).get_columns("users")}
    with engine.begin() as conn:
        for column in ("is_lawyer", "is_pending"):
            if column not in existing:
                conn.execute(
                    text(f"ALTER TABLE users ADD COLUMN {column} BOOLEAN NOT NULL DEFAULT FALSE")
                )
