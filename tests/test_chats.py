"""Open Claude Code chats carry on after a switch.

Claude Code 2.1.339 started tying a running chat to the account it began on:
after a switch, the next message is refused with "Nothing was sent: this
session can't continue on your current sign-in", in the terminal as a prompt
and in VS Code as an error. Its own documented way out is the variable
``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1`` (changelog 2.1.339 and 2.1.341), and
Claude Code applies the ``env`` block of its user ``settings.json`` to itself.

So Shambles puts that one key there, the first time it switches Claude Code,
and says so once. Everything it does to that file is undone by turning the
setting off or by ejecting, and nothing a person wrote there is overwritten.
"""

import json
import os

import pytest

from conftest import posix_only
from helpers import make_live_claude_login, make_live_codex_login, make_profile
from shambles import chats, eject, providers, settings
from shambles.app import cli
from shambles.app.service import ShamblesService
from shambles.paths import Paths

VAR = "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"


def service(paths, env=None):
    return ShamblesService(paths=paths,
                           providers=providers.all_providers(env=env or {}),
                           platform="linux")


def claude_settings(paths):
    return paths.claude_dir / "settings.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def two_claude_accounts(paths):
    make_profile(paths, "claude", "Work", active=True)
    make_profile(paths, "claude", "Personal")
    make_live_claude_login(paths, access_token="tok-Work")


def note_in(result):
    return [w for w in result.warnings if "chats" in w.lower()]


# -- the switch --------------------------------------------------------------

def test_the_first_claude_switch_adds_the_key_and_says_so_once(paths):
    two_claude_accounts(paths)
    claude_settings(paths).write_text(json.dumps(
        {"model": "opus", "permissions": {"allow": ["Bash(ls)"]}}, indent=2),
        encoding="utf-8")

    first = service(paths).switch("claude", "Personal")
    assert first.ok
    data = read(claude_settings(paths))
    assert data["env"] == {VAR: "1"}
    # Everything that was there stays, in the same order.
    assert list(data)[:2] == ["model", "permissions"]
    assert data["permissions"] == {"allow": ["Bash(ls)"]}
    [note] = note_in(first)
    assert "claude.chats_follow_switch false" in note

    before = claude_settings(paths).read_bytes()
    second = service(paths).switch("claude", "Work")
    assert second.ok
    assert note_in(second) == []
    assert claude_settings(paths).read_bytes() == before


def test_a_missing_settings_file_is_created_with_only_the_key(paths):
    two_claude_accounts(paths)
    assert not claude_settings(paths).exists()
    assert service(paths).switch("claude", "Personal").ok
    assert read(claude_settings(paths)) == {"env": {VAR: "1"}}


def test_a_value_the_person_set_is_never_changed(paths):
    two_claude_accounts(paths)
    claude_settings(paths).write_text(
        json.dumps({"env": {VAR: "0", "OTHER": "x"}}), encoding="utf-8")
    before = claude_settings(paths).read_bytes()

    result = service(paths).switch("claude", "Personal")
    assert result.ok
    assert claude_settings(paths).read_bytes() == before
    assert note_in(result) == []
    assert settings.load_settings(paths).get(chats.OWNED) is None


def test_an_unreadable_settings_file_is_left_alone_and_the_switch_still_works(paths):
    two_claude_accounts(paths)
    claude_settings(paths).write_text('{"model": "opus",', encoding="utf-8")

    result = service(paths).switch("claude", "Personal")
    assert result.ok
    assert claude_settings(paths).read_text(encoding="utf-8") == '{"model": "opus",'


@posix_only
def test_a_symlinked_settings_file_stays_a_symlink(paths, tmp_path):
    two_claude_accounts(paths)
    real = tmp_path / "dotfiles" / "claude-settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"model": "opus"}), encoding="utf-8")
    claude_settings(paths).symlink_to(real)

    assert service(paths).switch("claude", "Personal").ok
    assert claude_settings(paths).is_symlink()
    assert read(real) == {"model": "opus", "env": {VAR: "1"}}


@posix_only
def test_the_file_keeps_its_permissions(paths):
    two_claude_accounts(paths)
    claude_settings(paths).write_text("{}", encoding="utf-8")
    os.chmod(claude_settings(paths), 0o644)
    assert service(paths).switch("claude", "Personal").ok
    assert (claude_settings(paths).stat().st_mode & 0o777) == 0o644


def test_a_relocated_claude_config_dir_is_the_one_written(paths, tmp_path):
    two_claude_accounts(paths)
    elsewhere = tmp_path / "claude-work"
    elsewhere.mkdir()
    provider = providers.load("claude", env={"CLAUDE_CONFIG_DIR": str(elsewhere)})
    assert chats.settings_file(provider, home=paths.home) == elsewhere / "settings.json"


def test_a_codex_switch_does_not_touch_claude_settings(paths):
    make_profile(paths, "codex", "Main", active=True, email="m@example.com")
    make_profile(paths, "codex", "Spare", email="s@example.com")
    make_live_codex_login(paths, email="m@example.com")
    result = service(paths).switch("codex", "Spare")
    assert result.ok
    assert not claude_settings(paths).exists()
    assert note_in(result) == []


