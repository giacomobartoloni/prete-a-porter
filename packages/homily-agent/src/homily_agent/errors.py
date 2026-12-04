"""Safe application errors returned by the Homily Agent."""


class HomilyOutputLimitError(RuntimeError):
    """The provider stopped before returning a complete homily."""

    def __init__(self) -> None:
        super().__init__("The model response reached its output limit before it could return a complete homily.")


class InvalidHomilyOutputError(ValueError):
    """No complete model output satisfied the hard constraints."""

    def __init__(self) -> None:
        super().__init__("The model did not produce a valid homily after one correction.")
