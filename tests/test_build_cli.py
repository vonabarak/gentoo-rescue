import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cli(monkeypatch):
    main = runpy.run_path(str(ROOT / "scripts/build.py"))["main"]
    namespace = main.__globals__
    events = []
    missing = set()
    monkeypatch.delenv("GENTOO_PORTAGE_TREE", raising=False)
    monkeypatch.delenv("IMAGE_POLICY", raising=False)

    def run(*args, **kwargs):
        if args == ("doas", "eix-sync"):
            assert kwargs == {"check": True}
            events.append(("sync",))
            return subprocess.CompletedProcess(args, 0)
        if args[0] == "bash":
            events.append(("check", args[2]))
            return subprocess.CompletedProcess(args, 3 if args[2] in missing else 0)
        raise AssertionError(args)

    def crv(action, path, *args):
        if action == "disk":
            assert (path, *args) == ("cleanup", "--all")
            events.append(("cleanup",))
            return
        if action == "apply":
            events.append(("apply", path.name))
            return
        assert args[-1] == "--wait"
        pipeline = yaml.safe_load(path.read_text())["pipeline"]
        builds = [step["build"] for step in pipeline if "build" in step]
        templates = {
            template["name"]: template
            for step in pipeline
            for template in step.get("apply", {}).get("templates", [])
        }
        bake_names = {build["template"] for build in builds}
        for name, template in templates.items():
            shares = [
                share
                for share in template.get("sharedDirs", [])
                if share["tag"] == "gentoo_repo"
            ]
            if name in bake_names:
                assert shares == [
                    {
                        "tag": "gentoo_repo",
                        "path": "{{ host_portage_tree }}",
                        "readOnly": True,
                    }
                ]
            else:
                assert shares == []
        for build in builds:
            assert build["name"].endswith(":candidate")
            for step in build["provisioners"]:
                if "file" in step:
                    assert (path.parent / step["file"]["from"]).is_file()
        events.append(
            (
                "build",
                tuple(build["name"].removesuffix(":candidate") for build in builds),
                args,
            )
        )

    def python(*args, **kwargs):
        if args[:2] == ("-I", "-S"):
            args[4].touch()
            return
        if args[:3] == ("-m", "pytest", "-m"):
            events.append(("test", args[3], kwargs.get("env")))
            return
        assert args[0].name == "upload.py"
        events.append(("upload", args[-1] if len(args) == 4 else "gentoo-rescue"))

    monkeypatch.setitem(namespace, "run", run)
    monkeypatch.setitem(namespace, "crv", crv)
    monkeypatch.setitem(namespace, "python", python)

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["scripts/build.py", *args])
        return main()

    return invoke, events, missing, namespace


def test_default_builds_tests_then_uploads(cli, monkeypatch):
    invoke, events, _, _ = cli
    monkeypatch.setenv("RESCUE_IMAGE", "gentoo-rescue:older")
    monkeypatch.setenv("MINIMAL_IMAGE", "gentoo-musl-openrc-minimal:older")
    assert invoke() == 0
    assert events[0] == ("sync",)
    assert events[-1] == ("cleanup",)
    images = [
        "gentoo-glibc-systemd-headless",
        "gentoo-musl-openrc-headless",
        "gentoo-glibc-systemd-headless-cloudinit",
        "gentoo-musl-openrc-headless-cloudinit",
        "gentoo-rescue",
        "gentoo-glibc-systemd-builder",
        "gentoo-musl-openrc-builder",
        "gentoo-musl-openrc-minimal",
        "corvus-test-node-base",
    ]
    assert [event[1] for event in events if event[0] == "build"] == [
        (image,) for image in [*images, "corvus-test-node-full"]
    ]
    ordered = [event for event in events if event[0] in {"build", "test", "upload"}]
    assert [event[0] for event in ordered] == ["build"] * 10 + ["test"] * 2 + [
        "upload"
    ] * 9
    local, integration = ordered[10:12]
    assert local == ("test", "not integration", None)
    assert integration[1] == "integration"
    assert integration[2]["RESCUE_IMAGE"] == "gentoo-rescue:candidate"
    assert integration[2]["MINIMAL_IMAGE"] == "gentoo-musl-openrc-minimal:candidate"
    uploads = ordered[12:]
    assert uploads == [("upload", image) for image in images]
    assert events[events.index(("upload", "gentoo-rescue")) - 1] == (
        "apply",
        "export-helper.yml",
    )


