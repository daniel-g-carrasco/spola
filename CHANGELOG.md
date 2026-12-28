# Changelog

What changed in Spola, version by version, the newest first. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions
are still `0.x`, development releases, published as Flatpak updates from
Spola's repository and, since 0.3.11, as Windows installers. The same notes,
shorter, are in the app's metainfo, which software centres show.

## [Unreleased]

## [0.3.59] - 2026-12-29

### Changed

- The website link in Spola and in its Noctalia plugin opens spola.neitela.com.

## [0.3.58] - 2026-12-19

### Fixed
- The folders a sync cannot read are listed one per row. Each row has a button to open its parent folder, and "Copy Paths" confirms the copy and keeps the list open.
- When you shorten how long backups are kept, Preferences says whether the kept copies changed in the meantime or could not be read. The message appears in Preferences itself.
- Spola tells you with a notification when it cannot start because a command is still working on its profile, or because the settings folder cannot be reserved. It used to quit silently.
- When Koofr no longer accepts the saved app password, the sign-in page names the account and asks only for a new app password.
- Spola reports a file manager that cannot be opened instead of ignoring it.
- An incomplete preview has a single "Try Again" action.

### Changed
- You can open the error log from the main menu. Handled errors now record the operation and error type without the exception text.
- On Windows, Preferences fits the available screen space and Spola blocks installation while a sync is running.
- A switch in Preferences returns to its effective value if a change fails.
- While a preview is prepared, a folder's page shows the spinner and the count without a second progress bar.
- On Windows, Spola checks an update's declared size and the free disk space before downloading it.

## [0.3.57] - 2026-12-17

### Fixed
- Prevent a network change during a standalone command from starting a sync of other folders.
- Discard late sharing replies after switching Koofr accounts and stop further requests from the previous session.
- Check exactly which backups were reviewed before removing them when retention is shortened.
- Keep unexpected command errors out of terminal output and logs. Scripts can recognize them by the `command_failed` code.

### Security
- Ship rclone 1.76.1. Check advisories and the packaged binaries before signing. Both packages include a component inventory.

## [0.3.56] - 2026-12-17

### Added
- Control Spola from the terminal while the app stays open. Check live status, change exclusions and preferences, resolve conflicts and manage kept copies, shared links and folder access. Use `--json` for scripts. On Windows, run `Spola-cli.exe` next to `Spola.exe`.
- Review an alignment or a sync stopped by safety checks with `preview`. Pass its single-use code with `--confirm`. Spola checks the plan again and refuses to proceed if it has changed.

### Fixed
- After exclusions change, Spola remembers that the folder needs a new alignment even after a restart. It no longer offers to resume from an old file list in this case.

## [0.3.55] - 2026-12-16

### Fixed
- When Spola cannot read a local folder, it lists the blocked paths and checks them again in the background. Other folder pairs can keep syncing. Ordinary sync resumes when access returns and the safety checks pass.
- Spola checks a rejected login before asking for a new app password. If Koofr denies access to a folder, Spola retries safe operations at longer intervals.
- An incomplete preview cannot be confirmed. A failed verification no longer reports that all files match.

### Changed
- The folder page shows progress while a preview runs in the background. Choose Show Preview to return to the same comparison. A preview never changes your files.
- The repair dialog shows both recovery options and explains when deleted files could return. Pressing Enter now selects Not Now.

## [0.3.54] - 2026-12-07

### Fixed
- The troubleshooting text no longer shows the home folder's name in any of its forms, from the shared diagnostics.
- Clicking Spola's icon in the panel brings its window to the front on Wayland, when it is on another workspace or behind other windows, with panels that pass on the click's activation token. With a panel that does not, the compositor may still leave the window where it is.

### Changed
- The update window shows the notes of a new version in Italian when the language is Italian: the release carries them from this version on.
- The command line lists what a sync would do in the same order and with the same words as the window's review, uploads and downloads first, then what is moved, replaced and deleted.

## [0.3.53] - 2026-12-06

