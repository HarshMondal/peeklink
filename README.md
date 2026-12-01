# PeekLink

PeekLink publishes a self-contained HTML file as a temporary HTTPS preview on your Tailscale network.

```console
$ peeklink ./analysis.html
✓ Artifact published successfully

File: analysis.html
ID: 82fd91a4c3b2
Preview URL:
https://your-device.example.ts.net:8443/artifacts/82fd91a4c3b2/analysis.html
```

## Install and initialize

```bash
# Ubuntu/Debian, if pipx is not installed:
sudo apt install pipx
pipx ensurepath

pipx install .
peeklink init
```

If you already use `uv`, install without pipx:

```bash
uv tool install .
peeklink init
```

PeekLink requires a centralized publishing directory and an existing Tailscale Serve route. If this is your first setup, follow [TAILSCALE_SETUP.md](TAILSCALE_SETUP.md). Initialization checks and reuses a compatible route; it does not change Tailscale configuration.

## Commands

```text
peeklink <file.html> [--ttl 2h | --keep] [--name served.html] [--json | --url-only]
peeklink init [--port PORT] [--mount-path PATH] [--directory DIR]
peeklink list [--verbose] [--json]
peeklink url <id>
peeklink remove <id>
peeklink clean [--dry-run] [--all]
peeklink status
peeklink config show | set <key> <value>
peeklink cleanup install | enable | disable | status
```

Publishing the same canonical source path again updates its preview in place and keeps its ID and URL, including after the file contents change. `--name` chooses the served filename; republishing with a new name updates that preview. Previews expire after 24 hours by default. Install and enable the user systemd timer for automatic cleanup, or run `peeklink clean` manually. `peeklink clean --all` removes all managed previews.

## Coding agent use

Whenever generating an HTML artifact:

1. Generate a self-contained HTML file and save it in the project directory.
2. Run `peeklink <absolute-file-path> --json`.
3. Return the generated preview URL. Republish the same file after modifying it.
4. Report failures and do not publish unrelated or confidential files without authorization.

PeekLink supports `.html` and `.htm` files, including inline CSS and JavaScript. Separate local CSS, JavaScript, and image files are not copied. Previews are private to the tailnet only when Serve is configured without Funnel; HTML can execute JavaScript, so publish only trusted files. Access also depends on your Tailscale policies.

## Run tests

```bash
python3 -m unittest discover -s tests -v
```
