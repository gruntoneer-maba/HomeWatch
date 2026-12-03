# Security policy

## Reporting a vulnerability

Please don't open a public issue for a security problem. Report it privately instead, through GitHub's **Report a vulnerability** button on this repository's **Security** tab.

Include what you found, how to reproduce it, and which version or commit you tested. HomeWatch is a personal project maintained in spare time, so replies can take a while, but every report is read.

## Supported versions

Only the latest code on the `main` branch gets security fixes.

## Running HomeWatch safely

HomeWatch handles live camera feeds and face data, so treat it as sensitive:

- Don't expose it directly to the internet. Reach it from outside your home through a VPN (for example WireGuard or Tailscale) rather than by forwarding a port on your router.
- Set a long, unique password, and change any default passwords on your cameras.
- Keep the host, Docker and HomeWatch itself updated.
- Keep your cameras on a separate network or VLAN if your router supports it.

HomeWatch is provided "as is", without warranty of any kind. See [LICENSE](LICENSE).