@pytest.mark.parametrize("flavor", ["glibc-systemd", "musl-openrc"])
def test_single_rebuild_prepares_missing_builder(cli, monkeypatch, flavor):
    invoke, events, missing, _ = cli
    builder = f"gentoo-{flavor}-builder"
    base = f"gentoo-{flavor}-headless"
    seed = f"{base}-cloudinit"
    missing.update({f"disk:{builder}:candidate", f"disk:{builder}:latest"})
    monkeypatch.setenv("GENTOO_PORTAGE_TREE", "/custom/tree")
    assert invoke("rebuild", base, "--host-portage-tree", "/override/tree") == 0
    assert ("check", f"disk:{seed}:candidate") in events
    builds = [event for event in events if event[0] == "build"]
    assert [event[1] for event in builds] == [(builder,), (base,)]
    assert "image_if_exists=skip" in builds[0][2]
    assert "image_if_exists=overwrite" in builds[1][2]
    assert all("host_portage_tree=/override/tree" in event[2] for event in builds)
    assert all(event[0] != "upload" for event in events)


def test_cloudinit_build_prepares_missing_base(cli):
    invoke, events, missing, _ = cli
    base = "gentoo-glibc-systemd-headless"
    missing.add(f"disk:{base}:candidate")
    assert invoke("build", f"{base}-cloudinit") == 0
    builds = [event for event in events if event[0] == "build"]
    assert [event[1] for event in builds] == [(base,), (f"{base}-cloudinit",)]
    assert "image_if_exists=skip" in builds[0][2]
    assert "image_if_exists=update" in builds[1][2]
    assert "host_portage_tree=/var/db/repos/gentoo" in builds[1][2]


def test_build_failure_prevents_tests_and_upload(cli, monkeypatch):
    invoke, events, _, namespace = cli

    def fail(*args):
        raise subprocess.CalledProcessError(7, args)

    monkeypatch.setitem(namespace, "crv", fail)
    with pytest.raises(SystemExit) as error:
        invoke()
    assert error.value.code == 7
    assert all(
        event[0] not in {"test", "apply", "upload", "cleanup"} for event in events
    )


@pytest.mark.parametrize(
    "markers", [("not integration",), ("not integration", "integration")]
)
def test_test_failure_prevents_upload(cli, monkeypatch, markers):
    invoke, events, _, namespace = cli
    python = namespace["python"]

    def fail(*args, **kwargs):
        python(*args, **kwargs)
        if args == ("-m", "pytest", "-m", markers[-1]):
            raise subprocess.CalledProcessError(5, args)

    monkeypatch.setitem(namespace, "python", fail)
    with pytest.raises(SystemExit) as error:
        invoke()
    assert error.value.code == 5
    assert tuple(event[1] for event in events if event[0] == "test") == markers
    assert all(event[0] not in {"apply", "upload", "cleanup"} for event in events)


@pytest.mark.parametrize(
    ("command", "policy"), [("build", "skip"), ("rebuild", "overwrite")]
)
def test_build_all_policy(cli, monkeypatch, command, policy):
    invoke, events, _, namespace = cli
    monkeypatch.setenv("IMAGE_POLICY", "skip")
    assert invoke(command) == 0
    builds = [event for event in events if event[0] == "build"]
    assert [event[1] for event in builds] == [
        (image,) for image in namespace["BUILD_IMAGES"]
    ]
    assert all(f"image_if_exists={policy}" in event[2] for event in builds)
    assert all(event[0] not in {"test", "apply", "upload"} for event in events)


def test_publish_uses_latest_builder_when_candidate_is_missing(cli):
    invoke, events, missing, _ = cli
    builder = "gentoo-glibc-systemd-builder"
    missing.add(f"disk:{builder}:candidate")
    assert invoke("publish") == 0
    assert ("check", f"disk:{builder}:latest") in events
    builds = [event for event in events if event[0] == "build"]
    assert [event[1] for event in builds] == [("gentoo-rescue",)]
    assert "bootstrap_tag=latest" in builds[0][2]


def test_publish_uses_host_tree_from_environment(cli, monkeypatch):
    invoke, events, _, _ = cli
    monkeypatch.setenv("GENTOO_PORTAGE_TREE", "/srv/gentoo tree")
    assert invoke("publish") == 0
    assert (
        "host_portage_tree=/srv/gentoo tree"
        in next(event for event in events if event[0] == "build")[2]
    )


def test_reject_relative_host_tree_before_submitting(cli, capsys):
    invoke, events, _, _ = cli
    with pytest.raises(SystemExit) as error:
        invoke("publish", "--host-portage-tree", "repos/gentoo")
    assert error.value.code == 1
    assert "must be absolute" in capsys.readouterr().err
    assert events == []


def test_builder_can_bootstrap_from_stable_seed(cli):
    invoke, events, missing, _ = cli
    seed = "gentoo-glibc-systemd-headless-cloudinit"
    missing.add(f"disk:{seed}:candidate")
    assert invoke("build", "gentoo-glibc-systemd-builder") == 0
    assert ("check", f"disk:{seed}:stable") in events
    builds = [event for event in events if event[0] == "build"]
    assert len(builds) == 1
    assert "bootstrap_tag=stable" in builds[0][2]


