"""Values that reach git as arguments are positional, and a git failure is
never read as "nothing there"."""
import pytest
from conftest import git, run

from crossbox import gitutil, siblings
from crossbox.config import load_config


def test_for_each_ref_treats_a_dash_pattern_as_a_pattern(repo):
    assert gitutil.for_each_ref(repo, ["--shell", "refs/heads"]) == ["refs/heads/main"]


def test_for_each_ref_failure_raises_instead_of_reading_as_no_refs(tmp_path):
    not_a_repo = tmp_path / "nowhere"
    not_a_repo.mkdir()
    with pytest.raises(gitutil.GitError):
        gitutil.for_each_ref(not_a_repo, ["refs/heads"])


def test_ref_set_is_not_evaluable_when_extra_refs_cannot_be_listed(repo, monkeypatch):
    cfg = load_config(repo)
    cfg.extra_refs = ["refs/remotes/*"]
    real = gitutil.git

    def failing(r, *a, **k):
        if a and a[0] == "for-each-ref":
            return real(r, "no-such-subcommand")
        return real(r, *a, **k)
    monkeypatch.setattr(gitutil, "git", failing)
    with pytest.raises(gitutil.GitError):
        siblings.ref_set(cfg)


def test_renumber_moves_a_tracked_file_under_a_dash_leading_directory(tmp_path):
    from conftest import init_repo
    d = init_repo(tmp_path / "dash", commit=False)
    (d / ".crossbox" / "config.yaml").write_text("prefix: TASK\ndir: -q\n")
    q = d / "-q" / "queue"
    q.mkdir(parents=True)
    (q / "TASK-A-001.yaml").write_text(
        "id: TASK-A-001\ntitle: t\npriority: normal\nsteps:\n"
        "- id: a\n  title: s\n  status: pending\n")
    git(d, "add", "-A")
    git(d, "commit", "-q", "-m", "tasks")
    r = run(d, "renumber", "TASK-A-001", "7")
    assert r.code == 0, r
    assert (q / "TASK-A-007.yaml").exists() and not (q / "TASK-A-001.yaml").exists()
