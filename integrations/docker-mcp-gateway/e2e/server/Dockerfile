# SPDX-License-Identifier: Apache-2.0
# The fake MCP server that Docker MCP Gateway starts in the end-to-end check.
FROM python:3.15-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b
COPY server.py /server.py
ENTRYPOINT ["python", "-u", "/server.py"]
