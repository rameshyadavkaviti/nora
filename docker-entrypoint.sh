#!/bin/sh
set -eu

# Railway mounts volumes as root. Make the mount directory writable, then
# run the application as the unprivileged NORA user.
chown nora:nora /data
exec gosu nora "$@"
