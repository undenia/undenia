---
title: Verify a log
description: Verify an evidence bundle offline, without an account.
---

Anyone can verify an evidence bundle, without an account and without trusting us:

```bash
undenia verify evidence.undenia
```

Or online at verify.undenia.com: the file is checked in your browser and never uploaded.

The result is either `intact`, or the exact number of the first line that was modified, deleted or moved.
