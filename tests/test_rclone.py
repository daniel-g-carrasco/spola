#!/usr/bin/env python3
"""rclone command lines and log parsing, on logs recorded from rclone 1.74.3."""

import json
import unittest
from pathlib import Path

from _setup import fixture_lines

from spola.app.rclone import (DEFAULT_EXCLUDES, DEFAULT_FILTERS, FORBIDDEN_FLAGS, BisyncRequest, Event, Kind, Mode,
                              Plan, Result, bisync_args, clean_env, confirmed_max_delete, conflict_suffix,
                              default_excluded, describe, effective_max_delete, exclude_lines,
                              fold_case_renames, koofr_env, parse_line, relative_path, remote_spec, summarize)


def request(**kw):
    base = dict(path1="/home/u/data/work", path2="koofr:data/work", workdir=Path("/s/wd"),
                rclone_config=Path("/s/no.conf"), filters_file=Path("/s/f.txt"),
                backup_dir1=Path("/d/bk"), max_delete=10)
    base.update(kw)
    return BisyncRequest(**base)


class LocalAccessTest(unittest.TestCase):
    def test_windows_access_denied_requires_the_exact_local_root(self):
        event = Event(Kind.ERROR, r'failed to open directory "sub/a": open \\?\C:\work\sub\a: Access is denied.', "error")
        self.assertEqual(summarize(7, [event], "C:/work/", "koofr:b").unreadable_dirs, ("sub/a",))
        self.assertFalse(summarize(7, [event], "C:/other/", "koofr:b").unreadable_dirs)

    def test_local_denials_and_resilient_abort(self):
        errors = [f'failed to open directory "work/{i}": open /a/work/{i}: permission denied' for i in range(32)]
        messages = errors * 2 + ["There were errors while building listings. Aborting as it is too dangerous to continue.",
                                "Bisync critical error: <nil>",
                                "Bisync aborted. Error is retryable without --resync due to --resilient mode.",
                                "Failed to bisync with 33 errors: last error was: bisync aborted"]
        events = [parse_line(json.dumps({"level": "error" if i <= 65 else "notice", "msg": line}))
                  for i, line in enumerate(messages)]
        events.append(parse_line(json.dumps({"level": "info", "msg": "", "stats":
                                            {"transfers": 0, "deletes": 0, "renames": 0, "bytes": 0}})))
        out = summarize(7, events, "/a/", "koofr:b")
        self.assertIs(out.result, Result.RETRY)
        self.assertEqual(len(out.unreadable_dirs), 32)
        self.assertTrue(out.retry_without_resync)
        for other in ("corrupt listing", "Invalid response status! Got 403", "dial tcp: connection refused",
                      'failed to open directory "../bad": open /bad: permission denied'):
            mixed = summarize(7, events + [Event(Kind.ERROR, other, "error")], "/a/", "koofr:b")
            self.assertIs(mixed.result, Result.NEEDS_REPAIR)
        self.assertIs(summarize(7, events[:-3], "/a/", "koofr:b").result, Result.NEEDS_REPAIR)
        events[-1].stats["deletes"] = 1
        self.assertIs(summarize(7, events, "/a/", "koofr:b").result, Result.NEEDS_REPAIR)