def test_with_the_setting_off_nothing_is_added_and_the_switch_says_why(paths):
    two_claude_accounts(paths)
    settings.set_chats_follow_switch(paths, False)

    result = service(paths).switch("claude", "Personal")
    assert result.ok
    assert not claude_settings(paths).exists()
    [said] = note_in(result)
    assert "Continue in a copy" in said


# -- turning it off and on ---------------------------------------------------

def test_the_setting_is_on_unless_turned_off(paths):
    assert settings.chats_follow_switch(paths) is True
    settings.set_chats_follow_switch(paths, False)
    assert settings.chats_follow_switch(paths) is False


def test_turning_it_off_removes_only_what_shambles_added(paths):
    two_claude_accounts(paths)
    claude_settings(paths).write_text(
        json.dumps({"model": "opus", "env": {"KEEP": "1"}}), encoding="utf-8")
    assert service(paths).switch("claude", "Personal").ok
    assert read(claude_settings(paths))["env"] == {"KEEP": "1", VAR: "1"}

    assert cli.main(["config", "set", "claude.chats_follow_switch", "false",
                     "--home", str(paths.home)]) == cli.EXIT_OK
    assert read(claude_settings(paths)) == {"model": "opus", "env": {"KEEP": "1"}}
    assert settings.chats_follow_switch(paths) is False


def test_turning_it_off_drops_an_env_block_shambles_emptied(paths):
    two_claude_accounts(paths)
    claude_settings(paths).write_text(json.dumps({"model": "opus"}),
                                      encoding="utf-8")
    assert service(paths).switch("claude", "Personal").ok
    chats.withdraw(paths, providers.load("claude", env={}))
    assert read(claude_settings(paths)) == {"model": "opus"}


def test_turning_it_off_leaves_a_key_the_person_added(paths):
    claude_settings(paths).parent.mkdir(parents=True, exist_ok=True)
    claude_settings(paths).write_text(json.dumps({"env": {VAR: "1"}}),
                                      encoding="utf-8")
    assert chats.withdraw(paths, providers.load("claude", env={})) is False
    assert read(claude_settings(paths)) == {"env": {VAR: "1"}}


def test_turning_it_back_on_adds_the_key_straight_away(paths):
    paths.claude_dir.mkdir(parents=True, exist_ok=True)
    settings.set_chats_follow_switch(paths, False)
    assert cli.main(["config", "set", "claude.chats_follow_switch", "true",
                     "--home", str(paths.home)]) == cli.EXIT_OK
    assert read(claude_settings(paths)) == {"env": {VAR: "1"}}


def test_turning_it_on_without_claude_code_creates_nothing(paths, capsys):
    assert cli.main(["config", "set", "claude.chats_follow_switch", "true",
                     "--home", str(paths.home)]) == cli.EXIT_OK
    assert not paths.claude_dir.exists()
    assert "next time" in capsys.readouterr().out


def test_turning_it_on_says_when_the_persons_own_value_wins(paths, capsys):
    claude_settings(paths).parent.mkdir(parents=True, exist_ok=True)
    claude_settings(paths).write_text(json.dumps({"env": {VAR: "0"}}),
                                      encoding="utf-8")
    assert cli.main(["config", "set", "claude.chats_follow_switch", "true",
                     "--home", str(paths.home)]) == cli.EXIT_OK
    assert "already set" in capsys.readouterr().out
    assert read(claude_settings(paths)) == {"env": {VAR: "0"}}


def test_config_get_reads_the_setting(paths, capsys):
    assert cli.main(["config", "get", "claude.chats_follow_switch",
                     "--home", str(paths.home)]) == cli.EXIT_OK
    assert capsys.readouterr().out == "true\n"


def test_the_update_check_setting_still_works(paths, capsys):
    assert cli.main(["config", "get", "update.check",
                     "--home", str(paths.home)]) == cli.EXIT_OK
    assert capsys.readouterr().out == "false\n"


# -- eject -------------------------------------------------------------------

def test_eject_removes_the_key_shambles_added(paths):
    two_claude_accounts(paths)
    claude_settings(paths).write_text(json.dumps({"model": "opus"}),
                                      encoding="utf-8")
    assert service(paths).switch("claude", "Personal").ok
    eject.run(paths, providers.all_providers(env={}), platform="linux")
    assert read(claude_settings(paths)) == {"model": "opus"}


# -- doctor ------------------------------------------------------------------

def test_doctor_says_whether_open_chats_follow(paths):
    from shambles import diagnose
    two_claude_accounts(paths)
    assert service(paths).switch("claude", "Personal").ok
    found = diagnose.diagnose(paths, [providers.load("claude", env={})],
                              platform="linux", env={}, which=lambda n: None,
                              wsl=False, running=lambda n: [])
    [finding] = [f for f in found if f.code == "chats_follow_switch"]
    assert finding.level == diagnose.INFO


def test_doctor_warns_when_the_settings_file_cannot_be_read(paths):
    from shambles import diagnose
    claude_settings(paths).parent.mkdir(parents=True, exist_ok=True)
    claude_settings(paths).write_text("{", encoding="utf-8")
    found = diagnose.diagnose(paths, [providers.load("claude", env={})],
                              platform="linux", env={}, which=lambda n: None,
                              wsl=False, running=lambda n: [])
    [finding] = [f for f in found if f.code == "chats_follow_switch"]
    assert finding.level == diagnose.WARNING
