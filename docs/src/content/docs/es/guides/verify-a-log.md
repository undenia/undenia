---
title: Verificar un registro
description: Compruebe usted mismo un paquete de pruebas, sin conexión y sin confiar en nadie.
sidebar:
  order: 1
---

Cualquiera puede verificar un paquete de pruebas, sin cuenta y sin confiar en Undenia:

```bash
undenia-verify evidence.jsonl
```

## Probarlo sin instalar nada

El repositorio contiene registros de prueba. Compruebe uno intacto, elimine una línea y vuelva a comprobarlo:

```bash
curl -LO https://raw.githubusercontent.com/undenia/undenia/main/spec/vectors/valid-chain.jsonl
undenia-verify valid-chain.jsonl      # INTACT
sed '3d' valid-chain.jsonl > edited.jsonl
undenia-verify edited.jsonl           # TAMPERED, con el evento que falta
```

## Interpretar el resultado

| Resultado | Significado |
| --- | --- |
| `intact` | Cada evento está encadenado y firmado. Nada se ha modificado, eliminado ni reordenado. |
| `incomplete` | Nada se ha modificado, pero los últimos eventos aún no están firmados, o el sensor declaró eventos perdidos. El informe los enumera. |
| `tampered` | Un hash o una firma no coincide. El informe indica el número de secuencia exacto de la primera línea modificada, eliminada o desplazada. |

El verificador termina con un código distinto de cero siempre que el resultado no sea `intact`, de modo que puede usarlo en scripts y canalizaciones.

## Qué necesita el verificador

- el registro exportado (JSON Lines);
- las claves públicas de los sensores, incluidas en sus puntos de control firmados y en sus eventos de cambio de clave;
- de forma opcional, `anchors.jsonl`, para comprobar las fechas en los registros públicos.

El verificador es de código abierto. Puede leerlo, compilarlo usted mismo y comparar el resultado. Consulte el [formato de prueba](/es/reference/evidence-format/) para conocer las reglas exactas.
