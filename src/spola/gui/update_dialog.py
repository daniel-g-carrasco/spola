"""Spola's policy for the shared update dialog."""

import subprocess
from pathlib import Path

from spola import APP_ID, APP_NAME
from spola.app import services, updates

from . import release_dialog, style_values
from .ui import run_in_thread


def launch_installer(installer: Path) -> None:
    # Setup coordinates the running process and preserves its sync state.
    subprocess.Popen(updates.installer_command(installer), close_fds=True)


class UpdateDialog(release_dialog.UpdateDialog):
    def __init__(self, release: updates.Release, *, can_install=lambda: True):
        super().__init__(
            release, project=services.project(), app_name=APP_NAME, app_icon=APP_ID,
            layout=release_dialog.UpdateLayout(
                style_values.SIZE_UPDATE_WIDTH, style_values.SIZE_UPDATE_HEIGHT,
                style_values.SIZE_UPDATE_CONTENT, style_values.SPACE_L, style_values.SPACE_XL,
            ),
            channel=updates.distribution_channel(), run_in_thread=run_in_thread,
            can_install=can_install, launch=launch_installer,
        )

    def request_install(self) -> bool:
        """Activate the same action as the dialog, once, for a reviewed release."""
        if self.installer is None or not self.action.get_sensitive():
            return False
        self.action.emit("clicked")
        return True
