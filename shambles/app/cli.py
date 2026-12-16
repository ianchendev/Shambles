"""The command line, which is also the contract native shells speak.

Two jobs in one surface, on purpose. The CLI has to exist anyway -- a Windows
tray app manages a different Claude Code install from the one inside WSL, and
only a CLI running inside WSL can reach that one. Since it must exist, the
native shells consume it rather than embedding a Python runtime or standing up
a local server.

The boundary is therefore observable by hand: whatever the menu bar shows,
``shambles list --json`` prints the same thing, so a rendering bug and a logic
bug can be told apart without a debugger.

Switching goes through :class:`shambles.app.service.ShamblesService`, which
delegates to the shared switcher, as the terminal UI and the window do. Sharing
the switcher preserves the ordering that stops a failed switch destroying the
account it switched away from.
"""

import argparse
import json
import sys

from .. import chats
from .. import diagnose
from .. import providers as registry
from .. import settings
from ..paths import Paths
from . import snapshot as snapshot_mod
from .launch import LaunchRequest, replace_process
from . import service as service_mod
from .service import ShamblesService

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

#: Every setting ``config`` will read or write. The list is printed verbatim
#: when somebody names a key that is not in it, so a typo gets told what to
#: type instead of what went wrong.
CONFIG_KEYS = (settings.UPDATE_CHECK, settings.CHATS_FOLLOW_SWITCH)

#: What ``true`` and ``false`` are allowed to look like: exactly those two
#: words. :func:`shambles.settings.update_check_enabled` counts only a JSON
#: ``true`` as on, so accepting ``yes`` or ``1`` here would write a file that
#: reads back as off -- the CLI would report success for a switch it had not
#: thrown.
CONFIG_BOOLEANS = {"true": True, "false": False}

CONFIG_USAGE = """\
shambles config get update.check   print whether update checks are on
shambles config set update.check true|false
shambles config get claude.chats_follow_switch
                                   print whether open Claude Code chats
                                   carry on with the account you switch to
shambles config set claude.chats_follow_switch true|false
"""

#: Printed after a listing that found nothing anywhere. A fresh install is
#: always in this state, so ending there with "no accounts yet" and no next
#: step is the most likely first thing anybody sees.
NO_ACCOUNTS_HINT = ("No accounts yet. Run 'shambles' to add one, "
                    "or 'shambles --help' for the full list of commands.")

#: Said once, at the moment somebody turns the network on. Naming who is
#: asked, how often and what is sent is the whole difference between an opt-in
#: and a surprise.
UPDATE_CHECK_ON = (
    "Update checks are on. Shambles will ask GitHub for the latest release "
    "tag at most once a day, and sends nothing about you or your accounts."
)

UPDATE_CHECK_OFF = "Update checks are off. Shambles will not contact GitHub."

#: Said when open Claude Code chats are set to follow a switch again.
CHATS_FOLLOW_ON = ("Claude Code chats that are already open will carry on "
                   "with the account you switch to.")

#: Said when they are set to ask instead. A chat that is open now may keep
#: the settings it started with until it restarts.
CHATS_FOLLOW_OFF = ("Claude Code chats that are already open will ask before "
                    "carrying on with another account after a switch. A chat "
                    "open right now may not change until it restarts.")

#: Why turning it on did not take, per :mod:`shambles.chats` status.
CHATS_FOLLOW_BLOCKED = {
    "kept_off": ("{variable} is already set in {file}, so Shambles leaves it "
                 "as it is. Remove it there to let Shambles manage it."),
    "unreadable": ("{file} is not a JSON object Shambles can read, so it was "
                   "left alone. Run 'shambles doctor' for more."),
    "no_folder": ("Claude Code has no settings folder here yet. Shambles "
                  "will add the setting the next time it switches Claude "
                  "Code."),
    "unwritable": ("{file} could not be written. Shambles will try again the "
                   "next time it switches Claude Code."),
}


