"""Read-only path and PID checks, also sent as Python source to remote hosts."""

import errno
import json
import os


def probe(kind, value):
    try:
        if kind == "path":
            os.lstat(value)
        else:
            os.kill(value, 0)
    except OSError as exc:
        missing = errno.ENOENT if kind == "path" else errno.ESRCH
        if exc.errno == missing:
            return "absent", None
        return "unknown", errno.errorcode.get(exc.errno, "OS error")
    except UnicodeError:
        return "unknown", "path cannot be encoded"
    return "present", None


def reply(request_id, host, rows):
    results = [[index, *probe(kind, value)] for index, kind, value in rows]
    print(json.dumps([request_id, host, results], separators=(",", ":")))
