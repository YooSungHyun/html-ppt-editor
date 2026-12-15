#!/bin/sh
# The room stays up and passes its one way out (127.0.0.1:3128) to the editor's proxy, which lets Anthropic's hosts through.
exec socat TCP-LISTEN:3128,bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:/run/hpe/out.sock
