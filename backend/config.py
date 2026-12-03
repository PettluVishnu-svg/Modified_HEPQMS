from dotenv import load_dotenv
import os

load_dotenv()


def _env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}

class Config:
    # Gemini
    GOOGLE_API_KEY   = os.getenv("GOOGLE_API_KEY")

    # PostgreSQL
    DB_HOST          = os.getenv("DB_HOST", "localhost")
    DB_PORT          = int(os.getenv("DB_PORT", 5432))
    DB_NAME          = os.getenv("DB_NAME", "hospital_queue")
    DB_USER          = os.getenv("DB_USER", "postgres")
    DB_PASSWORD      = os.getenv("DB_PASSWORD", "")

    # Test DB
    TEST_DB_NAME     = os.getenv("TEST_DB_NAME")

    # Flask
    # Never fall back to a predictable signing key. Production startup must
    # provide FLASK_SECRET_KEY explicitly.
    SECRET_KEY       = os.getenv("FLASK_SECRET_KEY")
    TEST_SECRET_KEY  = os.getenv("TEST_FLASK_SECRET_KEY")
    PORT             = int(os.getenv("FLASK_PORT", 5000))
    FLASK_ENV        = os.getenv("FLASK_ENV", "development")
    DEBUG            = FLASK_ENV == "development"

    # PostgreSQL session-token cookie and CSRF configuration.
    AUTH_COOKIE_NAME       = "heqms_session"
    AUTH_COOKIE_HTTPONLY   = True
    AUTH_COOKIE_SECURE     = (
        True
        if FLASK_ENV == "production"
        else _env_bool("AUTH_COOKIE_SECURE", default=False)
    )
    AUTH_COOKIE_SAMESITE   = "Lax"
    AUTH_COOKIE_PATH       = "/api"
    AUTH_COOKIE_MAX_AGE    = 8 * 60 * 60
    AUTH_CSRF_MAX_AGE      = 30 * 60

    @classmethod
    def get_dsn(cls, test=False):
        """Return psycopg2 DSN dict for production or test database."""
        return {
            "host"    : cls.DB_HOST,
            "port"    : cls.DB_PORT,
            "dbname"  : cls.TEST_DB_NAME if test else cls.DB_NAME,
            "user"    : cls.DB_USER,
            "password": cls.DB_PASSWORD
        }
