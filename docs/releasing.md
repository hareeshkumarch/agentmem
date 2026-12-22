# Releasing to PyPI

agentmem ships as three packages from this repository. None of them has been uploaded yet.

| PyPI name | Import name | What it is | Folder |
|---|---|---|---|
| `agentmem-store` | `agentmem` | Python client, sync and async | `sdk/` |
| `agentmem-store-server` | `agentmem_server` | The API server and the `agentmem-server` command | `server/` |
| `agentmem-store-mcp` | `agentmem_mcp` | The MCP server and the `agentmem-mcp` command | `mcp/` |

The name `agentmem` on PyPI belongs to an unrelated project, which also installs an import package called `agentmem`. That is why the distributions carry the `-store` suffix, and why `agentmem-store` and that project cannot be installed in the same environment. The memory inspector is a Next.js app and is not packaged for PyPI.

## Before the first release

1. **Pick a license.** The repository has no license file, so a published package would be "all rights reserved" by default. Add a `LICENSE` file at the root and in `sdk/`, `server/` and `mcp/`, and add `license = "<SPDX id>"` and `license-files = ["LICENSE"]` under `[project]` in each `pyproject.toml`. MIT and Apache-2.0 are the common choices for libraries like this.
2. **Create a PyPI account** at pypi.org and turn on two-factor authentication. TestPyPI (test.pypi.org) is a separate account if you want a dry run.
3. **Check the names are still free**: `https://pypi.org/project/agentmem-store/`, `.../agentmem-store-server/` and `.../agentmem-store-mcp/` should show "Not Found".

## Publish with the release workflow (recommended)

`.github/workflows/release.yml` runs only when a tag starting with `v` is pushed. It checks that the tag matches the version in all three `pyproject.toml` files, builds the sdists and wheels, runs `twine check --strict`, and uploads with PyPI trusted publishing, so no token is stored in GitHub.

1. On PyPI, open **Your account > Publishing > Add a new pending publisher** and add one entry for each of the three names, all with owner `hareeshkumarch`, repository `agentmem`, workflow `release.yml` and environment `pypi`.
2. On GitHub, open **Settings > Environments**, create an environment called `pypi`, and add yourself as a required reviewer so every upload waits for your click.
3. Tag the commit on `main` and push the tag:

   ```bash
   git checkout main && git pull
   git tag v0.1.0
   git push origin v0.1.0
   ```

4. Approve the `publish` job in the Actions tab when it asks.

## Publish by hand

```bash
rm -rf dist
for package in agentmem-store agentmem-store-server agentmem-store-mcp; do
  uv build --package "$package" -o dist
done
uvx twine check --strict dist/*
uvx twine upload dist/*            # asks for a PyPI API token
```

Add `--repository testpypi` to the upload for a dry run on TestPyPI.

## After a release

- Check it installs: `uv venv /tmp/check && uv pip install -p /tmp/check agentmem-store` and `python -c "import agentmem; print(agentmem.__version__)"`.
- Replace the "not uploaded yet" notes in `README.md`, `docs/getting-started.md` and `docs/using-with-agents.md` with plain `pip install` lines.
- For the next release, raise `version` in all three `pyproject.toml` files together and tag the same number.

## How the packages were checked

The build, `twine check --strict`, and a clean-virtualenv install of all three wheels followed by a live run (migrate, create a project, serve, then SDK writes, a past-date search, a context block and an async search against that server) are repeated by `tests/test_packaging.py`.
