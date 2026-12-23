# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Sequence

import pytest

from discopop_library.Cluster import helper as helper_module
from discopop_library.Cluster.__main__ import main
from discopop_library.Cluster.connection import Connection
from discopop_library.Cluster.helper import IMPORT, helper_files, prepare_helper
from discopop_library.Cluster.project import RemoteProject
from discopop_library.Cluster.settings import DELETE_ALL, KEEP, KEEP_PROJECT, Cluster, ClusterError, save_cluster

PACKAGES = {"filelock", "networkx", "termcolor", "tqdm"}


@pytest.fixture
def connection(tmp_path: Path, fake_ssh: Path) -> Connection:
    cluster = Cluster("lab", "me@login", str(tmp_path / "base"), python="cluster_python")
    save_cluster(cluster)
    connection = Connection(cluster)
    connection.login()
    return connection


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project with files of all kinds."""
    root = tmp_path / "my project"
    contents = {
        "code.cpp": "int main() {}",
        "input/data.bin": "x" * 1000,
        "big/input.bin": "x" * 5000,
        "build/CMakeCache.txt": "CMAKE_HOME_DIRECTORY:INTERNAL=" + str(root),
        ".discopop/FileMapping.txt": "1\t" + str(root) + "/code.cpp\n",
        ".discopop/line_mapping.json": "{}",
        ".discopop/patch_generator/1/1.patch": "patch",
        ".discopop/profiler/dynamic_dependencies.txt": "large",
        ".discopop/blocker_resolution/transcripts/1.txt": "transcript",
        ".discopop/project/configs/par_settings.json": "local",
        ".discopop/project/configs/cfg/execute.sh": "cd " + str(root),
        ".discopop/project/copy_exclude.json": '{"copy_exclude": ["big"]}',
        ".discopop/project/prompts/x.md": "prompt",
        ".discopop/project/execution_results.json": "{}",
        ".discopop/project/builds/cfg_par.json": "{}",
        ".discopop/project/clusters/lab/par_settings.json": "of the cluster",
    }
    for name, content in contents.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content)
    (root / "link.cpp").symlink_to("code.cpp")
    (root / "dangling").symlink_to("nowhere")
    return root


def _names(directory: str) -> set[str]:
    return {str(path.relative_to(directory)) for path in Path(directory).rglob("*") if path.is_file()}


def test_the_helper_works_without_anything_else(tmp_path: Path) -> None:
    """Fails if what runs on a node starts to import more: then extend PACKAGES, or import it only where it is used."""
    files, packages = helper_files()
    assert packages == PACKAGES
    assert not [
        name for name in files if "gui" in name or "llm" in name.lower() or "agent" in name.lower() or "test_" in name
    ]
    (tmp_path / "others").mkdir()
    for name in PACKAGES:
        found = importlib.util.find_spec(name)
        assert found is not None and found.origin is not None
        (tmp_path / "others" / name).symlink_to(os.path.dirname(found.origin))
    for name, path in files.items():
        (tmp_path / "helper" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "helper" / name).symlink_to(path)
    modules = [name[: -len(".py")].replace("/", ".").removesuffix(".__init__") for name in sorted(files)]
    code = f"import sys, importlib; sys.path[:0] = {[str(tmp_path / 'helper'), str(tmp_path / 'others')]}\n"
    code += f"for name in {modules}: importlib.import_module(name)"
    # without the packages installed here
    done = subprocess.run([sys.executable, "-I", "-S", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_helper_is_copied_once_per_version(
    connection: Connection, fake_ssh: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = prepare_helper(connection)
    assert prepare_helper(connection) == first
    assert (fake_ssh / "log").read_text().count("venv") == 1 and len((fake_ssh / "rsync").read_text().splitlines()) == 1
    assert PACKAGES <= set((fake_ssh / "pip").read_text().split())
    assert connection.run(first.command(IMPORT + "; print(sys.argv[1:])", "a b")).stdout == "['a b']\n"

    # another version; the first one was not used for a long time
    long_ago = time.time() - 40 * 86400
    os.utime(first.directory, (long_ago, long_ago))
    # not created by DiscoPoP
    foreign = Path(first.directory).parent / "foreign"
    foreign.mkdir()
    os.utime(foreign, (long_ago, long_ago))
    monkeypatch.setattr(helper_module, "_version", lambda _files: "new")
    second = prepare_helper(connection)
    assert second.python == first.python and Path(second.directory).is_dir() and not Path(first.directory).exists()
    assert foreign.is_dir()


def test_an_interrupted_installation_is_repeated(connection: Connection) -> None:
    helper = prepare_helper(connection)
    environment = Path(helper.python).parent.parent
    (environment / ".complete").unlink()
    (environment / "half").touch()
    prepare_helper(connection)
    assert (environment / ".complete").exists() and not (environment / "half").exists()


def test_the_working_copy_holds_what_builds_need(connection: Connection, project: Path) -> None:
    remote = RemoteProject(connection, str(project))
    assert not remote.exists()
    remote.sync()
    assert remote.exists() and _names(remote.project) == {
        "code.cpp",
        "link.cpp",
        "input/data.bin",
        ".discopop/FileMapping.txt",
        ".discopop/line_mapping.json",
        ".discopop/patch_generator/1/1.patch",
        ".discopop/project/configs/par_settings.json",
        ".discopop/project/configs/cfg/execute.sh",
        ".discopop/project/copy_exclude.json",
    }
    dot = Path(remote.project, ".discopop")
    assert (dot / "FileMapping.txt").read_text() == "1\t" + remote.project + "/code.cpp\n"
    assert (dot / "project" / "configs" / "par_settings.json").read_text() == "of the cluster"
    assert (dot / "profiler").is_dir()
    # builds recognize an unchanged file by its time
    for name in ("code.cpp", ".discopop/FileMapping.txt"):
        assert Path(remote.project, name).stat().st_mtime_ns == (project / name).stat().st_mtime_ns


def test_changes_are_transferred_and_builds_stay(connection: Connection, project: Path) -> None:
    remote = RemoteProject(connection, str(project))
    remote.sync()
    build = Path(remote.project, ".discopop", "project", "builds", "cfg_par.json")
    build.parent.mkdir()
    build.write_text("of the cluster")
    (project / "input" / "data.bin").unlink()
    (project / "new.cpp").touch()
    remote.sync()
    names = _names(remote.project)
    assert "new.cpp" in names and "input/data.bin" not in names and build.read_text() == "of the cluster"


def test_the_extent_names_what_is_large_and_what_may_not_work(connection: Connection, project: Path) -> None:
    extent = RemoteProject(connection, str(project)).extent()
    assert extent.files == 3 and extent.largest[0] == ("input", 1000)
    assert extent.local_paths == ["cfg/execute.sh"]


@pytest.mark.parametrize(
    "cleanup, left",
    [(KEEP, {"owner.json", "project", "project_discopop_builds"}), (KEEP_PROJECT, {"owner.json", "project"})],
)
def test_the_clean_up_deletes_what_is_not_kept(
    connection: Connection, project: Path, cleanup: str, left: set[str]
) -> None:
    remote = RemoteProject(connection, str(project))
    assert not remote.clean(cleanup)
    remote.sync()
    Path(remote.project + "_discopop_builds").mkdir()
    assert remote.clean(cleanup)
    assert set(os.listdir(remote.root)) == left
    assert remote.clean(DELETE_ALL) and not Path(remote.root).exists()


def test_an_interrupted_clean_up_can_be_repeated(connection: Connection, project: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root can delete everything")
    remote = RemoteProject(connection, str(project))
    remote.sync()
    locked = Path(remote.project, "input")
    locked.chmod(0o500)
    try:
        with pytest.raises(ClusterError, match="clean-up"):
            remote.clean(DELETE_ALL)
        # a new working copy is not affected
        remote.sync()
    finally:
        (locked,) = Path(remote.root).parent.glob("*.deleted-*/project/input")
        locked.chmod(0o700)
    assert remote.clean(DELETE_ALL) and not list(Path(remote.root).parent.glob(Path(remote.root).name + "*"))


def test_a_file_deleted_during_the_transfer(
    connection: Connection, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = RemoteProject(connection, str(project))
    transfer = connection.rsync

    def deleting(arguments: Sequence[str]) -> "subprocess.CompletedProcess[str]":
        if not (project / "code.cpp").exists():
            return transfer(arguments)
        (project / "code.cpp").unlink()
        return subprocess.CompletedProcess([], 23, "", "symlink has no referent")

    monkeypatch.setattr(connection, "rsync", deleting)
    remote.sync()
    assert "code.cpp" not in _names(remote.project)
    monkeypatch.setattr(connection, "rsync", lambda _: subprocess.CompletedProcess([], 23, "", "disk full"))
    with pytest.raises(ClusterError, match="disk full"):
        remote.sync()


def test_links_on_the_cluster_are_refused(connection: Connection, project: Path, tmp_path: Path) -> None:
    remote = RemoteProject(connection, str(project))
    remote.sync()
    (tmp_path / "foreign").mkdir()
    (tmp_path / "foreign" / "thesis.txt").touch()
    remote.clean(KEEP_PROJECT)
    Path(remote.project).rename(tmp_path / "moved")
    Path(remote.project).symlink_to(tmp_path / "foreign")
    for action in (remote.sync, lambda: remote.clean(DELETE_ALL)):
        with pytest.raises(ClusterError, match="is a link"):
            action()
    assert (tmp_path / "foreign" / "thesis.txt").exists()


def test_data_of_inner_projects_and_cycles_are_left_out(connection: Connection, project: Path) -> None:
    (project / "input" / ".discopop" / "profiler").mkdir(parents=True)
    (project / "input" / ".discopop" / "profiler" / "data.txt").touch()
    (project / "input" / "up").symlink_to("..")
    (project / "input" / "self").symlink_to(".")
    remote = RemoteProject(connection, str(project))
    remote.sync()
    assert {name for name in _names(remote.project) if name.startswith("input")} == {"input/data.bin"}


def test_a_directory_with_a_space(tmp_path: Path, fake_ssh: Path) -> None:
    connection = Connection(Cluster("lab", "me@login", str(tmp_path / "my base"), python="cluster_python"))
    connection.login()
    prepare_helper(connection)
    prepare_helper(connection)
    assert (fake_ssh / "log").read_text().count("venv") == 1


def test_a_directory_of_somebody_else_is_not_touched(connection: Connection, project: Path) -> None:
    remote = RemoteProject(connection, str(project))
    Path(remote.root).mkdir(parents=True)
    Path(remote.root, "precious").touch()
    for action in (remote.sync, lambda: remote.clean(DELETE_ALL)):
        with pytest.raises(ClusterError, match="not created by DiscoPoP"):
            action()
    assert os.listdir(remote.root) == ["precious"]


def test_equally_named_projects_have_directories_of_their_own(
    connection: Connection, project: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other" / project.name / ".discopop"
    other.mkdir(parents=True)
    (other / "FileMapping.txt").touch()
    roots = {RemoteProject(connection, str(path)).root for path in (project, other.parent)}
    assert len(roots) == 2 and not any(" " in Path(root).name for root in roots)
    with pytest.raises(ClusterError, match="no project"):
        RemoteProject(connection, str(tmp_path))


def test_the_first_transfer_is_asked_about(
    connection: Connection, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def command(*arguments: str) -> int:
        monkeypatch.setattr(sys, "argv", ["discopop_cluster", *arguments, "lab", "--project", str(project)])
        with pytest.raises(SystemExit) as ended:
            main()
        return int(ended.value.code or 0)

    remote = RemoteProject(connection, str(project))
    monkeypatch.setattr("builtins.input", lambda _question: "")
    assert command("sync") == 1 and not remote.exists()
    assert "Largest: input (1 KB)" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _question: "y")
    assert command("sync") == 0 and remote.exists()
    monkeypatch.setattr("builtins.input", lambda _question: pytest.fail("asked again"))
    assert command("sync") == 0
    assert command("clean") == 0 and not remote.exists()
