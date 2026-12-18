"""Editable settings and their effects, shared by Preferences and commands."""
from dataclasses import dataclass

from spola import WINDOWS
from spola.i18n import _
from .command_errors import CommandError, stale_confirmation
from . import autostart, conflicts, file_managers


@dataclass(frozen=True)
class Setting:
    limits: tuple[int, int] | None = None
    choices: tuple[str, ...] | None = None
    effect: str = ""

    def parse(self, value):
        if self.limits:
            try:
                number = int(value)
                if self.limits[0] <= number <= self.limits[1] and str(number) == str(value):
                    return number
            except (TypeError, ValueError):
                pass
        elif self.choices:
            if value in self.choices:
                return value
        elif str(value).lower() in ("true", "false", "on", "off"):
            return str(value).lower() in ("true", "on")
        raise CommandError(_("Invalid setting value. Allowed values or range: {values}").format(
            values=self.choices or self.limits or "true, false"))


INTERVAL = Setting((1, (2**31 - 1) // 60), effect="poll")
BANDWIDTH = Setting((0, 1_000_000))
GENERAL = {
    "paused_all": Setting(effect="pause"),
    "pause_on_metered": Setting(effect="conditions"),
    "pause_on_power_saver": Setting(effect="conditions"),
    "keep_awake": Setting(),
    "upload_limit_kb": BANDWIDTH,
    "download_limit_kb": BANDWIDTH,
    "autostart": Setting(effect="startup"),
    "backup_days": Setting((1, 365)),
    "conflict_rule": Setting(choices=(conflicts.ASK, conflicts.NEWER, conflicts.BOTH)),
    "conflict_language": Setting(choices=("", "en", "it")),
    "poll_minutes": INTERVAL,
    "full_check_minutes": INTERVAL,
}
if WINDOWS:
    GENERAL.update(check_updates=Setting(), explorer_status=Setting(effect="status"),
                   explorer_menu=Setting(effect="menu"))
else:
    GENERAL.update(tray_icon=Setting(effect="tray"), nautilus_integration=Setting(effect="files"))

PAIR = {
    "paused": Setting(effect="pause"),
    "conflict_rule": Setting(choices=("", *GENERAL["conflict_rule"].choices, conflicts.LOCAL, conflicts.KOOFR)),
    "max_delete_percent": Setting((0, 100)),
}


def conflict_choices(*, pair):
    names = {"": _("As in Preferences"), conflicts.ASK: _("Ask Me"),
             conflicts.NEWER: _("Keep the Newer Version"), conflicts.BOTH: _("Keep Both Versions"),
             conflicts.LOCAL: _("Keep This Computer's Version"), conflicts.KOOFR: _("Keep Koofr's Version")}
    return [(code, names[code]) for code in (PAIR if pair else GENERAL)["conflict_rule"].choices]


def current(cfg, name, pair=None):
    """What is in force. Desktop integration can change outside the app."""
    spec = (PAIR if pair else GENERAL)[name]
    return file_managers.installed() if spec.effect == "files" else getattr(pair or cfg, name)


def values(cfg, pair=None):
    return {name: current(cfg, name, pair) for name in (PAIR if pair else GENERAL)}


def shorten_retention(engine, plan):
    apply(engine, "backup_days", plan.days, reviewed=plan)


def apply(engine, name, value, pair=None, *, reviewed=None):
    spec = (PAIR if pair else GENERAL).get(name)
    if not spec:
        raise CommandError(_("Unknown setting: {name}").format(name=name))
    value = spec.parse(value)
    effect = spec.effect
    if name == "backup_days" and (reviewed is not None or value < engine.cfg.backup_days):
        if (reviewed is None or reviewed.previous != engine.cfg.backup_days
                or reviewed.days != value or value >= reviewed.previous):
            raise stale_confirmation()
    if effect == "pause":
        if pair:
            engine.set_paused(pair.id, value)
        else:
            engine.set_paused_all(value)
        return
    if pair and name == "conflict_rule":
        engine.set_conflict_rule(pair.id, value)
        return
    if effect == "files":
        (file_managers.install if value else file_managers.uninstall)()
    target = pair or engine.cfg
    previous = getattr(target, name)
    setattr(target, name, value)
    engine.save_config()
    if isinstance(value, bool) and engine.save_error:
        # Keep a failed change out of the next save. Do not start its
        # dependent service. For file managers current() reads the disk.
        setattr(target, name, previous)
        raise CommandError(engine.save_error)
    if name == "backup_days" and reviewed is not None:
        if engine.save_error:
            engine.cfg.backup_days = reviewed.previous
        elif reviewed.runs:
            engine.prune_now(reviewed)
        return
    app = getattr(engine, "app", None)
    if pair:
        engine.invalidate_preview(pair.id)
    if effect == "conditions":
        engine.conditions_changed()
    elif effect == "startup":
        autostart.apply(value, app.get_dbus_connection() if app else None)
    elif effect == "poll" and app:
        engine._reschedule_poll()
    elif effect == "tray" and app:
        app.apply_tray()
    elif effect == "menu" and app:
        app.register_explorer()
    elif effect == "status" and getattr(app, "explorer_status", None):
        app.explorer_status.update()