### Security
- The rclone that comes with Spola is now 1.76.0 (it was 1.75.2): it fixes seven security advisories published for 1.75.2 on 6 November 2026. None of them touches what Spola asks of rclone (they concern rclone's servers, its remote control and storage services other than Koofr), but every package carries the whole of rclone. Spola now also watches rclone's own advisories, which the database it checked before did not list.
- The `.flatpak` bundle attached to every release now has a minisign signature next to it (`spola.flatpak.minisig`), made with the same key as the Windows installer, so it can be checked by hand like the installer.

### Fixed
- A previous version can be opened a second time. It failed with "Permission denied", because the read-only copy opened the first time was in the way.
- Renaming the files whose names Koofr refuses first checks that the synced folder is still the one you paired, as restoring a version or resolving a conflict does: if it, or a folder on the way to the file, has been replaced by another folder or by a link, nothing is renamed and Spola says why.
- The daily cleanup of the fragments that a cut-short download leaves behind (`*.partial`) works only in the very folder you paired, never in another drive or folder found in its place, and notes in the log each fragment it removes.
- The Noctalia widget shows the same progress as the window while a sync deletes files on Koofr, instead of staying at 100 %.
- Files, Nemo and Caja open only Koofr's own pages from "Open on Koofr".
- The `spola` command line now syncs through the app's own engine, with the same checks as the window. `spola sync` no longer removes on Koofr a file or folder that has a public link without asking: it stops, and `spola sync --force` names the links, with how many times each was opened, and asks first. A folder renamed or moved, and a rename that only changes upper and lower case, are moved on Koofr as they are, keeping their public links, instead of being deleted and uploaded again. A sync does not start when the folder's disk is nearly full. After a sync from the terminal the copies of the replaced and deleted files show up among the folder's versions, and the last synced state is kept for a repair, as after a sync from the window.
- The update check no longer stops with an internal error when GitHub's answer is malformed or cut short: it fails like any other check, with "unexpected answer from GitHub".
- Windows: saving a folder's exclusions, the list of kept copies or the recent files no longer fails when an antivirus or the search indexer holds the file for an instant; Spola tries again for a moment, as it already did for the settings.

### Changed
- More folders that hold keys and credentials cannot be added as synced folders: `.gnupg` on Windows too, and `.aws`, `.azure`, `.kube`, `.docker`, `.minikube`, `.oci`, `.password-store` and `.thunderbird` on Linux and Windows alike. Folders already synced are not affected.
- A folder pair whose id or local folder is not valid in the settings file (edited by hand or by another program) is left out, the log says why, and the entry is kept as it was so it can be put right.
- Windows: errors of the sync status in File Explorer go to Spola's error log, the one the problem report includes, instead of a separate `explorer.log`.
- `spola sync --force` asks only when a safety check stops the sync, and then shows what it would do, as the window's review does; otherwise it syncs as `spola sync`. `spola sync` answers for a paused folder as Sync Now does, instead of syncing it. `spola align` also compares both sides by checksum afterwards, as the window does, and says if they differ. Ctrl+C stops a sync gracefully, a second Ctrl+C at once.
- The troubleshooting text under About is safe to paste in a public issue: the home folder is written as `~`, the synced folders as folder-1, folder-2… in the order of Spola's window, the messages of a sync without the names of files, and the account's e-mail is left out. It now also says whether Spola runs as a built app or from the sources, and any repair made to the settings file.
- In Italian, the update window says when the notes of the new version are only in English.
- Windows: the installer of an update is checked on the file already held open, so nothing can swap it between the check and the installation; GTK's own texts follow the language of Spola's.

## [0.3.52] - 2026-12-06

### Fixed
- Logging out or restarting while a folder syncs no longer leaves the sync's lock behind. Spola used to die on the spot (and rclone with it) when the session ended, and the lock made the next start fail. Now, when the session ends, Spola stops rclone at once, removes its lock and quits; the next start picks up the interrupted sync. rclone's own graceful stop takes some 30 s with a transfer under way, where the system allows a few seconds, and an abrupt stop is what the sync's recovery is made for. The same happens when rclone itself crashes while Spola runs.
- A sync that ended abruptly (Spola stopped with the session during an upload, a crash) no longer leaves its folder in error for hours. The lock it left behind expires on its own within two minutes: the next sync waits for it ("Picking up an interrupted sync…") and goes ahead. It used to fail on it ("A previous sync was interrupted: trying again in 3 min"), lose its turn to another folder, and stay in error, with the minutes never counting down, for as long as that other folder took: hours, for a large upload.
- A folder whose retry, or whose Sync Now, waits for another folder to finish syncing says so, by that folder's name ("It starts as soon as “archive” is done"), instead of staying in error.

### Changed
- Sync Now puts the folder next in line, before the syncs Spola started by itself: one folder syncs at a time, and the one asked for no longer waits behind all the others.

## [0.3.51] - 2026-11-27

### Fixed
- Windows: a file whose name Koofr refuses (an emoji in it, a path too long), inside a subfolder of a synced folder, is left out of the sync as it should be. It used to be listed but not left out, so the sync could fail on it.
- Windows: a folder's rule for conflicts (keep the newer version, this computer's, Koofr's, or both) resolves conflicts in subfolders too. It used to resolve only those at the top of the folder and leave the others to you.
- Restoring a previous version or resolving a conflict first checks that the synced folder is still the one you paired. If it has been replaced by another one, its drive is no longer connected, or a folder on the way to the file has become a link, nothing is written and Spola says why.

### Changed
- The rclone password, in the form rclone reads it, no longer appears in the error log or in an error's details.
- Windows: the rclone that comes with Spola is checked against its fixed checksum also when the installer is built.

## [0.3.50] - 2026-11-21

### Changed
- The icon sits on the round disc with its thickness that my other apps use, and is drawn a little larger on Windows (the taskbar, the title bar), out to the edge as the other apps' icons. The drawing is the same.

## [0.3.49] - 2026-11-21

### Fixed
- A folder you left out with a line of your own in a folder's exclusions (for instance `- /music/**`) is left out for all of Spola, as it always was for the sync itself. Spola used to look into it all the same for the names Koofr refuses: a file with an emoji in its name there made the folder say "1 file left out" and ask for a look, although nothing in that folder is ever synced, and renaming the file did not clear it, because a change in a folder left out starts no sync. The file managers showed what is in such a folder as waiting to be synced: they show it as not synced now, and so does File Explorer on Windows.
- The exclusions are read in one place, as rclone reads them, for everything that needs them (the names Koofr refuses, the folder monitor, the status in the file managers, sharing): rules deeper than the first level (`- /projects/cache/**`), folder rules (`cache/`) and `+` rules are followed by the folder monitor too, which read only the simplest ones. A change to the exclusions made while Spola runs, in its window or in the file by hand, reaches the monitor at the next sync: it used to wait for Spola to be started again.
- The list of the files Koofr refuses follows what is on the disk: a file renamed or deleted leaves it at once, and the list is checked again when Review is opened. It used to change only at the end of the next sync, so a file that was no longer there could stay in it.
- Sync Now always answers. What the sync did, or that the folder was already up to date, is said in a notification when the window is not in front (Sync Now from the tray or from a file manager used to say nothing), and also when a sync of that folder was on its way already. When no sync can start it says why (the folder is paused, waits for its first alignment, for a confirmation or for a repair). When the folder has to wait for another one that is syncing, it says which. Sync All Now is one answer, not one a folder.
- A folder whose sync waits for another folder's to end says so ("It starts as soon as the sync in progress is done"): "Changes waiting to be synced" alone, for as long as a large upload of another folder lasted, looked like a sync that never starts.

### Added
- Sync Now when a folder is in sync but for a few files (names Koofr refuses, conflicts): a button next to Review… on the folder's page, and a row in the Files Not Synced window, which looks at the names again first. After renaming the files elsewhere, the sync can be asked for there.

## [0.3.48] - 2026-11-16

### Changed
- Spola is free software under the GNU General Public License, version 3 or later (GPL-3.0-or-later), from this version: it now shares some of its modules with the author's other apps, which are under that licence. The versions up to 0.3.47 were released under the MIT licence and stay so. The Files and Dolphin extensions and the Noctalia plugin follow the same licence. The licence's text comes with the program: LICENSE.txt in Spola's folder on Windows, in the app's licences folder in the Flatpak.
- Windows: Spola looks for a newer version at start and when its window comes back, at most every 4 hours. It used to look once a day, at start only, so a version published after the morning's check waited until the next day. A newer version found while a folder is syncing is offered when the sync is over.
- The window's errors are kept in a file too (errors.log in Spola's state folder, at most about 1 MB, then one older file): started at login or from the tray nobody reads them otherwise. The troubleshooting text in About says where it is.

