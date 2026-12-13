"""Configure Portage repositories and synchronize verified sources."""

import os
import shutil
import subprocess
import tempfile
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

from ..core import BuildContext
from ._files import asset, copy_asset, write
from .base import GentooStage
from .settings import Settings

GENTOO_REPOSITORY = Path("/var/db/repos/gentoo")


class RepositoryStage(GentooStage):
    """Configure builder Portage caches and signed binary and source repositories.

    Initialize trust with getuto, fetch a verified snapshot, and sync the tree.
    """

    requires = frozenset({"workspace"})
    produces = frozenset({"repository"})

    def execute(self, context: BuildContext) -> None:
        if not Path("/usr/share/openpgp-keys/gentoo-release.asc").is_file():
            raise ValueError("Builder lacks the Gentoo release verification key")
        config = Path("/etc/portage/make.conf")
        lines = [
            line
            for line in config.read_text().splitlines()
            if not line.lstrip().startswith(("FEATURES=", "DISTDIR=", "PKGDIR="))
        ]
        config.write_text(
            "\n".join(lines)
            + (
                asset(
                    "RepositoryStage/etc/portage/make.conf.cache.fragment.in",
                    cache=self.settings.cache,
                    variant=self.settings.variant,
                )
            )
        )
        write(
            Path("/etc/portage/binrepos.conf/zz-corvus-python.conf"),
            (
                asset(
                    "RepositoryStage/etc/portage/binrepos.conf/zz-corvus-python.conf.in",
                    cache=self.settings.cache,
                    variant=self.settings.variant,
                )
            ),
        )
        write(
            Path("/etc/portage/repos.conf/zz-corvus-python.conf"),
            (
                asset(
                    "RepositoryStage/etc/portage/repos.conf/zz-corvus-python.conf.in",
                    keyserver=os.environ.get(
                        "PORTAGE_KEYSERVER", "hkps://keys.gentoo.org"
                    ),
                )
            ),
        )
        helper = Path("/etc/portage/corvus-python-getuto")
        write(helper, (asset("RepositoryStage/etc/portage/corvus-python-getuto")))
        helper.chmod(0o755)
        with config.open("a") as stream:
            stream.write(asset("RepositoryStage/etc/portage/make.conf.trust.fragment"))
        self.command_string(context, "getuto")
        self.sync_repository(context)
        context.artifacts["repository"] = GENTOO_REPOSITORY

    def sync_repository(self, context: BuildContext) -> None:
        # Direct webrsync ignores repos.conf's key refresh policy. Scope the
        # same gemato adapter used by the shell builds to these subprocesses.
        gemato = shutil.which("gemato")
        if gemato is None:
            raise ValueError("Missing prerequisite: gemato")
        directory = tempfile.mkdtemp(prefix="corvus-sync-")
        context.own(lambda: shutil.rmtree(directory))
        adapter = Path(directory) / "gemato"
        write(
            adapter,
            (asset("RepositoryStage/helpers/gemato")),
        )
        adapter.chmod(0o755)
        variables = {
            "PATH": directory + os.pathsep + os.environ["PATH"],
            "CORVUS_GEMATO": gemato,
            "PORTAGE_KEYSERVER": os.environ.get(
                "PORTAGE_KEYSERVER", "hkps://keys.gentoo.org"
            ),
        }
        for command in ("emerge-webrsync -k", "emerge --sync"):
            for attempt in range(1, 4):
                try:
                    self.command_string(context, command, **variables)
                    break
                except subprocess.CalledProcessError:
                    if attempt == 3:
                        raise
                    print(
                        (
                            f"{command} failed; retrying ({attempt + 1}/3) "
                            "with key refresh and signature verification enabled."
                        ),
                        flush=True,
                    )
                    time.sleep(5)


class CachedRepositoryStage(RepositoryStage):
    """Reuse a verified Gentoo tree from the locked workspace cache."""

    produces = RepositoryStage.produces | {"cached-repository"}

    @staticmethod
    def tree_age(tree: Path) -> float | None:
        """Return the age of a usable tree, in seconds."""
        try:
            if (tree / "profiles/repo_name").read_text().strip() != "gentoo":
                return None
            if not (tree / "metadata/layout.conf").is_file():
                return None
            stamp = parsedate_to_datetime(
                (tree / "metadata/timestamp.chk").read_text().strip()
            )
            if stamp.tzinfo is None:
                return None
            age = time.time() - stamp.timestamp()
        except (FileNotFoundError, NotADirectoryError, ValueError, OverflowError):
            return None
        return age if age >= 0 else None

    def sync_repository(self, context: BuildContext) -> None:
        cache = self.settings.cache / "portage"
        cache.mkdir(parents=True, exist_ok=True)
        current = cache / "current"
        destination = GENTOO_REPOSITORY
        age = self.tree_age(current / "gentoo")
        if age is None or age > 86400:
            print("Refreshing cached Gentoo repository", flush=True)
            super().sync_repository(context)
            if self.tree_age(destination) is None:
                raise ValueError("Synced Gentoo repository lacks valid metadata")
            generation = Path(tempfile.mkdtemp(prefix="tree-", dir=cache))
            self.command(
                context,
                "cp",
                "-a",
                "--no-preserve=ownership",
                str(destination),
                str(generation / "gentoo"),
            )
            pointer = generation / "next"
            pointer.symlink_to(generation.name)
            # Keep older generations mounted by retained build VMs intact.
            pointer.replace(current)
        else:
            print("Reusing cached Gentoo repository", flush=True)

        destination.mkdir(parents=True, exist_ok=True)
        self.command(
            context, "mount", "--bind", str(current / "gentoo"), str(destination)
        )
        context.own(lambda: self.command(context, "umount", str(destination)))
        self.command(context, "mount", "--make-rprivate", str(destination))
        self.command(context, "mount", "-o", "remount,bind,ro", str(destination))
        context.artifacts["cached-repository"] = destination


class OverlayRepositoryStage(CachedRepositoryStage):
    """Apply builder Portage policy and sync overlays after the cached Gentoo tree."""

    def __init__(
        self,
        settings: Settings,
        *,
        asset_root: Path,
        config_files: tuple[str, ...],
        overlays: tuple[str, ...],
    ) -> None:
        super().__init__(settings)
        self.asset_root = asset_root
        self.config_files = config_files
        self.overlays = overlays

    def execute(self, context: BuildContext) -> None:
        for path in self.config_files:
            copy_asset(self.asset_root, Path("/"), path)
        super().execute(context)
        for overlay in self.overlays:
            self.command(context, "emaint", "sync", "--repo", overlay)
