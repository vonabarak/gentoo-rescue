"""Add native build tools to a disposable overlay of a Gentoo cloud image."""

import os
from pathlib import Path

from ..core import BuildContext, BuildManager, ImageRecipe
from ._files import remove, write
from .base import GentooStage
from .builders import TOOLS, BuilderIdentityStage, BuilderWorkspaceStage
from .repository import CachedRepositoryStage
from .settings import Settings
from .workspace import NativeBuilderProfileStage


class OverlayBuilderTools(GentooStage):
    requires = frozenset({"cached-repository"})
    produces = frozenset({"system"})

    def execute(self, context: BuildContext) -> None:
        self.packages(context, TOOLS, native=True, noreplace=True)
        context.artifacts["system"] = context.root


class OverlayBuilderIdentity(BuilderIdentityStage):
    def clean(self, context: BuildContext) -> None:
        super().clean(context)
        # The private root view exposes the disk beneath the read-only mount.
        remove(context.root, "var/db/repos/gentoo", keep_directory=True)

        # The attached target can share the seed's EFI label or UUID.
        fstab = context.root / "etc/fstab"
        if not fstab.is_file():
            return
        lines = fstab.read_text().splitlines(keepends=True)
        for index, line in enumerate(lines):
            fields = line.rstrip("\n").split(None, 4)
            if (
                line.lstrip().startswith("#")
                or len(fields) < 4
                or fields[1] != "/boot/efi"
            ):
                continue
            options = fields[3].split(",")
            if "noauto" not in options:
                options.append("noauto")
                fields[3] = ",".join(options)
                lines[index] = "\t".join(fields) + ("\n" if line.endswith("\n") else "")
        write(fstab, "".join(lines))


def build(name: str, libc: str, init: str) -> None:
    settings = Settings(
        name=name,
        disk=Path("/dev/vda"),
        cache=Path("/mnt/corvus-cache"),
        kernel_config=None,
        libc=libc,
        init=init,
        use_binary=os.environ.get("USEPKG", "true") == "true",
        fetch_binary=os.environ.get("GETBINPKG", "true") == "true",
    )
    recipe = ImageRecipe(
        [
            BuilderWorkspaceStage(settings),
            CachedRepositoryStage(settings),
            NativeBuilderProfileStage(settings),
            OverlayBuilderTools(settings),
            OverlayBuilderIdentity(settings),
        ]
    )
    manager = BuildManager()
    context = BuildContext(Path("/"))
    if os.environ.get("IMAGE_BUILD_PLAN") == "1":
        print("\n".join(manager.plan(recipe, context)))
    else:
        manager.run(recipe, context)
