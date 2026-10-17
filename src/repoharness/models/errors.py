"""Errors shared by the concrete client and format converters."""


class ModelError(Exception):
    """A model error safe to display without credentials or response bodies."""
