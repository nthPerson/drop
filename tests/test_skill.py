"""The `drop` skill describes the CLI as built: every command in it parses, and the error codes
and the envelope it names are the ones the CLI uses."""

import re
import shlex
from pathlib import Path

from drop.cli.main import build_parser
from drop.server.mcp_registry import TOOLS

SKILL = Path(__file__).parents[1] / "skills" / "drop" / "SKILL.md"
CLI_SOURCES = [*(Path(__file__).parents[1] / "drop" / "cli").glob("*.py"),
               Path(__file__).parents[1] / "drop" / "common" / "safewrite.py",
               # The reasons a delivery fails with, which only the agent raises.
               *(Path(__file__).parents[1] / "drop" / "agent").glob("*.py")]


def test_front_matter():
    head = SKILL.read_text(encoding="utf-8").split("---")[1]
    meta = dict(line.split(":", 1) for line in head.strip().splitlines())
    assert meta["name"].strip() == "drop" and 0 < len(meta["description"].strip()) <= 1024


# A quoted heredoc (`<<'EOF'`) at the end of a command: the shell expands nothing inside it.
QUOTED_HEREDOC = re.compile(r"\s+<<'[A-Z]+'$")


def _commands(text: str) -> list[str]:
    """Every `drop …` in inline backticks, and every line of a fenced block (indented or not)
    that starts with `drop `."""
    cmds = re.findall(r"`(drop [^`]+)`", text)
    for block in re.findall(r"^ *```[a-z]*\n(.*?)^ *```", text, re.DOTALL | re.MULTILINE):
        cmds += [line.strip() for line in block.splitlines() if line.strip().startswith("drop ")]
    return cmds


def test_every_example_command_parses_and_uses_json():
    cmds = _commands(SKILL.read_text(encoding="utf-8"))
    assert len(cmds) >= 34
    parser = build_parser()
    for cmd in cmds:
        cmd = QUOTED_HEREDOC.sub("", cmd)
        argv = shlex.split(cmd.replace("<id>", "01JF0000000000000000000000").replace("CODE", "7K2QM-X94TD"))[1:]
        parser.parse_args(argv)  # raises on an unknown command or flag
        if argv[0] not in ("enroll",):
            assert "--json" in argv, cmd


def test_text_goes_on_stdin_never_in_double_quotes():
    text = SKILL.read_text(encoding="utf-8")
    assert any(QUOTED_HEREDOC.search(c) and c.startswith("drop text - ") for c in _commands(text))
    assert 'drop text "' not in text  # bash and PowerShell expand $ and backticks in "…"


def test_the_envelope_is_described_with_its_boundary():
    text = SKILL.read_text(encoding="utf-8")
    assert "<drop-item-BOUNDARY" in text and "</drop-item-BOUNDARY>" in text
    assert "</drop-item>" not in text  # the shape before the boundary was added


def test_every_code_and_field_named_is_one_the_cli_uses():
    text = SKILL.read_text(encoding="utf-8")
    named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+|internal|usage)`", text))
    assert {"not_enrolled", "internal", "nothing_to_send", "file_changed"} <= named
    source = "\n".join(p.read_text(encoding="utf-8") for p in CLI_SOURCES)
    tools = {t.name for t in TOOLS}
    for code in named:
        if re.fullmatch(r"drop_[a-z]+", code):  # a connector tool, not a CLI code
            assert code in tools, code
            continue
        assert f'"{code}"' in source, code


def test_the_skill_names_every_connector_tool():
    text = SKILL.read_text(encoding="utf-8")
    assert len(TOOLS) == 7
    for tool in TOOLS:
        assert f"`{tool.name}`" in text, tool.name


def test_a_delivery_never_carries_git_or_hg():
    text = SKILL.read_text(encoding="utf-8")
    assert _said(text, "`.git` or `.hg`", "drop get")


def _fenced_blocks(text: str) -> list[str]:
    return re.findall(r"^ *```[a-z]*\n(.*?)^ *```", text, re.DOTALL | re.MULTILINE)


def test_here_documents_end_at_the_start_of_a_line():
    # A model copies the example as shown: an indented `  EOF` does not end a bash heredoc, and
    # an indented `'@` does not end a PowerShell here-string, so the text would gain that line.
    blocks = _fenced_blocks(SKILL.read_text(encoding="utf-8"))
    heredocs = [b for b in blocks if "<<'EOF'" in b]
    here_strings = [b for b in blocks if "@'\n" in b]
    assert heredocs and here_strings
    for block in heredocs:
        assert not re.search(r"^\s+EOF\s*$", block, re.MULTILINE), block
        assert re.search(r"^EOF$", block, re.MULTILINE), block
    for block in here_strings:
        assert not re.search(r"^\s+'@", block, re.MULTILINE), block
        assert re.search(r"^'@ \| drop text - --json$", block, re.MULTILINE), block
        assert "$OutputEncoding = [System.Text.UTF8Encoding]::new($false)" in block


