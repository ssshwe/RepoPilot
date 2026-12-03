"""Record a read-only workspace and Qdrant inventory before and after Task 12."""
import argparse
import asyncio
import hashlib
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"services/api"), str(ROOT)]
from app.core.config import get_settings
from app.retrieval.vector_store import create_qdrant_client
from evaluation.stage4.state import full_snapshot, read_json, safe_configuration, write_new

OUTPUT = Path(__file__).parent


async def run(after):
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")[:-1]
    if not after:
        protected = set(tracked)
        for directory in (ROOT, ROOT/"services/api", ROOT/"apps/web", ROOT/"infra"):
            protected.update(p.relative_to(ROOT).as_posix() for p in directory.glob(".env*") if p.is_file())
        write_new(OUTPUT/"workspace-before.json", {
            name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in sorted(protected)
        })
        write_new(OUTPUT/"configuration.json", safe_configuration(get_settings()))
    else:
        protected = read_json(OUTPUT/"workspace-before.json")
        changed = [name for name, sha in protected.items()
                   if hashlib.sha256((ROOT/name).read_bytes()).hexdigest() != sha]
        assert set(changed) == {"README.md", "evaluation/README.md"}, changed
        assert read_json(OUTPUT/"configuration.json") == safe_configuration(get_settings())

    client = create_qdrant_client(get_settings())
    try:
        indexed = await full_snapshot(client)
    finally:
        await client.close()
    if after:
        assert indexed == read_json(OUTPUT/"qdrant-before.json")
        write_new(OUTPUT/"protection-result.json", {
            "protected_files": len(protected), "changed_existing_files": sorted(changed),
            "verified_unchanged_files": len(protected) - len(changed),
            "qdrant_equal": True, "collections": sorted(indexed),
        })
    else:
        write_new(OUTPUT/"qdrant-before.json", indexed)
    print(f"Verified {len(protected)} protected paths and {len(indexed)} collections")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--after", action="store_true")
    asyncio.run(run(cli.parse_args().after))
