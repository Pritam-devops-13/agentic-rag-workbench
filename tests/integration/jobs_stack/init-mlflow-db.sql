-- MLflow keeps its own database in the disposable stack. (In the real stack it shares the application database,
-- which is why every table of ours is prefixed async_.)
CREATE DATABASE it_mlflow;
