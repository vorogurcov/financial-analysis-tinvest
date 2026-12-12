"""Optional ClickHouse analytics store.

Nothing is imported here on purpose: ``import tinvest.clickhouse`` must stay
free of the driver, of network access and of environment reads. Import the
specific module you need (``publish``, ``reader``, ``wiring``) instead.
"""
