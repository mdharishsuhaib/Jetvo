#!/bin/sh
# Run inside the HAProxy container: which internal services can it reach? Only Jetvo should answer.
for t in "$@"; do
  h=${t%:*}; p=${t##*:}
  if timeout 3 nc -z "$h" "$p" 2>/dev/null; then echo "from proxy: $t REACHABLE"; else echo "from proxy: $t unreachable"; fi
done
