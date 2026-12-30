"""Watch-folder watcher: queues ``ingest.document`` jobs in PostgreSQL for new SeaweedFS watch objects.

Modules:
- ``source``: S3 object listing, key validation, bounded reads, and settle-time tracking.
- ``ledger``: ``Ledger`` protocol, ``MemoryLedger`` (tests), and ``PostgresLedger`` (``async_folder_seen``).
- ``metrics``: Isolated ``WatcherMetrics`` bundle and default Prometheus registry/server (port 9466).
- ``watcher``: ``FolderWatcher`` scan loop, per-tenant/global admission backoff, and CLI entrypoint.

See ``docs/folder_watch.md`` for the bucket layout and deployment overlay.
"""
