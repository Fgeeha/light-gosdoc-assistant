"""Настройки приложения из переменных окружения."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://gosdoc:gosdoc@db:5432/gosdoc"
    secret_key: str = Field(min_length=32)
    session_ttl_minutes: int = 12 * 60
    cookie_secure: bool = False
    # Swagger и схема API открыты без входа — включать только для разработки.
    docs_enabled: bool = False

    # Заявки на регистрацию со страницы входа; учётная запись закрыта, пока её не одобрит
    # администратор. false — учётные записи заводит только администратор.
    registration_enabled: bool = True

    # Первый администратор создаётся при старте, если пользователей нет.
    admin_username: str | None = None
    admin_password: str | None = None

    # Любой OpenAI-совместимый сервер: Ollama, vLLM, llama.cpp, LM Studio, облако.
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "local"
    llm_model: str = "qwen3:14b"
    llm_temperature: float = 0.2
    llm_timeout_seconds: float = 600
    # Одновременных запросов к модели; остальные ждут очереди (обычно один GPU).
    llm_max_concurrency: int = Field(default=2, ge=1)
    # true, если шаблон модели сам открывает <think> и в ответ приходит только «…</think>ответ».
    llm_think_prefilled: bool = False
    # Дополнительные поля тела запроса, например {"reasoning_effort": "none"}.
    llm_extra_body: dict = {}


@lru_cache
def get_settings() -> Settings:
    return Settings()
