"""Exercise preparation and publishing without a live server."""

import hashlib
import re
import shlex
import shutil
import subprocess
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
import upload


def test_prepare_pins_image_and_hashes_staged_bytes(tmp_path, monkeypatch):
    source = b"raw disk"
    client, node, disk, placement = object(), object(), object(), object()
    lookup = Mock(
        side_effect=[(node, disk, placement), AssertionError("candidate moved")]
    )
    open_image = Mock(
        return_value=nullcontext((tmp_path / "corvus.raw", BytesIO(source)))
    )
    export = Mock()
    monkeypatch.setattr(upload, "connect", lambda: nullcontext(client))
    monkeypatch.setattr(upload, "resolve_image", lookup)
    monkeypatch.setattr(upload, "open_raw_image", open_image)
    monkeypatch.setattr(upload, "download_payloads", export)

    path = upload.prepare(tmp_path)

    lookup.assert_called_once_with(client, "gentoo-rescue:candidate")
    open_image.assert_called_once_with(node, disk, placement)
    export.assert_called_once_with(
        client, tmp_path, node, disk, progress=upload.report, require_inventory=True
    )
    assert path == tmp_path / "corvus.raw"
    assert (tmp_path / upload.RAW_MANIFEST).read_text() == (
        f"{hashlib.sha256(source).hexdigest()}  {upload.RAW}\n"
    )


@pytest.mark.parametrize("fail", [False, True])
def test_transfer(tmp_path, monkeypatch, capsys, fail):
    path = tmp_path / "corvus.raw"
    process = Mock()
    process.stdout.read1.side_effect = [b"\r 50%\r 100%\r\n", b""] * len(upload.RELEASE)
    process.wait.return_value = int(fail)
    scp = Mock(return_value=nullcontext(process))
    monkeypatch.setattr(upload.subprocess, "Popen", scp)

    if fail:
        with pytest.raises(subprocess.CalledProcessError):
            upload.transfer(tmp_path, path, upload.PUBLIC)
        assert scp.call_count == 1
    else:
        upload.transfer(tmp_path, path, upload.PUBLIC)
        assert [shlex.split(call.args[0][3])[-1] for call in scp.call_args_list] == [
            f"{upload.HOST}:{upload.PUBLIC}/{name}"
            for name in (
                upload.RAW,
                *upload.PAYLOADS,
                upload.INVENTORY,
                *upload.MANIFESTS,
            )
        ]
    assert (
        "50%\n"
        " 100%\n"
    ) in capsys.readouterr().out
    assert shlex.split(scp.call_args_list[0].args[0][3])[:2] == ["scp", str(path)]


@pytest.mark.parametrize(
    "status,body", [("200", b"fresh"), ("200", b"stale"), ("404", b"")]
)
def test_verify_public(tmp_path, monkeypatch, status, body):
    for name in (upload.INVENTORY, *upload.MANIFESTS):
        (tmp_path / name).write_bytes(b"fresh")

    def curl(args, **kwargs):
        return body + status.encode()

    monkeypatch.setattr(upload.subprocess, "check_output", curl)
    if status == "200" and body == b"fresh":
        upload.verify_public(tmp_path)
    else:
        with pytest.raises(ValueError, match="https://"):
            upload.verify_public(tmp_path)


def test_transfer_relays_terminal_meter_to_captured_output(
    tmp_path, monkeypatch, capsys
):
    fake_scp = tmp_path / "scp"
    fake_scp.write_text(

            "#!/bin/sh\n"
            "test -t 1 || exit 1\n"
            "printf '\\r 25%%\\r 100%%\\n'\n"

    )
    fake_scp.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    upload.transfer(tmp_path, tmp_path / "corvus.raw", upload.PUBLIC, (upload.RAW,))

    assert (
        "25%\n"
        " 100%\n"
    ) in capsys.readouterr().out