#: What a person at this prompt does next, per notice code. The snapshot says
#: what is true in words that suit any frontend; only the CLI knows its own
#: commands, and it has no save of its own, so it sends people to the one
#: interface that does.
CLI_REMEDIES = {
    "unsaved_login": "Run 'shambles' and press s to save it.",
    "signed_in_elsewhere": "Run 'shambles switch {provider} {account}' to "
                           "settle it.",
    # The CLI does not sign in (it lists and switches); the terminal UI does.
    "sign_in_soon": "Run 'shambles', select '{account}' and press l to sign "
                    "in again.",
}


def _notice_lines(group) -> list[str]:
    lines = []
    for notice in group["notices"]:
        remedy = CLI_REMEDIES.get(notice["code"], notice["remedy"])
        lines.append(f"  ! {notice['message']}")
        if remedy:
            lines.append("    " + remedy.format(
                provider=group["provider"], account=notice["account"] or ""))
    return lines


def _paths(args) -> Paths:
    override = getattr(args, "home", None)
    return Paths.for_home(override) if override else Paths.real()


def _service(args):
    return ShamblesService(paths=_paths(args),
                           providers=registry.all_providers(),
                           platform=sys.platform)


def _ready_service(args):
    """A service whose store has been brought up to date first.

    The same two migrations every window runs at startup. Without them a
    1.0 store listed no accounts here, and the pre-1.0 layout refused every
    Claude switch with an instruction no command could carry out. What they
    did goes to stderr, so the JSON contract on stdout is untouched.
    """
    service = _service(args)
    for notice in service.run_migrations():
        sys.stderr.write(notice.message.rstrip() + "\n")
    return service


def _tui_entry():
    """``run_tui``, imported through a function so its absence is catchable.

    Textual is a declared dependency, so this fails only for a clone that was
    never installed -- which is exactly the case worth a sentence instead of a
    traceback.
    """
    from .tui.application import run_tui

    return run_tui


def cmd_tui(args) -> int:
    try:
        run_tui = _tui_entry()
    except ModuleNotFoundError as exc:
        # Only Textual's own absence. A missing import inside the TUI is a
        # bug, and reporting it as a missing dependency sends the reader off
        # to reinstall something they already have.
        if (exc.name or "").partition(".")[0] != "textual":
            raise
        from shambles.__main__ import TEXTUAL_MISSING
        sys.stderr.write(TEXTUAL_MISSING)
        return EXIT_FAILED

    service = _service(args)
    encoding = (sys.stdout.encoding or "").lower().replace("-", "")
    provider = run_tui(
        service,
        motion=not getattr(args, "no_motion", False),
        unicode=encoding in ("utf8", "utf"),
    )
    # run_tui returns only after Textual restores the terminal. Keep the
    # process handoff here; the TUI itself returns only a provider ID.
    if provider is not None:
        replace_process(LaunchRequest(provider), providers=service.providers)
    return EXIT_OK


def _window_entry():
    """``run_window``, if this install can open the Qt window.

    Raises ``ImportError`` when it cannot, for any of three reasons. PySide6
    is an optional extra, so it may be absent. On a bare Linux install it
    can be present and fail to import for want of a system library. And it
    can import and still be unable to open a window, because Qt's platform
    plugin needs libraries of its own. Qt answers that last one with
    ``abort()``, so :mod:`.window_check` asks a child process first, and
    reports it as :class:`~.window_check.QtCannotStart`.
    """
    from .qt.application import run_window

    from . import window_check
    if window_check.needs_probe():
        problem = window_check.start_failure()
        if problem is not None:
            raise problem
    return run_window


def _window_help(problem) -> str:
    """What `shambles gui` prints when the window cannot open."""
    from shambles.__main__ import (QT_BROKEN, QT_FIX_LIBRARIES,
                                   QT_FIX_REINSTALL, QT_MISSING,
                                   WINDOW_MISSING)

    from . import window_check
    if window_check.not_installed(problem):
        # A release binary has no Qt by design; its window is a separate
        # archive, and pip is no use to it.
        missing = (WINDOW_MISSING if getattr(sys, "frozen", False)
                   else QT_MISSING)
        return missing.format(install=window_check.install_command())
    if sys.platform.startswith("linux"):
        names_library = (getattr(problem, "missing", None)
                         or "shared object file" in str(problem))
        fix = (QT_FIX_LIBRARIES.format(apt=window_check.apt_command())
               if names_library else "")
    else:
        fix = QT_FIX_REINSTALL.format(install=window_check.install_command())
    return QT_BROKEN.format(reason=problem, fix=fix)


