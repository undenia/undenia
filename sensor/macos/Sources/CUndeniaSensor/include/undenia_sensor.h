/* SPDX-License-Identifier: Apache-2.0 */
/*
 * C interface of the Undenia sensor core, as linked into the Endpoint
 * Security system extension (static library libundenia_sensor_macos.a,
 * built from sensor/macos/core-ffi). Safety contracts: see
 * sensor/macos/core-ffi/src/ffi.rs.
 */
#ifndef UNDENIA_SENSOR_H
#define UNDENIA_SENSOR_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define UNDENIA_OK            0
#define UNDENIA_ERR_ARGUMENT  1
#define UNDENIA_ERR_CONFIG    2
#define UNDENIA_ERR_RUNTIME   3
#define UNDENIA_ERR_PANIC     4
#define UNDENIA_FILTERED      5

typedef struct Sensor UndeniaSensor;

/* Starts the core. seed and journal_key point to 32 bytes each (copied). */
int32_t undenia_sensor_start(const char *config_path,
                             const uint8_t *seed,
                             const uint8_t *journal_key,
                             const char *os,
                             UndeniaSensor **out,
                             char *err, size_t err_len);

/* Submits one JSON observation. Returns UNDENIA_OK or UNDENIA_FILTERED. */
int32_t undenia_sensor_submit(const UndeniaSensor *sensor, const uint8_t *data, size_t len);

/* Reports observations lost by the extension. */
void undenia_sensor_lost(const UndeniaSensor *sensor, uint64_t n);

/* 1 while the core pipeline runs. */
int32_t undenia_sensor_healthy(const UndeniaSensor *sensor);

/* Writes the sensor id (36 characters + NUL, len >= 37). */
int32_t undenia_sensor_id(const UndeniaSensor *sensor, char *out, size_t len);

/* Writes the base64url public key of seed (43 characters + NUL). */
int32_t undenia_sensor_public_key(const uint8_t *seed, char *out, size_t len);

/* Records sensor.stopped, signs the final checkpoint and frees sensor. */
int32_t undenia_sensor_stop(UndeniaSensor *sensor, const char *reason);

#ifdef __cplusplus
}
#endif

#endif /* UNDENIA_SENSOR_H */
