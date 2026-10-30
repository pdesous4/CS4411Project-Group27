# Custom Superset image = official release image + the two database drivers we need.
# The official "lean" image ships with no database drivers at all.
FROM apache/superset:6.1.0

# Installing packages requires root; we switch back to the unprivileged user afterwards.
USER root

# Superset 6.x keeps its Python packages in a virtualenv at /app/.venv and uses `uv`
# (a fast pip replacement) to manage it. Versions are pinned for reproducibility:
#   - psycopg2-binary 2.9.9 is the exact version Superset 6.1.0 declares for Postgres
#   - clickhouse-connect must be < 1.0 for Superset 6.1.0 (see its pyproject.toml)
RUN uv pip install --python /app/.venv/bin/python --no-cache \
        psycopg2-binary==2.9.9 \
        clickhouse-connect==0.15.1

USER superset
