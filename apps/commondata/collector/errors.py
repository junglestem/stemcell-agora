class NotConfigured(Exception):
    """Required credentials or settings are absent. Nothing was read."""


class PollError(Exception):
    """A poll failure whose text is an error class, never a body or a credential."""

    def __init__(self, error_class):
        super().__init__(error_class)
        self.error_class = error_class
