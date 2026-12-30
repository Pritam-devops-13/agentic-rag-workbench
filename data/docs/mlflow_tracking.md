# MLflow tracking architecture

An MLflow tracking server has two storage responsibilities. The backend store contains structured metadata such as experiments, runs, parameters, metrics, and tags. PostgreSQL is suitable for this metadata because it supports concurrent clients and durable transactions.

The artifact store contains larger files such as models, plots, evaluation reports, and datasets. It can be a local volume during development or object storage in a deployed environment. Keeping artifacts separate from backend metadata makes the architecture easier to scale and operate.

Clients send tracking requests to the MLflow server URI. They should not connect directly to the server's backend database. This keeps database credentials inside the server boundary and gives every client one consistent tracking interface.
