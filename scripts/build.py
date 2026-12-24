"""Build Gentoo images in Corvus and publish downloads."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECIPES = ROOT / "recipes"
NODE_BASE = "corvus-test-node-base"
NODE_FULL = "corvus-test-node-full"
RESCUE = "gentoo-rescue"
MINIMAL = "gentoo-musl-openrc-minimal"
MINIMAL_RECIPE = "musl-openrc-minimal"
FLAVORS = ("glibc-systemd", "musl-openrc")
GROUPS = tuple(
    tuple(
        f"gentoo-{flavor}-{variant}"
        for variant in ("builder", "headless", "headless-cloudinit")
    )
    for flavor in FLAVORS
)
RELEASE_IMAGES = (
    *(base for _, base, _ in GROUPS),
    *(seed for _, _, seed in GROUPS),
    RESCUE,
    *(builder for builder, _, _ in GROUPS),
    MINIMAL,
    NODE_BASE,
)
BUILD_IMAGES = (*RELEASE_IMAGES, NODE_FULL)
OUTPUTS = (
    f"disk:{RESCUE}:candidate",
    "template:gentoo-rescue-bake",
    "template:gentoo-rescue",
)


def run(*command, **kwargs):
    return subprocess.run(command, cwd=ROOT, **kwargs)


def python(*args, **kwargs):
    return run(os.environ.get("PYTHON", sys.executable), *args, check=True, **kwargs)


def crv(*args):
    run(os.environ.get("CRV", "crv"), *args, check=True)


def check_outputs(*outputs):
    share = Path(os.environ.get("CORVUS_SHARE_DIR", "/usr/share/corvus"))
    result = run("bash", share / "yaml/check-images.sh", *outputs)
    if result.returncode not in (0, 3):
        result.check_returncode()
    return result.returncode


def present(image, tag="candidate"):
    return check_outputs(f"disk:{image}:{tag}") == 0


def bundles(directory, rescue=False, selected=None):
    for script in sorted(directory.glob("build*.py")):
        if selected and script.name != selected:
            continue
        extra = ("--include-module", "rescue_stages.py") if rescue else ()
        python(
            "-I",
            "-S",
            ROOT / "src/imgkiln/bundle.py",
            script,
            script.with_suffix(".pyz"),
            *extra,
        )


def submit(recipe, policy, selected=None, *, host_portage_tree, bootstrap_tag=None):
    rescue = recipe == RESCUE
    recipe_dir = MINIMAL_RECIPE if recipe == MINIMAL else recipe
    variables = {
        "image_if_exists": policy,
        "bake_ram": os.environ.get("BAKE_RAM", "5G"),
        "build_jobs": os.environ.get("BUILD_JOBS", "2"),
        "cache_dir": os.environ.get("GENTOO_CACHE_DIR", "/data/corvus-cache"),
        "USEPKG": os.environ.get("USEPKG", "true"),
        "GETBINPKG": os.environ.get("GETBINPKG", "true"),
        "host_portage_tree": host_portage_tree,
    }
    if bootstrap_tag:
        variables["bootstrap_tag"] = bootstrap_tag
    if rescue:
        variables.update(
            rescue_tmpfs=os.environ.get("RESCUE_TMPFS", "false"),
        )
    with tempfile.TemporaryDirectory(prefix="gentoo-build-") as temp:
        directory = Path(temp) / recipe_dir
        ignore = shutil.ignore_patterns("*.pyz", "*.tmp", "__pycache__")
        shutil.copytree(RECIPES / recipe_dir, directory, ignore=ignore)
        if recipe == MINIMAL or recipe.endswith("-headless"):
            shutil.copytree(RECIPES / "common", Path(temp) / "common", ignore=ignore)
        pipeline = directory / ("rescue.yml" if rescue else f"{recipe_dir}.yml")
        script = None
        if selected:
            import yaml

            document = yaml.safe_load(pipeline.read_text(encoding="utf-8"))
            document["pipeline"] = [
                step
                for step in document["pipeline"]
                if "build" not in step
                or step["build"]["name"] == f"{selected}:candidate"
            ]
            if not any("build" in step for step in document["pipeline"]):
                raise ValueError(f"{selected} is missing from {recipe}.yml")
            pipeline.write_text(
                yaml.safe_dump(document, sort_keys=False), encoding="utf-8"
            )
            script = (
                "build-cloudinit.py"
                if selected.endswith("-cloudinit")
                else "build-base.py"
            )
        bundles(directory, rescue, script)
        args = [
            arg
            for key, value in variables.items()
            for arg in ("--var", f"{key}={value}")
        ]
        crv("build", pipeline, *args, "--wait")


def bootstrap(image, fallback="stable"):
    for tag in ("candidate", fallback):
        if present(image, tag):
            return tag
    raise ValueError(f"Missing bootstrap image {image}:candidate or {image}:{fallback}")


def prepare_builder(builder, host_portage_tree):
    if present(builder):
        return "candidate"
    if present(builder, "latest"):
        return "latest"
    build(builder, "skip", host_portage_tree)
    return "candidate"


def build(image, policy, host_portage_tree):
    if image in (NODE_BASE, NODE_FULL, MINIMAL, RESCUE):
        builder = GROUPS[1 if image == MINIMAL else 0][0]
        tag = prepare_builder(builder, host_portage_tree)
        if image in (NODE_BASE, NODE_FULL):
            ensure(GROUPS[0][1] if image == NODE_BASE else NODE_BASE, host_portage_tree)
        submit(image, policy, host_portage_tree=host_portage_tree, bootstrap_tag=tag)
        return
    builder, base, seed = next(group for group in GROUPS if image in group)
    if image == builder:
        submit(
            builder.removeprefix("gentoo-"),
            policy,
            host_portage_tree=host_portage_tree,
            bootstrap_tag=bootstrap(seed),
        )
        return
    tag = prepare_builder(builder, host_portage_tree)
    if image == seed:
        ensure(base, host_portage_tree)
    submit(
        base.removeprefix("gentoo-"),
        policy,
        image,
        host_portage_tree=host_portage_tree,
        bootstrap_tag=tag,
    )


def ensure(image, host_portage_tree):
    if not present(image):
        build(image, "skip", host_portage_tree)


def build_all(policy, host_portage_tree):
    for image in BUILD_IMAGES:
        build(image, policy, host_portage_tree)


def export_helper(host_portage_tree):
    ensure(GROUPS[0][1], host_portage_tree)
    crv("apply", RECIPES / RESCUE / "export-helper.yml", "--wait")


def upload(image, output, host_portage_tree):
    if image == RESCUE:
        export_helper(host_portage_tree)
    args = () if image == RESCUE else ("--image", image)
    python(ROOT / "scripts/upload.py", output, *args)


def run_tests(marker, **kwargs):
    python("-m", "pytest", "-m", marker, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("build", help="build one image or all images").add_argument(
        "image", nargs="?", choices=BUILD_IMAGES
    )
    commands.add_parser(
        "rebuild", help="force a new version of one image or all images"
    ).add_argument("image", nargs="?", choices=BUILD_IMAGES)
    publish = commands.add_parser("upload", help="upload registered images")
    publish.add_argument("image", nargs="?", choices=RELEASE_IMAGES)
    publish.add_argument("--all", action="store_true", help="upload all release images")
    for name, help_text in {
        "dependencies": "prepare the rescue builder",
        "publish": "build rescue in Corvus using the prepared builder",
        "ensure": "fill missing rescue outputs",
        "check": "check for registered rescue outputs",
        "bundle": "bundle the rescue recipe",
        "plan": "show the selected image build stages",
        "export": "export rescue payloads",
        "clean": "remove the local build directory",
        "test": "run local regression tests",
        "test-integration": "run Corvus boot tests",
    }.items():
        commands.add_parser(name, help=help_text)
    for name, help_text in (
        ("usb-write", "flash the rescue image to a USB drive"),
        ("usb-update", "update the payloads on a USB drive"),
    ):
        commands.add_parser(name, help=help_text).add_argument("device")

    for name in ("build", "rebuild", "dependencies", "publish", "ensure"):
        commands.choices[name].add_argument(
            "--host-portage-tree",
            metavar="PATH",
            help="Gentoo repository on the Corvus build node (default /var/db/repos/gentoo)",
        )
    args = parser.parse_args()
    command = args.command
    policy = os.environ.get("IMAGE_POLICY", "update")
    output = os.environ.get("OUTPUT_DIR", "build/gentoo-rescue")
    if command == "upload" and args.all and args.image:
        parser.error("upload accepts either IMAGE or --all")
    host_portage_tree = getattr(args, "host_portage_tree", None)
    if host_portage_tree is None:
        host_portage_tree = (
            os.environ.get("GENTOO_PORTAGE_TREE") or "/var/db/repos/gentoo"
        )
    try:
        if (
            command
            in (
                None,
                "build",
                "rebuild",
                "publish",
                "dependencies",
                "ensure",
                "export",
                "upload",
                "test-integration",
            )
            and not Path(host_portage_tree).is_absolute()
        ):
            raise ValueError("The host Portage tree path must be absolute")
        match command:
            case None:
                run("doas", "eix-sync", check=True)
                build_all(policy, host_portage_tree)
                run_tests("not integration")
                run_tests(
                    "integration",
                    env={
                        **os.environ,
                        "GENTOO_PORTAGE_TREE": host_portage_tree,
                        "RESCUE_IMAGE": f"{RESCUE}:candidate",
                        "MINIMAL_IMAGE": f"{MINIMAL}:candidate",
                    },
                )
                for image in RELEASE_IMAGES:
                    upload(image, output, host_portage_tree)
                crv("disk", "cleanup", "--all")
            case "build" | "rebuild":
                if command == "rebuild":
                    policy = "overwrite"
                if args.image is None:
                    build_all(policy, host_portage_tree)
                else:
                    build(args.image, policy, host_portage_tree)
            case "upload":
                for image in RELEASE_IMAGES if args.all else (args.image or RESCUE,):
                    upload(image, output, host_portage_tree)
            case "dependencies":
                prepare_builder(GROUPS[0][0], host_portage_tree)
            case "publish":
                submit(
                    RESCUE,
                    policy,
                    host_portage_tree=host_portage_tree,
                    bootstrap_tag=bootstrap(GROUPS[0][0], fallback="latest"),
                )
            case "check" | "ensure":
                status = check_outputs(*OUTPUTS)
                if command == "check":
                    return status
                if status:
                    build(RESCUE, "skip", host_portage_tree)
            case "bundle" | "plan":
                image = os.environ.get("IMAGE") or RESCUE
                if image not in (RESCUE, MINIMAL, NODE_BASE, NODE_FULL):
                    raise ValueError(f"No standalone stage plan for {image}")
                directory = RECIPES / (MINIMAL_RECIPE if image == MINIMAL else image)
                bundles(directory, rescue=image == RESCUE)
                if command == "plan":
                    python(
                        "-I",
                        directory / "build.pyz",
                        env={**os.environ, "IMAGE_BUILD_PLAN": "1"},
                    )
            case "export":
                export_helper(host_portage_tree)
                python(ROOT / "scripts/export.py", output)
            case "clean":
                try:
                    shutil.rmtree(ROOT / "build")
                except FileNotFoundError:
                    pass
            case "test" | "test-integration":
                run_tests(
                    "integration"
                    if command == "test-integration"
                    else "not integration"
                )
            case "usb-write":
                python(ROOT / "scripts/write_usb.py", args.device)
            case "usb-update":
                python(ROOT / "scripts/update_usb.py", args.device, "--source", output)
    except subprocess.CalledProcessError as exc:
        parser.exit(
            exc.returncode if exc.returncode > 0 else 128 - exc.returncode, f"{exc}\n"
        )
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Interrupted.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
