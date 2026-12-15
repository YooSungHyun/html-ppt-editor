#!/bin/sh
# A hook of Claude Code: its JSON goes to the editor, and what the editor answers is the hook's output.
exec socat -t 20 - "UNIX-CONNECT:/run/hpe/$HPE_DOC.hook"
