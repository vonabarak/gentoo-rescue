"""Build the integration-test outer node by customizing a Python headless image."""

import os
import shutil
import subprocess
from pathlib import Path

from imgkiln.core import BuildContext, BuildManager, ImageRecipe
from imgkiln.gentoo import (
    ChrootEnvironmentStage,
    DeferredProfileWorkspaceStage,
    ExistingImageStage,
    FinalizeStage,
    GentooStage,
    NativeBuilderProfileStage,
    OverlayRepositoryStage,
    PackageInstallStage,
    PostgreSQLInitializationStage,
    Settings,
    VdeNetworkConfigurationStage,
    copy_asset,
    link,
)

ASSETS = Path("/run/corvus-node-assets")
PORTAGE_CONFIG = (
    "etc/portage/package.use/corvus",
    "etc/portage/package.accept_keywords/corvus",
    "etc/portage/repos.conf/corvus.conf",
)


class NodeWorkspace(DeferredProfileWorkspaceStage):
    """Require enough helper disk space to compile the node's runtime packages."""

    def execute(self, context: BuildContext) -> None:
        super().execute(context)
        if shutil.disk_usage("/").total < 30_000_000_000:
            raise ValueError(
                "The test-node builder needs a root filesystem of at least 30 GB"
            )


class NodePackages(PackageInstallStage):
    """Extend the inherited system and rebuild pycapnp against its capnproto ABI."""

    requires = frozenset({"disk", "interfaces"})
    atoms = (
        "app-admin/sudo",
        "net-misc/socat",
        "app-emulation/qemu",
        "media-video/pipewire",
        "app-crypt/swtpm",
        "net-misc/vde",
        "net-dns/dnsmasq",
        "net-firewall/nftables",
        "app-emulation/virtiofsd",
        "app-cdr/cdrtools",
        "sys-fs/dosfstools",
        "sys-fs/mtools",
        "sys-firmware/edk2-bin",
        "dev-db/postgresql:18",
        "dev-vcs/git",
        "net-misc/curl",
        "app-arch/zstd",
        "sys-process/htop",
        "app-misc/jq",
        "dev-python/pip",
        "dev-python/click",
        "dev-python/cryptography",
        "dev-python/jinja2",
        "dev-python/pyyaml",
        "dev-python/pycapnp",
        "dev-python/uvicorn",
        "dev-python/fastapi",
        "dev-python/prometheus-client",
        "dev-python/httptools",
        "dev-python/uvloop",
        "dev-python/watchfiles",
        "dev-python/websockets",
    )

    def execute(self, context: BuildContext) -> None:
        # An overlay already has merged-/usr and a complete system: never bootstrap it.
        self.install_system(context)
        self.configure_portage(context)
        context.artifacts["system"] = context.root

    def install_system(self, context: BuildContext) -> None:
        self.packages(context, self.atoms, noreplace=True)
        self.packages(
            context,
            ("dev-python/pycapnp",),
            usepkg_exclude=("dev-python/pycapnp",),
            reinstall_atoms=("dev-python/pycapnp",),
        )
        self.chroot_string(context, "python3 -c 'import capnp'")


