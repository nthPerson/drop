"""What a delivery the Claude connector asked for may carry, in one place. Pure, no I/O.

The server's `drop_deliver` reads these rules before it queues anything (`drop.server.mcp_write
.precheck`), so Claude gets an answer at once; the agent enforces them when it writes
(`drop.agent.policy.connector_vet` and `connector_vet_head`). Both read this one copy, so the two
never disagree. What only the machine can judge (the target, `deny.check`'s refusals, the names
already in the inbox) stays the agent's.

A connector delivery never brings a name a tool loads or runs on its own (`deny.TOOL_NAMES`,
`.git` and `.hg` among them) at any depth, a folder laid out as a git repository, or a shortcut,
script or executable, by its name or by its first bytes.
"""

from drop.common import deny

# Shortcuts, executables, scripts and libraries: a connector-requested delivery never brings one.
BLOCKED_SUFFIXES = frozenset({
    ".lnk", ".url", ".desktop", ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".psd1",
    ".ps1xml", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".msi", ".msp", ".scr",
    ".pif", ".cpl", ".reg", ".jar", ".sh", ".bash", ".zsh", ".fish", ".py", ".pyw", ".rb", ".pl",
    ".appimage", ".run", ".command", ".scpt", ".dll", ".so",
    # Windows types that run code or point at something that does when opened.
    ".msc", ".application", ".appref-ms", ".ws", ".wsc", ".sct", ".chm", ".settingcontent-ms",
    ".library-ms", ".search-ms", ".searchconnector-ms", ".inf", ".xll", ".msix", ".appx",
    ".appinstaller", ".jnlp", ".diagcab", ".msixbundle", ".appxbundle", ".rdp", ".mst", ".iqy",
    ".scf", ".pyz", ".pyzw", ".pyc", ".mjs", ".cjs",
    # Disk images: what they hold loses its Mark of the Web once the image is mounted.
    ".iso", ".img", ".vhd", ".vhdx"})
# Windows (MZ), ELF, a script's `#!`, Mach-O (both byte orders, 32 and 64 bit) and fat binaries.
BLOCKED_HEADS = (b"MZ", b"\x7fELF", b"#!", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf",
                 b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def windows_extension(name: str) -> str:
    """The extension Windows opens `name` by, casefolded: from the last dot, even a leading one
    (`.bat` is a batch file), after the trailing dots and spaces Windows drops (`x.exe.`)."""
    name = name.rstrip(". ")
    dot = name.rfind(".")
    return name[dot:].casefold() if dot >= 0 else ""


def refusal(rels: list[str]) -> tuple[str, str | None] | None:
    """Why a connector delivery of the item whose paths are `rels` (files and empty folders,
    `/`-separated, as the agent plans them) is refused, as `WriteRefused`'s `(code, detail)`;
    None when it is not. The rels are taken in order, and the first that fails decides:
    `("denied", "tool_name")` when one of its segments is a tool name (`.git`, `.hg`, `.claude`,
    `CLAUDE.md`, ...), else `("blocked_type", rel)` when its name is a shortcut, script or
    executable type. After them all, `("denied", "git_layout")` for a folder inside the item
    laid out as a git repository. This is `connector_vet`'s order after its target check."""
    for rel in rels:
        segments = rel.split("/")
        if any(deny.is_tool_name(s) for s in segments):
            return ("denied", "tool_name")
        if windows_extension(segments[-1]) in BLOCKED_SUFFIXES:
            return ("blocked_type", rel)
    if deny.holds_git_layout(rels):
        return ("denied", "git_layout")
    return None


def head_refused(head: bytes) -> bool:
    """Whether a file starting with `head` (its first `safewrite.HEAD_BYTES` bytes) is an
    executable, whatever its name."""
    return head.startswith(BLOCKED_HEADS)
