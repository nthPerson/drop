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


def test_every_example_command_parses_and_uses_json():
    cmds = re.findall(r"`(drop [^`]+)`", SKILL.read_text(encoding="utf-8"))
    assert len(cmds) >= 8
    parser = build_parser()
    for cmd in cmds:
        argv = shlex.split(cmd.replace("<id>", "01JF0000000000000000000000").replace("CODE", "7K2QM-X94TD"))[1:]
        parser.parse_args(argv)  # raises on an unknown command or flag
        if argv[0] not in ("enroll",):
            assert "--json" in argv, cmd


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
