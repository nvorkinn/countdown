# Running the render pool and providers with Docker

Two compose projects: `docker-compose.renderer.yml` (project
`renderer`) runs the render pool (`worker-1`, `worker-2`, `ticker`) and `docker-compose.providers.yml` (project
`providers`) one service per provider. Containers are named `<project>-<service>-1`, for example `renderer-ticker-1` and
`providers-tfl-1`. Both run on the same host as countdown-server and its Redis, with host networking, so Redis is at `127.0.0.1:6379` and
metrics go to the host's Fluent Bit at `127.0.0.1:4318` (without one the workers log a warning each minute). How
rendering works: [How rendering works](../../docs/stateless-renderers.md).

## The images

Every release builds `ghcr.io/nvorkinn/countdown-renderer` (the pool) and `ghcr.io/nvorkinn/countdown-providers` from
that release's wheels, tagged `<tag>` and `latest`. The renderer image's entrypoint is `countdown-render-worker`; the
ticker overrides it with `countdown-render-ticker`. It keeps nothing: no identity, no volume. To build one locally,
from the repository root:

```sh
./dev/build_dist.sh   # the wheels and each image's requirements, in dist/
docker build -f renderer/Dockerfile -t countdown-renderer:dev .   # or providers/Dockerfile
```

## Adding a screen

Nothing to deploy. Pair the screen on the broker's config page: the broker lists it in `v1:render:screens`, and the pool
draws it from the next minute on (at once after a config save).

## Deploying

`.github/workflows/deploy.yml` runs `deploy.sh <tag>` on the runner against one environment's Docker daemon over
ssh (`DOCKER_HOST`), so the host needs only Docker. The script pins the images to the release, brings each project up in
turn with `--wait` (first taking down the old `countdown-renderers` project, which was both in one file), and removes
leftover `renderer-<slug>` containers (label `countdown.managed=1`) and their `-data` and `-key` volumes. It then removes
older tags of the two images, keeping the running one and the newest other (to roll back to), and prunes dangling
layers, so the host's disk doesn't fill with every release's images. It checks out the tag it deploys, so the compose
files are that release's.

There are two environments, each its own host with its own countdown-server and Redis:

- **dev**: `release.yml` calls the deploy after it has built and published a release, with no approval. The release
  stays a pre-release.
- **prod**: only `promote.yml` (Actions > Promote > Run workflow, input `tag`) deploys there. It needs a tag that is
  on `main` and deployed to dev, waits for a reviewer of the `approve-prod` environment, runs the same deploy,
  and then marks the release as the latest.

Services only dev runs are in the compose profile `dev` (today the bikes stub, which writes made-up bikes):
`deploy.yml` passes the environment's name as `COUNTDOWN_ENVIRONMENT`, and `deploy.sh` turns the profile on only when
that is `dev`. Nothing to set up: production's deploy, and one run by hand without it, never starts them.

To roll back, promote an older tag. To redeploy a release to dev, re-run its deploy job from the Actions tab.

Set up once in the repo's settings (see also the [README](../../../README.md#one-time-github-setup)):

- dev runs on the home server, which is reachable over Tailscale only: its environment also has the variables
  `TAILSCALE_CLIENT_ID` and `TAILSCALE_AUDIENCE` (a federated identity: GitHub's OIDC token, no secret), and the deploy joins the tailnet (`tag:ci`) before it
  connects. Production has neither and connects directly.
- Environments `dev` and `prod` (restricted to `main` and `v*` tags), no reviewers on either, and
  `approve-prod` with the required reviewers.
- In each of `dev` and `prod`, secrets `DEPLOY_USER`, `DEPLOY_HOST`, `ORACLE_SSH_TOKEN` (the private key) and
  `DEPLOY_SSH_KNOWN_HOSTS`, the same as countdown-server's for that host. The user must be in the `docker` group.
- In OpenBao (KV v2 at `secret/`), the values `secrets-map.json` lists as `<path>#<key>`: `REDIS_PASSWORD` at
  `countdown/<env>/redis` (`dev` or `prod`), and `TFL_APP_KEY`, `OPENAI_API_KEY` and `BINABLE_API_KEY`, which both
  environments share. `REDIS_PASSWORD` is the one countdown-server uses for that environment, or the pool and providers
  can't log in. A missing path or key fails the deploy. The shared action `nvorkinn/.github/actions/openbao-secrets`
  logs in with the job's GitHub OIDC token as the role `countdown-<env>` (bound to this repository and the environment)
  and writes them into `redis.env`, `tfl.env`, `openai.env` and `binable.env`, which the compose files list as
  `env_file`. To add one, add it to cloud-stack's `openbao/mapping.tsv` with this repository's roles as readers, run its
  `configure.sh`, write the value, and add it to `secrets-map.json`.
- Optionally in each, variables `COUNTDOWN_APP_HOST` and `COUNTDOWN_SITE_NAME`: the pairing screen's website and the
  host its QR code opens (`https://<COUNTDOWN_APP_HOST>/pair?code=...`). Unset, they are `app.countdown.run` and
  `countdown.run`. Only the render workers read them.
- Deploy countdown-server to an environment first: Redis is deployed there, and this stack connects to it on
  `127.0.0.1:6379`.

## Providers

One service per provider: `tfl`, `tfl-notices`, `entur`, `entur-situations`, `weather`, `met-office`,
`bank-holidays`, `floods`, `metalerts`, `mta`, `lametro`, `nws`, `bins`, `locations` and `background`, and on dev
only `bikes-stub`, made-up bike share for trying the touchscreen's Bikes tab (the compose profile `dev`; it goes when
the real `bikes` provider ships). The pool reads what they write, so a panel has nothing to draw until its provider has written.
Providers fetch as they start, so that takes seconds. See [the providers](../../providers/README.md) for what each
writes and how to check.

## Checking on the host

```sh
docker compose -p renderer ps
docker compose -p providers ps
docker logs -f renderer-worker-1-1  # warnings and errors only: no line per frame
docker exec redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli HGETALL v1:render:screens'
docker exec redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli HMGET v1:frame:<device id> etag rendered_at'
docker exec redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli LLEN v1:render:jobs'   # 0, between minutes
```
