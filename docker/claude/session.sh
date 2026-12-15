#!/bin/bash
# Claude Code on one document: session.sh <claude's options…>. Goes on with this document's last conversation, if any.
work="$HOME/docs/$HPE_DOC"
mkdir -p "$work" && cd "$work" || exit 1
echo $$ > "/tmp/$HPE_DOC.pid"
# The folder above these is ours and holds nothing but empty folders: say it is trusted, or Claude Code asks about each
# new document's folder (with "No, exit" chosen).
set_up="$HOME/.claude.json"
[ -s "$set_up" ] || echo '{}' > "$set_up"
if ! jq -e --arg at "$HOME/docs" '.projects[$at].hasTrustDialogAccepted' "$set_up" > /dev/null; then
  jq --arg at "$HOME/docs" '.projects[$at].hasTrustDialogAccepted = true' "$set_up" > "$set_up.new" && mv "$set_up.new" "$set_up"
fi
records="$HOME/.claude/projects/$(printf %s "$work" | tr -c 'A-Za-z0-9' -)"
more=()
if compgen -G "$records/*.jsonl" > /dev/null; then more=(--continue); fi
exec claude "${more[@]}" "$@"
