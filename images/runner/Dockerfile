# Omnigent runner ("host") image: the upstream host image (Claude Code, Codex, pi, git, gh, Node 22,
# Python 3.12) plus opencode, a build toolchain and the house rules every agent follows.
# Runner pods get HOME as an emptyDir, so nothing here lives under HOME: opencode's config sits
# under XDG_CONFIG_HOME (/factory/config, not /opt: Omnigent can mount the chart's
# runner.opencode.config over it, and refuses mounts under /opt) and Claude Code's rules in
# its managed-memory path.
#
# Omnigent is Apache-2.0: its LICENSE and NOTICE are kept in the image under /licenses/omnigent.
ARG OMNIGENT_VERSION=v0.20.0
FROM ghcr.io/omnigent-ai/omnigent-host:${OMNIGENT_VERSION}

# node-gyp toolchain (Debian base) so agents can compile native modules.
RUN apt-get update \
    && apt-get install -y --no-install-recommends make g++ python3 \
    && rm -rf /var/lib/apt/lists/* \
    && make --version | head -1 && g++ --version | head -1

# Native-build smoke: npm ci + node-gyp + compile better-sqlite3 in a scratch dir.
# Fails the image build on a toolchain regression; leaves nothing behind.
COPY images/runner/smoke/ /tmp/smoke/
RUN sh /tmp/smoke/smoke.sh && rm -rf /tmp/smoke

# opencode at the version Omnigent's opencode harness supports (1.18.x).
RUN npm install -g "opencode-ai@~1.18.0" && npm cache clean --force && opencode --version

COPY images/runner/rootfs/ /
COPY LICENSE NOTICE /licenses/omnifleet/
COPY third_party/omnigent/ /licenses/omnigent/
# Commit identity of the agents. Override at build time (--build-arg) to match your organisation.
ARG GIT_AUTHOR_NAME="factory agent"
ARG GIT_AUTHOR_EMAIL="factory-agent@users.noreply.invalid"
ENV XDG_CONFIG_HOME=/factory/config \
    GIT_AUTHOR_NAME=${GIT_AUTHOR_NAME} GIT_AUTHOR_EMAIL=${GIT_AUTHOR_EMAIL} \
    GIT_COMMITTER_NAME=${GIT_AUTHOR_NAME} GIT_COMMITTER_EMAIL=${GIT_AUTHOR_EMAIL}
