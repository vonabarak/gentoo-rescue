"""Mount the Corvus host repository and configure Portage."""

import subprocess
from pathlib import Path

from ..core import BuildContext
from ._files import asset, copy_asset, write
from .base import GentooStage
from .settings import Settings

GENTOO_REPOSITORY = Path("/var/db/repos/gentoo")


class RepositoryStage(GentooStage):
    """Mount the Gentoo tree read-only and configure package caches and trust."""

    requires = frozenset({"workspace"})
    produces = frozenset({"repository"})

    def execute(self, context: BuildContext) -> None:
        self.mount_repository(context)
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
            asset("RepositoryStage/etc/portage/repos.conf/zz-corvus-python.conf"),
        )
        helper = Path("/etc/portage/corvus-python-getuto")
        write(helper, (asset("RepositoryStage/etc/portage/corvus-python-getuto")))
        helper.chmod(0o755)
        with config.open("a") as stream:
            stream.write(asset("RepositoryStage/etc/portage/make.conf.trust.fragment"))
        self.command_string(context, "getuto")
        context.artifacts["repository"] = GENTOO_REPOSITORY

    def mount_repository(self, context: BuildContext) -> None:
        destination = GENTOO_REPOSITORY
        destination.mkdir(parents=True, exist_ok=True)
        try:
            self.command(
                context,
                "mount",
                "-t",
                "virtiofs",
                "-o",
                "ro",
                "gentoo_repo",
                str(destination),
            )
        except subprocess.CalledProcessError as error:
            raise ValueError(
                "Cannot mount the Corvus host Portage tree (gentoo_repo)"
            ) from error
        context.own(lambda: self.command(context, "umount", str(destination)))
        self.command(context, "mount", "--make-private", str(destination))
        try:
            name = (destination / "profiles/repo_name").read_text().strip()
            (destination / "metadata/layout.conf").read_text()
        except (OSError, UnicodeError) as error:
            raise ValueError(
                "Cannot read Gentoo repository metadata from gentoo_repo"
            ) from error
        if name != "gentoo":
            raise ValueError("Invalid Gentoo repository metadata on gentoo_repo")


class OverlayRepositoryStage(RepositoryStage):
    """Apply builder Portage policy and sync overlays after the host Gentoo tree."""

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
