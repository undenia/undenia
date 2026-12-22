/* SPDX-License-Identifier: Apache-2.0 */
/*
 * undenia-filter: protection of the service registry keys.
 *
 * Denies, outside maintenance mode and except for kernel-mode callers and
 * the connected service, the modification of
 *   HKLM\SYSTEM\<any control set>\Services\UndeniaSensor[\...]
 *   HKLM\SYSTEM\<any control set>\Services\UndeniaFilter[\...]
 * (set or delete a value, delete or rename a key, change its security).
 * This keeps an agent running with administrative rights from disabling
 * the service or the driver through the registry (Start = 4, ImagePath,
 * ProtectedPaths…). Configuration changes go through the installer, which
 * stops the service first (maintenance mode).
 *
 * Not covered: hive-level operations (RegRestoreKey, RegReplaceKey,
 * offline hive edits), which require backup/restore privileges or physical
 * access; see README.md.
 */

#include "undenia_filter.h"

static EX_CALLBACK_FUNCTION UndeniaRegistryCallback;

#ifdef ALLOC_PRAGMA
#pragma alloc_text(PAGE, UndeniaRegisterRegistryProtection)
#pragma alloc_text(PAGE, UndeniaUnregisterRegistryProtection)
#endif

/* Next backslash-separated component of *Rest, advancing *Rest. Component
 * is only meaningful when TRUE is returned. */
_Success_(return != FALSE)
static BOOLEAN UndeniaNextComponent(_Inout_ PUNICODE_STRING Rest, _Out_ PUNICODE_STRING Component)
{
    USHORT i = 0;
    USHORT n = Rest->Length / sizeof(WCHAR);

    RtlZeroMemory(Component, sizeof(*Component));
    while (n > 0 && Rest->Buffer[0] == L'\\') {
        Rest->Buffer++;
        Rest->Length -= sizeof(WCHAR);
        n--;
    }
    if (n == 0) {
        return FALSE;
    }
    while (i < n && Rest->Buffer[i] != L'\\') {
        i++;
    }
    Component->Buffer = Rest->Buffer;
    Component->Length = (USHORT)(i * sizeof(WCHAR));
    Component->MaximumLength = Component->Length;
    Rest->Buffer += i;
    Rest->Length -= (USHORT)(i * sizeof(WCHAR));
    return TRUE;
}

/* Whether a full key name belongs to the sensor's or the driver's service. */
static BOOLEAN UndeniaIsProtectedKey(_In_ PCUNICODE_STRING Name)
{
    static const UNICODE_STRING expected[] = {
        RTL_CONSTANT_STRING(L"REGISTRY"),
        RTL_CONSTANT_STRING(L"MACHINE"),
        RTL_CONSTANT_STRING(L"SYSTEM"),
    };
    static const UNICODE_STRING services = RTL_CONSTANT_STRING(L"Services");
    static const UNICODE_STRING sensor = RTL_CONSTANT_STRING(L"UndeniaSensor");
    static const UNICODE_STRING filter = RTL_CONSTANT_STRING(L"UndeniaFilter");
    UNICODE_STRING rest = *Name;
    UNICODE_STRING c;
    ULONG i;

    for (i = 0; i < RTL_NUMBER_OF(expected); i++) {
        if (!UndeniaNextComponent(&rest, &c) || !RtlEqualUnicodeString(&c, &expected[i], TRUE)) {
            return FALSE;
        }
    }
    if (!UndeniaNextComponent(&rest, &c)) { /* ControlSet001, CurrentControlSet… */
        return FALSE;
    }
    if (!UndeniaNextComponent(&rest, &c) || !RtlEqualUnicodeString(&c, &services, TRUE)) {
        return FALSE;
    }
    if (!UndeniaNextComponent(&rest, &c)) {
        return FALSE;
    }
    return RtlEqualUnicodeString(&c, &sensor, TRUE) || RtlEqualUnicodeString(&c, &filter, TRUE);
}

_Use_decl_annotations_
static NTSTATUS UndeniaRegistryCallback(PVOID CallbackContext, PVOID Argument1, PVOID Argument2)
{
    REG_NOTIFY_CLASS cls = (REG_NOTIFY_CLASS)(ULONG_PTR)Argument1;
    PVOID object = NULL;
    PCUNICODE_STRING name = NULL;
    NTSTATUS status = STATUS_SUCCESS;

    UNREFERENCED_PARAMETER(CallbackContext);
    if (Argument2 == NULL) {
        return STATUS_SUCCESS;
    }
    switch (cls) {
    case RegNtPreSetValueKey:
        object = ((PREG_SET_VALUE_KEY_INFORMATION)Argument2)->Object;
        break;
    case RegNtPreDeleteValueKey:
        object = ((PREG_DELETE_VALUE_KEY_INFORMATION)Argument2)->Object;
        break;
    case RegNtPreDeleteKey:
        object = ((PREG_DELETE_KEY_INFORMATION)Argument2)->Object;
        break;
    case RegNtPreRenameKey:
        object = ((PREG_RENAME_KEY_INFORMATION)Argument2)->Object;
        break;
    case RegNtPreSetKeySecurity:
        object = ((PREG_SET_KEY_SECURITY_INFORMATION)Argument2)->Object;
        break;
    default:
        return STATUS_SUCCESS;
    }
    if (object == NULL || UndeniaIsExempt(ExGetPreviousMode())) {
        return STATUS_SUCCESS;
    }
    if (!NT_SUCCESS(CmCallbackGetKeyObjectIDEx(&Globals.CmCookie, object, NULL, &name, 0))) {
        return STATUS_SUCCESS;
    }
    if (UndeniaIsProtectedKey(name)) {
        UndeniaNotify(UndeniaOpRegistry, PsGetCurrentProcessId(), TRUE, 0, name, NULL);
        status = STATUS_ACCESS_DENIED;
    }
    CmCallbackReleaseKeyObjectIDEx(name);
    return status;
}

_Use_decl_annotations_
NTSTATUS UndeniaRegisterRegistryProtection(VOID)
{
    UNICODE_STRING altitude = RTL_CONSTANT_STRING(UNDENIA_ALTITUDE);
    NTSTATUS status;
    PAGED_CODE();
    status = CmRegisterCallbackEx(UndeniaRegistryCallback, &altitude, Globals.DriverObject, NULL,
                                  &Globals.CmCookie, NULL);
    Globals.CmRegistered = NT_SUCCESS(status);
    return status;
}

_Use_decl_annotations_
VOID UndeniaUnregisterRegistryProtection(VOID)
{
    PAGED_CODE();
    if (Globals.CmRegistered) {
        CmUnRegisterCallback(Globals.CmCookie);
        Globals.CmRegistered = FALSE;
    }
}