def _window_options(args) -> list:
    """The options an installed window bundle is started with."""
    passed = []
    if getattr(args, "home", None):
        passed += ["--home", args.home]
    if getattr(args, "no_motion", False):
        passed.append("--no-motion")
    return passed


def _open_window(args):
    """Open the Qt window if this install can. Returns ``(status, reason)``.

    ``status`` is the exit status when the window ran, else None with the
    reason it could not. A release binary has no Qt of its own and hands
    over to the installed bundle, which does not return.
    """
    try:
        run_window = _window_entry()
    except ImportError as exc:
        from . import launch
        bundle = launch.window_bundle()
        if bundle is not None:
            launch.replace_with_window(bundle, _window_options(args))
        return None, exc
    return run_window(_service(args),
                      motion=not getattr(args, "no_motion", False)), None


def cmd_gui(args) -> int:
    """The window, or what this install needs before it can open one.

    There is no other window to fall back to: the classic Tk one was retired
    in 2.3.0. Where Qt is missing or cannot start, this says what to install
    and points at the terminal UI, which needs none of it, and exits 1 so a
    script that opens the window can tell it did not.

    ``--classic`` is still accepted for 2.3.0 only, so a script or shortcut
    that names it is told what happened instead of failing on an unknown
    option. ``--new`` was the way to ask for the Qt window while both
    existed, and is now the same as no option at all.
    """
    from shambles.__main__ import CLASSIC_RETIRED, write_stream

    if getattr(args, "classic", False):
        write_stream(sys.stderr, CLASSIC_RETIRED)
        return EXIT_USAGE

    status, reason = _open_window(args)
    if reason is None:
        return status
    # write_stream, not sys.stderr.write: the windowed Windows launcher has
    # no stderr at all, and a crash there would say even less than this.
    write_stream(sys.stderr, _window_help(reason))
    return EXIT_FAILED


def cmd_list(args) -> int:
    snap = _ready_service(args).snapshot()
    payload = snapshot_mod.to_dict(snap)

    if args.json:
        json.dump(payload, sys.stdout)
        sys.stdout.write("\n")
        return EXIT_OK

    for group in payload["groups"]:
        surfaces = ", ".join(s["label"] for s in group["surfaces"])
        print(f"{group['display_name']}  ({surfaces})")
        for line in _notice_lines(group):
            print(line)
        if not group["accounts"]:
            print("    no accounts yet")
        for account in group["accounts"]:
            mark = "*" if account["active"] else " "
            bits = [account["email"] or "unknown"]
            if account["plan"]:
                bits.append(account["plan"])
            if account["needs_login"]:
                bits.append("needs login")
            elif account["status_label"] == "soon":
                # Said for both vendors: Codex's is kept by using it, and a
                # Claude one also has a notice above saying what to do.
                bits.append("expires soon")
            for window in account["usage"]:
                percent = window["used_percent"]
                bits.append(f"{window['label']} "
                            + (f"{percent}%" if percent is not None else "—"))
            print(f"  {mark} {account['name']:<14} {'  ·  '.join(bits)}")
        print()

    # Only when there is nothing at all. A provider with no accounts beside one
    # that has them is a normal arrangement, not a person who needs onboarding.
    if not any(group["accounts"] or group["can_save"]
               for group in payload["groups"]):
        print(NO_ACCOUNTS_HINT)
    return EXIT_OK


def _say_waiting() -> None:
    # stderr, so --json output on stdout stays one parseable line.
    print(service_mod.waiting_for_refresh(), file=sys.stderr, flush=True)


