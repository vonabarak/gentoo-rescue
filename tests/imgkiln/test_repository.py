import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from imgkiln.core import BuildContext, CommandRunner
from imgkiln.gentoo import RepositoryStage, Settings


@pytest.mark.parametrize("failure", [None, "mount", "unreadable", "wrong-name"])
def test_host_repository_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    tree = tmp_path / "gentoo"
    (tree / "profiles").mkdir(parents=True)
    (tree / "metadata").mkdir()
    if failure != "unreadable":
        (tree / "profiles/repo_name").write_text(
            "overlay\n" if failure == "wrong-name" else "gentoo\n"
        )
    (tree / "metadata/layout.conf").touch()
    monkeypatch.setattr("imgkiln.gentoo.repository.GENTOO_REPOSITORY", tree)
    runner = Mock(spec=CommandRunner)
    if failure == "mount":
        runner.run.side_effect = subprocess.CalledProcessError(1, "mount")
    context = BuildContext(tmp_path, runner)
    cache = tmp_path / "cache"
    stage = RepositoryStage(Settings(Path("/dev/vdb"), cache, None))
    if failure:
        with pytest.raises(ValueError, match="gentoo_repo"):
            stage.mount_repository(context)
    else:
        stage.mount_repository(context)
    context.close(failed=failure is not None)
    commands = [call.args[0] for call in runner.run.call_args_list]
    assert commands[0] == (
        "mount",
        "-t",
        "virtiofs",
        "-o",
        "ro",
        "gentoo_repo",
        str(tree),
    )
    if failure is None:
        assert commands[1:] == [
            ("mount", "--make-private", str(tree)),
            ("umount", str(tree)),
        ]
    else:
        assert all(command[0] == "mount" for command in commands)
    assert not cache.exists()
