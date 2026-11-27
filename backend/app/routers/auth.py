import threading
import time

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.audit import audit, client_ip
from app.config import get_settings
from app.db import User
from app.schemas import LoginIn, PasswordChange, RegisterIn, UserOut
from app.security import (
    COOKIE_NAME,
    DB,
    CurrentUser,
    hash_password,
    set_session_cookie,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Защита учётной записи от перебора независимо от того, сколько адресов у атакующего.
# ponytail: счётчик в памяти процесса — сбрасывается при рестарте, у каждого воркера свой.
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
MAX_TRACKED = 10_000  # перебор по случайным логинам не должен съесть память
# Логин → время попыток без успешного входа. Порядок вставки = давность последней попытки.
_failures: dict[str, list[float]] = {}
_lock = threading.Lock()  # вход — синхронный обработчик, вызовы идут из пула потоков
# Регистрация открыта без входа: потолок нерассмотренных заявок не даёт забить ими таблицу.
MAX_PENDING = 200


def _reserve_attempt(name: str) -> bool:
    """Учесть попытку входа заранее; False — лимит исчерпан.

    Проверка и учёт под одной блокировкой: иначе параллельные запросы проходят проверку раньше,
    чем записан хоть один отказ. Успешный вход стирает счётчик (_forget).
    """
    now = time.monotonic()
    with _lock:
        recent = [t for t in _failures.pop(name, []) if now - t < LOCK_SECONDS]
        if len(recent) >= MAX_FAILURES:
            _failures[name] = recent
            return False
        _failures[name] = [*recent, now]
        while len(_failures) > MAX_TRACKED:
            _failures.pop(next(iter(_failures)))  # вытесняем логин, давно не встречавшийся
        return True


def _forget(name: str) -> None:
    with _lock:
        _failures.pop(name, None)


@router.post("/login", response_model=UserOut)
def login(body: LoginIn, request: Request, response: Response, db: DB) -> User:
    login_name = body.username.strip().lower()
    ip = client_ip(request)
    # Ответ одинаков для существующих и несуществующих логинов — не раскрывает, кто есть в системе.
    if not _reserve_attempt(login_name):
        audit.warning("Вход заблокирован после неудачных попыток: %r, адрес %s", login_name, ip)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Слишком много неудачных попыток входа. Повторите через 15 минут",
        )
    # В старой БД могут быть «Admin» и «admin»: точное совпадение имеет приоритет.
    user = db.scalar(
        select(User)
        .where(func.lower(User.username) == login_name)
        .order_by((User.username == body.username.strip()).desc(), User.id)
        .limit(1)
    )
    if not verify_password(body.password, user.password_hash if user else None) or user is None:
        audit.warning("Неудачный вход: %r, адрес %s", login_name, ip)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверный логин или пароль")
    if not user.is_active:
        audit.warning("Вход в заблокированную учётную запись: %r, адрес %s", user.username, ip)
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Заявка ещё не одобрена администратором"
            if user.is_pending
            else "Учётная запись заблокирована",
        )
    _forget(login_name)
    audit.info("Вход: %r, адрес %s", user.username, ip)
    set_session_cookie(response, user)
    return user


@router.get("/registration")
def registration_status() -> dict[str, bool]:
    """Открыт ли приём заявок — страница входа прячет форму, если нет."""
    return {"enabled": get_settings().registration_enabled}


@router.post("/register", status_code=status.HTTP_202_ACCEPTED)
def register(body: RegisterIn, request: Request, db: DB) -> dict[str, str]:
    """Заявка на учётную запись: создаётся закрытой, доступ открывает администратор."""
    if not get_settings().registration_enabled:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Регистрация отключена администратором")
    paused = HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Приём заявок приостановлен — обратитесь к администратору",
    )
    # Пока нет администратора, одобрять заявки некому, а непустая таблица пользователей
    # помешала бы создать первого администратора при старте (main.bootstrap_admin).
    if db.scalar(select(User.id).where(User.is_admin).limit(1)) is None:
        raise paused
    if db.scalar(select(func.count()).select_from(User).where(User.is_pending)) >= MAX_PENDING:
        audit.warning("Заявка отклонена: слишком много нерассмотренных заявок")
        raise paused
    # Хеш считается до проверки логина, а ответ одинаков для занятого и свободного логина:
    # сама форма не подсказывает, какие учётные записи существуют. Полностью это не скрыть —
    # вход с только что отправленными логином и паролем различит заявку (403) и чужую
    # запись (401); каждая такая проверка стоит заявки из MAX_PENDING и записи в журнале.
    password_hash = hash_password(body.password)
    ip = client_ip(request)
    created = False
    if not db.scalar(select(User.id).where(func.lower(User.username) == body.username.lower())):
        db.add(
            User(
                username=body.username,
                full_name=body.full_name.strip(),
                password_hash=password_hash,
                is_active=False,
                is_pending=True,
            )
        )
        try:
            db.commit()
            created = True
        except IntegrityError:  # тот же логин создан параллельным запросом
            db.rollback()
    if created:
        audit.info("Заявка на регистрацию: %r, адрес %s", body.username, ip)
    else:
        audit.warning("Заявка на занятый логин: %r, адрес %s", body.username, ip)
    return {"detail": "Заявка принята. Войти можно после одобрения администратором"}


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(body: PasswordChange, user: CurrentUser, response: Response, db: DB) -> None:
    # Тот же счётчик, что у входа: украденная сессия не даёт перебирать текущий пароль.
    name = user.username.lower()
    if not _reserve_attempt(name):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Слишком много неудачных попыток. Повторите через 15 минут",
        )
    if not verify_password(body.current_password, user.password_hash):
        audit.warning("Неудачная смена пароля: %r", user.username)
        # Не 401: сессия действительна, выбрасывать пользователя на страницу входа незачем.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Текущий пароль указан неверно")
    _forget(name)
    user.password_hash = hash_password(body.new_password)
    user.token_version += 1  # завершает сессии на других устройствах
    db.commit()
    audit.info("Смена пароля: %r", user.username)
    set_session_cookie(response, user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(user: CurrentUser, response: Response, db: DB) -> None:
    user.token_version += 1
    db.commit()
    audit.info("Выход: %r", user.username)
    response.delete_cookie(COOKIE_NAME)


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> User:
    return user
