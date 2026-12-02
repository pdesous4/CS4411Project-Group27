"""
Superset configuration for the NYC Taxi case study.

Superset loads this file because docker-compose.yml sets
SUPERSET_CONFIG_PATH=/app/pythonpath/superset_config.py. Every value here
overrides the matching default in superset/config.py.

All secrets and hostnames come from environment variables (see .env.example),
so nothing sensitive is stored in this file.
"""
import os

from cachelib.redis import RedisCache
from celery.schedules import crontab

# --------------------------------------------------------------------------
# Security
# --------------------------------------------------------------------------
# Superset will refuse to start with the built-in default key, so we require one.
SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]

# --------------------------------------------------------------------------
# Metadata database (where Superset stores users, charts, dashboards...)
# This is NOT the taxi data; it's a separate Postgres container.
# --------------------------------------------------------------------------
SQLALCHEMY_DATABASE_URI = (
    "postgresql+psycopg2://"
    f"{os.environ['SUPERSET_META_USER']}:{os.environ['SUPERSET_META_PASSWORD']}"
    f"@superset-db:5432/{os.environ['SUPERSET_META_DB']}"
)

# --------------------------------------------------------------------------
# Redis: one server, separate logical DBs for each purpose so they are easy
# to inspect (e.g. `redis-cli -n 1 KEYS '*'`) or flush independently.
# --------------------------------------------------------------------------
REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
REDIS_CELERY_DB = 0         # Celery broker (task queue)
REDIS_CELERY_RESULTS_DB = 1 # Celery task results
REDIS_CACHE_DB = 2          # Superset caches (metadata, chart data, filter state)
REDIS_SQLLAB_RESULTS_DB = 3 # Results of async SQL Lab queries


def redis_cache(prefix: str, timeout_seconds: int) -> dict:
    """Build a Flask-Caching config that stores entries in Redis."""
    return {
        "CACHE_TYPE": "RedisCache",
        "CACHE_DEFAULT_TIMEOUT": timeout_seconds,
        "CACHE_KEY_PREFIX": prefix,
        "CACHE_REDIS_HOST": REDIS_HOST,
        "CACHE_REDIS_PORT": REDIS_PORT,
        "CACHE_REDIS_DB": REDIS_CACHE_DB,
    }


ONE_DAY = 24 * 60 * 60

# General cache (dashboard/metadata lookups)
CACHE_CONFIG = redis_cache("superset_meta_", ONE_DAY)
# Chart query results. This is the cache the benchmark measures (warm vs cold).
DATA_CACHE_CONFIG = redis_cache("superset_data_", ONE_DAY)
# Native dashboard filter selections (default is the metadata DB; we use Redis)
FILTER_STATE_CACHE_CONFIG = {**redis_cache("superset_filter_", 90 * ONE_DAY),
                             "REFRESH_TIMEOUT_ON_RETRIEVAL": True}
# Unsaved chart state while you edit in Explore
EXPLORE_FORM_DATA_CACHE_CONFIG = {**redis_cache("superset_explore_", 7 * ONE_DAY),
                                  "REFRESH_TIMEOUT_ON_RETRIEVAL": True}

# --------------------------------------------------------------------------
# Celery (background workers). The worker runs async SQL Lab queries and
# the beat container triggers scheduled jobs (reports, log pruning).
# --------------------------------------------------------------------------
class CeleryConfig:
    broker_url = f"redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_CELERY_DB}"
    result_backend = f"redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_CELERY_RESULTS_DB}"
    imports = (
        "superset.sql_lab",
        "superset.tasks.scheduler",
        "superset.tasks.cache",
    )
    worker_prefetch_multiplier = 1
    task_acks_late = False
    beat_schedule = {
        "reports.scheduler": {
            "task": "reports.scheduler",
            "schedule": crontab(minute="*", hour="*"),
        },
        "reports.prune_log": {
            "task": "reports.prune_log",
            "schedule": crontab(minute=10, hour=0),
        },
    }


CELERY_CONFIG = CeleryConfig

# --------------------------------------------------------------------------
# Async SQL Lab: queries run on the Celery worker, and results are stored
# here so the browser can fetch them when the worker finishes.
# Each database connection must also have "Allow async query execution"
# switched on; scripts/bootstrap.py does that for both taxi databases.
# --------------------------------------------------------------------------
RESULTS_BACKEND = RedisCache(
    host=REDIS_HOST, port=REDIS_PORT, db=REDIS_SQLLAB_RESULTS_DB, key_prefix="sqllab_"
)
SQLLAB_ASYNC_TIME_LIMIT_SEC = 60 * 60

# --------------------------------------------------------------------------
# Timeouts. Postgres queries over 12 months of data can take a while, so
# raise the web request timeout (gunicorn's timeout is set in docker-compose).
# --------------------------------------------------------------------------
SUPERSET_WEBSERVER_TIMEOUT = 300
SQLLAB_TIMEOUT = 300

# --------------------------------------------------------------------------
# Features used by the demo (scripts/bootstrap.py sets them up)
# --------------------------------------------------------------------------
FEATURE_FLAGS = {
    # Jinja templating in SQL Lab and virtual datasets, e.g. {{ current_username() }},
    # {{ filter_values('pickup_borough') }}, {{ url_param('x') }}
    "ENABLE_TEMPLATE_PROCESSING": True,
}
# Exposes /api/v1/security/roles/ and /users/ so bootstrap.py can create the
# row-level-security demo role and user through the REST API.
FAB_ADD_SECURITY_API = True

# --------------------------------------------------------------------------
# Local-only conveniences
# --------------------------------------------------------------------------
# Content-Security-Policy headers are meant for production HTTPS deployments.
TALISMAN_ENABLED = False
