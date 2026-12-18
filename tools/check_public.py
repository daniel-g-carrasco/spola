#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check an index or outgoing Git history, including ZIP archives. No network or dependencies."""
import hashlib
import io
import re
import subprocess
import sys
import zipfile
from pathlib import Path

HOME_PATH = re.compile(r"(?:[a-z]:[/\\]+users[/\\]+[^/\\\s<>$%]+|/home/[\w.-]+|/[v]ar/home/|(?<!\w)i:[/\\])", re.IGNORECASE)
EMAIL = re.compile(r"[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
SECRETS = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"
    r"|(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{16,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,}"
    r"|glpat-[\w-]{20,}|AIza[\w-]{35}|sk_live_[A-Za-z0-9]{16,})"
)
ASSIGNMENT = re.compile(
    r"""(?ix)\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|password|secret[_-]?key)["']?\s*[:=]\s*"""
    r"""["']([a-z0-9+/_=.@!-]{8,})["']"""
)


ENV_SECRET = re.compile(
    r"(?i)^\s*(?:export\s+)?(?:[a-z0-9]+_)*(?:api_key|token|password|secret|access_key)"
    r"\s*=\s*[a-z0-9+/_.=@!-]{8,}\s*(?:#.*)?$"
)
URL_SECRET = re.compile(r"(?i)\b(?:https?|postgres(?:ql)?|mysql|mongodb)://[^/\s:@]+:[^/\s@$]+@")


def credentials(line):
    return SECRETS.search(line) or ASSIGNMENT.search(line) or ENV_SECRET.search(line) or URL_SECRET.search(line)


def category(line, public):
    if HOME_PATH.search(line):
        return "personal path"
    if credentials(line):
        return "possible credential"
    if "@" not in line:
        return None
    for address in EMAIL.findall(line):
        address = address.casefold()
        domain = address.split("@", 1)[1]
        if domain in {"example.com", "example.net", "example.org", "users.noreply.github.com"}:
            continue
        if domain.endswith((".invalid", ".test", ".example")) or address in public:
            continue
        return "unlisted email"
    return None


def decode(blob):
    if blob.startswith((b"\xff\xfe", b"\xfe\xff")):
        return blob.decode("utf-16", "replace")
    if b"\0" in blob:
        return ""
    return blob.decode("utf-8-sig", "replace")


def contents(name, blob, depth=0, budget=None):
    """Visit names, comments and payloads without extracting untrusted paths."""
    if budget is None:
        budget = [256 * 1024 * 1024, 20000]
    yield name
    stream = io.BytesIO(blob)
    if not (name.lower().endswith((".zip", ".whl")) or blob.startswith((b"PK\x03\x04", b"PK\x05\x06"))
            or zipfile.is_zipfile(stream)):
        yield decode(blob)
        return
    if depth >= 5:
        raise ValueError("archive nesting limit")
    with zipfile.ZipFile(stream) as archive:
        yield decode(archive.comment)
        for member in archive.infolist():
            budget[0] -= member.file_size
            budget[1] -= 1
            if min(budget) < 0 or member.flag_bits & 1:
                raise ValueError("unreadable or oversized archive")
            yield decode(member.comment)
            yield from contents(member.orig_filename, archive.read(member), depth + 1, budget)


GIT = ["git", "--no-replace-objects"]


