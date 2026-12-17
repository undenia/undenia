---
title: Formato de prueba
description: Resumen del formato de prueba de Undenia, versión 1.
---

Esta página resume el formato de prueba de Undenia, versión 1. El texto de referencia es [`spec/SPEC.md`](https://github.com/undenia/undenia/blob/main/spec/SPEC.md) en el repositorio de código abierto, en inglés; todo componente que produzca, almacene o verifique pruebas debe cumplirlo y superar sus vectores de prueba.

:::note[Estado]
Borrador 1 de la especificación. Todavía puede cambiar antes de la primera versión.
:::

## Objetivos

1. Cualquier eliminación, inserción, reordenación o modificación de un evento registrado puede detectarla cualquiera que tenga el registro y la clave pública del sensor.
2. La verificación no exige confiar en Undenia, en el operador de la plataforma ni en la red.
3. Las implementaciones en lenguajes distintos producen hashes idénticos byte a byte.

## Primitivas

| Uso | Algoritmo |
| --- | --- |
| Hash | SHA-256 |
| Firma | Ed25519 (RFC 8032) |
| Codificación canónica | JSON Canonicalization Scheme (RFC 8785) |
| Datos binarios en JSON | base64url sin relleno |
| Identificadores | UUID v7 |

## Eventos

Un evento es un objeto JSON con exactamente estos miembros: `v` (versión del formato, `1`), `id`, `sensor`, `seq` (posición en la cadena del sensor, desde 0 y sin huecos), `time` (RFC 3339 en UTC, con nanosegundos), `kind`, `agent` (`id` y `name`), `data` (contenido propio de cada tipo) y `prev` (hash de la entrada anterior).

El orden lo define únicamente `seq`; `time` es informativo. Los números son enteros; los valores decimales se escriben como cadenas para que todos los lenguajes los codifiquen igual.

## La cadena

```text
entry_hash(e) = SHA-256( "undenia/v1/entry" || 0x00 || JCS(e) )
```

El `prev` de cada evento es el `entry_hash` del evento anterior. El primer evento de un sensor tiene 32 bytes a cero como `prev`.

## Puntos de control

El sensor firma la cabeza de su cadena como mínimo cada 1000 eventos o cada 10 segundos cuando hay novedades, y siempre al detenerse. Un punto de control contiene el sensor, el número de secuencia, el hash de cabeza, la hora, la clave pública y la firma Ed25519. Un verificador rechaza un punto de control que retrocede o que contradice un punto de control anterior con el mismo número de secuencia (detección de bifurcaciones).

La clave privada del sensor debe residir en hardware (TPM 2.0, Secure Enclave o el almacén de claves del sistema) y nunca sale de la máquina.

## Tipos de eventos

| Tipo | Qué registra |
| --- | --- |
| `process.exec`, `process.exit` | Un proceso iniciado (ruta, argumentos, usuario, directorio) o finalizado (código) |
| `file.open`, `file.write`, `file.delete`, `file.rename` | Acceso a archivos |
| `net.connect` | Conexión saliente: protocolo, dirección de destino, puerto y nombre de host si se conoce |
| `llm.request`, `llm.response` | Intercambio con un modelo: proveedor, modelo, tokens y hash del contenido, almacenado aparte |
| `mcp.call`, `mcp.result` | Llamada a una herramienta MCP y su resultado, mediante hash |
| `approval.requested`, `approval.decided` | Aprobación humana de una acción |
| `sensor.started`, `sensor.stopped` | Ciclo de vida del sensor: versión, máquina, sistema operativo |
| `sensor.key_rotated` | Nueva clave del sensor, firmada con la clave anterior |
| `sensor.gap` | Eventos que el propio sensor perdió, y el motivo |
| `sensor.health` | Procesador, memoria, búfer y retraso de envío del sensor |

Se pueden añadir tipos nuevos; los verificadores aceptan los tipos desconocidos y los verifican como cualquier otro evento.

## Exportación y verificación

Una exportación es un archivo JSON Lines en el que cada línea es un evento o un punto de control. El verificador agrupa las líneas por sensor, comprueba cada evento y la cadena, comprueba la firma de cada punto de control e indica, para cada sensor, el rango de secuencias, el número de eventos, la última secuencia firmada, cada interrupción y los eventos sin firmar al final.

Termina con error ante cualquier fallo y siempre distingue entre:

- **falsificado**: un hash o una firma no coincide, o dos puntos de control se contradicen;
- **incompleto**: los últimos eventos aún no están cubiertos por una firma, o se declaró una interrupción.

## Anclaje

La plataforma agrupa los puntos de control en un árbol de Merkle (RFC 6962) y ancla su raíz como mínimo cada hora con OpenTimestamps y una autoridad de sellado de tiempo RFC 3161 y, de forma opcional, con un sello de tiempo cualificado eIDAS. Las pruebas se exportan junto al registro en `anchors.jsonl`.

## Transporte y versiones

Los componentes intercambian los eventos en Protobuf por eficiencia, pero los hashes y las firmas siempre usan la forma JSON descrita arriba. La versión `v` del formato solo cambia en caso de cambios incompatibles; la plataforma acepta la versión actual y la anterior.
