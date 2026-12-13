"""Initialize PostgreSQL inside a Gentoo image."""

from pathlib import Path, PurePosixPath

from ..core import BuildContext
from .base import GentooStage
from .settings import Settings


class PostgreSQLInitializationStage(GentooStage):
    """Initialize PostgreSQL and seed a database using a socket-only server."""

    requires = frozenset({"system", "interfaces"})
    produces = frozenset({"database"})

    def __init__(
        self,
        settings: Settings,
        *,
        slot: str,
        bin_dir: str,
        init_sql: Path,
        database: str,
    ) -> None:
        super().__init__(settings)
        self.slot = slot
        self.bin_dir = PurePosixPath(bin_dir)
        self.init_sql = init_sql
        self.database = database

    def execute(self, context: BuildContext) -> None:
        root = context.root
        self.chroot_string(context, f"eselect postgresql set {self.slot}")
        self.chroot_string(context, f"emerge --config dev-db/postgresql:{self.slot}")
        self.command(
            context,
            "systemctl",
            f"--root={root!s}",
            "enable",
            f"postgresql-{self.slot}.service",
        )
        self.chroot_string(
            context, "install -d -o postgres -g postgres /run/postgresql"
        )
        control = (
            "runuser",
            "-u",
            "postgres",
            "--",
            str(self.bin_dir / "pg_ctl"),
            "-D",
            f"/var/lib/postgresql/{self.slot}/data",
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
            str(self.bin_dir / "psql"),
            "-h",
            "/run/postgresql",
            "-v",
            "ON_ERROR_STOP=1",
            input=self.init_sql.read_bytes(),
        )
        self.chroot(context, *control, "-m", "fast", "-w", "stop")
        context.artifacts["database"] = self.database
