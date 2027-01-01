"""Recolectores: cada uno copia una parte del tenant a disco."""

import json
import re
from collections import Counter
from pathlib import Path

from .graph import GraphError

_RESERVED = {"con", "prn", "aux", "nul",
             *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_name(name: str) -> str:
    """Nombre válido también en Windows y sin posibilidad de salir de la carpeta."""
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "").rstrip(" .")
    if not clean:
        return "_"
    return f"_{clean}" if clean.split(".")[0].lower() in _RESERVED else clean


class Backup:
    """`check=True` lee y cuenta, pero no escribe ni descarga nada."""

    def __init__(self, client, out: Path | None, check: bool = False):
        self.client = client
        self.out = out
        self.check = check
        self.counts: Counter = Counter()
        self.errors: list[dict] = []
        self.skipped: list[dict] = []
        self._used: set[str] = set()
        self._users: list[dict] | None = None

    # --- utilidades ---

    def _path(self, *parts: str) -> Path:
        """Ruta única: dos nombres que se limpian igual no se sobrescriben."""
        folder = self.out.joinpath(*(safe_name(p) for p in parts[:-1]))
        name = safe_name(parts[-1])
        candidate, n = folder / name, 1
        while str(candidate).lower() in self._used:
            n += 1
            stem, dot, ext = name.rpartition(".")
            candidate = folder / (f"{stem} ({n}).{ext}" if dot and stem else f"{name} ({n})")
        self._used.add(str(candidate).lower())
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    def _save(self, data, *parts: str) -> None:
        if not self.check:
            self._path(*parts).write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _try(self, section: str, item: str, action, missing_ok: bool = False):
        """Un fallo se anota en el informe y no detiene el resto del respaldo."""
        try:
            return action()
        except (GraphError, OSError) as exc:
            entry = {"section": section, "item": item, "reason": str(exc)}
            if missing_ok and isinstance(exc, GraphError) and exc.status == 404:
                self.skipped.append(entry)
            else:
                self.errors.append(entry)
            return None

    def _list(self, path: str) -> list[dict]:
        return list(self.client.pages(path))

    def _all_users(self) -> list[dict]:
        if self._users is None:
            self._users = self._list("/users?$top=999")
        return self._users

    # --- secciones ---

    def directory(self) -> None:
        for name, path in {"organization": "/organization", "domains": "/domains"}.items():
            data = self._try("directory", name, lambda p=path: self._list(p))
            if data is not None:
                self.counts[name] += len(data)
                self._save(data, "directory", f"{name}.json")
        users = self._try("directory", "users", self._all_users)
        if users is not None:
            self.counts["users"] += len(users)
            self._save(users, "directory", "users.json")

    def groups(self) -> None:
        groups = self._try("groups", "groups", lambda: self._list("/groups?$top=999")) or []
        for group in groups:
            for relation in ("members", "owners"):
                group[relation] = self._try(
                    "groups", f"{group['id']}/{relation}",
                    lambda g=group, r=relation: self._list(f"/groups/{g['id']}/{r}"))
        self.counts["groups"] += len(groups)
        self._save(groups, "groups.json")

    def apps(self) -> None:
        apps = self._try("apps", "applications",
                         lambda: self._list("/applications?$top=999")) or []
        for app in apps:
            app["federatedIdentityCredentials"] = self._try(
                "apps", app["id"],
                lambda a=app: self._list(f"/applications/{a['id']}/federatedIdentityCredentials"))
        self.counts["applications"] += len(apps)
        self._save(apps, "applications.json")

    def sites(self) -> None:
        for site in self._team_sites("sites"):
            label = site.get("displayName") or site.get("name") or site["id"]
            lists = self._try("sites", site["id"],
                              lambda s=site: self._list(f"/sites/{s['id']}/lists")) or []
            self.counts["sites"] += 1
            self._save(site, "sites", site["id"], "site.json")
            for lst in lists:
                base = f"/sites/{site['id']}/lists/{lst['id']}"
                item = f"{label}/{lst.get('displayName', lst['id'])}"
                columns = self._try("sites", f"{item} (columnas)",
                                    lambda b=base: self._list(f"{b}/columns"))
                rows = self._try("sites", item,
                                 lambda b=base: self._list(f"{b}/items?$expand=fields"))
                self.counts["lists"] += 1
                self.counts["list_items"] += len(rows or [])
                self._save({"list": lst, "columns": columns, "items": rows},
                           "sites", site["id"], f"{lst.get('displayName', lst['id'])}.json")

    def files(self) -> None:
        for user in self._try("files", "users", self._all_users) or []:
            upn = user["userPrincipalName"]
            drive = self._try("files", upn,
                              lambda u=user: self.client.get(f"/users/{u['id']}/drive"),
                              missing_ok=True)
            if drive:
                self._drive(drive["id"], ("files", "users", upn))
        for site in self._team_sites("files"):
            label = site.get("displayName") or site.get("name") or site["id"]
            for drive in self._try("files", site["id"],
                                   lambda s=site: self._list(f"/sites/{s['id']}/drives")) or []:
                # El sufijo separa sitios distintos que comparten nombre.
                suffix = site["id"].split(",")[1][:8] if "," in site["id"] else ""
                self._drive(drive["id"], ("files", "sites", f"{label} {suffix}".strip(),
                                          drive.get("name", drive["id"])))

    def calendars(self) -> None:
        for user in self._try("calendars", "users", self._all_users) or []:
            upn = user["userPrincipalName"]
            calendars = self._try(
                "calendars", upn,
                lambda u=user: self._list(f"/users/{u['id']}/calendars"), missing_ok=True) or []
            for cal in calendars:
                events = self._try(
                    "calendars", f"{upn}/{cal.get('name')}",
                    lambda u=user, c=cal: self._list(
                        f"/users/{u['id']}/calendars/{c['id']}/events?$top=100"))
                self.counts["calendars"] += 1
                self.counts["events"] += len(events or [])
                self._save({"calendar": cal, "events": events},
                           "calendars", upn, f"{cal.get('name') or cal['id']}.json")

    def _team_sites(self, section: str) -> list[dict]:
        sites = self._try(section, "sites", lambda: self._list("/sites/getAllSites")) or []
        return [s for s in sites if not s.get("isPersonalSite")]

    def _drive(self, drive_id: str, root: tuple[str, ...]) -> None:
        pending = [(f"/drives/{drive_id}/root/children", root)]
        while pending:
            path, folder = pending.pop()
            for item in self._try("files", "/".join(folder), lambda: self._list(path)) or []:
                parts = (*folder, item["name"])
                if "folder" in item:
                    pending.append((f"/drives/{drive_id}/items/{item['id']}/children", parts))
                elif "file" in item:
                    self.counts["files"] += 1
                    self.counts["bytes"] += item.get("size", 0)
                    if not self.check:
                        self._try("files", "/".join(parts), lambda i=item, p=parts:
                                  self.client.download(
                                      f"/drives/{drive_id}/items/{i['id']}/content", self._path(*p)))
                else:
                    self.skipped.append({"section": "files", "item": "/".join(parts),
                                         "reason": "Sin contenido descargable (p. ej. OneNote)"})


SECTIONS = ("directory", "groups", "apps", "sites", "files", "calendars")
