"""Build the cloud-init enabled Corvus development image."""

import os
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
    Settings,
    copy_asset,
    link,
    remove,
)
from imgkiln.portage import InstallRequest, PortageBackend

ASSETS = Path("/run/corvus-node-assets")
PORTAGE_CONFIG = (
    "etc/portage/package.use/corvus",
    "etc/portage/package.accept_keywords/corvus",
    "etc/portage/repos.conf/corvus.conf",
)


class DevelopmentWorkspace(DeferredProfileWorkspaceStage):
    """Provide disk-backed swap for large Haskell compilation and link steps."""

    def execute(self, context: BuildContext) -> None:
        super().execute(context)
        scratch = Path(str(context.artifacts["scratch"]))
        swap = scratch / "build.swap"
        swap.touch(mode=0o600, exist_ok=False)
        self.command(
            context,
            "dd",
            "if=/dev/zero",
            f"of={swap}",
            "bs=1M",
            "count=4096",
            "status=none",
        )
        self.command(context, "mkswap", str(swap))
        self.command(context, "swapon", str(swap))
        context.own(lambda: self.command(context, "swapoff", str(swap)))


class DevelopmentPackages(PackageInstallStage):
    """Install the live Corvus package and its build dependencies in the artifact."""

    atoms = ("app-emulation/corvus", "app-emulation/cloud-init")

    def execute(self, context: BuildContext) -> None:
        self.install_system(context)
        self.configure_portage(context)
        context.artifacts["system"] = context.root

    def install_system(self, context: BuildContext) -> None:
        backend = PortageBackend(context.runner, context.root)
        # GHC binary libraries embed dependency IDs that Portage atom matching
        # cannot verify. Build the Haskell dependency graph together.
        haskell_libraries = tuple(
            sorted(
                {
                    f"dev-haskell/{package.name}"
                    for package in Path("/var/db/repos").glob("*/dev-haskell/*")
                    if package.is_dir()
                }
            )
        )
        common = {
            "root": context.root,
            "use_binary": self.settings.use_binary,
            "fetch_binary": self.settings.fetch_binary,
            "tmpdir": Path(str(context.artifacts["scratch"])),
            "root_deps": True,
            "usepkg_exclude": ("app-emulation/corvus", *haskell_libraries),
        }
        backend.install(
            InstallRequest(("=app-emulation/corvus-9999",), onlydeps=True, **common)
        )
        backend.install(InstallRequest(("=app-emulation/corvus-9999",), **common))
        self.packages(context, ("app-emulation/cloud-init",), noreplace=True)


class DevelopmentConfiguration(GentooStage):
    """Enable NoCloud, optional shared caches and development login guidance."""

    requires = frozenset({"system"})
    produces = frozenset({"configured"})

    def execute(self, context: BuildContext) -> None:
        root = context.root
        self.command(
            context,
            "systemctl",
            f"--root={root}",
            "disable",
            "opt-corvus-bin.mount",
            "home-corvus-VMs-BaseImagesRO.mount",
        )
        for unit in ("corvus", "corvus-netd", "corvus-nodeagent"):
            remove(root, f"etc/systemd/system/{unit}.service")
        remove(root, "etc/profile.d/50-corvus.sh")
        self.command(
            context,
            "systemctl",
            f"--root={root!s}",
            "enable",
            "cloud-init.target",
            "cloud-init-main.service",
            "cloud-init-local.service",
            "cloud-config.service",
            "cloud-final.service",
            "cloud-init-hotplugd.socket",
        )
        copy_asset(ASSETS, root, "etc/cloud/cloud.cfg.d/90_corvus_nocloud.cfg")
        copy_asset(ASSETS, root, "etc/cloud/cloud.cfg.d/91_corvus_locale.cfg")
        cfg = root / "etc/cloud/cloud.cfg"
        cfg.write_text(
            "\n".join(
                line
                for line in cfg.read_text().splitlines()
                if line.strip() != "- locale"
            )
            + "\n"
        )
        with (root / "etc/portage/make.conf").open("a") as stream:
            stream.write((ASSETS / "cache.make.conf").read_text())
        copy_asset(ASSETS, root, "etc/portage/binrepos.conf/zz-corvus-python.conf")
        for directory in ("distfiles", "packages/x86-64"):
            (root / "mnt/corvus-cache" / directory).mkdir(parents=True, exist_ok=True)
        with (root / "etc/fstab").open("a") as stream:
            stream.write((ASSETS / "cache.fstab").read_text())
        copy_asset(ASSETS, root, "etc/issue")
        link(root / "etc/motd", "/etc/issue")
        copy_asset(ASSETS, root, "etc/ssh/sshd_config.d/90-corvus-banner.conf")
        context.artifacts["configured"] = root


class DevelopmentFinalize(FinalizeStage):
    """Publish a clean development image after configuration is complete."""

    requires = frozenset({"configured", "bootloader"})


def build_recipe(settings: Settings) -> ImageRecipe:
    """Compose the development overlay without executing it."""
    return ImageRecipe(
        [
            DevelopmentWorkspace(settings),
            OverlayRepositoryStage(
                settings,
                asset_root=ASSETS,
                config_files=PORTAGE_CONFIG,
                overlays=("vonabarak", "haskell"),
            ),
            NativeBuilderProfileStage(settings),
            ExistingImageStage(settings),
            ChrootEnvironmentStage(settings),
            DevelopmentPackages(settings),
            DevelopmentConfiguration(settings),
            DevelopmentFinalize(settings),
        ]
    )


if __name__ == "__main__":
    settings = Settings(
        name="corvus-test-node-full",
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
