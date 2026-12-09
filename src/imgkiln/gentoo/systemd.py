"""Configure services and locales for glibc/systemd images."""

from ..core import BuildContext
from ._files import asset, link, write
from .base import GentooStage


class SystemdConfigurationStage(GentooStage):
    """Configure the glibc/systemd image's filesystems, locales, and boot services.

    Enable DHCP networking, DNS resolution, SSH, QGA, and the serial console;
    arrange SSH host-key generation on first boot.
    """

    requires = frozenset({"kernel"})
    produces = frozenset({"configured"})

    def execute(self, context: BuildContext) -> None:
        root = context.root
        write(
            root / "etc/fstab",
            (asset("SystemdConfigurationStage/etc/fstab")),
        )
        write(
            root / "etc/hostname",
            asset(
                "SystemdConfigurationStage/etc/hostname.in", hostname=self.settings.name
            ),
        )
        write(root / "etc/hosts", (asset("shared/etc/hosts")))
        link(root / "etc/localtime", "../usr/share/zoneinfo/UTC")
        write(
            root / "etc/locale.conf", asset("SystemdConfigurationStage/etc/locale.conf")
        )
        write(
            root / "etc/locale.gen", (asset("SystemdConfigurationStage/etc/locale.gen"))
        )
        (root / "usr/lib/locale").mkdir(parents=True, exist_ok=True)
        for source, destination in (("en_US", "en_US.UTF-8"), ("C", "C.UTF-8")):
            self.command(
                context,
                "chroot",
                str(root),
                "localedef",
                "-i",
                str(source),
                "-f",
                "UTF-8",
                str(destination),
                LC_ALL="C",
            )
        write(
            root / "etc/systemd/network/20-wired.network",
            (asset("SystemdConfigurationStage/etc/systemd/network/20-wired.network")),
        )
        write(
            root / "etc/systemd/system/sshd-hostkeys.service",
            (
                asset(
                    "SystemdConfigurationStage/etc/systemd/system/sshd-hostkeys.service"
                )
            ),
        )
        hostkeys_dropin = asset(
            "SystemdConfigurationStage/etc/systemd/system/sshd.service.d/10-hostkeys.conf"
        )
        for consumer in ("sshd.service", "sshd-vsock.socket", "sshd-unix-local.socket"):
            write(
                root / f"etc/systemd/system/{consumer}.d/10-hostkeys.conf",
                hostkeys_dropin,
            )
        self.command(
            context,
            "systemctl",
            f"--root={root!s}",
            "enable",
            "systemd-networkd.service",
            "systemd-resolved.service",
            "sshd.service",
            "qemu-guest-agent.service",
            "serial-getty@ttyS0.service",
        )
        link(root / "etc/resolv.conf", "/run/systemd/resolve/stub-resolv.conf")
        context.artifacts["configured"] = root
