---
title: Primer uso en cinco minutos
description: Registrar y verificar la primera sesión de un agente.
---

1. [Instale Undenia](/es/getting-started/installation/).
2. Inicie su agente habitual, por ejemplo Claude Code. Los agentes conocidos (Claude Code, Codex, Cursor, Copilot, Aider, OpenHands) se detectan automáticamente.
3. Abra el icono de Undenia en la barra de tareas: aparece el agente y sus acciones se muestran en directo.
4. Verifique su registro:

   ```bash
   undenia verify
   ```

   Resultado esperado: `intact`.

## Qué está viendo

Cada línea de la vista en directo es un evento observado por el sensor: un proceso iniciado, un archivo escrito, una conexión de red, una solicitud a un modelo. Ninguna procede del propio agente. Consulte [cómo funciona](/es/concepts/how-it-works/).

## Si el resultado no es `intact`

El verificador le indica si el registro ha sido **falsificado** (una huella o una firma no coincide) o si está **incompleto** (los últimos eventos aún no están firmados, o el sensor declaró eventos perdidos). Consulte [verificar un registro](/es/guides/verify-a-log/).
