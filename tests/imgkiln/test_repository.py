import shutil
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from imgkiln.core import BuildContext
from imgkiln.gentoo import CachedRepositoryStage, RepositoryStage, Settings


def make_tree(path: Path, stamp: str) -> None:
    (path / "profiles").mkdir(parents=True)
    (path / "profiles/repo_name").write_text("gentoo\n")
    (path / "metadata").mkdir()
    (path / "metadata/layout.conf").touch()
    (path / "metadata/timestamp.chk").write_text(stamp)


@pytest.mark.parametrize(
    ("age", "refresh"),
    [
        (None, True),
        (1, False),
        (86400, False),
        (86401, True),
        (-1, True),
        ("invalid", True),
    ],
)
def test_cached_repository(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    age: int | str | None,
    refresh: bool,
) -> None:
    now = 1800000000

    def timestamp(age: int) -> str:
        return format_datetime(datetime.fromtimestamp(now - age, timezone.utc))

    monkeypatch.setattr("imgkiln.gentoo.repository.time.time", lambda: now)
    local = tmp_path / "local"
    make_tree(local, timestamp(0))
    monkeypatch.setattr("imgkiln.gentoo.repository.GENTOO_REPOSITORY", local)
    sync = Mock()
    monkeypatch.setattr(RepositoryStage, "sync_repository", sync)
    stage = CachedRepositoryStage(Settings(Path("/dev/vdb"), tmp_path, None))
    context = BuildContext(tmp_path)
    cache = tmp_path / "portage"
    current = cache / "current"
    if age is not None:
        make_tree(
            cache / "tree-old/gentoo", age if isinstance(age, str) else timestamp(age)
        )
        current.symlink_to("tree-old")

    def command(_context: BuildContext, *argv: str) -> None:
        if argv[0] == "cp":
            shutil.copytree(argv[-2], argv[-1])

    monkeypatch.setattr(stage, "command", command)
    stage.sync_repository(context)
    assert sync.call_count == int(refresh)
    assert current.is_symlink()
    assert (current / "gentoo").is_dir()
    assert context.artifacts["cached-repository"] == local
    if age is not None:
        assert (cache / "tree-old/gentoo").is_dir()


@pytest.mark.parametrize("operation", ["sync", "copy"])
def test_failed_refresh_preserves_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    cache = tmp_path / "portage"
    make_tree(cache / "tree-old/gentoo", "invalid")
    current = cache / "current"
    current.symlink_to("tree-old")
    local = tmp_path / "local"
    make_tree(local, format_datetime(datetime.now(timezone.utc)))
    monkeypatch.setattr("imgkiln.gentoo.repository.GENTOO_REPOSITORY", local)
    sync = Mock(
        side_effect=RuntimeError("sync failed") if operation == "sync" else None
    )
    monkeypatch.setattr(RepositoryStage, "sync_repository", sync)
    stage = CachedRepositoryStage(Settings(Path("/dev/vdb"), tmp_path, None))
    monkeypatch.setattr(stage, "command", Mock(side_effect=RuntimeError("copy failed")))
    with pytest.raises(RuntimeError, match=f"{operation} failed"):
        stage.sync_repository(BuildContext(tmp_path))
    assert current.readlink() == Path("tree-old")
    assert (current / "gentoo").is_dir()
    assert len(list(cache.glob("tree-*"))) == (2 if operation == "copy" else 1)


def test_legacy_repository_runs_both_sync_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = RepositoryStage(Settings(Path("/dev/vdb"), tmp_path, None))
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    command = Mock()
    monkeypatch.setattr(stage, "command_string", command)
    context = BuildContext(tmp_path)
    stage.sync_repository(context)
    context.close(failed=False)
    assert [call.args[1] for call in command.call_args_list] == [
        "emerge-webrsync -k",
        "emerge --sync",
    ]
