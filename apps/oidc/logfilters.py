import logging


class DropPasswordGrantNotice(logging.Filter):
    """DOT logs an RFC 9700 deprecation line on EVERY password-grant request while that gate is off (config/settings.py: the owner-ruled
    exception for back-channel login validation). One line per sign-in would bury the log, so this drops that one message and nothing else
    from DOT's logger."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "resource owner password credentials grant" not in record.getMessage()
