#!/usr/bin/env python3
"""Merge TSRO's variables into an existing kolla-ansible globals.yml.

    python3 merge_globals.py /etc/kolla/globals.yml \
        --registry 192.168.2.180:5000 --namespace trilio --tag 1.0.25

Idempotent: re-running it updates the managed block in place rather than
duplicating it, so it is safe to re-run after changing a flag (tag, registry,
enable_tsro) without hand-editing the live file.

Deliberately NOT a YAML round-trip (no ruamel.yaml / PyYAML dump): this file
is the operator's own globals.yml, already full of their own comments,
ordering, and quoting choices, built up over who knows how many edits. A
YAML library's load-then-dump cycle normalizes all of that -- different
quote style, reordered keys, possibly reflowed comments -- producing a
diff that touches every line instead of just the lines that changed. A
delimited marker block, found and replaced as plain text, changes only
what this script owns and leaves the other several hundred lines of a
real deployment's globals.yml untouched. This is the same approach widely
used for "ansible managed block" style config merges for exactly this
reason.
"""
import argparse
import re
import sys
from datetime import datetime, timezone

MARKER_BEGIN = "# BEGIN TSRO MANAGED BLOCK (scripts/merge_globals.py)"
MARKER_END = "# END TSRO MANAGED BLOCK"


def render_block(args):
    lines = [
        MARKER_BEGIN,
        f"# Generated {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} -- re-run"
        " merge_globals.py to update, do not hand-edit between the markers.",
        f'enable_tsro: "{"yes" if args.enable else "no"}"',
        f'tsro_docker_registry: "{args.registry}"',
        f'tsro_docker_namespace: "{args.namespace}"',
        f'tsro_tag: "{args.tag}"',
    ]
    if args.registry_insecure:
        lines.append('tsro_docker_registry_insecure: "yes"')
    if args.extra:
        lines.append("")
        lines.append("# --extra-vars passed to this run:")
        for kv in args.extra:
            if "=" not in kv:
                sys.exit(f"--extra value '{kv}' is not key=value")
            key, value = kv.split("=", 1)
            lines.append(f'{key}: "{value}"')
    lines.append(MARKER_END)
    return "\n".join(lines) + "\n"


def merge(existing_text, block):
    pattern = re.compile(
        re.escape(MARKER_BEGIN) + r".*?" + re.escape(MARKER_END) + r"\n?",
        re.DOTALL,
    )
    if pattern.search(existing_text):
        return pattern.sub(block, existing_text)
    sep = "" if existing_text.endswith("\n") or not existing_text else "\n"
    return f"{existing_text}{sep}\n{block}"


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("globals_file",
                   help="Path to the target globals.yml (e.g. /etc/kolla/globals.yml)")
    p.add_argument("--registry", required=True,
                   help="Docker registry host:port TSRO images were pushed to")
    p.add_argument("--namespace", default="trilio", help="Image namespace (default: trilio)")
    p.add_argument("--tag", required=True, help="TSRO image tag")
    p.add_argument("--enable", dest="enable", action="store_true", default=True,
                   help="Set enable_tsro: yes (default)")
    p.add_argument("--disable", dest="enable", action="store_false",
                   help="Set enable_tsro: no, without removing the rest of the block")
    p.add_argument("--registry-insecure", action="store_true",
                   help="Registry is plain HTTP or self-signed TLS")
    p.add_argument("--extra", action="append", default=[], metavar="KEY=VALUE",
                   help="Additional raw key: \"value\" line to include in the "
                        "managed block. Repeatable.")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the resulting file to stdout instead of writing it")
    args = p.parse_args()

    try:
        with open(args.globals_file) as f:
            existing = f.read()
    except FileNotFoundError:
        sys.exit(f"{args.globals_file} does not exist -- this merges into an "
                 "existing kolla-ansible globals.yml, it does not create one")

    block = render_block(args)
    merged = merge(existing, block)

    if args.dry_run:
        sys.stdout.write(merged)
        return

    backup = f"{args.globals_file}.pre-tsro-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    with open(backup, "w") as f:
        f.write(existing)
    with open(args.globals_file, "w") as f:
        f.write(merged)
    print(f"Merged. Previous file backed up to {backup}")
    print("Review the diff before the next kolla-ansible deploy/reconfigure:")
    print(f"  diff -u {backup} {args.globals_file}")


if __name__ == "__main__":
    main()
