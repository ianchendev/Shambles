"""Shambles' own preferences, in ``~/.shambles/settings.json``.

There is one preference so far and it is the one that decides whether this
program may talk to the internet at all, so it gets a file of its own rather
than a corner of some provider's config. Absent, unparseable, or holding
something that merely looks like a yes all read the same way: off.

Keys are flat and dotted -- ``"update.check"``, not ``{"update": {"check":
true}}`` -- so the string in the file, the string in ``shambles config set
update.check true`` and the string in the README are the same string. A nested
tree would need translating in three places to say one thing.

Writes go through :func:`shambles.configjson.write_atomic`, which is where the
owner-only write-and-rename discipline already lives. Nothing stored here is
secret, but the directory around it holds OAuth refresh tokens, and one file
left at the umask's mercy in the middle of that is not worth saving three
lines over.
"""

from . import configjson

#: Whether Shambles may ask GitHub for the latest release tag. Off unless the
#: user says otherwise -- see :mod:`shambles.update_check`.
UPDATE_CHECK = "update.check"


def load_settings(paths) -> dict:
    """Every stored preference, or ``{}`` when there is nothing usable there.

    A settings file is a convenience, not a credential. Corruption costs the
    user their preferences, which is annoying; refusing to start over it would
    be worse.
    """
    return configjson.load(paths.settings_path)


def save_settings(paths, data: dict) -> None:
    """Replace the settings file with ``data``.

    The store is created first, so no caller has to remember to. Changing one
    key means reading, updating and passing the whole mapping back --
    :func:`set_update_check` is the worked example -- which is what keeps a key
    written by a newer version from vanishing when an older one toggles
    something.
    """
    paths.ensure_store()
    configjson.write_atomic(paths.settings_path, data)


def update_check_enabled(paths) -> bool:
    """Whether the user has turned update checks on.

    Only a JSON ``true`` counts. ``"true"``, ``1`` and ``"yes"`` are somebody
    guessing at the format, and the safe reading of a guess about a network
    switch is "off".
    """
    return load_settings(paths).get(UPDATE_CHECK) is True


def set_update_check(paths, enabled: bool) -> None:
    data = load_settings(paths)
    data[UPDATE_CHECK] = bool(enabled)
    save_settings(paths, data)


#: Whether chats already open in Claude Code carry on with the account a
#: switch moves to, as they did before Claude Code 2.1.339 began asking.
#: On unless turned off -- carrying on is what a switch is for. See
#: :mod:`shambles.chats` for what turning it on changes and how it is undone.
CHATS_FOLLOW_SWITCH = "claude.chats_follow_switch"


def chats_follow_switch(paths) -> bool:
    """On unless the file holds a JSON ``false``.

    The opposite of :func:`update_check_enabled`, on purpose: that switch
    decides whether Shambles talks to the internet, where a guess must read
    as "no"; this one keeps the behaviour switching has always had.
    """
    return load_settings(paths).get(CHATS_FOLLOW_SWITCH) is not False


def set_chats_follow_switch(paths, enabled: bool) -> None:
    data = load_settings(paths)
    data[CHATS_FOLLOW_SWITCH] = bool(enabled)
    save_settings(paths, data)


#: Which colours the window draws in. ``system`` follows the desktop where
#: the toolkit can tell what it is; under WSLg it cannot, which is why this
#: is a stored choice at all rather than something read from the OS.
WINDOW_THEME = "window.theme"
WINDOW_THEMES = ("system", "light", "dark")


def window_theme(paths) -> str:
    """The stored theme, or ``system`` for anything that is not one.

    A hand-edited file is a guess at the format. Reading a guess as the
    default costs nothing; handing the window a name it has no palette for
    would leave it unpainted.
    """
    value = load_settings(paths).get(WINDOW_THEME)
    return value if value in WINDOW_THEMES else WINDOW_THEMES[0]


def set_window_theme(paths, theme: str) -> None:
    """Remember ``theme``. Raises ``ValueError`` before writing anything."""
    if theme not in WINDOW_THEMES:
        raise ValueError(
            f"{theme!r} is not a theme. Choose one of: "
            + ", ".join(WINDOW_THEMES) + ".")
    data = load_settings(paths)
    data[WINDOW_THEME] = theme
    save_settings(paths, data)


#: Where the window was last left and how big, so it opens there again:
#: ``{"x", "y", "width", "height", "maximized"}`` in the toolkit's own units.
#: The size is the window's ordinary one; ``maximized`` says it was
#: maximised on top of that.
WINDOW_PLACE = "window.place"
_PLACE_NUMBERS = ("x", "y", "width", "height")


def _is_int(value) -> bool:
    # bool is an int to Python, and True is not a coordinate.
    return isinstance(value, int) and not isinstance(value, bool)


def window_place(paths):
    """The stored place, or None for anything that is not one.

    Like the theme: a hand-edited value is a guess at the format, and the
    window opening where it would with no file costs nothing.
    """
    value = load_settings(paths).get(WINDOW_PLACE)
    if not isinstance(value, dict):
        return None
    if not all(_is_int(value.get(key)) for key in _PLACE_NUMBERS):
        return None
    if value["width"] <= 0 or value["height"] <= 0:
        return None
    place = {key: value[key] for key in _PLACE_NUMBERS}
    place["maximized"] = value.get("maximized") is True
    return place


def set_window_place(paths, x, y, width, height, maximized=False) -> bool:
    """Remember where the window is. Returns whether the file was written.

    Raises ``ValueError`` before writing anything if the numbers are not a
    place. Writes nothing when the place is the one already stored: the
    window reports after every move, and most reports repeat the last.
    """
    numbers = (x, y, width, height)
    if not all(_is_int(n) for n in numbers) or width <= 0 or height <= 0:
        raise ValueError(f"{numbers!r} is not a window place.")
    place = dict(zip(_PLACE_NUMBERS, numbers), maximized=bool(maximized))
    if window_place(paths) == place:
        return False
    data = load_settings(paths)
    data[WINDOW_PLACE] = place
    save_settings(paths, data)
    return True


#: D4: the deadline lines the user closed, each with the local date they
#: did, as ``{"claude/Admin": "2026-11-18"}``. A line stays hidden only on
#: the date it was closed: "until tomorrow".
WINDOW_HIDDEN_DEADLINES = "window.hidden_deadlines"


def hidden_deadlines(paths) -> dict:
    """``{"provider/account": "YYYY-MM-DD"}``, ignoring anything else."""
    value = load_settings(paths).get(WINDOW_HIDDEN_DEADLINES)
    if not isinstance(value, dict):
        return {}
    return {key: day for key, day in value.items()
            if isinstance(key, str) and isinstance(day, str)}


def hide_deadline(paths, key: str, today: str) -> None:
    """Hide ``key``'s deadline line for ``today``. Lines closed on other
    days are dropped while at it, so the setting never grows."""
    if not key or not today:
        raise ValueError("A deadline is hidden by account, for a day.")
    kept = {k: day for k, day in hidden_deadlines(paths).items()
            if day == today}
    kept[key] = today
    data = load_settings(paths)
    data[WINDOW_HIDDEN_DEADLINES] = kept
    save_settings(paths, data)
