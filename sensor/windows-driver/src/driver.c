/* SPDX-License-Identifier: Apache-2.0 */
/*
 * undenia-filter: driver entry, registration and unload.
 *
 * What the driver protects (see README.md for the threat model):
 *
 *  - files and directories under the protected path prefixes (the sensor's
 *    configuration, state, keys, local buffer and binaries): no process
 *    other than the connected sensor service may open them for writing,
 *    delete, rename or hard-link them, create files inside them, or change
 *    their security descriptor;
 *  - the sensor service process: handles opened to it by other processes
 *    lose terminate, suspend, thread creation and memory write rights;
 *  - the registry keys of the sensor service and of this driver.
 *
 * Every denied attempt is reported to the service, which records it in the
 * evidence chain and in the Windows event log.
 *
 * The filter refuses to be unloaded on request (FltUnloadFilter, fltmc,
 * "sc stop"): FLTFL_REGISTRATION_DO_NOT_SUPPORT_SERVICE_STOP. It can only be
 * removed by uninstalling it and rebooting. Development builds defined with
 * UNDENIA_DEV_UNLOADABLE allow unloading for test cycles.
 */

#include "undenia_filter.h"

UNDENIA_GLOBALS Globals;

DRIVER_INITIALIZE DriverEntry;

static NTSTATUS FLTAPI UndeniaUnload(_In_ FLT_FILTER_UNLOAD_FLAGS Flags);

static NTSTATUS FLTAPI UndeniaInstanceSetup(
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_ FLT_INSTANCE_SETUP_FLAGS Flags,
    _In_ DEVICE_TYPE VolumeDeviceType,
    _In_ FLT_FILESYSTEM_TYPE VolumeFilesystemType);

static NTSTATUS FLTAPI UndeniaInstanceQueryTeardown(
    _In_ PCFLT_RELATED_OBJECTS FltObjects,
    _In_ FLT_INSTANCE_QUERY_TEARDOWN_FLAGS Flags);

#ifdef ALLOC_PRAGMA
#pragma alloc_text(INIT, DriverEntry)
#pragma alloc_text(PAGE, UndeniaUnload)
#pragma alloc_text(PAGE, UndeniaInstanceSetup)
#pragma alloc_text(PAGE, UndeniaInstanceQueryTeardown)
#endif

static const FLT_CONTEXT_REGISTRATION UndeniaContexts[] = {
    { FLT_CONTEXT_END }
};

static const FLT_REGISTRATION UndeniaRegistration = {
    sizeof(FLT_REGISTRATION),
    FLT_REGISTRATION_VERSION,
#ifdef UNDENIA_DEV_UNLOADABLE
    0,
#else
    FLTFL_REGISTRATION_DO_NOT_SUPPORT_SERVICE_STOP,
#endif
    UndeniaContexts,
    UndeniaCallbacks,
    UndeniaUnload,
    UndeniaInstanceSetup,
    UndeniaInstanceQueryTeardown,
    NULL, /* InstanceTeardownStart */
    NULL, /* InstanceTeardownComplete */
    NULL, NULL, NULL, NULL, NULL, NULL
};

/* Releases everything DriverEntry may have set up. Safe on partial init. */
_IRQL_requires_max_(PASSIVE_LEVEL)
static VOID UndeniaCleanup(VOID)
{
    /* Order matters: stop the sources of notifications, close the port so
     * that pending sends fail fast, wait for the queued work items (they use
     * the filter object), then unregister the filter. */
    InterlockedExchange(&Globals.Unloading, 1);
    UndeniaUnregisterRegistryProtection();
    UndeniaUnregisterProcessProtection();
    UndeniaClosePort();
    UndeniaWaitForNotifications();
    if (Globals.Filter != NULL) {
        FltUnregisterFilter(Globals.Filter);
        Globals.Filter = NULL;
    }
    UndeniaPathListFree(Globals.Protected);
    Globals.Protected = NULL;
    if (Globals.ParametersKey.Buffer != NULL) {
        ExFreePoolWithTag(Globals.ParametersKey.Buffer, UNDENIA_TAG);
        RtlZeroMemory(&Globals.ParametersKey, sizeof(Globals.ParametersKey));
    }
    if (Globals.ServiceImage.Buffer != NULL) {
        ExFreePoolWithTag(Globals.ServiceImage.Buffer, UNDENIA_TAG);
        RtlZeroMemory(&Globals.ServiceImage, sizeof(Globals.ServiceImage));
    }
    FltDeletePushLock(&Globals.Lock);
}

