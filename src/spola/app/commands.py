"""Commands on a single Engine. All mutations run on its GLib thread."""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from concurrent.futures import Future
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from gi.repository import GLib

from spola.data import atomic, listings
from spola.i18n import _
from . import account, config, conflicts, jobs, migrate, preferences, preflight, report, trash, versions
from . import explorer, koofr_api, remote_folders, sharing
from .command_errors import CommandError, failure
from .engine import PREVIEW_TTL_S, Status
from .rclone import Mode, Result, default_excluded
from .runner import newest_log


def select(cfg, key):
    exact = cfg.pair(key)
    if exact:
        return exact
    matches = [p for p in cfg.pairs if p.name == key or (Path(key).is_absolute() and Path(p.local) == Path(key))]
    if len(matches) > 1:
        raise CommandError(_("Several folders match. Use the pair id."))
    if not matches:
        raise CommandError(_("No such pair: {key}").format(key=key))
    return matches[0]


def describe(engine, pair, live):
    rt = engine.runtime[pair.id]
    preview = rt.preview
    state = rt.status.name.lower() if live or pair.needs_realign else (
        "paused" if pair.paused or engine.cfg.paused_all else "offline" if pair.initialized else "needs_setup")
    return dict(id=pair.id, name=pair.name, local=pair.local, remote=pair.remote, status=state,
                initialized=pair.initialized, paused=pair.paused, needs_realign=pair.needs_realign,
                message=rt.message, last_error=rt.detail or rt.last_failure or
                (rt.last_outcome.message if rt.last_outcome and rt.last_outcome.result != Result.OK else "") or
                (rt.message if rt.status in (Status.ERROR, Status.NEEDS_REPAIR) else ""),
                last_sync=rt.last_sync, blocked_paths=list(rt.unreadable_dirs), safety=rt.safety,
                conflicts=len(rt.conflicts), refused=len(rt.refused), gone=rt.gone, stats=rt.stats,
                preview=None if not preview else dict(mode=preview.mode.name.lower(), running=preview.running,
                                                      fresh=preview.fresh(), stats=preview.stats, error=preview.error),
                entries=None if live else listings.count(engine.paths.workdir(pair.id)))


def plan_of(outcome):
    plan = asdict(outcome.plan)
    for name, value in plan.items():
        if isinstance(value, (list, set)):
            plan[name] = sorted(value)
    return dict(plan=plan, complete=outcome.complete, result=outcome.result.name.lower(),
                message=outcome.message, identical=outcome.identical)


def receipt(paths, key, details, confirm):
    """Issue a one-use code only after a complete preview. A fresh dry run
    must reproduce its scope and plan, including the safety bounds."""
    path = paths.state / "confirmations" / key
    digest = hashlib.sha256(json.dumps(details, sort_keys=True).encode()).hexdigest()
    if confirm is None:
        token = secrets.token_hex(16)
        atomic.write_bytes(path, json.dumps([token, time.time(), digest]).encode())
        return token
    try:
        token, issued, expected = json.loads(path.read_bytes())
        if (expected == digest and 0 <= time.time() - issued < PREVIEW_TTL_S
                and secrets.compare_digest(token, confirm)):
            atomic.write_bytes(path, b"null")
            return None
    except (ValueError, TypeError, FileNotFoundError):
        pass
    raise CommandError(_("This confirmation is invalid or the plan changed. Request a new preview."))


def exclusions(engine, pair, args):
    text = jobs.read_filters(engine.paths, pair)
    lines = text.splitlines()
    changed = False
    if args.action != "list":
        rule = args.rule
        if args.action == "replace":
            text = rule
        else:
            if not rule.strip() or len(rule.splitlines()) != 1 or "\n" in rule or "\r" in rule:
                raise CommandError(_("Provide one filter rule per line."))
            if args.action == "add" and rule not in lines:
                lines.append(rule)
            elif args.action == "remove" and rule in lines:
                lines.remove(rule)
            text = "\n".join(lines)
        changed = engine.set_filters(pair.id, text)
        text = jobs.read_filters(engine.paths, pair)
    return dict(id=pair.id, text=text, rules=text.splitlines(), changed=changed,
                needs_realign=pair.needs_realign)


