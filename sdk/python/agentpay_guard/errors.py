class GuardError(Exception):
    """The API refused a request. `code` is its machine-readable problem code."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(f"{status} {code}: {detail}")
        self.status = status
        self.code = code
        self.detail = detail


class KeyTooWideError(Exception):
    """The API key can do more than decide. An Agent's key must hold only `decide`, or a
    prompt-injected Agent could approve its own step-up."""
