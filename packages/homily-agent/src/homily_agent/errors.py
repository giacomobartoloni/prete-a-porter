"""Safe application errors returned by the Homily Agent."""


class HomilyOutputLimitError(RuntimeError):
    """The provider stopped before returning a complete homily."""

    def __init__(self) -> None:
        super().__init__("The model response reached its output limit before it could return a complete homily.")
