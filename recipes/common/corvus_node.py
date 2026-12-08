"""Shared development database and nested-network configuration stages."""

import shutil
from pathlib import Path

from imgkiln.core import BuildContext
from imgkiln.gentoo import CachedRepositoryStage, GentooStage


class PostgreSQLInitializationStage(GentooStage):
    """Initialize PostgreSQL 18 and the test database using a socket-only server."""

    requires = frozenset({"system", "interfaces"})
    produces = frozenset({"database"})

    def execute(self, context: BuildContext) -> None:
        root = context.root
        self.chroot_string(context, "eselect postgresql set 18")
        self.chroot_string(context, "emerge --config dev-db/postgresql:18")
        self.command(
            context, "systemctl", f"--root={root!s}", "enable", "postgresql-18.service"
        )
        self.chroot_string(
            context, "install -d -o postgres -g postgres /run/postgresql"
        )
        pg = "/usr/lib64/postgresql-18/bin/"
        control = (
            "runuser",
            "-u",
            "postgres",
            "--",
            pg + "pg_ctl",
            "-D",
            "/var/lib/postgresql/18/data",
        )
        self.chroot(
            context,
            *control,
            "-w",
            "start",
            "-o",
            "-c listen_addresses='' -c unix_socket_directories=/run/postgresql",
        )
        self.chroot(
            context,
            "runuser",
            "-u",
            "postgres",
            "--",
            str(pg + "psql"),
            "-h",
            "/run/postgresql",
            "-v",
            "ON_ERROR_STOP=1",
            input=(ASSETS / "init.sql").read_bytes(),
        )
        self.chroot(context, *control, "-m", "fast", "-w", "stop")
        context.artifacts["database"] = "corvus"


class VdeNetworkConfigurationStage(GentooStage):
    """Configure the isolated VDE subnet, DHCP and outbound NAT."""

    requires = frozenset({"system"})
    produces = frozenset({"network"})

    def execute(self, context: BuildContext) -> None:
        root = context.root
        copy_asset(root, "etc/systemd/system/vde-switch.service")
        copy_asset(root, "etc/systemd/network/30-vde0.network")
        copy_asset(root, "etc/sysctl.d/30-corvus-vde-forward.conf")
        copy_asset(root, "etc/nftables/rules/main.nft")
        copy_asset(root, "etc/dnsmasq.conf")
        copy_asset(root, "etc/systemd/system/dnsmasq.service.d/wait-vde.conf")
        self.command(
            context,
            "systemctl",
            f"--root={root!s}",
            "enable",
            "vde-switch.service",
            "nftables.service",
            "dnsmasq.service",
        )
        context.artifacts["network"] = root


class OverlayRepositoryStage(CachedRepositoryStage):
    """Apply node package policy, prepare the Gentoo tree and sync Git overlays."""

    def execute(self, context: BuildContext) -> None:
        copy_asset(Path("/"), "etc/portage/package.use/corvus")
        copy_asset(Path("/"), "etc/portage/package.accept_keywords/corvus")
        copy_asset(Path("/"), "etc/portage/repos.conf/corvus.conf")
        super().execute(context)
        for overlay in ("vonabarak", "haskell"):
            self.command(context, "emaint", "sync", "--repo", overlay)


ASSETS = Path("/run/corvus-node-assets")


def copy_asset(root: Path, path: str) -> None:
    destination = root / path.lstrip("/")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ASSETS / path.lstrip("/"), destination)