def objects(ids):
    with subprocess.Popen([*GIT, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            for oid in ids:
                proc.stdin.write(oid + b"\n")
                proc.stdin.flush()
                actual, kind, size = proc.stdout.readline().split()
                if actual != oid or int(size) > 256 * 1024 * 1024:
                    raise ValueError("unexpected Git object")
                blob = proc.stdout.read(int(size))
                if proc.stdout.read(1) != b"\n":
                    raise ValueError("incomplete Git object")
                yield oid, kind, blob
        finally:
            proc.stdin.close()
            proc.stdout.close()
    if proc.returncode:
        raise ValueError("cannot read objects")


def local_rules(path):
    terms = [v.strip() for v in path.read_text("utf-8-sig").splitlines()
             if v.strip() and not v.lstrip().startswith("#")]
    if not terms:
        raise ValueError("missing rules")
    words = [re.escape(v) for v in terms if not v.isdecimal()]
    codes = [re.escape(v) for v in terms if v.isdecimal()]
    patterns = []
    if words:
        patterns.append(r"(?<![^\W_])(?:" + "|".join(words) + r")(?![^\W_])")
    if codes:
        patterns.append(r"(?<!\d)(?:" + "|".join(codes) + r")(?!\d)")
    return re.compile("|".join(patterns), re.I)


def restricted(text, rules, technical):
    if any(credentials(line) for line in text.splitlines()):
        return True
    if not rules.search(text):
        return False
    return any(rules.search(line) and hashlib.sha256(line.encode()).hexdigest() not in technical
               for line in text.splitlines())


def pre_push(remote, updates, path):
    """Check all objects sent by this push, regardless of repository visibility."""
    rules = local_rules(path)
    # Exact, locally reviewed schema lines only. Never exempt a name, file or credential.
    schema = path.with_name("schema-lines.sha256")
    technical = set(schema.read_text("ascii").splitlines()) if schema.is_file() else set()
    seen = set()
    tips, bases = set(), set()
    for line in updates:
        _, tip, ref, old = line.split()
        if not all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", oid) for oid in (tip, old)):
            raise ValueError("invalid revision")
        if not tip.strip("0"):
            continue
        if rules.search(ref):
            raise ValueError("restricted reference")
        tips.add(tip)
        if old.strip("0") and subprocess.run([*GIT, "cat-file", "-e", old], capture_output=True).returncode == 0:
            bases.add(old)
    if not tips:
        return 0
    if subprocess.check_output([*GIT, "rev-parse", "--is-shallow-repository"]).strip() != b"false":
        raise ValueError("incomplete history")
    command = [*GIT, "rev-list", "--objects", *sorted(tips), "--not", *sorted(bases)]
    if remote in subprocess.check_output([*GIT, "remote"]).decode().splitlines():
        command.append("--remotes=" + remote)
    entries = {}
    for row in subprocess.check_output(command).splitlines():
        oid, _, name = row.partition(b" ")
        entries[oid] = name.decode("utf-8", "replace")
    failed = False
    for oid, kind, data in objects(entries):
        if kind == b"tree":
            # rev-list prints one path per object. Include every alias of a reused blob.
            texts = tree_names(data, len(oid) // 2)
        elif kind == b"blob":
            texts = contents(entries[oid], data)
        else:
            texts = [decode(data)]
        for text in texts:
            digest = hashlib.sha256(text.encode()).digest()
            if digest in seen:
                continue
            seen.add(digest)
            if restricted(text, rules, technical if kind == b"blob" else set()):
                print(f"Restricted content in {kind.decode()} {oid[:12].decode()}.", file=sys.stderr)
                failed = True
                break
    print(f"Checked {len(entries)} outgoing objects.")
    return int(failed)


def tree_names(data, width):
    start = 0
    while start < len(data):
        end = data.index(b"\0", start)
        yield data[start:end].split(b" ", 1)[1].decode("utf-8", "replace")
        start = end + 1 + width
    if start != len(data):
        raise ValueError("invalid tree")




def scan():
    records = subprocess.check_output(["git", "ls-files", "--stage", "-z", "--", "."]).split(b"\0")
    files = []
    public = set()
    for record in filter(None, records):
        header, path = record.split(b"\t", 1)
        mode, oid, stage = header.split()
        if stage != b"0":
            raise ValueError("unmerged index")
        name = path.decode("utf-8", "replace")
        if name == ".public-emails":
            items = subprocess.check_output(["git", "cat-file", "blob", oid]).decode().splitlines()
            for item in filter(None, items):
                if not EMAIL.fullmatch(item):
                    raise ValueError("invalid public email declaration")
                public.add(item.casefold())
        files.append((name, mode, oid))

    failed = False
    blobs = {}
    for name, mode, oid in files:
        if label := category(name, public):
            print(f"<redacted filename> ({oid[:12].decode()}): {label}")
            failed = True
        if mode != b"160000":
            blobs.setdefault(oid, []).append(name)
    for oid, kind, blob in objects(blobs):
        if kind != b"blob":
            raise ValueError("unexpected Git object")
        for name in blobs[oid]:
            for text in contents(name, blob):
                for number, line in enumerate(text.splitlines(), 1):
                    if label := category(line, public):
                        print(f"{oid[:12].decode()}:{number}: {label}")
                        failed = True
    print(f"Checked {len(files)} tracked entries.")
    return int(failed)


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--pre-push"]:
            rules = Path.home() / ".config" / "riservati" / "elenco.txt"
            sys.exit(pre_push(sys.argv[2], sys.stdin, rules))
        sys.exit(scan())
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile, RuntimeError) as exc:
        sys.exit(f"Cannot check snapshot ({type(exc).__name__}).")
