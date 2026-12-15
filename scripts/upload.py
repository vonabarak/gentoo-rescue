"""Publish the candidate Gentoo disk and associated downloads."""

import argparse
import fcntl
import hashlib
import json
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import capnp
from corvus_client import CorvusError
from export import (
    INVENTORY,
    MANIFEST,
    PAYLOADS,
    connect,
    download_payloads,
    resolve_image,
)
from usb_media import open_raw_image

HOST = "gentoo-rescue.v7k.me"
PUBLIC = "/var/www/public"
RAW = "gentoo-rescue.raw"
RAW_MANIFEST = f"{RAW}.sha256"
MANIFESTS = (RAW_MANIFEST, MANIFEST)
RELEASE = (RAW, *PAYLOADS, INVENTORY, *MANIFESTS)
IMAGES = tuple(
    f"gentoo-{flavor}-{variant}"
    for flavor in ("glibc-systemd", "musl-openrc")
    for variant in ("builder", "headless", "headless-cloudinit")
) + ("gentoo-musl-openrc-minimal", "corvus-test-node-base")


def report(message):
    print(message, flush=True)


def prepare_with_progress(work):
    done = threading.Event()
    started = time.monotonic()

    def heartbeat():
        while not done.wait(10):
            report(f"Preparing release ({int(time.monotonic() - started)}s elapsed)")

    worker = threading.Thread(target=heartbeat)
    worker.start()
    try:
        return prepare(work)
    finally:
        done.set()
        worker.join()


def prepare(work):
    work.mkdir(parents=True, exist_ok=True)
    with connect() as client:
        report("Resolving gentoo-rescue:candidate")
        node, image, placement = resolve_image(client, "gentoo-rescue:candidate")
        with open_raw_image(node, image, placement) as (path, source):
            report(f"Calculating SHA-256 for {path}")
            digest = hashlib.file_digest(source, "sha256")
        (work / RAW_MANIFEST).write_text(
            f"{digest.hexdigest()}  {RAW}\n", encoding="ascii"
        )
        download_payloads(
            client, work, node, image, progress=report, require_inventory=True
        )
    return path


def transfer(work, raw_path, stage, names=RELEASE):
    for name in names:
        source = raw_path if name == names[0] else work / name
        destination = f"{HOST}:{stage}/{name}"
        print(f"Uploading {name} to {destination}", flush=True)
        scp = ["scp", str(source), destination]
        if sys.stdout.isatty():
            subprocess.run(scp, check=True)
            report(f"Uploaded {name}")
            continue

        command = ["script", "-qef", "-c", shlex.join(scp), "/dev/null"]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
            # SCP redraws its terminal meter with carriage returns.
            for chunk in iter(lambda: process.stdout.read1(4096), b""):
                sys.stdout.buffer.write(
                    chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                )
                sys.stdout.buffer.flush()
            status = process.wait()
        if status:
            raise subprocess.CalledProcessError(status, command)
        report(f"Uploaded {name}")


def remote(script, *args):
    return (
        subprocess.check_output(
            ["ssh", HOST, shlex.join(["bash", "-se", "--", *map(str, args)])],
            input=script.encode(),
        )
        .decode()
        .strip()
    )