class ArgsTest(unittest.TestCase):
    def test_safe_defaults(self):
        args = bisync_args("rclone", request())
        self.assertEqual(args[:4], ["rclone", "bisync", "/home/u/data/work/", "koofr:data/work"])
        self.assertEqual(args[args.index("--max-delete") + 1], "10")
        for flag in ("--resilient", "--recover", "--use-json-log", "--suffix-keep-extension",
                     "--skip-links", "--slow-hash-sync-only"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--conflict-resolve") + 1], "none")
        self.assertEqual(args[args.index("--config") + 1], str(Path("/s/no.conf")))     # the system's own path
        for flag in ("--resync", "--force", "--dry-run", "--check-sync"):
            self.assertNotIn(flag, args)
        self.assertIn("--track-renames", args)
        # two identical files moved in one run: each to its own place, not at random
        self.assertEqual(args[args.index("--track-renames-strategy") + 1], "hash,modtime")
        self.assertIn("--ignore-times", args)          # never a Koofr copy deleted ahead of its upload
        self.assertFalse(set(args) & FORBIDDEN_FLAGS)

    def test_times_within_a_millisecond_are_the_same(self):
        # Koofr keeps times to the millisecond: in every mode, or a file moved
        # here would look changed and go up again at the next run
        for mode in Mode:
            args = bisync_args("rclone", request(mode=mode))
            self.assertEqual(args[args.index("--modify-window") + 1], "1ms", mode)

    def test_resync_force_dryrun_only_when_asked(self):
        args = bisync_args("rclone", request(mode=Mode.RESYNC, dry_run=True))
        self.assertIn("--resync", args)
        self.assertEqual(args[args.index("--resync-mode") + 1], "newer")
        self.assertIn("--dry-run", args)
        self.assertNotIn("--force", args)
        self.assertIn("--force", bisync_args("rclone", request(force=True)))
        self.assertNotIn("--track-renames", args)
        args = bisync_args("rclone", request(mode=Mode.CHECK))
        self.assertEqual(args[args.index("--check-sync") + 1], "only")
        self.assertNotIn("--track-renames", args)

    def test_forbidden_flags_are_refused(self):
        for flag in ("--delete-excluded", "--inplace", "--copy-links", "-L"):
            with self.assertRaises(ValueError, msg=flag):
                bisync_args("rclone", request(extra_test_flags=[flag]))

    def test_password_never_in_argv_and_env_is_clean(self):
        env = koofr_env("me@example.com", "OBSCURED", base={"HOME": "/h", "RCLONE_CONFIG_PASS": "x",
                                                            "RCLONE_CONFIG_KOOFR_ENDPOINT": "evil"})
        self.assertEqual(env["RCLONE_CONFIG_KOOFR_PASSWORD"], "OBSCURED")
        self.assertEqual(env["RCLONE_CONFIG_KOOFR_TYPE"], "koofr")
        self.assertNotIn("RCLONE_CONFIG_PASS", env)
        self.assertNotIn("RCLONE_CONFIG_KOOFR_ENDPOINT", env)
        self.assertEqual(env["HOME"], "/h")
        self.assertNotIn("OBSCURED", " ".join(bisync_args("rclone", request())))
        self.assertEqual(clean_env({"RCLONE_X": "1", "A": "2"}), {"A": "2"})

    def test_remote_spec(self):
        self.assertEqual(remote_spec("/data/work"), "koofr:data/work")
        self.assertEqual(remote_spec("/"), "koofr:")

    def test_max_delete(self):
        self.assertEqual(effective_max_delete(10, None), 10)
        self.assertEqual(effective_max_delete(10, 60000), 1)     # 1%: 600 files, about the cap, not 6,000
        self.assertEqual(effective_max_delete(10, 20), 25)     # 5 of 20 files
        self.assertEqual(effective_max_delete(10, 3), 100)     # tiny folder
        self.assertEqual(effective_max_delete(0, None), 1)     # never "no limit"
        self.assertEqual(effective_max_delete(500, None), 100)


def events(name):
    return [e for e in (parse_line(line) for line in fixture_lines(name)) if e]


class ParseTest(unittest.TestCase):
    def test_max_delete_abort(self):
        out = summarize(1, events("max-delete-abort.jsonl"), "/ROOT/a/", "/ROOT/b/")
        self.assertIs(out.result, Result.NEEDS_CONFIRMATION)
        self.assertIn("too many deletes", out.message)

    def test_sync_with_conflict(self):
        evs = events("sync-with-conflict.jsonl")
        out = summarize(0, evs, "/ROOT/a/", "/ROOT/b/")
        self.assertIs(out.result, Result.OK)
        self.assertEqual(out.plan.conflicts, ["f1.txt"])
        self.assertEqual(out.plan.upload, ["f1.txt.conflict1", "new.txt"])
        self.assertEqual(out.plan.download, ["f1.txt.conflict2"])
        self.assertEqual(out.plan.delete_local, ["f3.txt"])
        self.assertEqual(out.plan.delete_remote, [])
        self.assertEqual(out.stats["transfers"], 5)
        deltas = [(e.side, e.action, e.path) for e in evs if e.kind is Kind.DELTA]
        self.assertIn(("Path2", "File was deleted", "f3.txt"), deltas)

    def test_sync_dry_run_plan(self):
        out = summarize(0, events("sync-dry-run.jsonl"), "/ROOT/a/", "/ROOT/b/")
        # the preview already names the conflict copies as they will be
        self.assertEqual(out.plan.upload, ["f1.txt.conflict1", "new.txt"])
        self.assertEqual(out.plan.download, ["f1.txt.conflict2"])
        self.assertEqual(out.plan.delete_local, ["f3.txt"])
        self.assertEqual(out.plan.conflicts, ["f1.txt"])

    def test_resync_preview_and_real(self):
        for name in ("resync-dry-run.jsonl", "resync.jsonl"):
            out = summarize(0, events(name), "/ROOT/a/", "/ROOT/b/")
            self.assertIs(out.result, Result.OK, name)
            self.assertEqual(sorted(out.plan.download), ["differ.txt", "only-remote.txt"], name)
            self.assertEqual(out.plan.upload, ["only-local.txt"], name)
            self.assertEqual(out.plan.replace_local, ["differ.txt"], name)
            self.assertEqual(out.plan.delete_local + out.plan.delete_remote, [], name)

    def test_real_koofr_paths(self):
        # recorded on Koofr: queue lines carry "koofr{hash}:" and "local{hash}:" prefixes
        for name in ("koofr-sync.jsonl", "koofr-sync-dry-run.jsonl"):
            out = summarize(0, events(name), "/home/user/scratch/spola-test/", "koofr:spola-test")
            self.assertIs(out.result, Result.OK, name)
            self.assertEqual(sorted(out.plan.upload), ["appunti.txt", "nuovo-locale.txt"], name)
            self.assertEqual(sorted(out.plan.download), ["dal-cloud.txt", "nuovo-cloud.txt"], name)
            self.assertEqual(out.plan.delete_remote, ["Progetti/nota-01.txt"], name)
        out = summarize(0, events("koofr-resync.jsonl"), "/home/user/scratch/spola-test/", "koofr:spola-test")
        self.assertEqual(len(out.plan.upload), 23)
        self.assertEqual(sorted(out.plan.download), ["comune.txt", "dal-cloud.txt"])
        self.assertEqual(out.plan.replace_local, ["comune.txt"])

    def test_renames_recorded_on_koofr(self):
        # recorded on Koofr: two files renamed here (one into a new folder), a
        # new file, a deleted one and a conflict, whose two copies bisync renames
        # with the same "Moved ... to" line as a rename; then a rename on Koofr.
        # The preview and the run say the same.
        roots = ("/home/user/renames/", "koofr:renames")
        for name in ("koofr-renames-dry-run.jsonl", "koofr-renames.jsonl"):
            plan = summarize(0, events(name), *roots).plan
            self.assertEqual(sorted(plan.moved_remote),
                             [("IMG_00.jpg", "2026/holiday-00.jpg"), ("IMG_01.jpg", "renamed-01.jpg")], name)
            self.assertEqual(plan.moved_local, [], name)
            # what a move replaces is neither an upload nor a delete; the rest is
            self.assertEqual(sorted(plan.upload), ["2026", "IMG_05.conflict-local-2026-10-13-1.jpg", "new.txt"], name)
            self.assertEqual(plan.download, ["IMG_05.conflict-koofr-2026-10-13-1.jpg"], name)
            self.assertEqual(plan.delete_remote, ["old.txt"], name)
            self.assertEqual(plan.conflicts, ["IMG_05.jpg"], name)
            self.assertIn("2 moved", describe(plan), name)
        for name in ("koofr-renamed-there-dry-run.jsonl", "koofr-renamed-there.jsonl"):
            plan = summarize(0, events(name), *roots).plan
            self.assertEqual(plan.moved_local, [("IMG_02.jpg", "from-windows-02.jpg")], name)
            self.assertEqual(plan.upload + plan.download + plan.delete_local + plan.delete_remote, [], name)
            self.assertFalse(plan.empty, name)

    def test_a_rename_by_case_alone_is_one_move(self):
        # recorded on Koofr: "Screencasts" renamed "screencasts" here, the
        # files of "00. Screen" moved into it, "00-readme.md" deleted. The
        # preview plans the renamed folder as deleted and uploaded again (Koofr
        # cannot tell the two names apart); the run, with the folder renamed
        # on Koofr first, finds both sides the same. Both say one move.
        from spola.app.preflight import CaseRename
        roots = ("/home/user/scratch/spola-case-probe/local/", "koofr:case-rename")
        renames = [CaseRename("Screencasts", "screencasts", "Screencasts")]
        moves = [("00. Screen/screen-0.mp4", "screencasts/screen-0.mp4"),
                 ("00. Screen/screen-1.mp4", "screencasts/screen-1.mp4"),
                 ("00. Screen/screen-2.mp4", "screencasts/screen-2.mp4")]
        for name in ("koofr-case-rename-dry-run.jsonl", "koofr-case-rename.jsonl"):
            plan = summarize(0, events(name), *roots).plan
            fold_case_renames(plan, renames)
            self.assertEqual(plan.moved_remote[0], ("Screencasts", "screencasts"), name)
            self.assertEqual(sorted(plan.moved_remote[1:]), moves, name)
            self.assertEqual(plan.upload, [], name)
            self.assertEqual(plan.delete_remote, ["00-readme.md", "00. Screen"], name)
            self.assertEqual(plan.conflicts, [], name)
        # without the rename, the preview would delete the folder on Koofr
        plan = summarize(0, events("koofr-case-rename-dry-run.jsonl"), *roots).plan
        self.assertIn("screencasts/cast-0.mp4", plan.delete_remote)

    def test_windows_paths(self):
        # recorded on Windows: rclone writes "local{HK82T}://?/D:/..." for a
        # local path; the root may come with backslashes, in another case
        base = "D:/a/_temp/msys64/tmp/spola-win-2zruds14"
        for path1 in (f"{base}/local/", base.replace("/", "\\") + "\\local\\", "d:/A/_temp/msys64/tmp/spola-win-2zruds14/local"):
            for name in ("windows-sync-dry-run.jsonl", "windows-sync.jsonl"):
                plan = summarize(0, events(name), path1, f"{base}/remote").plan
                self.assertEqual(sorted(plan.upload), ["f00.txt", "new.txt"], (path1, name))
                self.assertEqual(plan.download, ["from-koofr.txt"], (path1, name))
                self.assertEqual(plan.delete_remote, ["f01.txt"], (path1, name))
                self.assertEqual(plan.moved_remote, [("sub/photo.jpg", "sub/renamed.jpg")], (path1, name))
        self.assertEqual(relative_path("local{HK82T}://?/C:/Users/me/Koofr/a/b.txt", ["C:\\Users\\me\\Koofr/"]), "a/b.txt")
        self.assertEqual(relative_path("koofr{kFw_7}:data/work/x.txt", ["C:\\Users\\me\\work/", "koofr:data/work"]), "x.txt")
        # on Linux a backslash is part of a name
        self.assertEqual(relative_path("/home/u/a\\b.txt", ["/home/u/"]), "a\\b.txt")

    def test_which_safety_check_stopped_the_run(self):
        out = summarize(1, events("max-delete-abort.jsonl"), "/ROOT/a/", "/ROOT/b/")
        self.assertEqual((out.result, out.safety), (Result.NEEDS_CONFIRMATION, "deletes"))
        self.assertEqual(out.excess, {"Path2": (1, 4)})         # what bisync counted, for the confirmed run
        line = json.dumps({"level": "error", "object": "Safety abort",
                           "msg": 'Safety abort: all files were changed on Path1 "x". Run with --force if desired.'})
        out = summarize(1, [parse_line(line)], "/ROOT/a/", "/ROOT/b/")
        self.assertEqual((out.result, out.safety), (Result.NEEDS_CONFIRMATION, "all-changed"))
        self.assertEqual(summarize(0, events("koofr-sync.jsonl"), "/home/user/x/", "koofr:x").safety, "")

    def test_the_deletion_limit_has_a_floor_and_a_cap(self):
        from spola.app.rclone import MAX_FREE_DELETES, MIN_FREE_DELETES, allowed_changes
        self.assertEqual(effective_max_delete(10, 20), 25)                  # 5 files of 20 may go
        self.assertEqual(effective_max_delete(10, 1000), 10)
        self.assertEqual(effective_max_delete(10, 42579), 2)                # not 4,257 files unasked
        self.assertEqual(effective_max_delete(100, 42579), 2)
        self.assertGreaterEqual(effective_max_delete(10, 42579) * 42579 // 100, MAX_FREE_DELETES)
        self.assertEqual(effective_max_delete(10, None), 10)
        self.assertEqual(MIN_FREE_DELETES, 5)
        self.assertEqual(allowed_changes(10, 100), 50)                      # the floor
        self.assertEqual(allowed_changes(10, 3000), 300)
        self.assertEqual(allowed_changes(10, 42579), 500)                   # the cap

    def test_a_confirmed_run_may_change_what_its_preview_showed_and_little_more(self):
        from spola.app.rclone import confirmed_max_changes
        plan = Plan(upload=["a", "b", "c", "new1", "new2"])
        bases = ({"a": 1, "b": 1, "c": 1, "d": 1}, {})                       # here: a, b, c changed; the rest new
        self.assertEqual(confirmed_max_changes(plan, bases), 5)
        self.assertEqual(confirmed_max_changes(Plan(upload=[f"f{i}" for i in range(400)]),
                                               ({f"f{i}": 1 for i in range(400)}, {})), 408)
        self.assertEqual(confirmed_max_changes(plan, None), 2)
        # changed here and on Koofr both: a conflict in the plan, counted all the same
        self.assertEqual(confirmed_max_changes(Plan(upload=["a"], conflicts=["b", "c"]), bases), 5)
        # changed here the same way as on Koofr: in no list of the plan; the check's own count rules
        self.assertEqual(confirmed_max_changes(plan, bases, seen=60), 62)
        self.assertEqual(confirmed_max_changes(plan, bases, seen=2), 5)

    def test_a_confirmed_run_may_delete_what_its_preview_showed_and_little_more(self):
        plan = Plan(delete_remote=["a", "b", "c"], moved_remote=[("d", "e")], delete_local=["f"])
        # 4 gone here of 20 entries (20%), 1 gone on Koofr of 40: 20 + the margin
        self.assertEqual(confirmed_max_delete(plan, (20, 40)), 22)
        self.assertEqual(confirmed_max_delete(plan, (3, 3)), 100)          # more than all: capped
        self.assertEqual(confirmed_max_delete(Plan(), (20, 20)), 2)         # nothing to delete: next to none
        self.assertEqual(confirmed_max_delete(plan, None), 100)            # no listing to bound against
        # gone from both sides: nothing in the plan, but bisync counts them (20 of 40: 50%)
        self.assertEqual(confirmed_max_delete(Plan(), (40, 40), {"Path1": (20, 40)}), 52)
        self.assertEqual(confirmed_max_delete(plan, (20, 40), {"Path2": (2, 40)}), 22)

    def test_names_bisync_quotes(self):
        # a quote, a backslash or a control character in a name: bisync
        # writes the path the Go way, in quotes; the preview must show the name
        lines = [json.dumps({"level": "notice", "msg": m}) for m in (
            '- Path2             Queue delete                                - "local{HK82T}:/h/b/quote \\"q\\".txt"',
            '- Path2             Queue delete                                - "local{HK82T}:/h/b/back\\\\slash.txt"',
            '- Path2             Queue delete                                - local{HK82T}:/h/b/plain.txt',
            '- Path1             File was deleted                            - "quote \\"q\\".txt"')]
        out = summarize(0, [parse_line(l) for l in lines], "/h/a/", "/h/b")
        self.assertEqual(out.plan.delete_remote, ["back\\slash.txt", "plain.txt", 'quote "q".txt'])

    def test_a_control_character_in_a_left_out_name_cannot_split_the_rules(self):
        from spola.app.preflight import Refused
        self.assertEqual(exclude_lines([Refused("new\nline.txt", False, "emoji"), Refused("tab\there", True, "emoji")]),
                         "/new?line.txt\n/tab?here/**\n")

    def test_a_preview_rclone_counted_but_the_lines_did_not_say_is_refused(self):
        stats_only = [ev for ev in events("koofr-sync-dry-run.jsonl") if ev.kind is Kind.STATS]
        out = summarize(0, stats_only, "/home/user/x/", "koofr:x")
        self.assertIsNot(out.result, Result.OK)
        self.assertIn("could not be read", out.message)
        self.assertTrue(out.plan.empty)

    def test_forbidden_values_are_refused_too(self):
        for extra in (["--conflict-loser", "delete"], ["--conflict-resolve=newer"], ["--size-only"], ["--immutable"]):
            with self.assertRaises(ValueError, msg=extra):
                bisync_args("rclone", request(extra_test_flags=extra))
        bisync_args("rclone", request(extra_test_flags=["--conflict-loser", "num"]))     # the one Spola uses

    def test_a_pairs_own_exclusions(self):
        # read as rclone reads them (core/filters.py, test_filters.py)
        from spola.core.filters import Filters
        excluded = Filters("# mine\n- *.tmp\n+ keep.tmp\n- build/**\n- /Trash/**\n").excluded
        self.assertTrue(excluded("a/b.tmp"))
        self.assertTrue(excluded("a/keep.tmp"))         # the first rule that matches wins
        self.assertTrue(excluded("src/build/x.o"))
        self.assertTrue(excluded("Trash/x"))
        self.assertFalse(excluded("a/Trash/x"))
        self.assertFalse(excluded("a/b.txt"))

    def test_a_side_with_nothing_left(self):
        # recorded with rclone 1.75: a side emptied or gone stops bisync; a
        # resync on a folder gone says "directory not found"
        def outcome(*messages, code=7):
            return summarize(code, [parse_line(json.dumps({"level": "error", "msg": m})) for m in messages], "/h/a/", "koofr:x")
        out = outcome("Empty current Path2 listing. Cannot sync to an empty directory: /w/a..b.path2.lst-new",
                      "\u001b[31mBisync critical error: empty current Path2 listing: /w/a..b.path2.lst-new\u001b[0m")
        self.assertEqual((out.result, out.empty_side, out.root_missing), (Result.NEEDS_REPAIR, "Path2", False))
        self.assertEqual(outcome("Empty current Path1 listing. Cannot sync to an empty directory: /w/x").empty_side, "Path1")
        out = outcome("error reading source root directory: directory not found",
                      "Bisync critical error: directory not found")
        self.assertEqual((out.empty_side, out.root_missing), ("", True))
        self.assertEqual((outcome("Bisync critical error: path1 and path2 are out of sync").empty_side,
                          outcome("x").root_missing), ("", False))

    def test_a_preview_says_how_much_goes_each_way(self):
        out = summarize(0, events("resync-dry-run.jsonl"), "/ROOT/a/", "/ROOT/b/")
        self.assertEqual((out.plan.upload_bytes, out.plan.download_bytes), (6, 20))
        out = summarize(0, events("koofr-renames-dry-run.jsonl"), "/home/user/renames/", "koofr:renames")
        self.assertEqual(out.plan.upload_bytes, 8)               # new.txt; the moves copy nothing
        # a real run does not say
        out = summarize(0, events("resync.jsonl"), "/ROOT/a/", "/ROOT/b/")
        self.assertEqual((out.plan.upload_bytes, out.plan.download_bytes), (0, 0))

    def test_a_move_without_its_confirmation_is_not_a_rename(self):
        evs = [parse_line(text) for text in (
            '{"level":"info","msg":"- Path1 Do queued copies to - Path2"}',
            '{"level":"info","msg":"Moved (server-side) to: a.conflict-local-2026-10-13-1.txt","object":"a.txt"}',
            '{"level":"info","msg":"Moved (server-side) to: b.txt","object":"c.txt"}',
            '{"level":"info","msg":"Renamed from \\"x.txt\\"","object":"y.txt"}')]
        self.assertEqual([e.kind for e in evs[1:]], [Kind.MOVED, Kind.MOVED, Kind.RENAMED])
        self.assertEqual((evs[1].path, evs[1].target), ("a.txt", "a.conflict-local-2026-10-13-1.txt"))
        self.assertEqual(summarize(0, evs, "/h/x/", "koofr:x").plan.moved_remote, [])

    def test_a_warning_is_a_conflict_only_when_the_copies_are_renamed(self):
        # "New or changed in both paths", then: renamed copies (a conflict),
        # "Files are equal" (the same file on both sides), nothing (a folder
        # made on both sides). A dry run says "skipped rename" instead.
        def plan(lines, path2="koofr:x"):
            return summarize(0, [parse_line(text) for text in lines], "/h/x/", path2).plan
        warn = '{"level":"notice","msg":"- WARNING           New or changed in both paths                - %s"}'
        real = plan([warn % "a.txt",
                     '{"level":"notice","msg":"- Path1 Renaming Path1 copy - local{HK82T}:/h/x/a.conflict-local-2026-10-13-1.txt"}',
                     warn % "b.jpg", '{"level":"info","msg":"Files are equal! Skipping: b.jpg"}',
                     warn % "2021"])
        self.assertEqual(real.conflicts, ["a.txt"])
        dry = plan([warn % "a.txt",
                    '{"level":"notice","msg":"Skipped rename as --dry-run is set","skipped":"rename","object":"a.txt"}',
                    warn % "b.jpg", '{"level":"info","msg":"Files are equal! Skipping: b.jpg"}'])
        self.assertEqual(dry.conflicts, ["a.txt"])

    def test_remote_hashes_with_underscore_and_dash(self):
        # URL-safe base64: koofr{kFw_7}, koofr{a-b9Z}
        roots = ["/home/u/camera-roll/", "koofr:data/media/photos/camera-roll"]
        self.assertEqual(relative_path("koofr{kFw_7}:data/media/photos/camera-roll/2021/a.jpg", roots), "2021/a.jpg")
        self.assertEqual(relative_path("koofr{a-b9Z}:data/media/photos/camera-roll/b.jpg", roots), "b.jpg")
        self.assertEqual(relative_path("local{HK82T}:/home/u/camera-roll/c.jpg", roots), "c.jpg")

    def test_root_remote(self):
        out = summarize(0, [parse_line('{"level":"info","msg":"- Path1 Queue copy to Path2 - koofr{ab12}:a/b.txt"}')],
                        "/h/x/", "koofr:")
        self.assertEqual(out.plan.upload, ["a/b.txt"])

    def test_critical(self):
        out = summarize(7, events("critical-no-listings.jsonl"), "/ROOT/a/", "/ROOT/b/")
        self.assertIs(out.result, Result.NEEDS_REPAIR)

    def test_exit_codes(self):
        self.assertIs(summarize(1, [], "a", "b").result, Result.RETRY)
        self.assertIs(summarize(2, [], "a", "b").result, Result.FAILED)
        self.assertIs(summarize(7, [], "a", "b").result, Result.NEEDS_REPAIR)
        self.assertIs(summarize(1, [], "a", "b", cancelled=True).result, Result.CANCELLED)

    def test_plain_and_garbage_lines(self):
        self.assertIs(parse_line("2026/10/10 NOTICE: something").kind, Kind.OTHER)
        self.assertIsNone(parse_line("   "))
        self.assertIsNone(parse_line("[1, 2]"))


class DefaultsTest(unittest.TestCase):
    def test_default_excluded_mirrors_the_filters(self):
        for rel in ("a/b/node_modules/x/y.js", "node_modules/", "SyncTrash/a/b", ".cache/x", ".cache/",
                    "~$doc.docx", "sub/.~lock.a.odt#", "x/Thumbs.db", "a.part", ".Trash-1000/f",
                    "d/desktop.ini", "x.syncState"):
            self.assertTrue(default_excluded(rel), rel)
        for rel in ("doc.txt", "sub/.cache/x", "sub/.cache/", "node_modules.txt", "my node_modules/x",
                    "Thumbs.db.bak", "a/SyncTrash.txt"):
            self.assertFalse(default_excluded(rel), rel)
        for pattern in DEFAULT_EXCLUDES:
            self.assertIn(f"- {pattern}\n", DEFAULT_FILTERS)

    def test_conflict_suffix(self):
        self.assertEqual(conflict_suffix("conflitto-locale", "conflitto-koofr"),
                         "conflitto-locale-{DateOnly}-,conflitto-koofr-{DateOnly}-")
        self.assertEqual(conflict_suffix("bad, word/x", ""), "bad-word-x-{DateOnly}-,conflict-{DateOnly}-")
        args = bisync_args("rclone", request(conflict_suffix="a-{DateOnly}-,b-{DateOnly}-"))
        self.assertEqual(args[args.index("--conflict-suffix") + 1], "a-{DateOnly}-,b-{DateOnly}-")
        self.assertEqual(args[args.index("--conflict-loser") + 1], "num")     # never "pathname"
        self.assertEqual(args[args.index("--checkers") + 1], "16")
        args = bisync_args("rclone", request(bwlimit="500k:off"))
        self.assertEqual(args[args.index("--bwlimit") + 1], "500k:off")
        args = bisync_args("rclone", request(user_agent="Spola/0.1.0 (abcd1234)"))
        self.assertEqual(args[args.index("--user-agent") + 1], "Spola/0.1.0 (abcd1234)")

    def test_describe(self):
        self.assertEqual(describe(Plan()), "")
        plan = Plan(upload=["a", "b", "c"], download=["d"], replace_local=["d"], delete_remote=["e"],
                    delete_local=["f"], conflicts=["g"])
        self.assertEqual(describe(plan), "3 files to Koofr, 1 file from Koofr, 2 deleted, 1 conflict")
        self.assertEqual(describe(Plan(moved_remote=[("a", "b")], moved_local=[("c", "d")])), "2 moved")

    def test_network_failure_is_a_retry_not_a_repair(self):
        net = Event(Kind.ERROR, "Failed to copy: Post https://app.koofr.net/...: dial tcp: lookup app.koofr.net: no such host", "error")
        crit = Event(Kind.CRITICAL, "Bisync critical error: ...", "error")
        out = summarize(7, [net, crit], "/a/", "koofr:b")
        self.assertIs(out.result, Result.RETRY)
        self.assertTrue(out.network)
        self.assertIs(summarize(7, [crit], "/a/", "koofr:b").result, Result.NEEDS_REPAIR)

    REFUSAL = ("error reading destination directory: Invalid response status! Got 429, expected [200]; headers: map[Cache-Control:[no-cache] Content-Length:[117] Content-Type:[text/html]], content: <html><body><h1>429 Too Many Requests</h1>\\nYou have sent too many requests in a given amount of time.\\n</body></html>\\n")

    def test_a_refusal_of_koofr_is_a_retry_not_a_repair(self):
        # 13/11/2026: Koofr answered 429 to 365 folder listings of a run;
        # bisync stopped with a critical error and Spola asked for a repair,
        # which ran into the same refusal
        refused = Event(Kind.ERROR, self.REFUSAL, "error")
        crit = Event(Kind.CRITICAL, "Bisync critical error: march failed with 365 error(s)", "error")
        out = summarize(7, [refused, crit], "/a/", "koofr:b")
        self.assertIs(out.result, Result.RETRY)
        self.assertTrue(out.busy)
        self.assertFalse(out.network)
        gone = Event(Kind.ERROR, "Invalid response status! Got 503, expected [200]", "error")
        self.assertTrue(summarize(7, [gone, crit], "/a/", "koofr:b").busy)
        # A critical log without evidence of a safe retry still needs review.
        denied = Event(Kind.ERROR, "Invalid response status! Got 403, expected [200]", "error")
        out = summarize(7, [denied, crit], "/a/", "koofr:b")
        self.assertIs(out.result, Result.NEEDS_REPAIR)
        self.assertFalse(out.busy)

    def test_remote_denial_is_not_a_lost_listing_or_a_busy_service(self):
        for code in ("401", "403"):
            refused = Event(Kind.ERROR, f"Invalid response status! Got {code}, expected [200]; headers: secret", "error")
            events = [refused, Event(Kind.CRITICAL, "Bisync critical error: <nil>", "error"),
                      Event(Kind.OTHER, "Bisync aborted. Error is retryable without --resync due to --resilient mode.", "notice"),
                      Event(Kind.STATS, "", "notice", stats=dict.fromkeys(("bytes", "deletes", "renames", "transfers"), 0))]
            out = summarize(7, events, "/a/", "koofr:b")
            self.assertIs(out.result, Result.RETRY)
            self.assertEqual(out.remote_denial, code)
            self.assertNotIn("secret", out.message)
            self.assertFalse(out.busy or out.complete)
            self.assertIs(summarize(7, events, "/a/", "koofr:b", cancelled=True).result, Result.CANCELLED)
            for other in ("corrupt listing", "Invalid response status! Got 503", "dial tcp: connection refused"):
                mixed = summarize(7, events + [Event(Kind.ERROR, other, "error")], "/a/", "koofr:b")
                self.assertIs(mixed.result, Result.NEEDS_REPAIR)
            events[-1].stats["deletes"] = 1
            self.assertIs(summarize(7, events, "/a/", "koofr:b").result, Result.NEEDS_REPAIR)
            early = summarize(1, [refused], "/a/", "koofr:b")
            self.assertEqual(early.remote_denial, code)
            self.assertIs(early.result, Result.RETRY)

    def test_account_does_not_infer_a_rejected_password_from_a_file_name(self):
        from unittest import mock
        from spola.app import account
        paths = mock.Mock()
        creds = account.Credentials("dev", "")
        with mock.patch.object(account.subprocess, "run") as run:
            run.return_value.returncode = 1
            for text, expected in (("Failed to read folder 401.txt", "401.txt"),
                                   ("Invalid response status! Got 401, expected [200]", "app password"),
                                   ("HTTP 403 Forbidden; headers: secret", "permissions")):
                run.return_value.stderr = text
                with self.assertRaises(account.AccountError) as err:
                    account.check("rclone", paths, creds)
                self.assertIn(expected, str(err.exception))
                self.assertNotIn("secret", str(err.exception))

    def test_an_error_is_said_in_a_line_a_person_can_read(self):
        from spola.app.rclone import plain_reason, refusal
        self.assertEqual(refusal(self.REFUSAL), "429")
        said = plain_reason(self.REFUSAL)
        self.assertIn("too many requests", said)
        for junk in ("<html>", "headers", "Content-Length", "\n"):
            self.assertNotIn(junk, said)
        self.assertIn("503", plain_reason("Invalid response status! Got 503, expected [200]"))
        self.assertEqual(plain_reason("  first   line \n second line"), "first line")
        self.assertEqual(len(plain_reason("x" * 500)), 160)
        self.assertEqual(plain_reason(""), "")

    def test_after_a_refusal_the_run_asks_less_at_a_time(self):
        from spola.app.rclone import GENTLE_CHECKERS, GENTLE_TPS
        req = BisyncRequest(path1="/a", path2="koofr:b", workdir=Path("/w"), rclone_config=Path("/c"),
                            filters_file=Path("/f"), backup_dir1=Path("/k"), max_delete=10)
        usual = bisync_args("rclone", req)
        self.assertEqual(usual[usual.index("--checkers") + 1], "16")
        self.assertNotIn("--tpslimit", usual)
        req.gentle = True
        gentle = bisync_args("rclone", req)
        self.assertEqual(gentle.count("--checkers"), 1)
        self.assertEqual(gentle[gentle.index("--checkers") + 1], str(GENTLE_CHECKERS))
        self.assertEqual(gentle[gentle.index("--tpslimit") + 1], str(GENTLE_TPS))


class FindRcloneTest(unittest.TestCase):
    def test_the_windows_build_runs_only_the_rclone_it_ships(self):
        import os
        import sys
        import tempfile
        from unittest import mock

        from spola.app import rclone as rclone_mod
        with (tempfile.TemporaryDirectory() as tmp,
              mock.patch.dict(os.environ, {"SPOLA_RCLONE": "C:/elsewhere/rclone.exe"}),
              mock.patch.object(sys, "frozen", True, create=True),
              mock.patch.object(sys, "_MEIPASS", tmp, create=True)):
            self.assertIsNone(rclone_mod.find_rclone())         # none shipped: none at all, not the environment's
            (Path(tmp) / "rclone.exe").write_bytes(b"")
            self.assertEqual(rclone_mod.find_rclone(), str(Path(tmp) / "rclone.exe"))
        with mock.patch.dict(os.environ, {"SPOLA_RCLONE": "/opt/rclone"}):
            self.assertEqual(rclone_mod.find_rclone(), "/opt/rclone")     # from the sources: the tests' own


if __name__ == "__main__":
    unittest.main()
