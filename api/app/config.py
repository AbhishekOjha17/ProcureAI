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
    db_pool_max: int = 10
    bid_inbox: bool = True           # read bid PDFs that arrive by email (subject has bid/quotation/offer, or label "Bids")
    auto_migrate: bool = True        # apply schema.sql at start-up (safe to re-run)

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

    # --- integrations (all optional: without a key the feature reports "not configured", nothing crashes)
    tavily_api_key: str = ""               # web search + page extraction
    e2b_api_key: str = ""                  # cloud sandbox for agent-written scripts
    gmail_client_id: str = ""              # Gmail API (OAuth desktop client)
    gmail_client_secret: str = ""
    gmail_refresh_token: str = ""          # written by:  python -m scripts.gmail_auth
    gmail_sender: str = ""                 # the Gmail address that sends
    email_allowed_to: str = ""             # comma-separated allow-list; anything else is NOT sent (simulated)
    fred_api_key: str = ""                 # optional, public price indices

    # --- Neon free-tier guard
    storage_budget_mb: int = 400
    max_upload_mb: int = 8
    telegram_bot_token: str = ""
    company_name: str = "Countercheck"
    team_name: str = "Countercheck team"
    company_address: str = "IIIT Kota, Rajasthan"
    sarvam_api_key: str = ""
    deepgram_api_key: str = ""
    telegram_webhook_secret: str = ""
    public_base_url: str = ""
    web_base_url: str = "http://localhost:3000"   # where drivers open their share-location link
    site_name: str = "Mumbai site"                # delivery tracking: our final location
    site_lat: float = 19.0760
    site_lon: float = 72.8777
    # list prices used ONLY to show "what this would cost if paid" (USD per 1M tokens, Groq pricing page, 1 Dec 2026)
    price_in_120b: float = 0.33
    price_out_120b: float = 0.71
    price_in_20b: float = 0.17
    price_out_20b: float = 0.36
    groq_daily_token_quota: int = 200000    # free tier, gpt-oss-120b tokens per day           # refuse new scraped/processed data above this database size
    web_ttl_hours: int = 72                # scraped pages are deleted after this
    artifact_ttl_hours: int = 24           # sandbox outputs are deleted after this

    def allowed_recipients(self) -> set[str]:
        return {e.strip().lower() for e in self.email_allowed_to.split(",") if e.strip()}


@lru_cache
def settings() -> Settings:
    return Settings()
