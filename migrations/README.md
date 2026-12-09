# Database migrations

The initial revision establishes the current SQLAlchemy schema for a fresh database. Treat applied revisions as immutable. For every later model change, generate a new revision with `alembic revision --autogenerate -m "describe the change"`, inspect the generated operations, and apply it with `alembic upgrade head`.

The application does not create database tables during startup. Run migrations as a deployment step before starting application workers. Configure `DATABASE_URL` in the environment; Alembic reads the same setting as the API.
