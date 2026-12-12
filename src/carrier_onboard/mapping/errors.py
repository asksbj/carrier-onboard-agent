from enum import StrEnum


class ConfigurationErrorCode(StrEnum):
    INVALID_INPUT = "invalid_input"
    INPUT_TOO_LARGE = "input_too_large"
    INVALID_JSON = "invalid_json"
    RESOURCE_LIMIT = "resource_limit"
    INVALID_CONFIG = "invalid_config"


class ConfigurationError(ValueError):
    """Sanitized failure raised while loading untrusted mapping configuration."""

    def __init__(self, code: ConfigurationErrorCode, message: str) -> None:
        self.code = code
        self.message = message[:200]
        super().__init__(self.message)
