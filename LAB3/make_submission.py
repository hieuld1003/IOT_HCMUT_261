import re
import sys
from pathlib import Path

EXPR = re.compile(r"LAB_EXERCISE\s*(>=|==)\s*(\d+)")

RELEVANT = {
    1: ["src/main.cpp", "include/task_neopixel.h", "src/task_neopixel.cpp",
        "include/task_led_blinky.h", "src/task_led_blinky.cpp"],
    2: ["src/main.cpp", "include/task_neopixel.h", "src/task_neopixel.cpp",
        "include/task_led_blinky.h", "src/task_led_blinky.cpp"],
    3: ["src/main.cpp", "include/global.h", "src/task_neopixel.cpp",
        "src/task_led_blinky.cpp", "src/temp_humi_monitor.cpp"],
    4: ["src/temp_humi_monitor.cpp"],
    5: ["src/temp_humi_monitor.cpp"],
}


def holds(line, n):
    if line.startswith("#ifndef"):
        return False
    m = EXPR.search(line)
    op, val = m.group(1), int(m.group(2))
    return n >= val if op == ">=" else n == val


def resolve(text, n):
    out = []
    stack = []
    active = True
    for raw in text.split("\n"):
        s = raw.strip()
        if s.startswith("#if") and "LAB_EXERCISE" in s:
            c = holds(s, n)
            stack.append((active, c))
            active = active and c
        elif stack and s == "#else":
            parent, c = stack[-1]
            active = parent and not c
        elif stack and s == "#endif":
            active, _ = stack.pop()
        elif active:
            out.append(raw.rstrip())
    return out


def tidy(lines):
    kept = []
    for i, line in enumerate(lines):
        if line == "":
            if not kept or kept[-1] == "" or kept[-1].endswith("{"):
                continue
            nxt = next((l for l in lines[i + 1:] if l != ""), "")
            if nxt.lstrip().startswith("}"):
                continue
        kept.append(line)
    while kept and kept[-1] == "":
        kept.pop()
    return "\n".join(kept) + "\n"


def main():
    root = Path(".")
    files = sorted(list(root.glob("src/*.cpp")) + list(root.glob("include/*.h")))
    out_root = root / "submission"
    for n in range(1, 6):
        for f in files:
            dest = out_root / f"ex{n}" / f
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(tidy(resolve(f.read_text(), n)))
        parts = []
        for rel in RELEVANT[n]:
            body = (out_root / f"ex{n}" / rel).read_text()
            parts.append(f"===== {rel} =====\n{body}")
        (out_root / f"paste_ex{n}.txt").write_text("\n".join(parts))
        print(f"ex{n}: {len(RELEVANT[n])} file(s) -> submission/paste_ex{n}.txt")


main()
