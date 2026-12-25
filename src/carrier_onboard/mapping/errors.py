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


class TransformerError(ValueError):
    """Bounded, sanitized failure raised during transformer execution."""

    def __init__(
        self,
        description: str,
        *,
        index: int | None = None,
        transformer_type: str | None = None,
    ) -> None:
        if index is None or transformer_type is None:
            message = f"Transformer pipeline: {description}"
        else:
            message = f"Transformer at index {index} ({transformer_type}): {description}"
        self.index = index
        self.transformer_type = transformer_type
        self.message = message[:200]
        super().__init__(self.message)
