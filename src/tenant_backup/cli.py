"""Línea de comandos: tenant-backup --out CARPETA | --check."""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .collect import SECTIONS, Backup
from .graph import GraphClient


def main(argv=None, client=None) -> int:
    parser = argparse.ArgumentParser(
        prog="tenant-backup",
        description="Respaldo de solo lectura de un tenant de Microsoft 365.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="carpeta nueva o vacía para el respaldo")
    mode.add_argument("--check", action="store_true",
                      help="lee y cuenta sin guardar nada; no muestra nombres")
    parser.add_argument("--only", nargs="+", choices=SECTIONS, default=SECTIONS,
                        metavar="SECCIÓN", help=f"secciones: {', '.join(SECTIONS)}")
    args = parser.parse_args(argv)

    if args.out:
        if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
            parser.error("--out debe ser una carpeta nueva o vacía")
        args.out.mkdir(parents=True, exist_ok=True)

    backup = Backup(client or GraphClient(), args.out, check=args.check)
    started = datetime.now(timezone.utc)
    try:
        for section in args.only:
            print(f"{section}...", flush=True)
            getattr(backup, section)()
    except RuntimeError as exc:  # sin sesión o sin Azure CLI
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.out:
        report = {"started": started.isoformat(),
                  "finished": datetime.now(timezone.utc).isoformat(),
                  "sections": list(args.only), "counts": dict(backup.counts),
                  "errors": backup.errors, "skipped": backup.skipped}
        (args.out / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    for name, count in backup.counts.items():
        print(f"  {name}: {count}")
    print(f"Omitidos: {len(backup.skipped)}. Errores: {len(backup.errors)}.")
    # Solo sección y estado HTTP: los registros de CI pueden ser públicos.
    for (section, status), n in Counter(
            (e["section"], " ".join(e["reason"].split(":")[0].split()[:3]))
            for e in backup.errors).items():
        print(f"  {section}: {status} (x{n})")
    if args.out:
        print(f"Detalle en {args.out / 'report.json'}")
    return 1 if backup.errors else 0