def test_missing_seed_stops_with_bootstrap_error(cli, capsys):
    invoke, events, missing, _ = cli
    seed = "gentoo-glibc-systemd-headless-cloudinit"
    missing.update({f"disk:{seed}:candidate", f"disk:{seed}:stable"})
    with pytest.raises(SystemExit) as error:
        invoke("build", "gentoo-glibc-systemd-builder")
    assert error.value.code == 1
    assert (
        f"Missing bootstrap image {seed}:candidate or {seed}:stable"
        in capsys.readouterr().err
    )
    assert events == [
        ("check", f"disk:{seed}:candidate"),
        ("check", f"disk:{seed}:stable"),
    ]


def test_minimal_rebuild_prepares_missing_musl_builder(cli):
    invoke, events, missing, _ = cli
    minimal = "gentoo-musl-openrc-minimal"
    builder = "gentoo-musl-openrc-builder"
    missing.update({f"disk:{builder}:candidate", f"disk:{builder}:latest"})
    assert invoke("rebuild", minimal) == 0
    assert ("check", "disk:gentoo-musl-openrc-headless-cloudinit:candidate") in events
    builds = [event for event in events if event[0] == "build"]
    assert [event[1] for event in builds] == [(builder,), (minimal,)]
    assert "image_if_exists=skip" in builds[0][2]
    assert "image_if_exists=overwrite" in builds[1][2]
    assert invoke("upload", minimal) == 0
    assert events[-1] == ("upload", minimal)


def test_full_node_build_prepares_shared_base(cli):
    invoke, events, missing, _ = cli
    missing.add("disk:corvus-test-node-base:candidate")
    assert invoke("build", "corvus-test-node-full") == 0
    builds = [event for event in events if event[0] == "build"]
    assert [event[1] for event in builds] == [
        ("corvus-test-node-base",),
        ("corvus-test-node-full",),
    ]
    assert "image_if_exists=skip" in builds[0][2]
    assert all(event[0] != "upload" for event in events)


def test_low_memory_defaults_and_overrides(cli, monkeypatch):
    invoke, events, _, _ = cli
    monkeypatch.delenv("BAKE_RAM", raising=False)
    monkeypatch.delenv("BUILD_JOBS", raising=False)
    assert invoke("build") == 0
    builds = [event for event in events if event[0] == "build"]
    assert len(builds) == 10
    assert all(
        "bake_ram=5G" in event[2] and "build_jobs=2" in event[2] for event in builds
    )

    events.clear()
    monkeypatch.setenv("BAKE_RAM", "6G")
    monkeypatch.setenv("BUILD_JOBS", "1")
    assert invoke("build", "gentoo-musl-openrc-builder") == 0
    args = next(event[2] for event in events if event[0] == "build")
    assert "bake_ram=6G" in args and "build_jobs=1" in args


def test_direct_recipe_build_defaults():
    for path in sorted((ROOT / "recipes").glob("*/*.yml")):
        document = yaml.safe_load(path.read_text())
        if "pipeline" not in document:
            continue
        assert document["vars"]["bake_ram"] == "5G", path
        assert document["vars"]["build_jobs"] == "2", path
        templates = {
            template["name"]: template
            for step in document["pipeline"]
            for template in step.get("apply", {}).get("templates", [])
        }
        for step in document["pipeline"]:
            if "build" not in step:
                continue
            build = step["build"]
            template = templates[build["template"]]
            assert template.get("headless") is True, path
            assert template["ram"] == "{{ bake_ram }}", path
            assert template["cpuCount"] == 2, path
            assert build["shellDefaults"]["env"]["BUILD_JOBS"] == "{{ build_jobs }}", (
                path
            )


@pytest.mark.parametrize("step", ["sync", "upload", "cleanup"])
def test_default_workflow_command_failure(cli, monkeypatch, step):
    invoke, events, _, namespace = cli
    helper = {"sync": "run", "upload": "python", "cleanup": "crv"}[step]
    original = namespace[helper]

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        if events[-1] == (step,) or (step == "upload" and events[-1][0] == "upload"):
            raise subprocess.CalledProcessError(9, args)

    monkeypatch.setitem(namespace, helper, fail)
    with pytest.raises(SystemExit) as error:
        invoke()
    assert error.value.code == 9
    assert events[-1][0] == step
    if step == "sync":
        assert events == [("sync",)]
    if step == "upload":
        assert sum(event[0] == "upload" for event in events) == 1


@pytest.mark.parametrize("command", ["build", "upload"])
def test_explicit_commands_skip_sync_and_cleanup(cli, command):
    invoke, events, _, _ = cli
    assert invoke(command) == 0
    assert all(event[0] not in {"sync", "cleanup"} for event in events)
