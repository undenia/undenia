/* SPDX-License-Identifier: Apache-2.0 */
/*
 * undenia-filter: anti-tampering minifilter of the Undenia sensor.
 *
 * Internal declarations shared by the driver's translation units.
 *
 * Locking: every piece of mutable configuration lives in UNDENIA_GLOBALS and
 * is protected by Globals.Lock (a push lock, acquired at IRQL <= APC_LEVEL
 * through the Flt* helpers that enter a critical region). No callback sends
 * a message or allocates while holding the lock.
 */

#ifndef UNDENIA_FILTER_H
#define UNDENIA_FILTER_H

#include <fltKernel.h>
#include <ntstrsafe.h>
#include "undenia_protocol.h"

#define UNDENIA_TAG              'fdnU' /* "Undf" in pool dumps */
#define UNDENIA_ALTITUDE         L"385100" /* provisional: see README */
#define UNDENIA_MAX_INFLIGHT     64
#define UNDENIA_SEND_TIMEOUT_MS  100

/* Process rights stripped from handles to the sensor process. */
#define UNDENIA_DANGEROUS_PROCESS_RIGHTS \
    (PROCESS_TERMINATE | PROCESS_CREATE_THREAD | PROCESS_VM_OPERATION | \
     PROCESS_VM_WRITE | PROCESS_DUP_HANDLE | PROCESS_SET_INFORMATION | \
     PROCESS_SUSPEND_RESUME | WRITE_DAC | WRITE_OWNER)

#ifndef PROCESS_TERMINATE
#define PROCESS_TERMINATE         0x0001
#endif
#ifndef PROCESS_CREATE_THREAD
#define PROCESS_CREATE_THREAD     0x0002
#endif
#ifndef PROCESS_VM_OPERATION
#define PROCESS_VM_OPERATION      0x0008
#endif
#ifndef PROCESS_VM_WRITE
#define PROCESS_VM_WRITE          0x0020
#endif
#ifndef PROCESS_DUP_HANDLE
#define PROCESS_DUP_HANDLE        0x0040
#endif
#ifndef PROCESS_SET_INFORMATION
#define PROCESS_SET_INFORMATION   0x0200
#endif
#ifndef PROCESS_SUSPEND_RESUME
#define PROCESS_SUSPEND_RESUME    0x0800
#endif

/* Rights that modify a file or its metadata. */
#define UNDENIA_WRITE_RIGHTS \
    (FILE_WRITE_DATA | FILE_APPEND_DATA | FILE_WRITE_EA | FILE_WRITE_ATTRIBUTES | \
     DELETE | WRITE_DAC | WRITE_OWNER | GENERIC_WRITE | GENERIC_ALL | MAXIMUM_ALLOWED)

typedef struct _UNDENIA_PATH_LIST {
    ULONG          Count;
    UNICODE_STRING Paths[UNDENIA_MAX_PROTECTED_PATHS]; /* point into Buffer */
    PWCH           Buffer;                             /* pool, UNDENIA_TAG */
} UNDENIA_PATH_LIST, *PUNDENIA_PATH_LIST;

typedef struct _UNDENIA_GLOBALS {
    PDRIVER_OBJECT     DriverObject;
    PFLT_FILTER        Filter;
    PFLT_PORT          ServerPort;
    PFLT_PORT          ClientPort;       /* under Lock */
    EX_PUSH_LOCK       Lock;
    HANDLE             ServicePid;       /* under Lock; NULL when not connected */
    BOOLEAN            Maintenance;      /* under Lock */
    PUNDENIA_PATH_LIST Protected;        /* under Lock; never NULL after init */
    UNICODE_STRING     ParametersKey;    /* registry path of Parameters, pool */
    UNICODE_STRING     ServiceImage;     /* NT path of undenia-sensor.exe, pool, may be empty */
    PVOID              ObHandle;         /* ObRegisterCallbacks */
    LARGE_INTEGER      CmCookie;         /* CmRegisterCallbackEx */
    BOOLEAN            CmRegistered;
    volatile LONG      InFlight;         /* queued notifications */
    volatile LONG      Dropped;          /* notifications dropped */
    volatile LONG      Unloading;        /* set once, before cleanup */
} UNDENIA_GLOBALS;

extern UNDENIA_GLOBALS Globals;

/* config.c */
/* Fills the case table used by UndeniaPathIsProtected; first thing in
 * DriverEntry. */
_IRQL_requires_max_(PASSIVE_LEVEL)
VOID UndeniaInitCaseTable(VOID);

_IRQL_requires_max_(PASSIVE_LEVEL)
NTSTATUS UndeniaPathListFromMultiSz(
    _In_reads_bytes_(Bytes) const WCHAR *MultiSz,
    _In_ ULONG Bytes,
    _Outptr_ PUNDENIA_PATH_LIST *List);

_IRQL_requires_max_(APC_LEVEL)
VOID UndeniaPathListFree(_In_opt_ _Post_invalid_ PUNDENIA_PATH_LIST List);

_IRQL_requires_max_(APC_LEVEL)
BOOLEAN UndeniaPathIsProtected(
    _In_ const UNDENIA_PATH_LIST *List,
    _In_ PCUNICODE_STRING Name);

_IRQL_requires_max_(PASSIVE_LEVEL)
NTSTATUS UndeniaLoadParameters(_In_ PCUNICODE_STRING RegistryPath);

_IRQL_requires_max_(PASSIVE_LEVEL)
VOID UndeniaReplaceProtected(_In_ PUNDENIA_PATH_LIST NewList);

/* Returns TRUE when the current request is exempt from protection
 * (kernel-mode caller, the sensor service, or maintenance mode). */
_IRQL_requires_max_(APC_LEVEL)
BOOLEAN UndeniaIsExempt(_In_ KPROCESSOR_MODE RequestorMode);

/* notify.c */
_IRQL_requires_max_(APC_LEVEL)
VOID UndeniaNotify(
    _In_ UNDENIA_OPERATION Operation,
    _In_ HANDLE ProcessId,
    _In_ BOOLEAN Blocked,
    _In_ ACCESS_MASK DesiredAccess,
    _In_opt_ PCUNICODE_STRING Path,
    _In_opt_ PCUNICODE_STRING Target);

_IRQL_requires_max_(PASSIVE_LEVEL)
VOID UndeniaWaitForNotifications(VOID);

/* port.c */
_IRQL_requires_max_(PASSIVE_LEVEL)
NTSTATUS UndeniaCreatePort(VOID);

_IRQL_requires_max_(PASSIVE_LEVEL)
VOID UndeniaClosePort(VOID);

/* file.c */
extern const FLT_OPERATION_REGISTRATION UndeniaCallbacks[];

/* process.c */
_IRQL_requires_max_(PASSIVE_LEVEL)
NTSTATUS UndeniaRegisterProcessProtection(VOID);

_IRQL_requires_max_(PASSIVE_LEVEL)
VOID UndeniaUnregisterProcessProtection(VOID);

/* registry.c */
_IRQL_requires_max_(PASSIVE_LEVEL)
NTSTATUS UndeniaRegisterRegistryProtection(VOID);

_IRQL_requires_max_(PASSIVE_LEVEL)
VOID UndeniaUnregisterRegistryProtection(VOID);

#endif /* UNDENIA_FILTER_H */
