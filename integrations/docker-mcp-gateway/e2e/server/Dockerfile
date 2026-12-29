# SPDX-License-Identifier: Apache-2.0
# The fake MCP server that Docker MCP Gateway starts in the end-to-end check.
FROM python:3.13-alpine
COPY server.py /server.py
ENTRYPOINT ["python", "-u", "/server.py"]
