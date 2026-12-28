"""Start one SQLite-backed App on a VM behind Jupyter Server Proxy."""

import os
from pathlib import Path


def main():
    project = Path(__file__).resolve().parent
    configured = os.environ.get("SKIP_LOADING_DB_PATH", "").strip()
    database = Path(configured).expanduser() if configured else project / "data" / "skip_loading.db"
    if not database.is_absolute():
        raise SystemExit("SKIP_LOADING_DB_PATH must be an absolute local file path.")
    database = database.resolve()
    if database.is_relative_to("/gcs"):
        raise SystemExit("Choose a persistent local disk outside /gcs for SQLite.")

    # app.py reads the storage settings at import time.
    os.environ.pop("SKIP_LOADING_OMNIBASE_DATASET", None)
    os.environ["SKIP_LOADING_DB_PATH"] = str(database)
    os.environ["HOST"] = "127.0.0.1"
    os.environ["PORT"] = "8766"
    import app

    print(f"SQLite ({'existing' if database.exists() else 'new'}): {database}", flush=True)
    print("Jupyter Server Proxy path: /proxy/8766/", flush=True)
    app.run()


if __name__ == "__main__":
    main()
