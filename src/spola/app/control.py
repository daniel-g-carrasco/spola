"""One owner of a profile, with an authenticated local JSON channel.

The same lock covers loading the profile, serving requests and shutdown.
Only bytes on the connection, never multiprocessing's pickle protocol.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from contextlib import contextmanager
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener

from spola.data import atomic
from spola.i18n import _
from .command_errors import CommandError, failure
from .runner import release_pair_lock, take_pair_lock

MAX_REQUEST = 2 ** 20


@contextmanager
def owner(paths):
    lock = take_pair_lock(paths.config / "owner.lock")
    try:
        yield
    finally:
        release_pair_lock(lock)


def unavailable():
    return _("Spola is busy or unreachable. Retry in the same profile or quit the older Spola and restart it.")


def request(paths, data):
    try:
        endpoint = json.loads((paths.config / "control.json").read_bytes())
        payload = json.dumps(data).encode()
        if len(payload) > MAX_REQUEST:
            raise CommandError(_("The command is too large."))
        with Client(endpoint["address"], authkey=bytes.fromhex(endpoint["key"])) as channel:
            channel.send_bytes(payload)
            return json.loads(channel.recv_bytes())
    except (OSError, EOFError, AuthenticationError, KeyError, json.JSONDecodeError) as error:
        raise CommandError(unavailable()) from error


class Server:
    def __init__(self, paths, handle):
        self.handle = handle
        self.closed = False
        key = secrets.token_bytes(32)
        if os.name == "nt":
            address = r"\\.\pipe\spola-" + secrets.token_hex(16)
        else:
            folder = paths.config / "control"
            folder.mkdir(mode=0o700, exist_ok=True)
            address = str(folder / secrets.token_hex(6))
        self.listener = Listener(address, backlog=8, authkey=key)
        try:
            private = paths.config / "control.json"
            atomic.write_bytes(private, json.dumps({"address": address, "key": key.hex()}).encode())
            threading.Thread(target=self.listen, daemon=True, name="spola-control").start()
        except BaseException:
            self.close()
            raise

    def close(self):
        self.closed = True
        self.listener.close()

    def listen(self):
        while not self.closed:
            try:
                connection = self.listener.accept()
            except (OSError, EOFError, AuthenticationError):
                continue
            threading.Thread(target=self.serve, args=(connection,), daemon=True, name="spola-client").start()

    def serve(self, connection):
        with connection:
            try:
                if not connection.poll(10) or self.closed:
                    return
                try:
                    reply = self.handle(json.loads(connection.recv_bytes(MAX_REQUEST)))
                    payload = json.dumps(reply).encode()
                except Exception as error:
                    payload = json.dumps(failure(error)).encode()
                connection.send_bytes(payload)
            except (OSError, EOFError):
                pass
