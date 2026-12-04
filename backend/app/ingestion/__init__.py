"""Instrumentation can be imported without initializing database-backed ingestion."""
from importlib import import_module

__all__ = ["run_ingestion"]


def __getattr__(name):
    if name != "run_ingestion":
        raise AttributeError(name)
    value = import_module("backend.app.ingestion.ingest").run_ingestion
    globals()[name] = value
    return value
