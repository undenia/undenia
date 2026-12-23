// SPDX-License-Identifier: Apache-2.0
// n8n external hook file used by the capture script: writes the arguments of
// `workflow.postExecute` (run data, workflow, execution id) to
// UNDENIA_CAPTURE_DIR, one JSON file per execution.
"use strict";
const fs = require("node:fs");
const path = require("node:path");

module.exports = {
  workflow: {
    postExecute: [
      async function (fullRunData, workflowData, executionId) {
        const dir = process.env.UNDENIA_CAPTURE_DIR;
        if (!dir) return;
        fs.mkdirSync(dir, { recursive: true });
        const file = path.join(dir, `execution-${executionId}.json`);
        fs.writeFileSync(file, JSON.stringify({ fullRunData, workflowData, executionId }, null, 1));
      },
    ],
  },
};
