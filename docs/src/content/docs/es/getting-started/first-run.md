---
title: Primer uso en cinco minutos
description: Registrar y verificar la primera sesión de un agente.
---

1. [Instale Undenia](/es/getting-started/installation/).
2. Inicie su agente habitual, por ejemplo Claude Code. Los agentes conocidos (Claude Code, Codex, Cursor, Gemini CLI, Aider, OpenHands) se detectan automáticamente.
3. Deje que el agente trabaje un minuto. Por defecto, el sensor escribe un archivo local, una línea JSON por evento, en su carpeta de exportación:

   | Sistema | Carpeta |
   | --- | --- |
   | Linux | `/var/lib/undenia/export/` |
   | Windows | `C:\ProgramData\Undenia\export\` |
   | macOS | `/Library/Application Support/Undenia/export/` |

4. Verifique ese archivo con `undenia-verify`, incluido en el archivo de la versión. Se necesitan derechos de administrador para leer la carpeta:

   ```bash
   sudo undenia-verify /var/lib/undenia/export/<sensor>.jsonl
   ```

   Resultado esperado: `INTACT`.

## Qué está viendo

Cada línea del archivo es un evento observado por el sensor: un proceso iniciado, un archivo escrito, una conexión de red, una solicitud a un modelo. Ninguna procede del propio agente. Consulte [cómo funciona](/es/concepts/how-it-works/).

## Si el resultado no es `intact`

El verificador le indica si el registro ha sido **falsificado** (una huella o una firma no coincide) o si está **incompleto** (los últimos eventos aún no están firmados, o el sensor declaró eventos perdidos). Consulte [verificar un registro](/es/guides/verify-a-log/).
