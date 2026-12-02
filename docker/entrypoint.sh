#!/bin/sh
set -eu

# The image runs as the unprivileged tgsearch user (uid 10001). For bind-mounted
# data directories make sure the host directory is writable by that uid, e.g.:
#   sudo chown -R 10001:10001 ./data
exec "$@"
