"""Shared failures for Senses providers and the public engine."""

ERROR_CODES = frozenset({
    "invalid_request", "denied", "unsupported", "unavailable", "limit", "invalid_source", "stale", "not_found",
})


class SensesError(ValueError):
    """A provider failure with a stable public code and a safe message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
