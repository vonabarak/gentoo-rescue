"""Configure VDE networking in Gentoo images."""

from pathlib import Path

from ..core import BuildContext
from ._files import copy_asset
from .base import GentooStage
from .settings import Settings


class VdeNetworkConfigurationStage(GentooStage):
    """Configure the isolated VDE subnet, DHCP and outbound NAT."""

    requires = frozenset({"system"})
    produces = frozenset({"network"})

    def __init__(
        self,
        settings: Settings,
        *,
        asset_root: Path,
        config_files: tuple[str, ...],
        units: tuple[str, ...],
    ) -> None:
        super().__init__(settings)
        self.asset_root = asset_root
        self.config_files = config_files
        self.units = units

    def execute(self, context: BuildContext) -> None:
        root = context.root
        for path in self.config_files:
            copy_asset(self.asset_root, root, path)
        self.command(
            context,
            "systemctl",
            f"--root={root!s}",
            "enable",
            *self.units,
        )
        context.artifacts["network"] = root