_Use_decl_annotations_
NTSTATUS DriverEntry(PDRIVER_OBJECT DriverObject, PUNICODE_STRING RegistryPath)
{
    NTSTATUS status;
    PUNDENIA_PATH_LIST empty = NULL;
    static const WCHAR none[] = { 0, 0 };

    /* ExAllocatePool2 (Windows 10 2004+) returns zeroed, non-executable
     * pool: no ExInitializeDriverRuntime needed. */
    RtlZeroMemory(&Globals, sizeof(Globals));
    Globals.DriverObject = DriverObject;
    UndeniaInitCaseTable();
    FltInitializePushLock(&Globals.Lock);

    status = UndeniaPathListFromMultiSz(none, sizeof(none), &empty);
    if (!NT_SUCCESS(status)) {
        FltDeletePushLock(&Globals.Lock);
        return status;
    }
    Globals.Protected = empty;

    /* Protected paths persisted by the service: protection is active from
     * boot, before the service connects. A missing key is not an error. */
    status = UndeniaLoadParameters(RegistryPath);
    if (!NT_SUCCESS(status)) {
        DbgPrintEx(DPFLTR_IHVDRIVER_ID, DPFLTR_WARNING_LEVEL,
                   "undenia-filter: parameters not loaded (0x%08X)\n", status);
    }

    status = FltRegisterFilter(DriverObject, &UndeniaRegistration, &Globals.Filter);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }
    status = UndeniaCreatePort();
    if (!NT_SUCCESS(status)) {
        goto fail;
    }
    status = UndeniaRegisterProcessProtection();
    if (!NT_SUCCESS(status)) {
        /* Requires the image to be linked with /INTEGRITYCHECK and signed.
         * File protection still works without it. */
        DbgPrintEx(DPFLTR_IHVDRIVER_ID, DPFLTR_WARNING_LEVEL,
                   "undenia-filter: process protection unavailable (0x%08X)\n", status);
    }
    status = UndeniaRegisterRegistryProtection();
    if (!NT_SUCCESS(status)) {
        DbgPrintEx(DPFLTR_IHVDRIVER_ID, DPFLTR_WARNING_LEVEL,
                   "undenia-filter: registry protection unavailable (0x%08X)\n", status);
    }
    status = FltStartFiltering(Globals.Filter);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }
    return STATUS_SUCCESS;

fail:
    UndeniaCleanup();
    return status;
}

_Use_decl_annotations_
static NTSTATUS FLTAPI UndeniaUnload(FLT_FILTER_UNLOAD_FLAGS Flags)
{
    PAGED_CODE();
#ifndef UNDENIA_DEV_UNLOADABLE
    if ((Flags & FLTFL_FILTER_UNLOAD_MANDATORY) == 0) {
        return STATUS_FLT_DO_NOT_DETACH;
    }
#else
    UNREFERENCED_PARAMETER(Flags);
#endif
    UndeniaCleanup();
    return STATUS_SUCCESS;
}

_Use_decl_annotations_
static NTSTATUS FLTAPI UndeniaInstanceSetup(
    PCFLT_RELATED_OBJECTS FltObjects,
    FLT_INSTANCE_SETUP_FLAGS Flags,
    DEVICE_TYPE VolumeDeviceType,
    FLT_FILESYSTEM_TYPE VolumeFilesystemType)
{
    UNREFERENCED_PARAMETER(FltObjects);
    UNREFERENCED_PARAMETER(Flags);
    PAGED_CODE();

    /* Local disk volumes only: network redirectors are out of scope. */
    if (VolumeDeviceType != FILE_DEVICE_DISK_FILE_SYSTEM) {
        return STATUS_FLT_DO_NOT_ATTACH;
    }
    switch (VolumeFilesystemType) {
    case FLT_FSTYPE_NTFS:
    case FLT_FSTYPE_REFS:
    case FLT_FSTYPE_FAT:
    case FLT_FSTYPE_EXFAT:
        return STATUS_SUCCESS;
    default:
        return STATUS_FLT_DO_NOT_ATTACH;
    }
}

_Use_decl_annotations_
static NTSTATUS FLTAPI UndeniaInstanceQueryTeardown(
    PCFLT_RELATED_OBJECTS FltObjects,
    FLT_INSTANCE_QUERY_TEARDOWN_FLAGS Flags)
{
    UNREFERENCED_PARAMETER(FltObjects);
    UNREFERENCED_PARAMETER(Flags);
    PAGED_CODE();
#ifdef UNDENIA_DEV_UNLOADABLE
    return STATUS_SUCCESS;
#else
    /* Manual detach (fltmc detach) is refused. */
    return STATUS_FLT_DO_NOT_DETACH;
#endif
}
