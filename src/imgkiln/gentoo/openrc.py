"""Configure services and locales for musl/OpenRC images."""

import subprocess

from ..core import BuildContext
from ._files import asset, write
from .base import GentooStage
from .disk import partition_device


class OpenRCConfigurationStage(GentooStage):
    """Configure musl/OpenRC networking, logging, SSH, QGA, and serial login.

    Set runlevels, C.UTF-8 locale, UTC, and VSOCK forwarding to the SSH listener.
    """

    requires = frozenset({"kernel"})
    produces = frozenset({"configured"})

    def execute(self, context: BuildContext) -> None:
        root = context.root
        # The builder and the attached image use the same filesystem labels.
        esp_uuid, root_uuid = (
            subprocess.check_output(
                [
                    "blkid",
                    "-s",
                    "UUID",
                    "-o",
                    "value",
                    str(partition_device(self.settings.disk, number)),
                ],
                text=True,
            ).strip()
            for number in (2, 3)
        )
        write(
            root / "etc/fstab",
            (
                asset(
                    "OpenRCConfigurationStage/etc/fstab.in",
                    root_uuid=root_uuid,
                    esp_uuid=esp_uuid,
                )
            ),
        )
        write(
            root / "etc/conf.d/hostname",
            asset(
                "OpenRCConfigurationStage/etc/conf.d/hostname.in",
                hostname=self.settings.name,
            ),
        )
        write(root / "etc/hosts", (asset("shared/etc/hosts")))
        write(
            root / "etc/env.d/02locale",
            asset("OpenRCConfigurationStage/etc/env.d/02locale"),
        )
        write(
            root / "etc/locale.conf", asset("OpenRCConfigurationStage/etc/locale.conf")
        )
        write(
            root / "etc/env.d/00timezone",
            asset("OpenRCConfigurationStage/etc/env.d/00timezone"),
        )
        # Udev can expose the virtio port after OpenRC starts the agent.
        # Keep the agent alive until its transport becomes available.
        with (root / "etc/conf.d/qemu-guest-agent").open("a") as stream:
            stream.write(
                asset("OpenRCConfigurationStage/etc/conf.d/qemu-guest-agent.fragment")
            )
        (root / "etc/resolv.conf").unlink(missing_ok=True)
        write(root / "etc/resolv.conf", "")
        clock = root / "etc/conf.d/hwclock"
        write(
            clock,
            "\n".join(
                line
                for line in clock.read_text().splitlines()
                if not line.lstrip(" #\t").startswith("clock_hctosys=")
            )
            + (asset("OpenRCConfigurationStage/etc/conf.d/hwclock.fragment")),
        )
        write(
            root / "etc/init.d/vsock-sshd",
            (asset("OpenRCConfigurationStage/etc/init.d/vsock-sshd")),
        )
        (root / "etc/init.d/vsock-sshd").chmod(0o755)
        with (root / "etc/conf.d/sysklogd").open("a") as stream:
            stream.write(asset("OpenRCConfigurationStage/etc/conf.d/sysklogd.fragment"))
        for level, services in (
            ("sysinit", ("devfs", "dmesg", "udev", "udev-trigger")),
            (
                "boot",
                (
                    "hwclock",
                    "modules",
                    "sysctl",
                    "hostname",
                    "bootmisc",
                    "root",
                    "fsck",
                    "localmount",
                    "sysklogd",
                ),
            ),
            ("default", ("dhcpcd", "sshd", "vsock-sshd", "qemu-guest-agent")),
            ("shutdown", ("savecache", "killprocs", "mount-ro")),
        ):
            for service in services:
                self.command(
                    context,
                    "chroot",
                    str(root),
                    "rc-update",
                    "add",
                    str(service),
                    str(level),
                )
        inittab = root / "etc/inittab"
        if not any(line.startswith("s0:") for line in inittab.read_text().splitlines()):
            with inittab.open("a") as stream:
                stream.write(asset("OpenRCConfigurationStage/etc/inittab.fragment"))
        context.artifacts["configured"] = root
