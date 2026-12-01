# Tailscale setup for PeekLink

## 1. Install and connect Tailscale

Install [Tailscale for Linux](https://tailscale.com/download/linux) on the development machine and connect it to your tailnet. Install and connect Tailscale on the phone or other viewing device too.

## 2. Verify connectivity

```bash
tailscale status
```

## 3. Create the centralized publishing directory

```bash
mkdir -p ~/.local/share/artifact-preview/published
```

## 4. Configure Tailscale Serve

Run this once to serve only the centralized directory to your tailnet:

```bash
sudo tailscale serve --bg \
  --https=8443 \
  --set-path=/artifacts \
  "$HOME/.local/share/artifact-preview/published"
```

If Tailscale requests HTTPS authorization, follow its instructions. PeekLink does not run this privileged command for you.

## 5. Verify the configuration

```bash
tailscale serve status
```

Confirm the route is tailnet-only and uses port `8443`, path `/artifacts/`, and the directory above.

## 6. Test the connection

Create a simple HTML file in the published directory and open its HTTPS URL on another device connected to Tailscale. Use the hostname and port shown by `tailscale serve status`.

## 7. Initialize PeekLink

```bash
peeklink init
```

If you already have a compatible Tailscale Serve route, skip the infrastructure setup and run `peeklink init` directly.
