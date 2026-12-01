"""Ad-hoc sign Mach-O files, then seal enclosing Apple bundles inside out."""
from pathlib import Path
import subprocess
import sys


def sign_package(root: Path):
    # Thin 32/64-bit and universal Mach-O headers, in both byte orders.
    magic = {bytes.fromhex(value) for value in (
        "feedface", "cefaedfe", "feedfacf", "cffaedfe",
        "cafebabe", "bebafeca", "cafebabf", "bfbafeca",
    )}
    bundles = []
    count = 0
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        if path.is_dir():
            if path.suffix in {".framework", ".app", ".xpc", ".appex"}:
                bundles.append(path)
            continue
        with path.open("rb") as stream:
            header = stream.read(4)
        if header not in magic:
            continue
        # Java class files share the universal binary magic.
        if header == bytes.fromhex("cafebabe") and "Mach-O" not in subprocess.check_output(
            ["file", "-b", path], text=True
        ):
            continue
        subprocess.run(["codesign", "--force", "--sign", "-", path], check=True)
        count += 1

    for bundle in sorted(bundles, key=lambda path: len(path.parts), reverse=True):
        subprocess.run(["codesign", "--force", "--sign", "-", bundle], check=True)
        subprocess.run(["codesign", "--verify", "--strict", "--deep", "--verbose=2", bundle], check=True)
    for path in (root / "python/bin/python3", root / "maafw/libMaaFramework.dylib"):
        subprocess.run(["codesign", "--verify", "--strict", "--verbose=2", path.resolve(strict=True)], check=True)
    print(f"Ad-hoc signed {count} Mach-O files and verified {len(bundles)} bundles, Python and MaaFramework.")


if __name__ == "__main__":
    sign_package(Path(sys.argv[1]))