def test_transfer_preserves_native_terminal_output(tmp_path, monkeypatch):
    monkeypatch.setattr(upload.sys.stdout, "isatty", lambda: True)
    run = Mock()
    monkeypatch.setattr(upload.subprocess, "run", run)
    path = tmp_path / "corvus.raw"

    upload.transfer(tmp_path, path, upload.PUBLIC, (upload.RAW,))

    run.assert_called_once_with(
        ["scp", str(path), f"{upload.HOST}:{upload.PUBLIC}/{upload.RAW}"],
        check=True,
    )


def test_publish_retains_one_release(tmp_path, monkeypatch):
    monkeypatch.setattr(upload, "PUBLIC", str(tmp_path / "public"))
    work = tmp_path / "work"
    work.mkdir()
    path = work / "source"
    artifact = "disk.qcow2"
    manifest = artifact + ".sha256"

    def remote(script, *args):
        return (
            subprocess.check_output(
                ["bash", "-se", "--", *map(str, args)], input=script.encode()
            )
            .decode()
            .strip()
        )

    def transfer(work, source, stage, files):
        shutil.copyfile(source, Path(stage) / files[0])
        shutil.copyfile(work / files[1], Path(stage) / files[1])

    monkeypatch.setattr(upload, "remote", remote)
    monkeypatch.setattr(upload, "transfer", transfer)
    directory = Path(upload.PUBLIC) / "image"
    for content in (b"first", b"second"):
        path.write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        (work / manifest).write_text(f"{digest}  {artifact}\n")
        upload.publish(work, path, "image", (artifact, manifest), (manifest,))
        active = (directory / "latest").resolve()
        assert re.fullmatch(r"[0-9]{8}T[0-9]{12}Z", active.name)
        assert (active / artifact).read_bytes() == content
        assert set(directory.iterdir()) == {
            active,
            directory / "latest",
            directory / ".publish.lock",
        }

    path.write_bytes(b"corrupt")
    with pytest.raises(subprocess.CalledProcessError):
        upload.publish(work, path, "image", (artifact, manifest), (manifest,))
    assert (directory / "latest").resolve() == active
    assert (active / artifact).read_bytes() == b"second"


@pytest.mark.skipif(
    not shutil.which("qemu-img") or not shutil.which("qemu-io"),
    reason="requires QEMU disk tools",
)
@pytest.mark.parametrize("backed", [False, True])
def test_reusable_download_is_standalone(tmp_path, monkeypatch, backed):
    import json
    from types import SimpleNamespace

    source = tmp_path / "base.qcow2"
    subprocess.run(["qemu-img", "create", "-f", "qcow2", source, "1M"], check=True)
    subprocess.run(
        ["qemu-io", "-f", "qcow2", "-c", "write -P 0x42 0 512", source], check=True
    )
    if backed:
        for name in ("cloudinit", "builder"):
            overlay = tmp_path / f"{name}.qcow2"
            subprocess.run(
                [
                    "qemu-img",
                    "create",
                    "-f",
                    "qcow2",
                    "-F",
                    "qcow2",
                    "-b",
                    source,
                    overlay,
                ],
                check=True,
            )
            source = overlay
        subprocess.run(
            ["qemu-io", "-f", "qcow2", "-c", "write -P 0x99 512 512", source],
            check=True,
        )

    client = object()
    monkeypatch.setattr(upload, "connect", lambda: nullcontext(client))
    lookup = Mock(
        return_value=(
            SimpleNamespace(name="node"),
            SimpleNamespace(format="qcow2"),
            SimpleNamespace(file_path=str(source)),
        )
    )
    monkeypatch.setattr(upload, "resolve_image", lookup)
    work = tmp_path / "work"
    work.mkdir()
    path, files, manifests = upload.prepare_reusable(work, "test-image")
    lookup.assert_called_once_with(client, "test-image:candidate")
    assert path == (work / "test-image.qcow2" if backed else source)
    info = json.loads(
        subprocess.check_output(["qemu-img", "info", "--output=json", path])
    )
    assert "backing-filename" not in info
    subprocess.run(["qemu-img", "compare", source, path], check=True)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert (work / manifests[0]).read_text() == f"{digest}  {files[0]}\n"
