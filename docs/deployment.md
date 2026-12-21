# Deployment guide

## Requirements

Use a Linux Docker engine and Docker Compose v2, or Portainer managing that engine. Build on the target architecture; the template does not force one. The image includes Python, FFmpeg and locked dependencies. No Node runtime, registry account or frontend build is required on the deployment host.

Real operation requires reachable existing Lidarr and Tidarr, a valid Tidal session in Tidarr, a Lidarr API key, and shared staging. Do not create duplicate download services. The coordinator does not mount your music library or Docker socket.

Examples use `/srv/music-upgrader/state`, `/srv/music-upgrader/secrets`, `/srv/media/staging` and `/srv/tidarr/processing`. Replace these in a protected manifest outside Git. Application configuration uses flags and protected files, not `.env`.

## Build a pinned image

Clone on the Docker host and build a reviewed, clean commit:

```bash
git clone https://github.com/sgorman71/music-upgrader-public.git
cd music-upgrader-public
git status --short
revision=$(git rev-parse HEAD)
image_tag="music-upgrader:$(git rev-parse --short=12 HEAD)"
docker build --tag "$image_tag" .
docker image inspect "$image_tag" --format '{{.Id}}'
```

Record the full revision and image ID privately. CI checks source but does not publish images. The Dockerfile pins its base image, package snapshot, FFmpeg and dependencies. Investigate build failures rather than substituting floating pins.

The image defaults to non-root `10001:10001`. Preserve existing numeric ownership using `--build-arg APP_UID=YOUR_UID --build-arg APP_GID=YOUR_GID` and the same `user` in the manifest. Do not recursively change an existing shared staging tree to match the example. Choose an identity and host ACLs compatible with Tidarr and Lidarr.

## Prepare state and credentials

For a new installation, create protected directories on the Docker host:

```bash
sudo install -d -m 700 -o 10001 -g 10001 /srv/music-upgrader/state
sudo install -d -m 700 /srv/music-upgrader/secrets
```

Prepare staging and optional processing directories through your existing services' administration. The coordinator needs readable/writable staging for scoped cleanup, and writable state. Lidarr must see the same staged content. Source and the container root filesystem remain read-only.

From a trusted machine with the locked Python dependencies installed as described in the README, provision credentials interactively:

```bash
.venv/bin/python scripts/provision-local-secrets.py /protected/path/music-upgrader-secrets
```

The helper prompts for the admin password and creates `admin-password-hash`, `cli-token` and `session-secret` without printing secrets. It refuses to overwrite files. Securely transfer them to the host secrets directory. Create `lidarr-api-key` using the interactive [Configuration example](configuration.md#enable-metadata-in-local-development), changing the destination. Add a protected Tidarr API-key file if that service requires one.

On the Docker host, assign each secret file to the container UID/GID and mode `0400` or `0600`. The application rejects group/world-accessible secret files. The containing host directory can remain root-only because Docker mounts individual files. Never commit secrets or runtime state. Preserve existing secrets when transitioning an installation.

## Configure the manifest

Copy [the Compose/Portainer template](local-deployment.portainer.yaml) outside the checkout. Replace:

- `REPLACE_WITH_COMMIT_TAG` with the image's 12-character commit suffix.
- Example host paths, bind address and service origins. `lidarr.example` and `tidarr.example` are placeholders. Container `localhost` means the coordinator itself.
- Runtime `user` when preserving existing ownership.
- Catalog country if US is unsuitable.

The template maps shared host staging to coordinator `/staging`. Add `--lidarr-staging` and its value to `command` if Lidarr sees that directory somewhere other than default `/data/staging`. Tidarr output must map to those same files. Verify all three mappings before downloads. Remove both the processing mount and `--tidarr-processing-root` when optional temporary-storage accounting is unavailable. Authenticated Tidarr also needs an individual read-only key mount and `--tidarr-api-key-file /run/secrets/tidarr-api-key`.

Keep loopback binding unless you have a reviewed private access arrangement. Use an SSH tunnel or trusted private connection for remote administration; HTTP does not encrypt credentials. Do not expose the service directly to the Internet. Container networking must reach Lidarr and Tidarr.

The example disables automatic restart and image updates. Start explicitly after host reboots, or choose a deliberate restart policy. No library or Docker socket mount is needed.

## Start and verify

```bash
docker compose -f /protected/path/compose.yaml config --quiet
docker compose -f /protected/path/compose.yaml up -d --pull never coordinator
docker compose -f /protected/path/compose.yaml ps
```

For Portainer, select the correct Docker endpoint, paste the complete reviewed manifest, and deploy without pulling: the image must exist on that endpoint. Do not update a shared Tidarr stack for coordinator releases.

Open `http://127.0.0.1:8787/login` on the host or forwarded address. Sign in and inspect Library, Candidates, Status, Plans, History and Settings. Health checks establish only that login responds; separately verify image identity and mounts. Discovery and Lidarr synchronization start automatically under saved limits. Downloads/imports require explicit actions. Do not perform real downloads, imports, history deletion or catalog probes as deployment tests. Check integrity/schema using [Operations](operations.md#backup-and-migration).

## Existing installation transition

Back up stopped state and save the previous image/manifest first. Preserve UID/GID, paths, secrets, source origins and Lidarr staging mapping. Build with the existing ownership arguments and retain that user in the private manifest. Schema 13 is unchanged by the repository transition; no data conversion is needed solely for it.

Finish or reconcile external work before updating only the coordinator. Preserve settings.json, password override, database sidecars and candidate artifacts. Never run two coordinators against one database. Keep the old image and matching state for rollback. See [Operations](operations.md).

## Optional Portainer helpers

`scripts/nas-build.py` builds committed source remotely. `scripts/build-tidarr-hires.py` builds the optional pinned Tidarr patch. Run `--help`: builds require explicit `--portainer-url` (origin without `/api`), `--endpoint-id`, `--endpoint-name`, and either `--api-key-file` or `--keychain-service`. Keep actual invocations private. `--prepare-only` needs no Portainer connection.

Coordinator stack updates require both `--stack-file` and `--stack-id`. The complete-manifest update sends an empty Portainer environment list; use the UI if your stack depends on saved environment entries. Neither helper is needed for standard Docker deployment.
