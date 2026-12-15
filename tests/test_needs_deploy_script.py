""".github/scripts/needs-deploy.sh: does a push change the running app, or only documentation?"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / ".github" / "scripts" / "needs-deploy.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash") or not shutil.which("git"),
    reason="needs-deploy.sh needs bash and git on a POSIX host",
)


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "owner@example.com")
        self.git("config", "user.name", "Owner")
        self.base = self.commit({"drop/app.py": "x = 1\n", "README.md": "# Drop\n",
                                 "docs/SETUP.md": "setup\n"})

    def git(self, *args: str) -> str:
        r = subprocess.run(["git", *args], cwd=self.path, check=True, capture_output=True, text=True)
        return r.stdout.strip()

    def commit(self, files: dict[str, str | None]) -> str:
        for name, content in files.items():
            f = self.path / name
            if content is None:
                f.unlink()
            else:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(content)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def needs_deploy(self, before: str, after: str) -> str:
        r = subprocess.run(["bash", str(SCRIPT), before, after], cwd=self.path, check=False,
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


@pytest.mark.parametrize("files", [
    {"README.md": "# Drop\n\nmore\n"},
    {"CLAUDE.md": "notes\n"},
    {"docs/SETUP.md": "setup, revised\n"},
    {"docs/research/notes.txt": "a text file under docs\n"},
    {"docs/img/diagram.png": "not really a png\n"},
    {"web/README.md": "a readme deeper down\n"},
    {"README.md": "# Drop!\n", "docs/SETUP.md": "x\n", "docs/new/page.md": "y\n"},
    {"docs/SETUP.md": None},
])
def test_documentation_only_needs_no_deploy(repo, files):
    assert repo.needs_deploy(repo.base, repo.commit(files)) == "false"


@pytest.mark.parametrize("files", [
    {"drop/app.py": "x = 2\n"},
    {"web/src/App.tsx": "export {}\n"},
    {"deploy/compose.yml": "services: {}\n"},
    {"pyproject.toml": "[project]\n"},
    {".github/workflows/ci.yml": "name: ci\n"},
    {"README.md": "# Drop!\n", "drop/app.py": "x = 3\n"},  # one app file among documentation
    {"drop/app.py": None},
    {"notes.md.py": "x = 1\n"},
    {"mydocs/page.txt": "not under docs/\n"},
    {"docs.py": "x = 1\n"},
    {"README.MD.txt": "x\n"},
    {"dröp/ünïcode.py": "x = 1\n"},  # git quotes such names: unclear means deploy
])
def test_anything_else_needs_a_deploy(repo, files):
    assert repo.needs_deploy(repo.base, repo.commit(files)) == "true"


def test_every_commit_of_the_push_counts_not_only_the_last(repo):
    repo.commit({"drop/app.py": "x = 2\n"})
    last = repo.commit({"README.md": "# Drop, again\n"})
    assert repo.needs_deploy(repo.base, last) == "true"


def test_an_app_change_that_was_undone_within_the_push_needs_no_deploy(repo):
    repo.commit({"drop/app.py": "x = 2\n"})
    last = repo.commit({"drop/app.py": "x = 1\n", "README.md": "# Drop, again\n"})
    assert repo.needs_deploy(repo.base, last) == "false"


@pytest.mark.parametrize("before", [
    "0" * 40,  # a new branch
    "f" * 40,  # a commit this clone does not have (a force push)
    "",
    "main",
    "HEAD~1",
    "--name-only",
])
def test_an_unusable_starting_point_means_deploy(repo, before):
    last = repo.commit({"README.md": "# Drop, again\n"})
    assert repo.needs_deploy(before, last) == "true"


def test_nothing_changed_means_deploy(repo):
    assert repo.needs_deploy(repo.base, repo.commit({})) == "true"