### Fixed
- Windows: saving the settings is tried again for a moment when Windows refuses it (an antivirus or the search indexer holding the file just written), instead of failing at once.

## [0.3.47] - 2026-11-14

### Fixed
- Windows: the windows Spola opens over its own (Share, Preferences, Previous Versions, the update and the others) have Windows' own title bar and frame, as the main window has. They used to draw their own: resizing them was jerky, worst of all from a corner, a second line ran under their top edge, and they could not be snapped.
- Windows: Share on Koofr and Previous Versions, chosen from File Explorer's menu, open in front of File Explorer. They used to open behind it.
- Windows: a window opened over Spola's opens in the middle of it. When Spola's window had just been shown it opened at the corner of the screen.

## [0.3.46] - 2026-11-14

### Changed
- Share on Koofr works on one file or folder at a time, and says so: with several items selected the entry is there, nothing opens, and a notification says to select one. It used to be missing from the menu in Files, Nemo and Caja, to share only the first item in Thunar, and to open a window for each item in Dolphin and in File Explorer.
- Windows: the update window says how large the download is before it starts.

## [0.3.45] - 2026-11-13

### Fixed
- Renaming or moving a whole folder on this computer no longer destroys the public links and the shares that point to it on Koofr. The sync used to move its files one by one into a new folder on Koofr and remove the old one, and Koofr removes a link together with the folder it points to: on 2026-11-11 a link that had been opened four times stopped working this way, with no warning. Spola now moves the folder on Koofr itself, in one operation, before the sync: the folder stays the same folder, its links keep their address, nothing is uploaded again, and a large folder no longer counts as many deletions.

### Added
- A sync that would remove from Koofr a file or folder with a public link stops first and says which links would stop working, and how many times each was opened. It goes on only after a confirmation; to keep the link, put the file or folder back. After a confirmed sync a notification says so once more and, when the files went to one new folder, offers to share that folder again: a new link has a different address.

### Changed
- The sharing window is laid out again, after GNOME's guidelines. The public link comes first, with one evident action: create it, or copy it. Its password shows as dots until asked for, its expiration has a line of its own, and how many times it was opened is said under its address. People have their initials and their role; Revoke Link, which cannot be undone, is last and apart. While Koofr is asked there is a page that says so, and one with Try Again when it does not answer; what a change left unsaid stays in a banner at the top. Nothing is highlighted when the window opens: the first line of text used to come up selected.
- A file or folder with no link of its own, under a folder that has one, says so where its own link would be.
- Windows: the update window is laid out again the same way: "Later" and "Install Update" at the top, the version and what happens next, what is new as a list under the changelog's headings, the download as a progress bar, an error in a banner. The release pages now carry the changelog's notes for the version: they used to be one line with a link, and that line was all the window had to show.

## [0.3.44] - 2026-11-13

### Fixed
- When Koofr refuses requests because it received too many at once (or answers with an error of its own), Spola no longer asks to repair the folder: nothing was changed and nothing is lost, so it tries again by itself after 5, 15, 30 and 60 minutes and says so in the folder's line. The repair it used to ask for ran into the same refusal.
- After such a refusal the syncs ask Koofr for fewer folders at a time, for two hours: slower, and within what Koofr accepts.

### Changed
- The question after a sync that stopped is short: what happened in one line, one button to resume from the last successful sync. What rclone said word for word and the new alignment are under "Details", the latter with the warning that files deleted since the last sync come back.

## [0.3.43] - 2026-11-10

### Changed
- Windows: the window resizes, maximizes and drags as Windows itself does it again. The workarounds of the last versions got in the way of that and are replaced by lighter ones: opening the menu no longer shrinks a maximized window, and a menu left open when the window is minimized is closed when the window comes back.
- Windows: the title bar takes the window's own colours, in the light and in the dark theme, with a thin line under it; the main menu opens under its button, without an arrow.

### Fixed
- Windows: on a second screen with another scale, a line between the title bar and the content showed what was behind the window.

## [0.3.42] - 2026-11-10

### Fixed
- Noctalia plugin: the panel's folder list stays inside the panel and
  scrolls there; it used to run past the bottom edge. Starting a sync no
  longer moves everything: every folder row and the status at the top keep
  one height (a syncing folder shows its numbers on one line, without the
  progress bar that came and went), so the scroll bar no longer appears and
  disappears. Sync All and Pause moved next to Open Spola, which gives the
  status its whole line.

### Changed
- Windows: a newer version shows as a banner at the top of the window, with
  an Update button, for as long as the window is there; the notification
  stays for when the window is not in front, and the dialog with what is
  new opens from either, or at once when the check is asked for from the
  menu. It used to open by itself when the window was in front.
- A release is published only when all its files are there. 0.3.41 went out
  with the Flatpak alone, because its Windows build had stopped on a test of
  the build server's own shell: on Windows Spola announced a version it
  could not install and opened a page with nothing for Windows on it.
