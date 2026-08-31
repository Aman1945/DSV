"""requirements.txt aur asli imports ka mel check karta hai.

Kyun: `httpx` code mein use ho raha tha par requirements.txt mein nahi tha.
Local venv mein wo tests ki wajah se already tha, isliye pakda nahi gaya — aur
Render par deploy fail ho gaya. Ye test wahi galti dobara nahi hone deta.
"""
import ast, pathlib, sys, sysconfig

# import naam -> pip package naam (jahan alag hai)
MODULE_TO_PKG = {
    "fpdf": "fpdf2",
    "PIL": "pillow",
    "multipart": "python-multipart",
    "dotenv": "python-dotenv",
    "yaml": "pyyaml",
}

# Python 3.9 mein sys.stdlib_module_names nahi hai
STDLIB = set(getattr(sys, "stdlib_module_names", ())) | {
    "ast", "base64", "contextlib", "datetime", "hashlib", "io", "os",
    "pathlib", "socket", "sys", "sysconfig", "threading", "typing",
    "urllib", "uuid", "json", "time", "math", "re", "collections",
    "functools", "dataclasses", "enum", "logging", "secrets", "shutil",
    "subprocess", "tempfile", "textwrap", "traceback", "warnings",
    "__future__",
}
LOCAL = {p.stem for p in pathlib.Path(".").glob("*.py")}

req_text = pathlib.Path("requirements.txt").read_text()
req_pkgs = set()
for line in req_text.splitlines():
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    name = line.split("==")[0].split(">=")[0].split("[")[0].strip().lower()
    req_pkgs.add(name)

missing, seen = [], set()
for path in sorted(pathlib.Path(".").glob("*.py")):
    if path.stem.startswith("test_"):
        continue                       # test-only deps requirements mein nahi chahiye
    tree = ast.parse(path.read_text(), filename=str(path))
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods = [node.module.split(".")[0]]
        for m in mods:
            if m in STDLIB or m in LOCAL or m in seen:
                continue
            seen.add(m)
            pkg = MODULE_TO_PKG.get(m, m).lower()
            if pkg not in req_pkgs:
                missing.append(f"{path.name}: import {m}  ->  '{pkg}' requirements.txt mein nahi hai")

print("third-party imports mile:", ", ".join(sorted(seen)) or "(koi nahi)")
print("requirements.txt:", ", ".join(sorted(req_pkgs)))
print()
if missing:
    for m in missing:
        print("FAIL  " + m)
    print("\nRESULT: SOME FAILED")
    sys.exit(1)
print("PASS  har import requirements.txt mein hai")
print("\nRESULT: ALL PASS")
