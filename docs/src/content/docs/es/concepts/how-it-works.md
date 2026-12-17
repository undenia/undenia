---
title: Cómo funciona
description: Sensor, pasarela, ingesta, anclaje y verificación.
---

Undenia captura lo que hace un agente desde lugares que el agente no controla y, después, hace que el registro sea infalsificable.

```text
          llamadas al modelo
  Agente ───────────────► Pasarela ──┐
    ▲                                │ eventos firmados
    │ observa                        ▼
  Sensor ── eventos firmados ──► Ingesta ──► Registro de solo adición ──► Anclaje público
                                                      │
                                                      └──► Verificador
```

1. El **sensor** observa lo que hace el agente a través del sistema operativo: procesos, archivos, conexiones de red, acceso a secretos. Utiliza eBPF en Linux, ETW en Windows y muestreo en espacio de usuario en macOS (captura parcial, señalada como tal), y atribuye cada evento al agente mediante el árbol de procesos.
2. La **pasarela** se sitúa entre el agente y sus proveedores de modelos y herramientas MCP. Registra los prompts, las respuestas, las llamadas a herramientas, los tokens y los costes. El agente solo tiene una clave de la pasarela, nunca las claves reales de los proveedores.
3. Ambos envían eventos firmados a la **ingesta**, que comprueba las firmas, encadena los eventos y los escribe en un almacenamiento que nadie puede modificar.
4. Las huellas del registro se **anclan** en cadenas de bloques públicas, como Bitcoin mediante OpenTimestamps, y ante autoridades de sellado de tiempo, para demostrar en qué fecha existía el registro en esa forma exacta.
5. El **verificador** comprueba toda la cadena sin conexión, sin confiar en Undenia ni en el operador de la plataforma.

## Lo que nunca se da por cierto

Lo que el agente dice de sí mismo (su transcripción, sus propios registros) es un contexto útil, pero nunca la fuente de verdad. Cuando ambos están disponibles, Undenia muestra el relato del agente junto a lo observado, de modo que destacan las acciones declaradas que nunca se ejecutaron y las ejecutadas que nunca se declararon.