- Nothing else in what Spola does. Its code is now in four layers (core, data,
  app, gui) with the imports going one way only, checked by a test, as in
  my other apps: docs/progetto.md, appendix AQ.

## [0.3.41] - 2026-11-06

### Fixed
- Windows: dragging a maximized window down by its title bar made it jump
  between its sizes under the pointer: the workaround of 0.3.39 acted in
  the middle of Windows' own move. It now waits until the move is over
  and the button is up, and looks at the window's own size, not at
  GTK's, which lags behind during a move.

## [0.3.40] - 2026-11-06

### Fixed
- Windows: a window maximized with Windows' own button (or Win+Up, or a
  double click on the title bar) went back to its normal size as soon as
  the main menu opened, still counted as maximized: a floating window.
  A maximize made by Windows is now made GTK's own at once, and the menu
  leaves it alone (the third quirk of GTK 4.24, found in P7M Extractor
  right after 0.3.39).

## [0.3.39] - 2026-11-06

Two quirks of GTK 4.24 on Windows, worked around in Spola (and in the other
apps of the same family) until GTK fixes them.

### Fixed
- Windows: a window restored from maximized with Windows' own button (or
  Win+Down, or a double click on the title bar) stayed as big as the
  screen, a floating window, and from then on could not be resized: the
  borders dragged wrong or not at all. It happened every time Spola
  started maximized (as remembered) and was then restored. The window now
  gets its remembered size back at once.
- Windows: the main menu (or any popover) left open when the window was
  minimized came back with the window and could not be closed by a click
  outside it, only by choosing an item or with Escape. It is closed when
  the window comes back.

## [0.3.38] - 2026-10-30

A review of 0.3.34 to 0.3.37 against what they were asked to do.

### Fixed
- "Recently Deleted Files" and "Restore from Koofr's Trash" could never
  finish: a trash page was given 10 seconds, and on a trash of 88 pages
  (87,790 files) the first page takes 10 seconds and the last one 15. A
  page now has 40 seconds, still asked again on a timeout; an empty page,
  or a cursor that does not move, is the end of the list, not an error.
- Share on Koofr: an item could have more than one public link (every
  "Copy Koofr Share Link" of the versions before 0.3.36 made a new one), and
  the window showed one, so Revoke Link could leave the others alive. Every
  link to the item is found now, the window says how many, and Revoke Link
  removes them all.
- Share on Koofr: a file under a folder that has a public link only said
  that the folder "also provides access". The window now says that the
  folder's link opens this item too, whether it needs a password, and when
  it expires: the question a sharing window exists to answer.
- Share on Koofr: a name that differs from Koofr's only in upper and lower
  case made the window fail with "incomplete sharing information". Paths are
  compared as Koofr does, ignoring case.
- Share on Koofr: a link whose download button is hidden no longer says
  "view and download"; a link for which Koofr requires a password, with
  none set yet, says so instead of "no account is needed".

### Changed
- A stopped or failed trash search can be continued for five minutes;
  later it starts again from the newest deletions, which it would miss.
- The file manager entry is "Share on Koofr…", next to the file manager's
  own Share.
