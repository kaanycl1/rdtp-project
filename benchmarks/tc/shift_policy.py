"""Write copies of the course tc policies that start OFFSET seconds into the cycle.

Usage: python3 shift_policy.py SOURCE_TC_DIR OUTPUT_DIR OFFSET

The course policies repeat a 180 s cycle. Starting a run mid-cycle with a shifted
copy measures the same network conditions as waiting OFFSET seconds after starting
tc_policy.sh, without the wait. tc_policy.sh itself is copied unchanged.
"""
import shutil
import sys
from pathlib import Path

CYCLE = 180
REPEATS = 7


def phases(path):
    """Return ``(settings, seconds)`` per ``wait`` line. Settings carry over."""
    state, result = {}, []
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[0].startswith("#"):
            continue
        if parts[0] == "wait":
            result.append((dict(state), int(parts[1])))
        else:
            state[parts[0]] = parts[1]
    return result


def shifted(path, offset):
    cycle, total = [], 0
    for phase in phases(path):
        if total >= CYCLE:
            break
        cycle.append(phase)
        total += phase[1]
    if total != CYCLE:
        raise ValueError(f"{path}: first phases add up to {total} s, not {CYCLE} s")
    lines, end = [], 0
    for state, seconds in cycle * REPEATS:
        start, end = end, end + seconds
        if end <= offset:
            continue
        lines += [f"loss {state['loss']}", f"delay {state['delay']}",
                  f"rate {state['rate']}", f"wait {end - max(start, offset)}"]
    return "\n".join(lines) + "\n"


def main(source, output, offset):
    source, output, offset = Path(source), Path(output), int(offset)
    if not 0 <= offset < CYCLE:
        raise SystemExit(f"offset must be in [0, {CYCLE})")
    output.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "tc_policy.sh", output / "tc_policy.sh")
    for name in ("policy1", "policy2"):
        (output / name).write_text(shifted(source / name, offset))


if __name__ == "__main__":
    main(*sys.argv[1:])
