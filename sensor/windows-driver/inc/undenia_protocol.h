/* SPDX-License-Identifier: Apache-2.0 */
/*
 * Messages between the undenia-filter minifilter and the Undenia sensor
 * service (undenia-sensor.exe).
 *
 * The Rust side mirrors this layout in sensor/windows/src/driver_proto.rs.
 * Any change must be made on both sides and UNDENIA_PROTOCOL_VERSION bumped.
 * All integers are little-endian; structures use natural alignment and their
 * sizes are checked with C_ASSERT below.
 */

#ifndef UNDENIA_PROTOCOL_H
#define UNDENIA_PROTOCOL_H

#define UNDENIA_PORT_NAME           L"\\UndeniaSensorPort"
#define UNDENIA_PROTOCOL_VERSION    1u
#define UNDENIA_MAX_NAME_CHARS      1024u
#define UNDENIA_MAX_PROTECTED_PATHS 64u
#define UNDENIA_MAX_COMMAND_BYTES   (64u * 1024u)

/* Operations reported by the driver. */
typedef enum _UNDENIA_OPERATION {
    UndeniaOpWrite          = 1, /* open for write, overwrite, supersede, create inside */
    UndeniaOpDelete         = 2, /* delete-on-close, disposition */
    UndeniaOpRename         = 3, /* rename or hard link of or onto a protected file */
    UndeniaOpSetSecurity    = 4, /* DACL, owner or attribute change */
    UndeniaOpProcessAccess  = 5, /* dangerous rights requested on the sensor process */
    UndeniaOpRegistry       = 6  /* change of the services' registry keys */
} UNDENIA_OPERATION;

/*
 * Driver -> service notification, received with FilterGetMessage (after a
 * FILTER_MESSAGE_HEADER). Names[] holds Path (PathBytes) followed by Target
 * (TargetBytes), UTF-16, not NUL-terminated; PathBytes + TargetBytes never
 * exceeds sizeof(Names).
 */
typedef struct _UNDENIA_NOTIFICATION {
    unsigned long      Version;        /*  0 */
    unsigned long      Operation;      /*  4 UNDENIA_OPERATION */
    unsigned long      ProcessId;      /*  8 requesting process */
    unsigned long      Blocked;        /* 12 1 if denied */
    long long          Time;           /* 16 FILETIME (UTC) */
    unsigned long      DesiredAccess;  /* 24 */
    unsigned short     PathBytes;      /* 28 */
    unsigned short     TargetBytes;    /* 30 */
    wchar_t            Names[UNDENIA_MAX_NAME_CHARS]; /* 32 */
} UNDENIA_NOTIFICATION, *PUNDENIA_NOTIFICATION;

/* Service -> driver commands, sent with FilterSendMessage. */
typedef enum _UNDENIA_COMMAND_CODE {
    UndeniaCmdSetProtectedPaths = 1, /* Data: REG_MULTI_SZ of NT path prefixes */
    UndeniaCmdEnterMaintenance  = 2, /* suspend file and registry protection until next connect */
    UndeniaCmdPing              = 3
} UNDENIA_COMMAND_CODE;

typedef struct _UNDENIA_COMMAND {
    unsigned long Version;    /*  0 */
    unsigned long Command;    /*  4 UNDENIA_COMMAND_CODE */
    unsigned long DataBytes;  /*  8 */
    unsigned long Reserved;   /* 12 must be zero */
    unsigned char Data[1];    /* 16 */
} UNDENIA_COMMAND, *PUNDENIA_COMMAND;

#define UNDENIA_COMMAND_HEADER_BYTES 16u

#ifdef C_ASSERT
C_ASSERT(sizeof(UNDENIA_NOTIFICATION) == 32 + UNDENIA_MAX_NAME_CHARS * 2);
C_ASSERT(FIELD_OFFSET(UNDENIA_COMMAND, Data) == UNDENIA_COMMAND_HEADER_BYTES);
C_ASSERT(FIELD_OFFSET(UNDENIA_NOTIFICATION, Names) == 32);
#endif

#endif /* UNDENIA_PROTOCOL_H */