class NodeConfiguration(GentooStage):
    """Configure nested networking, services and debug commands."""

    requires = frozenset({"database", "kernel"})
    produces = frozenset({"configured"})

    def execute(self, context: BuildContext) -> None:
        root = context.root
        kernel = str(context.artifacts["kernel"]).removeprefix("vmlinuz-")
        config = (root / "boot" / f"config-{kernel}").read_text().splitlines()
        if not any(
            f"CONFIG_KVM_{vendor}={mode}" in config
            for vendor in ("INTEL", "AMD")
            for mode in ("y", "m")
        ):
            raise ValueError("Inherited kernel lacks nested KVM support")
        VdeNetworkConfigurationStage(
            self.settings,
            asset_root=ASSETS,
            config_files=(
                "etc/systemd/system/vde-switch.service",
                "etc/systemd/network/30-vde0.network",
                "etc/sysctl.d/30-corvus-vde-forward.conf",
                "etc/nftables/rules/main.nft",
                "etc/dnsmasq.conf",
                "etc/systemd/system/dnsmasq.service.d/wait-vde.conf",
            ),
            units=("vde-switch.service", "nftables.service", "dnsmasq.service"),
        ).execute(context)
        for directory in (
            "etc/corvus",
            "opt/corvus/bin",
            "mnt/corvus",
            "etc/systemd/system",
        ):
            (root / directory).mkdir(parents=True, exist_ok=True)
        copy_asset(ASSETS, root, "etc/systemd/system/corvus-netd.service")
        copy_asset(ASSETS, root, "etc/systemd/system/corvus-nodeagent.service")
        copy_asset(ASSETS, root, "etc/systemd/system/corvus-tcp-relay.service")
        copy_asset(ASSETS, root, "etc/systemd/system/corvus.service")
        copy_asset(
            ASSETS, root, "etc/systemd/system/home-corvus-VMs-BaseImagesRO.mount"
        )
        copy_asset(ASSETS, root, "etc/systemd/system/mnt-corvus.mount")
        copy_asset(ASSETS, root, "etc/systemd/system/opt-corvus-bin.mount")
        self.command(
            context,
            "systemctl",
            f"--root={root!s}",
            "enable",
            "opt-corvus-bin.mount",
            "mnt-corvus.mount",
            "home-corvus-VMs-BaseImagesRO.mount",
            "corvus-tcp-relay.service",
            "sshd.service",
        )
        self.command(
            context,
            "systemctl",
            f"--root={root!s}",
            "disable",
            "corvus.service",
            "corvus-netd.service",
            "corvus-nodeagent.service",
        )
        copy_asset(ASSETS, root, "etc/profile.d/50-corvus.sh")
        copy_asset(ASSETS, root, "etc/motd")
        context.artifacts["configured"] = root


class NodeFinalize(FinalizeStage):
    """Preserve systemd first-boot semantics and record node runtime tool versions."""

    requires = frozenset({"configured", "bootloader"})

    def reset_identity(self, context: BuildContext) -> None:
        super().reset_identity(context)
        copy_asset(ASSETS, context.root, "etc/machine-id")
        link(context.root / "var/lib/dbus/machine-id", "/etc/machine-id")

    def metadata(self, context: BuildContext) -> dict[str, object]:
        info = super().metadata(context)
        info["tools"] = {
            tool: subprocess.check_output(
                ["chroot", str(context.root), *argv],
                stderr=subprocess.STDOUT,
                text=True,
            ).splitlines()[0]
            for tool, argv in (
                ("qemu", ("qemu-system-x86_64", "--version")),
                ("postgresql", ("psql", "--version")),
                ("socat", ("socat", "-V")),
            )
        }
        return info


def build_recipe(settings: Settings) -> ImageRecipe:
    """Compose the overlay recipe without executing commands during planning."""
    return ImageRecipe(
        [
            NodeWorkspace(settings),
            OverlayRepositoryStage(
                settings,
                asset_root=ASSETS,
                config_files=PORTAGE_CONFIG,
                overlays=("vonabarak", "haskell"),
            ),
            NativeBuilderProfileStage(settings),
            ExistingImageStage(settings),
            ChrootEnvironmentStage(settings),
            NodePackages(settings),
            PostgreSQLInitializationStage(
                settings,
                slot="18",
                bin_dir="/usr/lib64/postgresql-18/bin",
                init_sql=ASSETS / "init.sql",
                database="corvus",
            ),
            NodeConfiguration(settings),
            NodeFinalize(settings),
        ]
    )


if __name__ == "__main__":
    settings = Settings(
        name="corvus-test-node-base",
        disk=Path(os.environ.get("TARGET_DISK", "/dev/vdb")),
        cache=Path(os.environ.get("IMAGE_CACHE", "/mnt/corvus-cache")),
        kernel_config=None,
        use_binary=os.environ.get("USEPKG", "true") == "true",
        fetch_binary=os.environ.get("GETBINPKG", "true") == "true",
    )
    context = BuildContext(Path(os.environ.get("IMAGE_ROOT", "/mnt/sysroot")).resolve())
    manager = BuildManager()
    recipe = build_recipe(settings)
    if os.environ.get("IMAGE_BUILD_PLAN") == "1":
        print("\n".join(manager.plan(recipe, context)))
    else:
        manager.run(recipe, context)
