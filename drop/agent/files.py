"""Where the agent keeps its own files: one folder, `<config_dir>/agent/`. Everything that opens
one of them takes its path from here."""
from dataclasses import dataclass
from pathlib import Path

AGENT_DIR = "agent"


@dataclass(frozen=True)
class AgentFiles:
    folder: Path

    @property
    def journal(self) -> Path:
        """Deliveries in progress (`drop.agent.journal.Journal`)."""
        return self.folder / "journal.jsonl"

    @property
    def status(self) -> Path:
        """What the running agent says about itself (`drop.agent.status`)."""
        return self.folder / "status.json"

    @property
    def lock(self) -> Path:
        """Held while an agent runs (`drop.agent.lock.AgentLock`)."""
        return self.folder / "agent.lock"

    @property
    def log(self) -> Path:
        """The agent's log, rotated (`drop.agent.log.open_log`)."""
        return self.folder / "agent.log"


def agent_files(config_dir: Path) -> AgentFiles:
    """The agent's files for the configuration folder `config_dir`. Makes nothing."""
    return AgentFiles(Path(config_dir) / AGENT_DIR)
