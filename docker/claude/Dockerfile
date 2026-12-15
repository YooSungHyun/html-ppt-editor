# One person's room (html-ppt-editor --terminal): Claude Code exactly as Anthropic publishes it (their installer, their
# binary), and socat to reach the editor through the socket files it mounts. The container runs without a network.
FROM debian:bookworm-slim
ARG CLAUDE_VERSION=2.1.337
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl jq socat tzdata \
 && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /opt/claude && export HOME=/opt/claude \
 && curl -fsSL https://claude.ai/install.sh -o /tmp/install.sh && bash /tmp/install.sh "$CLAUDE_VERSION" \
 && rm /tmp/install.sh && ln -s "$(readlink -f /opt/claude/.local/bin/claude)" /usr/local/bin/claude \
 && chmod -R a+rX /opt/claude && claude --version
RUN useradd --uid 1000 --create-home --shell /bin/bash person
COPY room.sh hook.sh session.sh /opt/room/
RUN chmod 755 /opt/room/*.sh
# a new image gets its updates by being built again; the update hosts are not reachable from the room anyway
ENV DISABLE_UPDATES=1 LANG=C.UTF-8 TZ=Asia/Seoul HOME=/home/person HTTPS_PROXY=http://127.0.0.1:3128 HTTP_PROXY=http://127.0.0.1:3128
USER person
WORKDIR /home/person
ENTRYPOINT ["/opt/room/room.sh"]
