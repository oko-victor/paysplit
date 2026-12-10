"""Dev utility: check connectivity and schema of the production Render database."""
import os

import psycopg

url = os.environ.get(
    "PROD_DB_URL",
    "postgresql://paysplit_db_7jfs_user:AU2lAjvVJOQrh0IqVsmXjpxpNNGBRDsa"
    "@dpg-dcdgf5m1egvs73acu9sg-a.frankfurt-postgres.render.com:5432/paysplit_db_7jfs",
)
with psycopg.connect(url, connect_timeout=20, sslmode="require") as conn:
    tables = [
        r[0]
        for r in conn.execute(
            "select tablename from pg_tables where schemaname='public' order by 1"
        )
    ]
    print(len(tables), "tables:", ", ".join(tables))
    print("alembic head:", conn.execute("select version_num from alembic_version").fetchone()[0])
