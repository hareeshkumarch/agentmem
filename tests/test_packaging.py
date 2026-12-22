from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import tomllib
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = {
    "agentmem-store": ("sdk", "agentmem"),
    "agentmem-store-server": ("server", "agentmem_server"),
    "agentmem-store-mcp": ("mcp", "agentmem_mcp"),
}
UV = shutil.which("uv")
needs_uv = pytest.mark.skipif(UV is None, reason="uv is not installed")


def _project(folder: str) -> dict[str, object]:
    with (ROOT / folder / "pyproject.toml").open("rb") as handle:
        data: dict[str, object] = tomllib.load(handle)["project"]
    return data


@pytest.mark.parametrize(("name", "where"), PACKAGES.items())
def test_each_package_has_the_metadata_pypi_needs(name, where):
    folder, module = where
    project = _project(folder)
    assert project["name"] == name
    assert project["description"]
    assert (ROOT / folder / str(project["readme"])).is_file()
    assert project["requires-python"] == ">=3.12"
    assert "Typing :: Typed" in project["classifiers"]  # type: ignore[operator]
    assert set(project["urls"]) >= {"Homepage", "Source", "Issues"}  # type: ignore[arg-type]
    assert (ROOT / folder / "src" / module / "py.typed").is_file()
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]


@pytest.mark.parametrize("folder", [folder for folder, _ in PACKAGES.values()])
def test_each_package_ships_the_same_license_as_the_repository(folder):
    root = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert root.startswith("MIT License")
    assert (ROOT / folder / "LICENSE").read_text(encoding="utf-8") == root


def test_every_package_shares_one_version():
    versions = {_project(folder)["version"] for folder, _ in PACKAGES.values()}
    assert len(versions) == 1


def test_the_mcp_package_depends_on_the_renamed_client():
    dependencies = _project("mcp")["dependencies"]
    assert any(str(item).startswith("agentmem-store>=") for item in dependencies)  # type: ignore[union-attr]
    assert not any(str(item).split(">=")[0] == "agentmem" for item in dependencies)  # type: ignore[union-attr]


def test_no_package_claims_the_name_taken_on_pypi():
    assert all(_project(folder)["name"] != "agentmem" for folder, _ in PACKAGES.values())


def test_readmes_use_absolute_links_only():
    for folder, _ in PACKAGES.values():
        text = (ROOT / folder / "README.md").read_text(encoding="utf-8")
        for piece in text.split("](")[1:]:
            target = piece.split(")", 1)[0]
            assert target.startswith("https://"), (folder, target)


def test_the_installed_versions_match_the_metadata():
    import agentmem
    import agentmem_server

    assert agentmem.__version__ == _project("sdk")["version"]
    assert agentmem_server.__version__ == _project("server")["version"]


def test_the_release_workflow_only_runs_on_tags():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    trigger = workflow.split("jobs:", 1)[0]
    assert "tags:" in trigger and "branches" not in trigger and "pull_request" not in trigger
    assert "id-token: write" in workflow
    assert "password" not in workflow.casefold() and "secrets." not in workflow


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if UV is None:
        pytest.skip("uv is not installed")
    out = tmp_path_factory.mktemp("dist")
    for name in PACKAGES:
        subprocess.run([UV, "build", "--package", name, "-o", str(out)], cwd=ROOT, check=True, capture_output=True)
    return out


