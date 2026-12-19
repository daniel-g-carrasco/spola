"""Errors allowed across the JSON channel, also used without a running owner."""
from spola.i18n import _
from .log import complain


class CommandError(ValueError):
    """Validation failure with text explicitly intended for the caller."""


def unavailable_action() -> str:
    return _("This action is unavailable on this system.")


def stale_confirmation() -> CommandError:
    """A confirmation that no longer matches what it confirmed: one wording
    for the receipts of a plan, the settings and the command line."""
    return CommandError(_("This confirmation is invalid or the plan changed. Request a new preview."))


def failure(error):
    # The provider, the OS and parsers may echo credentials, URLs or file
    # contents. The log gets the fixed label and the error's type only:
    # complain() (the model's app/log.py) never writes the exception's text,
    # its cause, a traceback or the command payload.
    from . import account, sharing
    if isinstance(error, (CommandError, sharing.SharingError)):
        return dict(error=str(error))
    if isinstance(error, account.CredentialsRejected):
        return dict(error=account.rejected_message())
    complain("command_failed", error)
    return dict(error=_("The command could not be completed."), error_code="command_failed")
