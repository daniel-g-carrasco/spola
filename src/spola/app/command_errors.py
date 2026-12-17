"""Errors allowed across the JSON channel, also used without a running owner."""
from spola.i18n import _
from .log import complain


class CommandError(ValueError):
    """Validation failure with text explicitly intended for the caller."""


def failure(error):
    # The provider, the OS and parsers may echo credentials, URLs or file
    # contents. Never log the exception, its cause or the command payload.
    from . import account, sharing
    if isinstance(error, (CommandError, sharing.SharingError)):
        return dict(error=str(error))
    if isinstance(error, account.CredentialsRejected):
        return dict(error=account.rejected_message())
    complain("command_failed", RuntimeError(type(error).__name__))
    return dict(error=_("The command could not be completed."), error_code="command_failed")