def _wheel(built: Path, name: str) -> list[str]:
    [wheel] = built.glob(name.replace("-", "_") + "-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        return archive.namelist()


@needs_uv
def test_each_wheel_ships_its_module_and_type_marker(built: Path):
    for name, (_, module) in PACKAGES.items():
        files = _wheel(built, name)
        assert f"{module}/__init__.py" in files
        assert f"{module}/py.typed" in files
        assert not any(item.startswith(("tests/", "benchmark/", "examples/")) for item in files)
        assert any(item.endswith(".dist-info/licenses/LICENSE") for item in files)


@needs_uv
def test_the_server_wheel_ships_every_migration(built: Path):
    files = _wheel(built, "agentmem-store-server")
    shipped = sorted(Path(item).name for item in files if item.endswith(".sql"))
    on_disk = sorted(path.name for path in (ROOT / "server/src/agentmem_server/db/migrations").glob("*.sql"))
    assert shipped == on_disk and shipped


@needs_uv
def test_the_server_wheel_declares_its_command(built: Path):
    [wheel] = built.glob("agentmem_store_server-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        entry = next(name for name in archive.namelist() if name.endswith("entry_points.txt"))
        assert "agentmem-server = agentmem_server.cli:main" in archive.read(entry).decode()


@needs_uv
def test_each_sdist_holds_only_its_package(built: Path):
    import tarfile

    for name, (_, module) in PACKAGES.items():
        [sdist] = built.glob(name.replace("-", "_") + "-*.tar.gz")
        with tarfile.open(sdist) as archive:
            members = archive.getnames()
        assert any(member.endswith(f"src/{module}/__init__.py") for member in members)
        assert not any("/tests/" in member for member in members)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="module")
def installed(built: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    assert UV is not None
    venv = tmp_path_factory.mktemp("venv") / "env"
    subprocess.run([UV, "venv", "-q", "-p", sys.executable, str(venv)], check=True, capture_output=True)
    python = venv / "bin" / "python"
    wheels = [str(path) for path in built.glob("*.whl")]
    subprocess.run([UV, "pip", "install", "-q", "-p", str(python), *wheels], check=True, capture_output=True)
    return venv


@pytest.fixture
def served(installed: Path, admin_url: str) -> Iterator[tuple[str, str]]:
    import psycopg

    name = "agentmem_pkg_" + uuid.uuid4().hex[:10]
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    base, _, _ = admin_url.rpartition("/")
    env = {
        **{key: value for key, value in os.environ.items() if not key.startswith("AGENTMEM_")},
        "AGENTMEM_DATABASE_URL": f"{base}/{name}",
        "AGENTMEM_EMBEDDING_PROVIDER": "hashing",
        "AGENTMEM_RETRIEVAL_TOKEN_COUNTER": "utf8-bytes",
    }
    command = str(installed / "bin" / "agentmem-server")
    subprocess.run([command, "migrate"], env=env, check=True, capture_output=True, cwd=installed)
    created = subprocess.run(
        [command, "create-project", "packaged"], env=env, check=True, capture_output=True, text=True, cwd=installed
    )
    key = next(line.split()[-1] for line in created.stdout.splitlines() if line.startswith("api key:"))
    port = _free_port()
    server = subprocess.Popen(
        [command, "serve", "--port", str(port)],
        env=env,
        cwd=installed,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.3)
        else:
            pytest.fail("the packaged server did not start")
        yield url, key
    finally:
        server.terminate()
        server.wait(timeout=20)
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


SMOKE = """
import asyncio, sys
from datetime import UTC, datetime
import agentmem
from agentmem import AsyncMemory, Memory
import agentmem_mcp.server

url, key = sys.argv[1], sys.argv[2]
assert "site-packages" in agentmem.__file__
with Memory(url, api_key=key, user="asha") as mem:
    mem.remember_fact("Asha", "lives_in", entity="Pune", cardinality="one", valid_from=datetime(2026, 1, 1, tzinfo=UTC))
    mem.remember_fact("Asha", "lives_in", entity="Hyderabad", cardinality="one",
                      valid_from=datetime(2026, 12, 2, tzinfo=UTC))
    assert mem.search("where does Asha live")[0].fact.object.display == "Hyderabad"
    past = mem.search("where does Asha live", as_of=datetime(2026, 11, 1, tzinfo=UTC))
    assert past[0].fact.object.display == "Pune"
    with mem.run("packaged-run") as run:
        assert "Hyderabad" in run.context("Where does Asha live?", token_budget=300).text


async def main():
    async with AsyncMemory(url, api_key=key, user="asha") as mem:
        assert await mem.search("Hyderabad")


asyncio.run(main())
print("ok")
"""


@needs_uv
def test_the_built_packages_install_and_run_against_a_live_server(installed: Path, served: tuple[str, str], tmp_path):
    url, key = served
    script = tmp_path / "smoke.py"
    script.write_text(SMOKE, encoding="utf-8")
    done = subprocess.run(
        [str(installed / "bin" / "python"), "-I", str(script), url, key],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip() == "ok"