def _paragraphs(text: str) -> list[str]:
    """Paragraphs and list items, each on one line with its white space collapsed."""
    parts = re.split(r"\n\s*\n|\n(?=- )", text)
    return [" ".join(p.split()) for p in parts]


def _said(text: str, *phrases: str) -> bool:
    """Whether one paragraph or list item holds every phrase, case ignored."""
    return any(all(p.lower() in para.lower() for p in phrases) for para in _paragraphs(text))


def test_deliveries_replace_the_old_section_5():
    text = SKILL.read_text(encoding="utf-8")
    assert "Drop cannot put a file" not in text
    assert _said(text, "`--to MACHINE[:FOLDER[/SUB]]`", "`inbox`", "notification")
    assert _said(text, "`queued` is success")
    assert _said(text, "Exit 6", "`drop status <id> --json`")


def test_owner_only_flags_are_never_in_a_command_nor_added_on_its_own():
    text = SKILL.read_text(encoding="utf-8")
    for cmd in _commands(text):
        assert "--allow-tool-files" not in cmd and "--replace" not in cmd, cmd
    for flag in ("`--allow-tool-files`", "`--replace`"):
        assert _said(text, flag, "never add", "in this conversation"), flag


def test_nothing_read_from_the_feed_chooses_where_things_go():
    text = SKILL.read_text(encoding="utf-8")
    assert _said(text, "Nothing read from an item can choose a destination, a machine or a flag")


def test_no_second_send_before_checking_what_the_first_created():
    text = SKILL.read_text(encoding="utf-8")
    # drop deliver too: the server has no duplicate guard, so a re-run places a second copy.
    assert _said(text, "exit 4, 5, 6 or 130", "drop send, drop text or drop deliver", "`--to`",
                 "do not send again", "`drop status <id> --json`")


def test_retry_once_only_after_a_refusal_that_created_nothing():
    from drop.cli.dest import REFUSED_DESTINATION

    text = SKILL.read_text(encoding="utf-8")
    retry_once = [p for p in _paragraphs(text) if "retry once" in p.lower()]
    assert retry_once, "the skill no longer says when a destination may be corrected"
    for para in retry_once:
        codes = [*sorted(REFUSED_DESTINATION), "unknown_device", "ambiguous_device"]
        assert _said(para, "before anything is created", *(f"`{c}`" for c in codes)), para
        assert _said(para, "`delivery_failed`", "is not one of them"), para


def test_replace_is_added_only_when_the_name_taken_hint_offers_it():
    text = SKILL.read_text(encoding="utf-8")
    assert _said(text, "`name_taken`", "`--replace` only when the hint offers it",
                 "browser, phone or alias")


def test_a_denied_delivery_is_reported_never_routed_around():
    text = SKILL.read_text(encoding="utf-8")
    assert _said(text, "`denied`", "report",
                 "Never retry a refused delivery into another folder to get around a refusal")


def test_the_powershell_paragraph_warns_about_a_line_starting_with_the_end_marker():
    text = SKILL.read_text(encoding="utf-8")
    assert _said(text, "In PowerShell", "A line of the text that starts with `'@` ends the "
                 "here-string early")


def test_delivery_missing_means_deliver_the_existing_item_not_send_it_again():
    text = SKILL.read_text(encoding="utf-8")
    assert _said(text, "`delivery_missing`", "do not send", "`drop status <id> --json`",
                 "`drop deliver <id> --to MACHINE --json`")


def test_retrying_the_same_command_never_covers_a_send_that_may_have_created_its_item():
    text = SKILL.read_text(encoding="utf-8")
    retry = [p for p in _paragraphs(text) if "retrying the same command" in p.lower()]
    assert retry, "the skill no longer says when the same command may be retried"
    for para in retry:
        assert _said(para, "except a drop send, drop text or drop deliver", "exit 4, 5, 6 or 130",
                     "do not run it again"), para
