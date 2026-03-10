from __future__ import annotations

import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # Idealista
    IDEALISTA_API_KEY: str = os.getenv("IDEALISTA_API_KEY", "")
    IDEALISTA_SECRET: str = os.getenv("IDEALISTA_SECRET", "")
    IDEALISTA_BASE_URL: str = os.getenv("IDEALISTA_BASE_URL", "https://api.idealista.com/3.5")

    # Supabase
    SUPABASE_URL: str = os.getenv("SUPABASE_URL", "")
    SUPABASE_SERVICE_KEY: str = os.getenv("SUPABASE_SERVICE_KEY", "")

    # OpenAI
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    OPENAI_MONTHLY_BUDGET_USD: float = float(os.getenv("OPENAI_MONTHLY_BUDGET_USD", "10.0"))
    OPENAI_SHORT_MODEL: str = "gpt-4o-mini"
    OPENAI_FULL_MODEL: str = "gpt-4o"

    # Telegram
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

    # Agente
    SCORE_ALERT_THRESHOLD: int = int(os.getenv("SCORE_ALERT_THRESHOLD", "55"))
    MAX_PRICE: int = int(os.getenv("MAX_PRICE", "1000000"))
    CHECK_INTERVAL_MINUTES: int = int(os.getenv("CHECK_INTERVAL_MINUTES", "30"))
    MUNICIPALITIES: list[str] = [
        m.strip()
        for m in os.getenv("MUNICIPALITIES", "majadahonda,pozuelo,las_rozas").split(",")
    ]

    # Scoring
    MIN_SCORE_FOR_OPENAI: int = 40       # no gastar tokens en listings malos
    MAX_DAILY_ANALYSES: int = 20

    # Logging
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")


settings = Settings()