class Command:
    def __init__(self, engine, data, live):
        self.engine = engine
        self.args = SimpleNamespace(**data)
        self.live = live
        self.result = Future()
        self.pair = None
        self.sharing = None

    def finish(self, **data):
        if not self.result.done():
            if self.engine.save_error:
                data["error"] = self.engine.save_error
            self.result.set_result(data)

    def guard(self, callback, *args):
        if self.result.done():
            return
        try:
            if self.engine._closing:
                raise CommandError(_("Stopped."))
            if self.pair and self.engine.cfg.pair(self.pair.id) is not self.pair:
                raise CommandError(_("This folder is no longer synced."))
            if self.sharing:
                self.sharing.require_current()
            callback(*args)
        except Exception as error:
            self.finish(**failure(error))

    def background(self, work, then):
        def run():
            try:
                value = work()
            except Exception as error:
                self.finish(**failure(error))
                return
            GLib.idle_add(self.guard, then, value)
        threading.Thread(target=run, daemon=True, name="command-read").start()

    def start(self):
        e, a = self.engine, self.args
        c, cfg = a.command, e.cfg
        e.save_error = ""
        pair = self.pair = select(cfg, a.pair) if getattr(a, "pair", None) is not None else None
        if pair:
            pid = pair.id
            rt = e.runtime[pid]
        if c in ("trash", "restore-trash") and e.dev_remote and not e.trash_read.read_at:
            raise CommandError(_("Account operations are disabled with a test remote."))
        if c == "status":
            self.finish(live=self.live, account=cfg.user, paused_all=cfg.paused_all,
                        login_required=e.login_required, blocked=e.blocked_reason() if self.live else "",
                        pairs=[describe(e, p, self.live) for p in ([pair] if pair else cfg.pairs)])
        elif c == "activity":
            self.finish(recent=[asdict(item) for item in e.recent.items],
                        transferring={k: v.transferring for k, v in e.runtime.items() if v.transferring})
        elif c == "settings":
            self.settings()
        elif c in ("pause", "resume", "pause-all", "resume-all"):
            preferences.apply(e, "paused" if pair else "paused_all", c.startswith("pause"), pair)
            self.finish(**preferences.values(cfg, pair))
        elif c == "sync-all":
            why = e.sync_all("manual")
            self.finish(**({"error": why} if why else {"accepted": True}))
        elif c == "exclusions":
            self.finish(**exclusions(e, pair, a))
        elif c in ("align", "repair", "preview", "verify", "sync"):
            self.transfer()
        elif c == "stop":
            e.stop(pid)
            self.finish(stopped=pid)
        elif c == "cancel-preview":
            e.cancel_preview(pid)
            self.finish(cancelled=pid)
        elif c == "remove":
            e.remove_pair(pid)
            self.finish(removed=pid)
        elif c == "koofr-desktop":
            if a.disable_login:
                preflight.turn_off_koofr_desktop_login()
            self.finish(**asdict(preflight.koofr_desktop_state()))
        elif c == "folders":
            backend = self.folders()
            path = config.normalize_remote(a.remote)
            if a.create:
                self.background(lambda: remote_folders.ensure(backend, path), lambda path: self.finish(path=path))
            else:
                self.background(lambda: backend.list(path), lambda children: self.finish(folders=children))
        elif c in ("sharing", "copy-link"):
            if not e.creds or e.dev_remote:
                raise CommandError(_("Sign in to Koofr first."))
            self.sharing = sharing.Session(e)
            client = self.sharing.client()
            relative = config.normalize_remote(a.path).lstrip("/")
            refusal = explorer.link_refusal(pair, relative, (Path(pair.local) / relative).is_dir(),
                                            default_excluded, e.paths)
            if refusal:
                raise CommandError(refusal)
            path = explorer.remote_path(pair, relative)
            if c == "copy-link":
                self.background(lambda: client.load(path), self.copy_link)
            else:
                self.background(lambda: share(self.sharing, client, path, a), lambda result: self.finish(**result))
        elif c == "add":
            self.add()
        elif c == "import-koofr-desktop":
            self.import_pairs()
        elif c == "listings":
            self.finish(listings=e.kept_listings(pid))
        elif c == "recover":
            if not e.restore_listings(pid, a.name):
                raise CommandError(_("Cannot resume from this saved state."))
            self.finish(recovered=a.name)
        elif c == "mkdir":
            e.make_koofr_folder(pid, lambda err: self.finish(**({"error": err} if err else {"created": pair.remote})))
        elif c in ("conflicts", "resolve"):
            if self.live:
                self.conflicts()
            else:
                e._refresh_listing(pair, rt, lambda *_: self.guard(self.conflicts))
        elif c in ("unsynced", "rename"):
            self.background(lambda: jobs.refused_names(e.paths, pair), self.refused)
        elif c == "log":
            file = newest_log(e.paths.log_dir(pid))
            self.finish(path=str(file) if file else None)
        elif c in ("versions", "restore"):
            self.background(lambda: versions.scan(e.paths, pair), self.copies)
        elif c in ("trash", "restore-trash"):
            e.trash_entries(self.trashed)
        elif c == "cancel-restore":
            e.cancel_restore(pid)
            self.finish(cancelled=pid)
        elif c == "check-updates":
            from spola import WINDOWS
            if not WINDOWS or not getattr(e, "app", None):
                raise CommandError(_("This action is unavailable on this system."))
            e.app.check_updates(manual=True, reply=self.finish, install=a.install)
        elif c == "diagnostics":
            head, ids = report.summary(e), [p.id for p in cfg.pairs]
            self.background(lambda: report.storage(e.paths, e.rclone, ids),
                            lambda storage: self.finish(report=head, storage=storage))
        elif c in ("login", "logout", "quota"):
            self.account()
        else:
            app = getattr(e, "app", None)
            if not app:
                raise CommandError(_("Start Spola first with spola --background."))
            app.command_action(a, pair)
            self.finish(accepted=True)

    def copy_link(self, state):
        if not state.link or not state.link.active:
            raise CommandError(_("No active link. Create one with sharing create first."))
        app = getattr(self.engine, "app", None)
        if app:
            app.copy_share_url(state.link.url)
        self.finish(url=state.link.url, copied=bool(app))

    def settings(self):
        e, a, pair = self.engine, self.args, self.pair
        cfg = e.cfg

        def apply(value=None):
            if value is not None:
                preferences.apply(e, a.name, value, pair)
            found = preferences.values(cfg, pair)
            if a.name and a.name not in found:
                raise CommandError(_("Unknown setting: {name}").format(name=a.name))
            self.finish(**({a.name: found[a.name]} if a.name else found))

        if pair or a.name != "backup_days" or a.value is None:
            return apply(a.value)
        days = preferences.GENERAL[a.name].parse(a.value)
        previous = cfg.backup_days
        if days >= previous and a.confirm is None:
            return apply(days)

        def counted(plan):
            if plan.runs or a.confirm is not None:
                code = receipt(e.paths, "backup", asdict(plan), a.confirm)
                if code:
                    details = dict(days=days, previous=previous, runs=len(plan.runs), bytes=plan.size,
                                   pairs=sorted({r.pair_id for r in plan.runs}),
                                   groups=[dict(pair=r.pair_id, run=r.name, bytes=r.size) for r in plan.runs])
                    return self.finish(preview=details, confirm=code)
            preferences.shorten_retention(e, plan)
            apply()
        self.background(lambda: jobs.expiry(e.paths, previous, days), counted)

    def folders(self):
        e = self.engine
        if e.dev_remote:
            return remote_folders.LocalFolders(e.dev_remote)
        if not e.creds:
            raise CommandError(_("Sign in to Koofr first."))
        return remote_folders.KoofrFolders(e.creds.user, e.creds.password, e.cfg.mount_id)

    def add(self):
        e, a = self.engine, self.args
        local, remote = a.local, config.normalize_remote(a.remote)

        def validate():
            problems = remote_folders.pair_problems(e.cfg, local, remote)
            if problems:
                raise CommandError("\n".join(f"{p.message} {p.path}" for p in problems))

        def add(result):
            nonlocal remote
            remote, problems = result
            validate()
            if problems:
                raise CommandError("\n".join(f"{p.message} {p.path}" for p in problems))
            pair = e.add_pair(local, remote, paused=a.paused)
            self.finish(id=pair.id, local=pair.local, remote=pair.remote)
        validate()
        backend = self.folders() if a.create else None

        def check():
            problems = preflight.scan_names(local, remote, skip=default_excluded)
            path = remote_folders.ensure(backend, remote) if backend and not problems else remote
            return path, problems
        self.background(check, add)

    def import_pairs(self):
        e = self.engine
        if migrate.koofr_desktop_active():
            raise CommandError(_("Koofr Desktop is running or set to start at login: stop it first."))
        if not e.cfg.mount_id and e.creds and not e.dev_remote:
            creds = e.creds
            self.background(lambda: koofr_api.primary_mount_id(creds.user, creds.password), self.import_selected)
        else:
            self.import_selected(e.cfg.mount_id)

    def import_selected(self, mount):
        e, a = self.engine, self.args
        if mount and not e.cfg.mount_id:
            e.cfg.mount_id = mount
            e.save_config()
        added, skipped = [], []
        for candidate in migrate.candidates(e.cfg, Path(a.config) if a.config else None):
            if a.only and candidate.local not in a.only:
                continue
            why = candidate.problem or migrate.problem_of(e.cfg, candidate.local, candidate.remote)
            if why:
                skipped.append((candidate.local, why))
            else:
                added.append(e.add_pair(candidate.local, candidate.remote, paused=candidate.paused).id)
        self.finish(added=added, skipped=skipped)

    def account(self):
        e, a = self.engine, self.args
        if e.dev_remote:
            raise CommandError(_("Account operations are disabled with a test remote."))
        if a.command == "quota" and not e.creds:
            raise CommandError(_("Sign in to Koofr first."))
        if a.command == "quota":
            self.background(lambda: account.check(e.rclone, e.paths, e.creds),
                            lambda quota: self.finish(**asdict(quota)))
        elif a.command == "logout":
            account.forget_password(e.cfg.user)
            e.sign_out()
            self.account_changed(False)
        else:
            def logged_in(result):
                creds, mount, quota = result
                e.signed_in(creds, mount)
                self.account_changed(True, **asdict(quota))
            self.background(lambda: account.login(e.rclone, e.paths, a.user, a.password), logged_in)

    def account_changed(self, signed_in, **data):
        window = getattr(getattr(self.engine, "app", None), "window", None)
        if window:
            window.show_page()
        self.finish(signed_in=signed_in, **data)

    def transfer(self):
        a, e, pair = self.args, self.engine, self.pair
        pid = pair.id
        if not e.creds:
            raise CommandError(_("Not signed in: run 'spola login'."))
        if a.command == "align" and pair.initialized:
            raise CommandError(_("This pair is already aligned."))
        if a.command == "verify":
            e.verify(pid, lambda result, err: self.guard(self.checked, result, err))
            return
        if a.command == "sync" and not a.dry_run and a.confirm is None:
            self.manual()
            return
        mode, review_force = e.review_args(pid) or (Mode.SYNC, False)
        if a.command in ("align", "repair") or a.realign:
            mode = Mode.RESYNC
        elif a.command == "preview" and review_force:
            a.force = True
        if a.command == "sync" and a.confirm is not None and (not a.force or mode != Mode.SYNC):
            raise CommandError(_("Use repair for alignment or sync --force for a safety review."))
        if a.force and mode != Mode.SYNC:
            raise CommandError(_("Use repair for alignment or sync --force for a safety review."))
        self.preview = e.preview(pid, mode, a.force, lambda out, err: self.guard(self.review, out, err),
                                 refresh=a.confirm is not None)

    def manual(self):
        e, pair = self.engine, self.pair

        def finished(_engine, pid, reason):
            if pid == pair.id and reason == "manual":
                disconnect()
                rt = e.runtime[pid]
                self.guard(self.completed, rt.last_outcome, rt.message)

        def disconnect():
            for handler in handlers:
                e.disconnect(handler)
            handlers.clear()

        def prepared():
            # A preflight refusal or dropped queue entry never starts rclone,
            # hence never emits run-finished.
            if self.result.done():
                return False
            rt = e.runtime.get(pair.id)
            if rt and (rt.task or e._queued(pair.id)):
                return True
            disconnect()
            self.guard(self.completed, None, rt.message if rt else "")
            return False

        handlers = [e.connect("run-finished", finished)]
        why = e.request_sync(pair.id, "manual")
        if why:
            disconnect()
            self.completed(None, why)
        elif not self.result.done():
            GLib.timeout_add(100, prepared)

    def checked(self, outcome, error):
        if not outcome or outcome.result != Result.OK:
            return self.finish(error=error or (outcome and outcome.message) or _("The verification failed"))
        plan = outcome.plan
        self.finish(different=bool(plan.upload or plan.download or plan.conflicts or plan.error_paths),
                    **plan_of(outcome))

    def review(self, outcome, error):
        pair, e, a, kept = self.pair, self.engine, self.args, self.preview
        if (error or not outcome or not outcome.complete or not kept or kept.outcome is not outcome
                or not kept.fresh() or e.runtime[pair.id].preview is not kept):
            return self.finish(error=error or (outcome and outcome.message) or _("The preview is no longer current."))
        data = dict(id=pair.id, mode=kept.mode.value, force=kept.force,
                    links=sorted([asdict(link) for link in kept.links_at_risk], key=lambda link: link["id"]),
                    **plan_of(outcome))
        if kept.mode == Mode.RESYNC or kept.force:
            scope = [e.cfg.user, e.cfg.mount_id, e.dev_remote, pair.local, pair.remote, pair.initialized,
                     pair.max_delete_percent, jobs.read_filters(e.paths, pair), kept.counts, kept.changed_count,
                     data["plan"], data["links"], data["mode"], data["force"]]
            if a.confirm is not None and (e._queued(pair.id) or e.active is not None):
                raise CommandError(_("Wait for the current sync to finish."))
            code = receipt(e.paths, pair.id, scope, a.confirm)
            if code is None:
                e.confirm(pair.id, kept.mode, kept.force, lambda out, err: self.guard(self.completed, out, err))
                return
            data["confirm"] = code
        self.finish(**data)

    def completed(self, outcome, error):
        rt = self.engine.runtime[self.pair.id]
        data = plan_of(outcome) if outcome else {}
        if not outcome or outcome.result != Result.OK:
            data["error"] = error or rt.message or data.get("message") or _("Stopped.")
        self.finish(id=self.pair.id, status=rt.status.name.lower(), **data)

    def conflicts(self):
        e, a, pid = self.engine, self.args, self.pair.id
        found = e.conflicts(pid)
        if a.command == "conflicts":
            return self.finish(conflicts=[asdict(item) for item in found])
        chosen = [item for item in found if a.all or (item.original == a.path and (a.date is None or item.date == a.date))]
        if not chosen or not a.all and len(chosen) != 1:
            raise CommandError(_("Choose an existing, unambiguous conflict."))
        decisions = [conflicts.decide(item, a.choice) for item in chosen]
        if any(d.choice is None for d in decisions):
            raise CommandError(_("Choose an existing, unambiguous conflict."))
        count, errors = e.resolve_conflicts(pid, decisions)
        self.finish(resolved=count, errors=errors)

    def refused(self, items):
        a, pair = self.args, self.pair
        plan = preflight.rename_plan(pair.local, items, pair.remote)
        if a.command == "unsynced":
            return self.finish(files=[dict(**asdict(item), suggested=new) for item, new in plan])
        moves = [(item.path, new) for item, new in plan if new and (a.all or item.path == a.path)]
        if not moves:
            raise CommandError(_("No matching name to rename."))
        count, errors = self.engine.rename_refused(pair.id, moves)
        self.finish(renamed=count, errors=errors)

    def copies(self, found):
        a = self.args
        index = versions.Index(self.pair, found)
        if a.command == "restore":
            self.engine.versions[self.pair.id] = index
            return self.restore()
        if a.open:
            version = index.by_id(a.open)
            app = getattr(self.engine, "app", None)
            if not app:
                raise CommandError(_("Start Spola first with spola --background."))
            if not version:
                raise CommandError(_("This action is unavailable on this system."))
            app.show_kept_copy(version)
            return self.finish(accepted=True)
        items = index.deleted_under(a.path or "") if a.deleted else index.of(a.path) if a.path else found
        self.finish(versions=[dict(id=v.id, **asdict(v)) for v in items])

    def restore(self):
        self.engine.restore_version(self.pair.id, self.args.version, self.args.mode,
                                    lambda rel, err: self.finish(path=rel, error=err))

    def trashed(self, entries, done, error):
        if error:
            self.finish(error=error)
        elif done:
            self.guard(self.from_trash, entries)

    def from_trash(self, entries):
        e, pair, a = self.engine, self.pair, self.args
        found = [entry for entry in entries if trash.in_folder(entry, e.cfg.mount_id, pair.remote)]
        if a.command == "trash":
            return self.finish(entries=[asdict(item) for item in found])
        chosen = [item for item in found if item.deleted == a.deleted and item.path in a.paths]
        if len(chosen) != len(a.paths):
            raise CommandError(_("The selected files are no longer in the trash."))

        def done(result, reuploads, error):
            self.finish(restored=asdict(result) if result else None, reuploads=reuploads, error=error)
        if not e.restore_from_trash(pair.id, chosen, lambda *_: None, done):
            raise CommandError(_("This folder is being synced by another Spola process."))


