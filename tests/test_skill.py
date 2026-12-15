"""The `drop` skill describes the CLI as built: every command in it parses, and the error codes
and the envelope it names are the ones the CLI uses."""

import re
import shlex
from pathlib import Path

from drop.cli.main import build_parser

SKILL = Path(__file__).parents[1] / "skills" / "drop" / "SKILL.md"
CLI_SOURCES = [*(Path(__file__).parents[1] / "drop" / "cli").glob("*.py"),
               Path(__file__).parents[1] / "drop" / "common" / "safewrite.py"]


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
    assert len(cmds) >= 8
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
    for code in named:
        assert f'"{code}"' in source, code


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
