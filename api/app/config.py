"""All settings come from environment variables (or api/.env locally). Nothing secret is hard-coded."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

API_DIR = Path(__file__).resolve().parent.parent          # .../maincodebase/api
REPO_DIR = API_DIR.parent                                  # .../maincodebase


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=API_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "local"                 # local | prod
    demo_mode: bool = True                 # enables simulated clock + /demo routes

    database_url: str = ""                 # Neon DIRECT connection string
    db_pool_max: int = 5

    groq_api_key: str = ""
    gemini_api_key: str = ""
    groq_main_model: str = "openai/gpt-oss-120b"
    groq_small_model: str = "openai/gpt-oss-20b"
    gemini_model: str = "gemini-2.5-flash"     # check the exact name in AI Studio; change via env var

    jwt_secret: str = "dev-only-change-me"
    jwt_minutes: int = 120
    mcp_admin_key: str = ""

    cors_origins: str = "http://localhost:3000"
    models_dir: Path = REPO_DIR / "models"

    run_background_loops: bool = True      # job loop, outbox, herald inside the API process


@lru_cache
def settings() -> Settings:
    return Settings()