def cmd_switch(args) -> int:
    try:
        result = _ready_service(args).switch(
            args.provider, args.account, on_wait=_say_waiting)
    except KeyError:
        known = ", ".join(registry.ids())
        return _fail(args, "unknown_provider",
                     f"Unknown provider '{args.provider}'. Shambles knows: "
                     f"{known}.")

    if not result.ok:
        return _fail(args, "refused", result.error.message)

    switched = next((
        account
        for group in (result.snapshot.groups if result.snapshot else ())
        if group.provider == args.provider
        for account in group.accounts
        if account.name == args.account
    ), None)
    if args.json:
        json.dump({"version": snapshot_mod.CONTRACT_VERSION, "ok": True,
                   "provider": args.provider, "switched_to": args.account,
                   "needs_login": switched.needs_login if switched else None,
                   "warnings": list(result.warnings)}, sys.stdout)
        sys.stdout.write("\n")
    else:
        print(f"Switched {args.provider} to {args.account}.")
        if switched and switched.needs_login and switched.login_hint:
            print(f"  {switched.login_hint}")
        for warning in result.warnings:
            print(f"  {warning}")
    return EXIT_OK


def cmd_doctor(args) -> int:
    """Say why switching might not work on this machine.

    Exits non-zero when something would stop a switch taking effect, so a
    script can ask the same question a person would.
    """
    findings = diagnose.diagnose(_paths(args), registry.all_providers(),
                                 platform=sys.platform)
    problems = any(f.level == diagnose.PROBLEM for f in findings)
    if args.json:
        json.dump({"version": snapshot_mod.CONTRACT_VERSION,
                   "ok": not problems,
                   "findings": [{"level": f.level, "provider": f.provider,
                                 "code": f.code, "message": f.message}
                                for f in findings]}, sys.stdout)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(diagnose.render(findings))
    return EXIT_FAILED if problems else EXIT_OK


def cmd_config(args) -> int:
    """``config`` with no action is not a command; say what the two are."""
    sys.stderr.write(CONFIG_USAGE)
    return EXIT_USAGE


#: How each setting in :data:`CONFIG_KEYS` is read.
CONFIG_READERS = {
    settings.UPDATE_CHECK: settings.update_check_enabled,
    settings.CHATS_FOLLOW_SWITCH: settings.chats_follow_switch,
}


def cmd_config_get(args) -> int:
    if args.key not in CONFIG_KEYS:
        return _unknown_key(args.key)
    print("true" if CONFIG_READERS[args.key](_paths(args)) else "false")
    return EXIT_OK


def cmd_config_set(args) -> int:
    """Write one setting, and say what turning it on signed the user up for.

    The value is checked before anything is written, so a refused command
    leaves the file exactly as it found it -- including not creating one.

    A store that cannot be written is reported the way every other command
    here reports one: a sentence and a non-zero exit. A preference is not
    worth a traceback, and the reader needs to know the toggle did not take.
    """
    if args.key not in CONFIG_KEYS:
        return _unknown_key(args.key)
    if args.value not in CONFIG_BOOLEANS:
        sys.stderr.write(
            f"{args.value!r} is not a value for {args.key}: "
            "write true or false.\n")
        return EXIT_USAGE

    enabled = CONFIG_BOOLEANS[args.value]
    paths = _paths(args)
    try:
        if args.key == settings.CHATS_FOLLOW_SWITCH:
            settings.set_chats_follow_switch(paths, enabled)
        else:
            settings.set_update_check(paths, enabled)
    except OSError as exc:
        return _fail(args, "unwritable",
                     f"Could not save {args.key}: {exc.strerror or exc}.")
    if args.key == settings.CHATS_FOLLOW_SWITCH:
        print(_chats_follow(paths, enabled))
    else:
        print(UPDATE_CHECK_ON if enabled else UPDATE_CHECK_OFF)
    return EXIT_OK


def _chats_follow(paths, enabled: bool) -> str:
    """Make Claude Code's settings match the setting just saved, and say how
    that went.

    Turning it on adds the key now rather than at the next switch, so a chat
    started after this command already has it.
    """
    if not enabled:
        chats.withdraw(paths)
        return CHATS_FOLLOW_OFF
    claude = registry.load("claude")
    chats.apply(paths, claude)
    file = chats.settings_file(claude, home=paths.home)
    state = chats.status(claude, home=paths.home)
    if state == chats.ON:
        return CHATS_FOLLOW_ON
    if state == chats.OFF:
        state = "unwritable" if file.parent.is_dir() else "no_folder"
    blocked = CHATS_FOLLOW_BLOCKED[state].format(variable=chats.VARIABLE,
                                                 file=file)
    return CHATS_FOLLOW_ON + " " + blocked


