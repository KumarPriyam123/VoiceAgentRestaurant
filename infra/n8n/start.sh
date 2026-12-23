#!/bin/sh
# Import and publish the workflows of this image, then start n8n. Workflows have fixed
# ids, so doing it at every start updates them in place.
set -eu

n8n import:workflow --separate --input=/workflows
# The one that reports errors first: the others name it as their error workflow.
for id in orderbolErrorAlerts01 orderbolStatusNotify1 orderbolDailyDigest01 orderbolCallRetain001 \
  orderbolOpsAlerts01; do
  n8n publish:workflow --id="$id"
done
exec n8n start