def publish(work, raw_path, image, files, manifests):
    directory = f"{PUBLIC}/{image}"
    stage = remote(
        'mkdir -p -- "$1"; mktemp -d -- "$1/.upload.XXXXXXXX"',
        directory,
    )
    try:
        transfer(work, raw_path, stage, files)
        remote(
            (
                "\n"
                "set -eu\n"
                "directory=$1 stage=$2\n"
                "shift 2\n"
                '(cd "$stage"; for manifest in "$@"; do sha256sum --strict -c -- "$manifest"; done)\n'
                'chmod 0755 -- "$stage"\n'
                'chmod 0644 -- "$stage"/*\n'
                'exec 9>"$directory/.publish.lock"\n'
                "flock -x 9\n"
                "# Remember the active release until the new symlink is in place.\n"
                'if [[ -e "$directory/latest" && ! -L "$directory/latest" ]]; then\n'
                '    echo "latest is not a symlink" >&2\n'
                "    exit 1\n"
                "fi\n"
                "stamp=$(date -u +%Y%m%dT%H%M%S%6NZ)\n"
                'destination="$directory/$stamp"\n'
                'test ! -e "$destination"\n'
                'link="$stage.link"\n'
                "trap 'rm -f -- \"$link\"' EXIT\n"
                'ln -s -- "$stamp" "$link"\n'
                'mv -T -- "$stage" "$destination"\n'
                'if ! mv -fT -- "$link" "$directory/latest"; then\n'
                '    rm -rf -- "$destination"\n'
                "    exit 1\n"
                "fi\n"
                'for release in "$directory"/*; do\n'
                "    name=${release##*/}\n"
                '    if [[ "$name" != "$stamp" && "$name" =~ ^[0-9]{8}T[0-9]{12}Z$ && -d "$release" && ! -L "$release" ]]; then\n'
                '        rm -rf -- "$release"\n'
                "    fi\n"
                "done\n"
            ),
            directory,
            stage,
            *manifests,
        )
    except (OSError, subprocess.CalledProcessError):
        try:
            remote('rm -rf -- "$1"', stage)
        except (OSError, subprocess.CalledProcessError) as cleanup_error:
            print(
                f"Could not clean staging directory {stage}: {cleanup_error}",
                file=sys.stderr,
            )
        raise


def prepare_reusable(work, image_name):
    with connect() as client:
        node, image, placement = resolve_image(client, f"{image_name}:candidate")
    path = Path(placement.file_path)
    if image.format != "qcow2" or not path.is_absolute() or not path.is_file():
        raise ValueError(
            f"Run on {node.name} with access to the registered qcow2 at {path}"
        )
    info = json.loads(
        subprocess.check_output(["qemu-img", "info", "--output=json", str(path)])
    )
    if info["format"] != "qcow2":
        raise ValueError(f"{path} must be a qcow2 image")
    filename = f"{image_name}.qcow2"
    if info.get("backing-filename") or info.get("format-specific", {}).get(
        "data", {}
    ).get("data-file"):
        staged = work / filename
        report(f"Preparing a standalone download from {path}")
        subprocess.run(
            [
                "qemu-img",
                "convert",
                "-f",
                "qcow2",
                "-O",
                "qcow2",
                "-c",
                str(path),
                str(staged),
            ],
            check=True,
        )
        path = staged
    with path.open("rb") as source:
        sha = hashlib.file_digest(source, "sha256").hexdigest()
    manifest = f"{filename}.sha256"
    (work / manifest).write_text(f"{sha}  {filename}\n", encoding="ascii")
    return path, (filename, manifest), (manifest,)


def verify_public(work, image="gentoo-rescue", names=(INVENTORY, *MANIFESTS)):
    for name in names:
        url = f"https://{HOST}/{image}/latest/{name}"
        report(f"Checking {url}")
        response = subprocess.check_output(
            [
                "curl",
                "--fail",
                "--silent",
                "--show-error",
                "--max-time",
                "30",
                "--header",
                "Cache-Control: no-cache",
                "--write-out",
                "%{http_code}",
                url,
            ]
        )
        body, status = response[:-3], response[-3:]
        if status != b"200" or body != (work / name).read_bytes():
            raise ValueError(f"Unexpected response from {url} (HTTP {status.decode()})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--image", choices=IMAGES)
    arguments = parser.parse_args()
    output = arguments.output.resolve()
    image = arguments.image or "gentoo-rescue"
    try:
        output.mkdir(parents=True, exist_ok=True)
        if arguments.image:
            with tempfile.TemporaryDirectory(prefix=".upload-", dir=output) as temp:
                work = Path(temp)
                path, files, manifests = prepare_reusable(work, image)
                publish(work, path, image, files, manifests)
                verify_public(work, image, manifests)
        else:
            with (output / ".publish.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                path = prepare_with_progress(output)
                publish(output, path, image, RELEASE, MANIFESTS)
                verify_public(output)
    except (
        OSError,
        ValueError,
        CorvusError,
        capnp.KjException,
        subprocess.CalledProcessError,
    ) as exc:
        sys.exit(f"{image} upload failed: {exc}")
    print(f"Published and verified https://{HOST}/{image}/latest/")


if __name__ == "__main__":
    main()
