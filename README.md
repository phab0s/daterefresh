# tenant-backup

Inventario y respaldo de un tenant de Microsoft 365 con Microsoft Graph. Solo hace
peticiones GET: no modifica nada en el tenant. Requiere Python 3.11 o posterior y Azure CLI.

## Qué copia

| Sección | Contenido |
| --- | --- |
| `directory` | Organización, dominios y usuarios |
| `groups` | Grupos, miembros y propietarios |
| `apps` | Registros de aplicaciones y credenciales federadas (no los valores de los secretos) |
| `sites` | Sitios de SharePoint, listas, columnas y elementos |
| `files` | Archivos de OneDrive y de las bibliotecas de SharePoint y Teams |
| `calendars` | Calendarios y eventos de cada usuario |

**No copia** correo, contactos, mensajes de Teams, OneNote, adjuntos de listas, versiones
anteriores de archivos, permisos de SharePoint ni Power Platform. Eso se exporta aparte.

## Preparar el acceso

1. En [Entra](https://entra.microsoft.com), crea un registro de aplicación para el respaldo.
2. Añade estos permisos **de aplicación** de Microsoft Graph y concede el consentimiento de
   administrador: `Organization.Read.All`, `Domain.Read.All`, `User.Read.All`,
   `Group.Read.All`, `Application.Read.All`, `Sites.Read.All`, `Files.Read.All`,
   `Calendars.Read`.
3. Crea un secreto de corta duración e inicia sesión desde PowerShell. En la ventana escribe
   el ID de aplicación como usuario y el secreto como contraseña:

   ```powershell
   $c = Get-Credential
   az login --service-principal --username $c.UserName --password $c.GetNetworkCredential().Password --tenant ID_DE_TENANT --allow-no-subscriptions
   ```

Al terminar, ejecuta `az logout` y elimina el secreto o la aplicación.

## Usar

```
pip install .
tenant-backup --check
tenant-backup --out C:\respaldo
tenant-backup --out C:\respaldo-apps --only directory apps
```

`--check` lee y cuenta sin guardar nada. En Windows conviene una ruta de destino corta.

Revisa siempre `report.json`: `errors` lista lo que falló y `skipped` lo que no tenía
contenido copiable, como usuarios sin OneDrive. El comando termina con código 1 si hubo
algún error. Abre también una muestra de los archivos antes de dar el respaldo por bueno.

El respaldo contiene datos personales. Guárdalo cifrado y no lo subas a este repositorio,
que es público.

## Desarrollo

```
pip install -e ".[dev]"
pytest
```

Las pruebas usan respuestas simuladas de Graph. El workflow de integración ejecuta
`--check` contra el tenant cuando cambia el código en `main`; usa los secretos
`AZURE_CLIENT_ID` y `AZURE_TENANT_ID` con OIDC.
