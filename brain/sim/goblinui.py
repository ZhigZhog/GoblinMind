from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[2]
UI = "addons/GoblinUI/"


def load_goblinui(lua, ref=None):
    def source(path):
        if ref:
            return subprocess.check_output(
                ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
            )
        return (ROOT / path).read_text(encoding="utf-8")

    for name in re.findall(r'<Script file="([^"]+)"', source(UI + "embeds.xml")):
        path = UI + name.replace("\\", "/")
        lua.execute(source(path), name=f"@{path}")
