#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Fake enrolment service for test-enroll.ps1 (loopback, standard library).

Accepts one token and checks the shape of the request. The proof itself is
checked by the tests of sensor/core (tests/enroll.rs) and by the vectors.
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

CERT = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
FIELDS = {"token", "csr_pem", "signing_key", "sensor_id", "proof", "host", "os", "key_storage"}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        ok = (
            self.path == "/v1/enroll"
            and set(body) == FIELDS
            and body["token"] == "und_enr_accepted-by-ci"
            and body["os"] == "windows"
            and body["csr_pem"].startswith("-----BEGIN CERTIFICATE REQUEST-----")
        )
        answer = (
            {"sensor_id": body["sensor_id"], "certificate_pem": CERT, "ca_pem": CERT}
            if ok
            else {"title": "unauthenticated"}
        )
        data = json.dumps(answer).encode()
        self.send_response(201 if ok else 401)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
