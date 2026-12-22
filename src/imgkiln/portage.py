"""Gentoo queries through Portage; installation through isolated emerge."""

import importlib
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .core import CommandRunner


def build_jobs() -> int:
    value = os.environ.get("BUILD_JOBS", "2")
    if not value.isascii() or not value.isdecimal() or int(value) < 1:
        raise ValueError("BUILD_JOBS must be a positive integer")
    return int(value)


def package_build_environment() -> dict[str, str]:
    jobs = build_jobs()
    return {"MAKEOPTS": f"-j{jobs}", "CARGO_BUILD_JOBS": str(jobs)}


@dataclass(frozen=True)
class InstallRequest:
    """Describe package atoms, destination root, and binary package preferences."""

    atoms: tuple[str, ...]
    root: Path
    use_binary: bool = True
    fetch_binary: bool = True
    noreplace: bool = False
    usepkg_exclude: tuple[str, ...] = ()
    reinstall_atoms: tuple[str, ...] = ()
    tmpdir: Path | None = None
    onlydeps: bool = False
    # True installs build dependencies into ROOT too; False/None use defaults.
    root_deps: bool | None = None
    update: bool = False
    deep: bool = False
    newuse: bool = False
    autounmask: bool | None = None
    binpkg_changed_deps: bool = False


class _PackageDatabase(Protocol):
    def match(self, atom: object, /) -> Iterable[str]: ...
    def aux_get(self, package: str, keys: tuple[str, ...], /) -> Iterable[str]: ...


class _InstalledTree(Protocol):
    @property
    def dbapi(self) -> _PackageDatabase: ...


class PortageBackend:
    """Query installed packages through Portage and install through emerge.

    Portage is imported lazily so recipe planning also works outside Gentoo.
    Installation runs in a subprocess and invalidates cached database trees.
    """

    def __init__(self, runner: CommandRunner, root: Path = Path("/")) -> None:
        self.runner = runner
        self.root = root
        self._trees: Mapping[str, Mapping[str, _InstalledTree]] | None = None

    def refresh(self) -> None:
        self._trees = None

    def _database(self) -> _PackageDatabase:
        if self._trees is None:
            portage = importlib.import_module("portage")
            environment = dict(os.environ)
            environment.pop("SYSROOT", None)
            self._trees = portage.create_trees(
                config_root="/", target_root=str(self.root), env=environment
            )
        return self._trees[str(self.root).rstrip("/") + "/"]["vartree"].dbapi

    def installed(self, atom: str) -> list[str]:
        portage = importlib.import_module("portage")
        return list(self._database().match(portage.dep.Atom(atom)))

    def metadata(self, package: str, keys: tuple[str, ...]) -> dict[str, str]:
        values = self._database().aux_get(package, keys)
        return dict(zip(keys, values, strict=True))

    def install(self, request: InstallRequest) -> None:
        portage = importlib.import_module("portage")
        for atom in (*request.atoms, *request.usepkg_exclude, *request.reinstall_atoms):
            if atom not in ("@system", "@world"):
                portage.dep.Atom(atom)
        if not request.atoms:
            raise ValueError("An installation requires package atoms")
        environment = dict(os.environ)
        environment.pop("SYSROOT", None)
        environment.update(package_build_environment())
        environment["ROOT"] = str(request.root)
        if request.tmpdir is not None:
            environment["PORTAGE_TMPDIR"] = str(request.tmpdir)
        environment["FEATURES"] = (
            environment.get("FEATURES", "")
            + " -userfetch -userpriv binpkg-multi-instance parallel-fetch -binpkg-request-signature -binpkg-ignore-signature -getbinpkg"
        )
        argv = [
            "emerge",
            "--ignore-default-opts",
            "--jobs=1",
            "--buildpkg",
            "--binpkg-respect-use=y",
            "--binpkg-changed-deps=" + ("y" if request.binpkg_changed_deps else "n"),
            "--usepkg=" + ("y" if request.use_binary else "n"),
            "--getbinpkg=" + ("y" if request.fetch_binary else "n"),
        ]
        for option in ("onlydeps", "update", "deep", "newuse"):
            if getattr(request, option):
                argv.append(f"--{option}")
        if request.root_deps:
            argv.append("--root-deps")
        if request.autounmask is not None:
            argv.append("--autounmask=" + ("y" if request.autounmask else "n"))
        if request.noreplace:
            argv.append("--noreplace")
        for option, atoms in (
            ("usepkg-exclude", request.usepkg_exclude),
            ("buildpkg-exclude", request.usepkg_exclude),
            ("reinstall-atoms", request.reinstall_atoms),
        ):
            if atoms:
                argv.append(f"--{option}=" + " ".join(atoms))
        argv.extend(("--", *request.atoms))
        try:
            self.runner.run(argv, env=environment)
        finally:
            self.refresh()