- The old code that created a public link on its own (the previous "Copy
  Koofr Share Link") is gone for good; nothing used it any more.

## [0.3.37] - 2026-10-29

### Fixed
- The release's filter comparison test uses an ordinary temporary rclone
  configuration file on Windows, where the null device is not accepted.
  This lets the sharing update pass the same release checks on both platforms.

## [0.3.36] - 2026-10-29

Published to the Linux Flatpak repository; Windows follows in 0.3.37. The
tag v0.3.35 was put on a build whose tests failed: nothing was published
under that number.

### Added
- A **Share…** window from the desktop file manager, on Linux and Windows:
  see who has access, invite people by email, change view/edit/custom
  permissions, and remove access. Permissions inherited from parent folders
  show their source and are managed there.
- Create, copy and revoke public links; manage passwords, expiration with a
  calendar and time selector, and the download button. The window explains
  whether a link needs a password or account and shows Koofr plan restrictions.

### Changed
- Opening sharing or copying an existing link never creates public access
  or resets its settings. Older menu commands open the same window; legacy
  D-Bus link retrieval only returns an existing active, unprotected link.
- Sharing changes reload the settings from Koofr, including after partial
  failures. Incomplete access information leaves changes unavailable until
  a successful reload. Owners and inherited members cannot be edited here.
- Sharing respects ordered folder exclusions. Advanced rclone filter syntax
  that cannot be checked locally redirects users to sharing on Koofr.
- Complete Italian translations for the new sharing controls.

## [0.3.34] - 2026-10-29

### Fixed
- Confirming a deletion preview no longer asks for confirmation again when
  identical files have different modification dates. The confirmation uses
  the preliminary count captured with the preview; later changes still
  need confirmation.
- Windows: Preferences opens at a manageable height and can be resized,
  with the settings accessible by scrolling.
- The conflicts window, Resolve All, Preferences and the notification of a
  folder's rule still said that the version not kept goes to the
  wastebasket: since 0.3.27 it stays among the folder's kept copies, where
  Previous Versions finds it.
- Translations: the name of a restored copy ("report (version of …).odt")
  and of the conflict copies could drop out of the Italian catalogue when
  it was refreshed.

### Changed
- Both Koofr trash dialogs show search progress and let you stop and
  continue. A failed page resumes where it stopped, keeping the entries
  already read; closing the last interested dialog stops further requests.
- Slow trash pages use a shorter timeout and show when they are retried.
  Incomplete searches are clearly marked; restoring a whole deletion group
  waits until the search is complete.

## [0.3.33] - 2026-10-20

### Fixed
- The window no longer stops for seconds with big folders: the lists of a
  preview, restoring a kept copy or opening one, the backups a shorter
  retention would delete, the troubleshooting text of "About", "Recently
  Deleted Files" while Koofr's trash is read, and a folder's page during a
  sync. On Linux, the folders to watch are found without stopping it.
- Windows: Add Folder offers "Same place as on this computer" on Koofr,
  which it never did on Windows; the window shows the home folder as "~"
  and groups the synced folders by where they are.
- Linux: a file whose name is not UTF-8 no longer takes away the emblems
  of every file in its folder.
- The kept copies said that Koofr keeps no older versions: it does (120
  days on free accounts, up to two years on paid ones), also of the files
  Spola replaces there.

### Changed
- No sync of a folder starts while a kept copy is put back in it.

## [0.3.32] - 2026-10-20

### Fixed
- Windows: when a synced folder went away and came back (a drive unplugged
  and plugged in again, a folder renamed and renamed back), Spola no longer
  saw its changes until it was restarted, and synced it only at its
  periodic checks. It now watches the folder again as soon as it is back.
- "Later" in the update window, chosen just as the download ended, still
  started the installer.
- A verification whose window was closed while it ran never said that
  everything matched.
- Closing Preferences right after changing how many days backups are kept
  could lose the change.
- The menu of a conflict could close by itself while the folder synced.
- Signing out while Koofr's trash was being read could still show the
  trash of the account just left.
- Linux: copying a Koofr link from the command line ended with an error,
  after copying the link.
- A file being written, with a line break in its name (possible on Linux),
  could keep other files out of that run.
- Folders that Windows links elsewhere (junctions) are no longer looked
  into: rclone does not sync them, and Spola counted their files.

### Changed
- The fragments rclone leaves next to a file when a download is cut short
  (a crash, the power gone), named "….partial", are removed after a day.
- What goes wrong is said instead of passing in silence: the password that
  cannot be read at the start, File Explorer's entries or the file manager
  extension that cannot be written, exclusions that cannot be saved (the
  dialog stays, with the text typed), a password that Sign Out cannot
  remove from the keyring.
- The exclusions are saved whole or not at all.

### Security
- The Koofr app password follows a redirect of Koofr's server only to
  Koofr itself, over https.
- An update downloads no more than the release says, and reads at most
  1 MB of GitHub's description of it.
- Windows: Spola runs only the rclone it ships, whatever the environment
  says (SPOLA_RCLONE, the PATH).
- Windows: an update removes the previous version's libraries before it
  installs the new ones.
- The CI's actions are pinned to exact commits.
- The command line takes a folder's lock before it forgets the folder, and
  says when it cannot tell whether Spola is running.

Not done, from the same review: copies on Koofr of what a first alignment
or a repair replaces there. Koofr keeps the previous versions of a file
itself (120 days on free accounts, two years on paid ones, up to five
versions, files up to 5 GB) and deleted files go to its trash; and rclone's
way of keeping such copies moves the files to replace away first, so that
for as long as the run lasts they are missing on Koofr, which another
computer syncing the same folder would take for deletions.

## [0.3.31] - 2026-10-20

### Fixed
- Two identical files moved in the same run (copies of a document in a
  reorganised folder) could each arrive with the date of the other, and
  the next run took them for changed and uploaded them again (737 files on
  2026-10-19). A move is now matched by content and date.
- A confirmation could go in circles: when files had gone from both sides
  (deleted on the web and here, or by two computers), or had changed the
  same way on both, the confirmed run stopped again at every confirmation.
  The confirmed run now allows what the safety check counted, and no more.
- After a run that made conflicts, the folder's status said "up to date"
  until the next run.
- The window froze for a moment 60 seconds after the start, and once a
  day, while old backups were removed: that now happens in the background.
- Restoring a previous version while the folder was syncing could fail on
  Windows (the file was open for the sync): Spola now says to wait for the
  sync to finish, as it does for conflicts.

### Changed
- A safety stop gives its reason in Spola's words ("20 of 40 files are gone
  from this computer at once") instead of rclone's line.

### Security
- Windows: an update installs only the installer of the version it
  announces (a tampered answer could have offered an older, duly signed
  one); the verified installer stays open until Spola exits, so that
  nothing else can replace it before Setup reads it; an installation for
  this user only is updated with /CURRENTUSER.
- The test jobs of the CI get read-only tokens and keep no credentials, and
  the rclone they run is checked against its SHA-256 first.
- Windows: "Open a Copy" of a previous version no longer runs a program, a
  script or a shortcut (a kept copy may come from anyone who shares the
  folder on Koofr): it shows the copy in its folder.

These come from an independent review of 0.3.30 (data integrity, security,
redundancy, speed, code), which found no path that loses or corrupts a file.

## [0.3.30] - 2026-10-19

### Fixed
- Windows: Spola could stay "Paused, offline" with the network working: the
  network monitor it relied on stopped at "no network" after a change of
  network. Spola now asks Windows itself, as the taskbar's network icon
  does.
- Windows: the icon in the title bar was a blurred smudge. Each window now
  gets Spola's icon at the size the title bar draws, from a version of the
  icon made for small sizes; the dialogs also get a dark title bar with the
  dark style.
- Windows: a folder's status icon in the window was the negative of the one
  in the notification area with the dark style; the window shows the same
  coloured badges.

### Changed
- Windows: the text is a size larger (10.5 points instead of 9, following
  the text size set in Windows): at 100% the smaller labels were hard to
  read.

### Added
- Windows: "Previous Versions…" on the files and "Recently Deleted Files…"
  on the folders of the synced folders, in File Explorer's menu, as in the
  Linux file managers. On Windows the first is on every file: Explorer
  cannot tell which have a kept copy, and the window says when there is
  none.
- Windows: an update runs the installer only with Spola's own signature
  (minisign), besides the SHA-256 GitHub gives: an installer replaced in
  the release is refused. The releases carry a `.minisig` for the installer
  and for the portable zip.

### Fixed
- Windows: each folder inside a synced folder had a change monitor of its
  own, and on Windows each holds half a megabyte: 1.5 GB of memory for a
  synced folder of 2,700 subfolders. One monitor now watches the whole
  tree, with no limit on the folders watched; and changes deep in the tree
  are matched against the exclusions as on Linux (their paths had "\").
- Windows: a sleep that comes regardless of the keep-awake request (the lid
  closed, the battery low) now stops the sync in progress gracefully, so
  that rclone saves its state, and the sync goes again on waking, as on
  Linux.
- Windows: for older versions of one's own edits, Spola points to Windows'
  File History, not to Déjà Dup.
- Windows: starting at login could not be turned on in a user profile that
  had never had a program started at login (no Run key yet).

## [0.3.28] - 2026-10-18

### Fixed
- "Recently Deleted Files" waited for the whole of Koofr's trash before
  showing anything (Koofr gives the trash of the whole account, not of one
  folder: 87 pages, close to 80 seconds for 87,000 files), and a single
  page that timed out made the whole reading fail. The files of the folder
  now show page by page, the newest deletions first, with how much of the
  trash has been read; a page that times out is asked again; what was read
  stays if one keeps failing.

### Changed
- Koofr's trash, once read, serves every window for five minutes (opening
  the dialog again, another folder, Restore from Koofr's Trash), and is read
  again after a restore or a sync that deleted on Koofr.

## [0.3.27] - 2026-10-18

### Added
- Previous versions, built on the copies Spola already keeps of what a sync
  replaces or deletes here. In Files, Nemo and Caja, "Previous Versions…"
  on a file that has kept copies, and "Recently Deleted Files…" on a
  folder; in Dolphin and Thunar the same entries in the Koofr submenu.
  Spola's window lists each copy with its date, size, reason and the day
  it expires; a copy opens read-only, comes back as a copy next to the file
  ("report (version of 2026-10-17 12.30).odt", in the language of the
  conflict copies) or replaces the file, which is kept among the copies
  first, so a replace can be undone. Recently deleted files also lists
  what is in Koofr's trash for that folder, with the day it leaves it. The
  window says before every restore that the next sync uploads it.
- A "Kept Copies" section on each folder's page: how many, how much space,
  since when, and the full list with a search by name.
- Each run's copies carry a small manifest with the reason of each file,
  written whole or not at all and deleted with its run by the retention.
- D-Bus interface `Sync1` version 2 (GetFolderVersions, ListVersions,
  ListDeleted, RestoreVersion, ShowVersions, ShowDeleted, VersionsChanged);
  version 1 methods unchanged, older extensions keep working.

### Changed
- The copy not kept when a conflict is resolved goes among the folder's
  kept copies, with its reason, instead of the system's wastebasket, and
  expires with the same rule. On Koofr it still goes to Koofr's trash.
- **Removed: the "Delete This Backup" and "Delete All" buttons of the local
  backups (0.3.24).** A kept copy is now deleted only by the retention;
  lowering the days in Preferences frees space at once, after saying how
  much.
- The icons follow the common style of my logos: the app icon is a disk with
  a vertical gradient lit from above (ivory on dark backgrounds, dark on
  light ones) and the motif in the complementary gradient; the trails are
  filled shapes joined to the balls. The status icons in colour have the
  disk in a gradient of its colour, the glyphs plain ivory; all glyphs are thinner, with sharp inner
  corners, and the warning triangle has rounded corners. The Files emblem
  for "pending" is a full disk with the clock hands cut out, like the
  other states; the bar of "excluded" is as thick as its ring. Tray, window, Files
  emblems and Windows' notification area all use the new glyphs.

### Added
- Noctalia plugin: the middle click on the bar widget pauses and resumes
  every folder; without Spola installed the widget hides and the panel says
  where to get it.
- This changelog.

## [0.3.26] - 2026-10-17

### Changed
- A folder whose two sides already match no longer waits for a confirmation
  of its first alignment: the preview Spola prepares on its own finds
  nothing to copy and the alignment goes on by itself. With anything to
  copy, the preview still asks.

## [0.3.25] - 2026-10-17

### Added
- A status file (`status.json` in Spola's state folder) kept current with
  what Spola is doing, every folder's status and progress, for the
  desktop's own widgets.
- A plugin for the Noctalia shell, in `noctalia/spola`: a cloud in the bar
  with the sync status, a panel with every folder and its progress, a
  control-centre tile that pauses and resumes, launcher results behind
  `/spola`.
- A preference to switch off the icon in the notification area when such a
  widget takes its place.

## [0.3.24] - 2026-10-17

Includes what was prepared as 0.3.23, whose tag was withdrawn before
anything was published.

### Added
- Verify both sides: a folder's page compares every file here and on Koofr
  by size and checksum, changing nothing, and shows what is only here, only
  on Koofr, different or not comparable, each as a tree. Every confirmed
  alignment is followed by a verification of its own. On the command line:
  `spola verify`.
- Local backups on the folder's page: the backups of past syncs with their
  size, each opened as a tree, a file put back in its place (the one there
  now kept first).
- After every successful sync Spola keeps a copy of the synced state it
  reached: a repair can go back to that state and sync normally from there,
  with every safety check, instead of a new alignment.

### Fixed
- The window no longer freezes while Spola reads the record of a large
  folder, at start and after each of its syncs (close to a second for
  40,000 files, now off the main loop).
- A damaged record of the last synced state stopped Spola from starting,
  or was retried every minute for ever: the folder now asks for a repair.

## [0.3.22] - 2026-10-17

### Added
- Troubleshooting page in the About window: versions, paths, every
  folder's state and last outcome, the room logs, listings and backups
  take, with a Save button. A folder's page opens the log of its last sync.

### Changed
- Settings survive accidents: every save keeps the previous file next to
  it; a damaged settings file is set aside and the previous save used
  (Spola says so at start); a file written by a newer Spola is read for
  what this version knows and written back whole; a save that fails is
  said instead of swallowed.
- Logs leave out the statistics lines past 50 MB; older logs are
  compressed, the newest kept readable.

### Fixed
- A nearly full disk stops a sync before it starts, with a clear message:
  the folder's disk must hold what a preview says comes down, with a
  margin, and the disk of Spola's own files must not be nearly full.

## [0.3.21] - 2026-10-17

### Changed
- The share of a folder a sync may delete unasked (10% by default) also has
  a cap of about 500 files: a folder of 40,000 files no longer allows 4,000
  deletions without a word. A confirmed sync still deletes what its preview
  showed.
- A sync that would upload many files changed on this computer at once (a
  snapshot put back, a program rewriting a whole library) stops before it
  starts and waits for a look at the preview; the threshold is the folder's
  percentage, between 50 and 500 files. A confirmed sync may upload what
  its preview showed and little more. The command line refuses the same
  way and says how to confirm.

## [0.3.20] - 2026-10-17

### Changed
- Lowering the backup retention asks first, saying how many backups and how
  much space would go.
- A restore from Koofr's trash puts back the dates only of files still the
  same here, by date and by Koofr's checksum.

### Fixed
- A sync asked for while one ran (a change on Koofr, a retry) waited for
  the hourly check.
- A sync interrupted by a crash showed an rclone message in red; it now
  says "a previous sync was interrupted: trying again in 3 min".
- A run that could not start went back to "up to date"; it stays an error
  until one does, and is tried again.
- Pausing a folder did not cancel a sync still being prepared; stopping a
  confirmed sync while prepared left the folder "up to date" instead of
  waiting for its confirmation.
- Exclusions changed during a sync now lead to a repair in Spola's words.
- A lost Koofr activity feed falls back to the periodic check whatever
  failed.
- A file name with a quote or a backslash showed as a quoted full path in
  previews; a preview rclone counted but whose lines could not be read
  showed "nothing to do" and is now refused.
- The folder monitor watched the folder's own exclusions; a folder too
  large to watch entirely now says so.
- Long syncs kept one line of statistics a second in memory.

## [0.3.19] - 2026-10-17

### Added
- The computer stays awake while a sync runs, on every Linux desktop
  (through logind, lid closed or not; a switch in Preferences turns it
  off), and a sleep that comes anyway stops the sync gracefully and starts
  it again after the wake.

### Changed
- A confirmation is worth what its preview showed, no more: a confirmed
  sync may delete the share of files the preview listed, with a small
  margin; if more would go, it stops and asks again.
- A preview overtaken by a change (here or on Koofr) can no longer be
  confirmed: the dialog says so and prepares it again.
- Nothing is published to the Flatpak repository, nor packaged for
  Windows, without the tests; the dialog tests run in the build too.

### Fixed
- An unexpected failure while a run was prepared, followed or read could
  leave a folder stuck in "Preparing…" or Spola unable to quit.
- Quitting waits for a preview being prepared too, and ends a stuck rclone
  after two minutes.

## [0.3.18] - 2026-10-17

### Changed
- A folder deleted or emptied on Koofr, or emptied here, no longer shows as
  "needs a repair": Spola says what happened and offers what helps: restore
  it from Koofr's trash, upload this computer's files again (after a
  preview), copy Koofr's files here again, or stop syncing it. The files on
  the other side are never touched meanwhile.

### Fixed
- A banner title with an apostrophe or an ampersand showed its markup.

## [0.3.17] - 2026-10-16

### Added
- A preview says how much of each folder a change touches ("the whole
  folder", "31% of the folder"), under every folder of the tree.

## [0.3.16] - 2026-10-16

### Changed
- Large previews are easy to read: each kind of change opens on a page of
  its own as a tree of folders, each with how many files it holds and how
  big they are; no file is left out of the list any more.

## [0.3.15] - 2026-10-16

### Fixed
- Windows: on a monitor whose scale differs from the main one, the window
  is scaled at the size of the other apps.

## [0.3.14] - 2026-10-16

### Changed
- Files still being written (a download, an export) wait before they are
  synced, at most five minutes, saying which file they wait for; synced
  half written, they looked changed on both sides at the next sync. Sync
  Now never waits.

### Fixed
- Windows: on a monitor with a fractional scale (125%, 150%, 250%), the text
  is as large as in the other apps.

## [0.3.13] - 2026-10-16

### Changed
- The tray icon is always in the panel's own colour, like its other icons;
  its shape says what is going on. The window and the notifications keep
  the coloured status.

## [0.3.12] - 2026-10-16

### Changed
- Windows: the window keeps the system title bar, so it snaps like any
  other. File Explorer shows a folder's status as soon as it is added, each
  file turning green when copied, never on a file changed since; the
  status can be turned off in Preferences.
- Removing a folder removes its state, never its backups; backups of
  removed folders expire as the others do.

### Fixed
- Stop, then Pause, Pause All or Quit ended rclone at once, and the next
  sync needed a repair.
- Two folders empty at their first alignment could settle a file new on
  both sides by date, without a preview.
- A folder removed while its sync was being prepared left its state behind.

### Security
- Windows updates: the installer is downloaded only from Spola's releases,
  with its checksum checked; Setup closes only Spola's own programs.

## [0.3.11] - 2026-10-15

### Added
- Spola for Windows, a first version: an installer and a portable zip, the
  status in the notification area and in File Explorer, Koofr's links from
  File Explorer, updates from the releases.
- Folders can be taken over from Koofr Desktop in the window, on Linux and
  on Windows.

### Fixed
- When many files changed only in their dates, a sync stopped half way
  could leave some of them missing on Koofr for a while: the copy on Koofr
  was deleted well before its new upload. Nothing was ever deleted on this
  computer.

## [0.3.10] - 2026-10-14

### Added
- Restore from Koofr's trash, on a folder's page: what was deleted on Koofr
  in that folder, grouped by when; the deletion you choose comes back,
  never the whole trash, with its empty folders and its files' dates.

## [0.3.9] - 2026-10-14

### Fixed
- A file or folder renamed here by case alone was not renamed on Koofr,
  which does not tell the two names apart; files came back in a second
  folder and the folder stopped for a repair. Spola now renames it on
  Koofr first, and the preview shows one move.

## [0.3.8] - 2026-10-14

### Added
- When less than 10% of the space on Koofr is left, the banner says how
  much remains.

### Changed
- A folder confirmed while another syncs says "Confirmed, starts after the
  sync in progress"; confirmed runs go in the order given, before every
  automatic one.
- A preview left running in the background shows in the banner, then says
  it is ready.

## [0.3.7] - 2026-10-13

### Fixed
- A sync looked stuck while it deleted files on Koofr one at a time; the
  status now counts them and then says when empty folders are removed.

## [0.3.6] - 2026-10-13

### Fixed
- After a big reorganisation the preview counted thousands of conflicts
  that do not exist; only files whose two copies are renamed are counted.
- Some Koofr paths kept a prefix like `koofr{kFw_7}:`, counting moves also
  as uploads and deletions.

## [0.3.5] - 2026-10-13

### Fixed
- A click on "Open Spola" in the tray menu could quit Spola, when the menu
  changed under the click during a sync.

## [0.3.4] - 2026-10-13

### Changed
- Previews run next to the syncs of the other folders, can be closed and
  reopened or cancelled, show their progress, say how much goes each way
  and warn when Koofr has no room. A folder waiting for you has its preview
  prepared ahead (not on a metered connection).
- What waits for you is in a banner under the header bar; the status at the
  top keeps saying what Spola is doing.

### Fixed
- Large previews froze the window for a moment.

## [0.3.3] - 2026-10-13

### Changed
- A move stays a move: a file renamed or moved on one side is moved the
  same way on the other, on Koofr's server, instead of deleted and copied
  again.

### Fixed
- After a file was renamed on Koofr, the next sync uploaded it again.

## [0.3.2] - 2026-10-12

### Added
- Resolve All for conflicts, after showing what happens to each file, and
  a rule to resolve new conflicts on their own, for all folders or for one.
  The version not kept goes to the wastebasket here and to Koofr's trash.
- Suggested names Koofr accepts for the files it refuses, applied once you
  confirm.
- A click on a file in a preview shows it in the file manager, or on Koofr.

## [0.3.1] - 2026-10-12

### Added
- The files being synced under the status, each with what is happening to
  it and its progress; the progress in the tray's tooltip and menu.

### Changed
- Spola no longer syncs while Koofr Desktop runs on the same computer or is
  set to start at login: the two engines on the same folders deleted a file
  on Koofr.
- A sync stops when the network becomes metered (if Spola pauses there)
  and starts again when it no longer is.
- The Flatpak follows the GTK 4 colours set by the desktop.

### Fixed
- Align and Review froze the window for a few seconds on large folders.

## [0.3.0] - 2026-10-12

### Added
- Emblems and the Koofr menu in Nemo and Caja; the Koofr menu in Dolphin and
  Thunar; overlay icons in Dolphin with a small plugin built on your system.

## [0.2.1] - 2026-10-11

### Fixed
- A change in a folder while its preview ran could queue a normal sync on a
  folder waiting for a repair.

## [0.2.0] - 2026-10-11

### Changed
- A new window after the GNOME guidelines: folders grouped by place, the
  overall status at the top, a page for each folder. Adding a folder
  suggests the matching one on Koofr.

### Fixed
- Files showed no emblems after Spola restarted; the Flatpak installed the
  Files extension where Files does not look.

## [0.1.1] - 2026-10-11

### Fixed
- A hidden marker file tells a synced folder from an empty one in its place
  (ext4 reuses inode numbers).

## [0.1.0] - 2026-10-10

### Added
- First development version: one or more folder pairs, two-way sync with
  previews and safety stops, tray icon.

[Unreleased]: https://github.com/daniel-g-carrasco/spola/compare/v0.3.58...main
[0.3.58]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.58
[0.3.57]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.57
[0.3.56]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.56
[0.3.55]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.55
[0.3.54]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.54
[0.3.53]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.53
[0.3.52]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.52
[0.3.51]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.51
[0.3.50]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.50
[0.3.49]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.49
[0.3.48]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.48
[0.3.47]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.47
[0.3.46]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.46
[0.3.45]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.45
[0.3.38]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.38
[0.3.37]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.37
[0.3.36]: https://github.com/daniel-g-carrasco/spola/tree/v0.3.36
[0.3.34]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.34
[0.3.33]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.33
[0.3.32]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.32
[0.3.31]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.31
[0.3.30]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.30
[0.3.29]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.29
[0.3.28]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.28
[0.3.27]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.27
[0.3.26]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.26
[0.3.25]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.25
[0.3.24]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.24
[0.3.22]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.22
[0.3.21]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.21
[0.3.20]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.20
[0.3.19]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.19
[0.3.18]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.18
[0.3.17]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.17
[0.3.16]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.16
[0.3.15]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.15
[0.3.14]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.14
[0.3.13]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.13
[0.3.12]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.12
[0.3.11]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.11
[0.3.10]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.10
[0.3.9]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.9
[0.3.8]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.8
[0.3.7]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.7
[0.3.6]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.6
[0.3.5]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.5
[0.3.4]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.4
[0.3.3]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.3
[0.3.2]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.2
[0.3.1]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.1
[0.3.0]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.3.0
[0.2.1]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.2.1
[0.2.0]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.2.0
[0.1.1]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.1.1
[0.1.0]: https://github.com/daniel-g-carrasco/spola/releases/tag/v0.1.0
