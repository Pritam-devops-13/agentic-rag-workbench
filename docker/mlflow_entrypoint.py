"""Construct the database URL without shell interpolation and start MLflow."""

import os
from urllib.parse import quote

user = quote(os.environ["POSTGRES_USER"], safe="")
password = quote(os.environ["POSTGRES_PASSWORD"], safe="")
database = quote(os.environ["POSTGRES_DB"], safe="")
uri = f"postgresql://{user}:{password}@postgres:5432/{database}"
os.execvp(
    "mlflow",
    [
        "mlflow",
        "server",
        "--host",
        "0.0.0.0",
        "--port",
        "5000",
        "--enable-workspaces",
        "--backend-store-uri",
        uri,
        "--default-artifact-root",
        "mlflow-artifacts:/",
        "--artifacts-destination",
        "/mlartifacts",
        "--serve-artifacts",
        "--allowed-hosts",
        "mlflow,mlflow:*,localhost,localhost:*,127.0.0.1,127.0.0.1:*",
    ],
)