def serve(engine, data):
    command = Command(engine, data, live=True)
    GLib.idle_add(command.guard, command.start)
    return command.result.result()


def share(session, client, path, args):
    """Use the sharing dialog's client. Never serialize passwords."""
    def link_data(link):
        return {key: value for key, value in asdict(link).items() if key != "password"}

    def access_data(access):
        return dict(path=access.path, can_manage=access.can_manage, inherited=access.inherited,
                    members=[dict(id=m.id, name=m.name, email=m.email, permissions=dict(m.permissions),
                                  owner=m.owner, group=m.is_group) for m in access.members])

    state = client.load(path)
    session.require_current()
    action = args.action
    if action == "list":
        return dict(links=[link_data(link) for link in state.links],
                    inherited_links=[link_data(link) for link in state.inherited_links],
                    access=access_data(state.access) if state.access else None,
                    inherited=[access_data(item) for item in state.inherited])
    if action == "create":
        return dict(link=link_data(client.create_link(path)))
    if action == "revoke" and state.links:
        client.revoke_links(state.links)
        return dict(revoked=len(state.links))
    if action == "edit" and state.link:
        link = client.update_link(state.link, password_mode=args.password_mode, password=getattr(args, "password", ""),
                                  valid_to=sharing.UNCHANGED if args.expires is None else args.expires or None,
                                  downloadable=sharing.UNCHANGED if not args.download else args.download == "on")
        return dict(link=link_data(link))
    access = state.access
    member = next((m for m in access.members if m.id == args.member and not m.owner and not m.is_group), None
                  ) if access and access.can_manage else None
    if action == "remove" and member:
        client.remove_member(access, member.id)
        return dict(removed=member.id)
    if action in ("invite", "update"):
        perms = sharing.permissions_for_role(args.role, member.permissions if member else None)
        if args.role == "custom":
            if not isinstance(args.permissions, dict) or not all(type(v) is bool for v in args.permissions.values()):
                raise CommandError(_("Choose a valid access role."))
            perms.update(args.permissions)
        if action == "invite" and state.can_invite and args.email:
            client.invite(path, args.email, perms)
            return dict(invited=args.email)
        if action == "update" and member:
            client.update_member(access, member.id, perms)
            return dict(updated=member.id)
    raise CommandError(_("This action is unavailable on this system."))
