import json
import os
from typing import List, Optional
from dotenv import load_dotenv

load_dotenv()

TWELVE_DATA_API_KEY = os.getenv("TWELVE_DATA_API_KEY")
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
FMP_API_KEY = os.getenv("FMP_API_KEY")
# Gemini models. The free tier of gemini-3-flash-preview only allows 20 requests per day, so it is
# reserved for the stock analysis (cached for an hour). High-volume calls (news formatting, the chat
# agent and its tool calls) use GEMINI_MODEL. Both can be overridden with env vars of the same name.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
GEMINI_ANALYSIS_MODEL = os.getenv("GEMINI_ANALYSIS_MODEL", "gemini-3-flash-preview")
TWELVE_DATA_API_URL = "https://api.twelvedata.com"
TAVILY_API_URL = "https://api.tavily.com/search"
FMP_API_URL = "https://financialmodelingprep.com/stable"
SQLITE_DB_FILE = "./app/database/test.db" # Using a relative path for simplicity, adjust as needed

REDIS_URL = os.getenv("REDIS_URL")  # e.g. redis://:password@host:6379/0 (takes precedence over the fields below)
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", 6379))
REDIS_PASSWORD=os.getenv("REDIS_PASSWORD", None)
REDIS_DB = int(os.getenv("REDIS_DB", 0))

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

_DEFAULT_CORS_ORIGINS = [
    "http://localhost:3000",
    "https://monodara.github.io",
]


def _parse_cors_origins(raw: Optional[str]) -> List[str]:
    """Parses CORS_ORIGINS from a JSON list or a comma-separated string."""
    if not raw or not raw.strip():
        return _DEFAULT_CORS_ORIGINS
    raw = raw.strip()
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(o).strip() for o in parsed if str(o).strip()]
        except json.JSONDecodeError:
            pass
    origins = [o.strip().strip("'\"") for o in raw.strip("[]").split(",")]
    return [o for o in origins if o] or _DEFAULT_CORS_ORIGINS


CORS_ORIGINS = _parse_cors_origins(os.getenv("CORS_ORIGINS"))

MARKET_ETFS = {
    "SPY": {"name": "S&P 500 ETF", "display_name": "S&P 500"},
    "QQQ": {"name": "Nasdaq 100 ETF", "display_name": "Nasdaq 100"},
    "DIA": {"name": "Dow Jones ETF", "display_name": "Dow Jones"},
    "IWM": {"name": "Russell 2000 ETF", "display_name": "Russell 2000"},
}
