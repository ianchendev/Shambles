"""Open Claude Code chats carry on after a switch.

Claude Code 2.1.339 began tying a chat to the account it started on. After a
switch, the next message in a chat that was already open is refused: "Nothing
was sent: this session can't continue on your current sign-in", a prompt in
the terminal and an error with "Continue in a copy" in VS Code. Before that a
chat simply carried on with whichever account was signed in, which is what
switching accounts in Shambles was for.

Claude Code's own way to keep that behaviour is the variable
``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1``: 2.1.339 added it "to turn the dialog
off", and 2.1.341 says it lets ``claude -p`` continue another account's
session. Claude Code applies the ``env`` block of its user ``settings.json``
to itself (checked against 2.1.346: variables put there change what the
running program does), and the terminal and VS Code both read that file. So
that block is where Shambles puts the one key.

Rules, in the order they matter:

- **Nothing a person wrote is changed.** A value already there, whatever it
  is, wins. A file that is not a JSON object is left alone and reported by
  ``shambles doctor``.
- **Only what Shambles added is removed.** The files it added the key to are
  recorded in Shambles' own settings (:data:`OWNED`). Turning the setting off
  and ejecting take the key out of exactly those files, and only while it
  still holds the value Shambles wrote.
- **It says so.** The switch or sign-in that adds the key says what changed
  and how to change it back.
- **A symlinked file stays a symlink.** Settings files are often kept in a
  dotfiles repository; the write goes to the file the link points at.

Nothing else in the file is changed.
"""

import json
import os
from pathlib import Path

from . import settings
from .providers import spec as specmod
from .stores import file as filemod

#: Claude Code's documented switch for the "this session belongs to another
#: account" check.
VARIABLE = "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"
VALUE = "1"

#: Shambles' record of the settings files it added :data:`VARIABLE` to.
OWNED = "claude.account_dialog_added"

FILE_NAME = "settings.json"

#: Said by the switch or sign-in that adds the key.
ADDED = ("Claude Code chats that are already open now carry on with the "
         "account you switch to, instead of stopping to ask. To have them "
         "ask again: shambles config set claude.chats_follow_switch false")

#: Said after a switch while the setting is off.
WILL_ASK = ("Claude Code chats that were already open will ask before "
            "carrying on as {target}: choose Continue in a copy there, or "
            "switch back.")

# What :func:`status` returns.
ON = "on"
OFF = "off"
KEPT_OFF = "kept_off"      # the person set the variable to something else
UNREADABLE = "unreadable"


def settings_file(provider, *, home) -> Path:
    """Claude Code's user settings file: ``settings.json`` in its config
    directory, which ``CLAUDE_CONFIG_DIR`` moves."""
    return specmod.config_dir(provider.spec, home=home,
                              env=getattr(provider, "env", None)) / FILE_NAME


def _load(path: Path):
    """The file as a dict, ``{}`` when there is none, None when it cannot be
    read or is not a JSON object."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError):
        return None
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _env_block(data: dict):
    """The ``env`` block, ``{}`` when absent, None when it is not an object."""
    env = data.get("env", {})
    return env if isinstance(env, dict) else None


def status(provider, *, home) -> str:
    """Whether chats open in Claude Code follow a switch, from its file."""
    data = _load(settings_file(provider, home=home))
    env = None if data is None else _env_block(data)
    if env is None:
        return UNREADABLE
    if VARIABLE not in env:
        return OFF
    return ON if str(env[VARIABLE]).strip().lower() in ("1", "true") else KEPT_OFF


def _write(path: Path, data: dict) -> None:
    """Replace the file the path leads to, keeping its permissions."""
    real = Path(os.path.realpath(path))
    try:
        mode = real.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = 0o644
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    filemod.replace_file(real, payload.encode("utf-8"), mode=mode)


def owned(paths) -> list:
    """The settings files Shambles added the key to."""
    value = settings.load_settings(paths).get(OWNED)
    return [p for p in value if isinstance(p, str)] if isinstance(value, list) else []


def _set_owned(paths, files) -> None:
    data = settings.load_settings(paths)
    if files:
        data[OWNED] = sorted(set(files))
    else:
        data.pop(OWNED, None)
    settings.save_settings(paths, data)


def apply(paths, provider):
    """Make open Claude Code chats follow a switch, if the setting is on.

    Returns :data:`ADDED` when this call added the key, else None. Never
    raises: a switch that worked has worked whether or not this could be
    done, and ``shambles doctor`` says why it was not.
    """
    if provider.id != "claude" or not settings.chats_follow_switch(paths):
        return None
    try:
        path = settings_file(provider, home=paths.home)
        if not path.parent.is_dir():
            # No Claude Code here: creating its folder would make one appear
            # installed to everything that looks for it.
            return None
        data = _load(path)
        env = None if data is None else _env_block(data)
        if env is None or VARIABLE in env:
            return None
        updated = dict(data)
        updated["env"] = {**env, VARIABLE: VALUE}
        _write(path, updated)
        _set_owned(paths, [*owned(paths), str(path)])
    except (OSError, ValueError):
        return None
    return ADDED


def withdraw(paths, provider=None) -> bool:
    """Take the key out of every file Shambles added it to.

    Leaves a file alone where the value is no longer the one Shambles wrote
    (the person changed it, so it is theirs now) and forgets it either way.
    A file that cannot be read stays on the record, to be tried again.
    Returns whether a key was removed.
    """
    removed = False
    keep = []
    for name in owned(paths):
        path = Path(name)
        data = _load(path)
        env = None if data is None else _env_block(data)
        if env is None:
            if data is None and path.exists():
                keep.append(name)
            continue
        if env.get(VARIABLE) != VALUE:
            continue
        updated = dict(data)
        rest = {k: v for k, v in env.items() if k != VARIABLE}
        if rest:
            updated["env"] = rest
        else:
            updated.pop("env", None)
        try:
            _write(path, updated)
            removed = True
        except OSError:
            keep.append(name)
    _set_owned(paths, keep)
    return removed
