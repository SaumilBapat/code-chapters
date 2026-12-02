# Self-hosting

Follow the build and initialization commands in the root README. Use one instance per state directory. The default front door listens only on loopback port 8080; the native reader uses 4060 and the guest API uses 4063. Those internal ports are fixed in this initial launcher and must be free.

## State and restart

`--state /path/to/state` selects a private state directory. Initialize and serve with the same path. `--port 8087` selects a different front-door port.

- `releases/` contains immutable published source collections.
- `current` selects the active collection.
- `control.sqlite3` contains crawl jobs and leases.
- `engagement.sqlite3` contains guest comments and reactions.
- `live-books/` contains generated books and images.
- `work/`, `book-work/`, `receipts/` contain bounded work and publication records.

Back up the entire state directory with the service stopped, or use SQLite's online backup support and coordinate snapshots with the publication lock. Protect backups as private data. Source collections are public material; guest identifiers and worker credentials are not public. Keep API keys in the process environment or your secret manager.

Ctrl+C or SIGTERM stops the local workers and native child. Restart with the same command to resume durable jobs. The code does not install an operating-system service or configure your reverse proxy.

## Optional book generation

Set `MINIMAX_API_KEY` in your process environment, then start:

```sh
python3 tools/serve.py --write-books
```

Do not put a real key into a committed file or a browser build variable. Alternatively configure `CODE_CRAWL_LLM_PROXY_URL`, `LLM_PROXY_AUTH_TOKEN` and `CODE_CRAWL_MINIMAX_IMAGE_API_KEY` in the server environment. This is the existing authenticated text-proxy adapter; your proxy must implement the provider contract in `book/live_provider.py`.

The software license is free. AI requests, hosting and storage can cost money. Without `--write-books`, completed atlas crawls release their queue slots and do not promise an automatically generated book.

## External HTTPS

Put an HTTPS reverse proxy in front of `127.0.0.1:8080` and pass the exact public origin:

```sh
python3 tools/serve.py --origin https://repos.example.org
```

Preserve the public Host and Origin headers, forward cookies and Set-Cookie, cap request bodies at 4096 bytes, and apply appropriate connection/rate limits. Do not expose ports 4060 or 4063 publicly. Use a dedicated hostname rather than a URL subpath. Secure guest cookies require HTTPS on a real hostname.

For direct local TLS termination, pass `--tls-cert` and `--tls-key` along with the HTTPS `--origin`. The listener remains loopback-only, so a public deployment still needs a fronting network proxy.

For per-visitor limits behind your HTTPS proxy, configure that proxy to **overwrite** `X-Real-IP` with the actual connection address (for example, Nginx `proxy_set_header X-Real-IP $remote_addr;`). Never append or preserve a caller-provided value. Then add `--proxy-address-header X-Real-IP`. This is an explicit trust setting for your loopback proxy. Without it, proxied visitors share the loopback address bucket; client-supplied forwarding headers cannot choose a new bucket. Keep the internal guest API private.

## Resource and abuse limits

The crawl queue permits at most ten active crawls. Public request aliases are limited to 64 per job and 4096 total; terminal aliases expire after 24 hours. Accepted keys still replay at the bound. Guest limits use the transport address by default; arbitrary forwarding headers are discarded. Initial standalone work and minimum-free-disk limits are each 512 MiB. Acquisition has separate file, byte, time and memory bounds in `control/github.py`. The native reader and proxy also impose response/request bounds. Raise limits only after understanding disk and memory use.

Guest comments are public and display names are unverified. The API has per-browser rate limits, ownership checks and CSRF protection; an internet-facing operator still needs abuse monitoring and a way to remove inappropriate content. There is no built-in moderator dashboard in this release. A public crawl form can consume compute; choose exposure and proxy limits to match your capacity.

## Supported scope

The native build targets Linux x86_64/ARM64 and macOS ARM64. Windows native installation and multi-host orchestration are not provided here. A hosted deployment may have additional platform adapters which are intentionally not included in this portable launcher.
