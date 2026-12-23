# syntax=docker/dockerfile:1
# n8n with OrderBol's workflows inside, for AWS. Build from the repo root:
#   docker build -f infra/n8n/Dockerfile -t orderbol-n8n .
FROM docker.n8n.io/n8nio/n8n:2.50.7
ADD --checksum=sha256:ca4a9dc14e06c3f84274eff3ffed0e5d4d3463141593e1159eb4a0904df6cd74 --chmod=444 \
  https://truststore.pki.rds.amazonaws.com/ap-south-1/ap-south-1-bundle.pem /etc/ssl/certs/rds-ca.pem
COPY --chown=node:node n8n/workflows /workflows
COPY --chmod=555 infra/n8n/start.sh /start.sh
ENTRYPOINT ["tini", "--", "/start.sh"]
