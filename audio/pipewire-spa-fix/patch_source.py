"""Fix SPA Props notification before the first negotiated audio format."""
from pathlib import Path
import hashlib
import sys


def patch(path):
    path = Path(path)
    raw = path.read_text()
    start = raw.index('static void set_volume(struct impl *this)\n{')
    end = raw.index('\nstatic char *format_position', start)
    body = raw[start:end]
    tail = '\tthis->info.change_mask |= SPA_NODE_CHANGE_MASK_PARAMS;\n\tthis->params[IDX_Props].user++;\n'
    guard = '\tif (this->mix.set_volume == NULL)\n\t\treturn;\n'
    assert body.count(tail) == body.count(guard) == 1
    changed = body.replace(tail, '').replace(guard,
        '\t/* Props change even before channelmix has a negotiated format.\n'
        '\t * Notify readers now; only the DSP operation needs a mixer. */\n'
        + tail + '\n' + guard)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text(raw[:start] + changed + raw[end:])
    return dict(before=before, after=hashlib.sha256(path.read_bytes()).hexdigest())


if __name__ == '__main__':
    import json
    print(json.dumps(patch(sys.argv[1])))