def _unknown_key(key: str) -> int:
    """Name the settings that do exist, rather than the one that does not."""
    sys.stderr.write(f"Unknown setting {key!r}. Shambles has: "
                     + ", ".join(CONFIG_KEYS) + ".\n")
    return EXIT_USAGE


def _fail(args, code: str, message: str) -> int:
    """Report a failure on the channel the caller asked for.

    A refusal exits non-zero *and* prints its reason, because the exit code
    only says something went wrong while the message says what to do about it.
    """
    if getattr(args, "json", False):
        json.dump({"version": snapshot_mod.CONTRACT_VERSION, "ok": False,
                   "error": {"code": code, "message": message}}, sys.stdout)
        sys.stdout.write("\n")
    else:
        sys.stderr.write(message.rstrip() + "\n")
    return EXIT_FAILED


def build_parser() -> argparse.ArgumentParser:
    # --home points the whole command at a synthetic home. Shared through a
    # parent parser so it is accepted on either side of the subcommand, and
    # default=SUPPRESS because an argument defined on both parent and
    # subparser is written twice -- the subparser's default would otherwise
    # overwrite what the top level captured, so `--home X list` silently lost X
    # while `list --home X` worked.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", default=argparse.SUPPRESS,
                        help=argparse.SUPPRESS)
    common.add_argument("--no-motion", action="store_true",
                        default=argparse.SUPPRESS,
                        help="disable nonessential terminal motion")

    parser = argparse.ArgumentParser(
        prog="shambles", parents=[common],
        description="Switch between Claude and Codex accounts.")
    sub = parser.add_subparsers(dest="command")

    terminal = sub.add_parser("tui", parents=[common],
                              help="open the terminal interface")
    terminal.set_defaults(func=cmd_tui)

    graphical = sub.add_parser("gui", parents=[common],
                               help="open the window")
    # Neither does anything now, so neither is offered in --help. --new
    # asked for the Qt window while the Tk one still existed; --classic
    # asked for the Tk one, and is kept for 2.3.0 only to say it is gone.
    graphical.add_argument("--new", action="store_true",
                           help=argparse.SUPPRESS)
    graphical.add_argument("--classic", action="store_true",
                           help=argparse.SUPPRESS)
    graphical.set_defaults(func=cmd_gui)

    listing = sub.add_parser("list", parents=[common],
                             help="show every account and its state")
    listing.add_argument("--json", action="store_true",
                         help="emit the machine-readable contract")
    listing.set_defaults(func=cmd_list)

    switching = sub.add_parser("switch", parents=[common],
                               help="make an account the one every surface uses")
    switching.add_argument("provider", help="claude or codex")
    switching.add_argument("account", help="the profile name to switch to")
    switching.add_argument("--json", action="store_true",
                           help="emit the machine-readable result")
    switching.set_defaults(func=cmd_switch)

    checking = sub.add_parser(
        "doctor", parents=[common],
        help="check whether switching can work on this machine, and why not")
    checking.add_argument("--json", action="store_true",
                          help="emit the machine-readable findings")
    checking.set_defaults(func=cmd_doctor)

    # `config` carries a func of its own so a bare `shambles config` explains
    # its two actions rather than printing the whole program's help; parsing a
    # get/set below replaces it, because a subparser's defaults are applied
    # after its parent's.
    configuring = sub.add_parser("config", parents=[common],
                                 help="read or change a setting")
    configuring.set_defaults(func=cmd_config)
    actions = configuring.add_subparsers(dest="action")

    reading = actions.add_parser("get", parents=[common],
                                 help="print a setting's current value")
    reading.add_argument("key", help=" or ".join(CONFIG_KEYS))
    reading.set_defaults(func=cmd_config_get)

    writing = actions.add_parser("set", parents=[common],
                                 help="change a setting")
    writing.add_argument("key", help=" or ".join(CONFIG_KEYS))
    writing.add_argument("value", help="true or false")
    writing.set_defaults(func=cmd_config_set)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))
    if not getattr(args, "func", None):
        parser.print_help()
        return EXIT_USAGE
    return args.func(args)
