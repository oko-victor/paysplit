"""Wait until the Render API pre-deploy migration reaches the current Alembic head."""
import logging
import time

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import engine

logger = logging.getLogger("paysplit.schema_wait")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    heads = set(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        try:
            with engine.connect() as connection:
                current = set(connection.scalars(text("SELECT version_num FROM alembic_version")))
            if current == heads:
                logger.info("Database schema is at Alembic head %s", sorted(heads))
                return
        except SQLAlchemyError:
            logger.info("Database is not ready for the salary worker yet")
        time.sleep(5)
    raise SystemExit("Database schema did not reach the current Alembic head within 15 minutes")


if __name__ == "__main__":
    main()
