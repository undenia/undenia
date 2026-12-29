# SPDX-License-Identifier: Apache-2.0
# The fake MCP server that Docker MCP Gateway starts in the end-to-end check.
FROM python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e
COPY server.py /server.py
ENTRYPOINT ["python", "-u", "/server.py"]
