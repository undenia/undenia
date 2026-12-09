/* SPDX-License-Identifier: Apache-2.0 */
/*
 * undenia-filter: protected path list, registry parameters and exemptions.
 *
 * Parameters (HKLM\SYSTEM\CurrentControlSet\Services\UndeniaFilter\Parameters,
 * ACL: SYSTEM and Administrators, set by the installer):
 *
 *   ProtectedPaths    REG_MULTI_SZ  NT path prefixes, e.g.
 *                                   \Device\HarddiskVolume3\ProgramData\Undenia\
 *                                   (written by the service at each start)
 *   ServiceImagePath  REG_SZ        Win32 path of undenia-sensor.exe; only
 *                                   this image may connect to the port
 *                                   (written by the installer)
 */

#include "undenia_filter.h"

#ifdef ALLOC_PRAGMA
#pragma alloc_text(PAGE, UndeniaInitCaseTable)
#pragma alloc_text(PAGE, UndeniaPathListFromMultiSz)
#pragma alloc_text(PAGE, UndeniaLoadParameters)
#pragma alloc_text(PAGE, UndeniaReplaceProtected)
#endif

/* Whether the WCHAR at index I lies within the first BYTES bytes (stated in
 * bytes so that the bound is the one the buffers are annotated with). */
#define UNDENIA_WCHAR_IN(I, BYTES) ((((SIZE_T)(I)) + 1) * sizeof(WCHAR) <= (SIZE_T)(BYTES))

_Use_decl_annotations_
NTSTATUS UndeniaPathListFromMultiSz(const WCHAR *MultiSz, ULONG Bytes, PUNDENIA_PATH_LIST *List)
{
    PUNDENIA_PATH_LIST list;
    PWCH buffer;
    ULONG i = 0;

    PAGED_CODE();
    *List = NULL;
    if (Bytes % sizeof(WCHAR) != 0 || Bytes < sizeof(WCHAR) ||
        Bytes > UNDENIA_MAX_PROTECTED_PATHS * (UNDENIA_MAX_NAME_CHARS + 1) * sizeof(WCHAR) + sizeof(WCHAR)) {
        return STATUS_INVALID_PARAMETER;
    }
    list = (PUNDENIA_PATH_LIST)ExAllocatePool2(POOL_FLAG_PAGED, sizeof(*list), UNDENIA_TAG);
    if (list == NULL) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    buffer = (PWCH)ExAllocatePool2(POOL_FLAG_PAGED, Bytes, UNDENIA_TAG);
    if (buffer == NULL) {
        ExFreePoolWithTag(list, UNDENIA_TAG);
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    RtlCopyMemory(buffer, MultiSz, Bytes);
    list->Buffer = buffer;

    /* Split the copy (never the caller's buffer, which may change). */
    while (UNDENIA_WCHAR_IN(i, Bytes) && buffer[i] != L'\0') {
        ULONG start = i;
        ULONG len;
        while (UNDENIA_WCHAR_IN(i, Bytes) && buffer[i] != L'\0') {
            i++;
        }
        if (!UNDENIA_WCHAR_IN(i, Bytes)) {
            goto invalid; /* not terminated */
        }
        len = i - start;
        if (len > UNDENIA_MAX_NAME_CHARS || list->Count >= UNDENIA_MAX_PROTECTED_PATHS) {
            goto invalid;
        }
        list->Paths[list->Count].Buffer = &buffer[start];
        list->Paths[list->Count].Length = (USHORT)(len * sizeof(WCHAR));
        list->Paths[list->Count].MaximumLength = (USHORT)(len * sizeof(WCHAR));
        list->Count++;
        i++; /* skip the terminator */
    }
    *List = list;
    return STATUS_SUCCESS;

invalid:
    ExFreePoolWithTag(buffer, UNDENIA_TAG);
    ExFreePoolWithTag(list, UNDENIA_TAG);
    return STATUS_INVALID_PARAMETER;
}

_Use_decl_annotations_
VOID UndeniaPathListFree(PUNDENIA_PATH_LIST List)
{
    if (List == NULL) {
        return;
    }
    if (List->Buffer != NULL) {
        ExFreePoolWithTag(List->Buffer, UNDENIA_TAG);
    }
    ExFreePoolWithTag(List, UNDENIA_TAG);
}

/*
 * Upper-case mapping of every UTF-16 code unit, filled at DriverEntry from
 * RtlUpcaseUnicodeChar. The file callbacks may run at APC_LEVEL, where the
 * Rtl comparison and case conversion routines (PASSIVE_LEVEL only) cannot
 * be called; the table gives the same case-insensitive comparison as
 * RtlEqualUnicodeString(..., TRUE) at any IRQL <= APC_LEVEL.
 */
static WCHAR UndeniaUpcaseTable[0x10000];

_Use_decl_annotations_
VOID UndeniaInitCaseTable(VOID)
{
    ULONG c;
    PAGED_CODE();
    for (c = 0; c < RTL_NUMBER_OF(UndeniaUpcaseTable); c++) {
        UndeniaUpcaseTable[c] = RtlUpcaseUnicodeChar((WCHAR)c);
    }
}

/* Case-insensitive equality of the first Bytes bytes of A and B. */
_IRQL_requires_max_(APC_LEVEL)
static BOOLEAN UndeniaEqualNoCase(
    _In_reads_bytes_(Bytes) const WCHAR *A,
    _In_reads_bytes_(Bytes) const WCHAR *B,
    _In_ USHORT Bytes)
{
    ULONG i;
    for (i = 0; UNDENIA_WCHAR_IN(i, Bytes); i++) {
        if (A[i] != B[i] && UndeniaUpcaseTable[A[i]] != UndeniaUpcaseTable[B[i]]) {
            return FALSE;
        }
    }
    return TRUE;
}

/*
 * A name is protected when it equals a prefix (with or without the trailing
 * backslash: the directory itself) or starts with a prefix that ends with a
 * backslash. Comparison is case-insensitive, as NTFS names are by default.
 */
_Use_decl_annotations_
BOOLEAN UndeniaPathIsProtected(const UNDENIA_PATH_LIST *List, PCUNICODE_STRING Name)
{
    ULONG i;
    for (i = 0; i < List->Count; i++) {
        const UNICODE_STRING *p = &List->Paths[i];
        if (p->Length == 0) {
            continue;
        }
        /* Name starts with the prefix, and the prefix ends with a backslash
         * or is followed by one (or is the whole name). */
        if (Name->Length >= p->Length && UndeniaEqualNoCase(p->Buffer, Name->Buffer, p->Length) &&
            (p->Buffer[p->Length / sizeof(WCHAR) - 1] == L'\\' || Name->Length == p->Length ||
             Name->Buffer[p->Length / sizeof(WCHAR)] == L'\\')) {
            return TRUE;
        }
        /* The directory named by "X\" is "X". */
        if (p->Buffer[p->Length / sizeof(WCHAR) - 1] == L'\\' && p->Length > sizeof(WCHAR) &&
            (SIZE_T)Name->Length + sizeof(WCHAR) == (SIZE_T)p->Length &&
            UndeniaEqualNoCase(p->Buffer, Name->Buffer, Name->Length)) {
            return TRUE;
        }
    }
    return FALSE;
}

_Use_decl_annotations_
VOID UndeniaReplaceProtected(PUNDENIA_PATH_LIST NewList)
{
    PUNDENIA_PATH_LIST old;
    PAGED_CODE();
    FltAcquirePushLockExclusive(&Globals.Lock);
    old = Globals.Protected;
    Globals.Protected = NewList;
    FltReleasePushLock(&Globals.Lock);
    UndeniaPathListFree(old);
}

_Use_decl_annotations_
BOOLEAN UndeniaIsExempt(KPROCESSOR_MODE RequestorMode)
{
    BOOLEAN exempt;
    if (RequestorMode == KernelMode) {
        return TRUE;
    }
    FltAcquirePushLockShared(&Globals.Lock);
    exempt = Globals.Maintenance ||
             (Globals.ServicePid != NULL && Globals.ServicePid == PsGetCurrentProcessId());
    FltReleasePushLock(&Globals.Lock);
    return exempt;
}

/* Reads one value into a pool buffer (at most MaxBytes of data). */
_IRQL_requires_max_(PASSIVE_LEVEL)
static NTSTATUS UndeniaQueryValue(
    _In_ HANDLE Key,
    _In_ PCWSTR Name,
    _In_ ULONG Type,
    _In_ ULONG MaxBytes,
    _Outptr_result_bytebuffer_(*Bytes) PVOID *Data,
    _Out_ PULONG Bytes)
{
    const ULONG header = (ULONG)FIELD_OFFSET(KEY_VALUE_PARTIAL_INFORMATION, Data);
    UNICODE_STRING name;
    PKEY_VALUE_PARTIAL_INFORMATION info;
    ULONG size = header + MaxBytes;
    ULONG got = 0;
    ULONG bytes;
    NTSTATUS status;
    PVOID out;

    *Data = NULL;
    *Bytes = 0;
    RtlInitUnicodeString(&name, Name);
    info = (PKEY_VALUE_PARTIAL_INFORMATION)ExAllocatePool2(POOL_FLAG_PAGED, size, UNDENIA_TAG);
    if (info == NULL) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    status = ZwQueryValueKey(Key, &name, KeyValuePartialInformation, info, size, &got);
    /* Only the first got bytes were written: the data length is taken from
     * got and must agree with the header. */
    if (NT_SUCCESS(status) && (got < header || got > size)) {
        status = STATUS_OBJECT_TYPE_MISMATCH;
    }
    if (!NT_SUCCESS(status)) {
        ExFreePoolWithTag(info, UNDENIA_TAG);
        return status;
    }
    bytes = got - header;
    if (info->Type != Type || bytes == 0 || bytes > MaxBytes || info->DataLength != bytes) {
        ExFreePoolWithTag(info, UNDENIA_TAG);
        return STATUS_OBJECT_TYPE_MISMATCH;
    }
    out = ExAllocatePool2(POOL_FLAG_PAGED, bytes, UNDENIA_TAG);
    if (out == NULL) {
        ExFreePoolWithTag(info, UNDENIA_TAG);
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    RtlCopyMemory(out, info->Data, bytes);
    *Bytes = bytes;
    *Data = out;
    ExFreePoolWithTag(info, UNDENIA_TAG);
    return STATUS_SUCCESS;
}

_Use_decl_annotations_
NTSTATUS UndeniaLoadParameters(PCUNICODE_STRING RegistryPath)
{
    static const WCHAR suffix[] = L"\\Parameters";
    OBJECT_ATTRIBUTES oa;
    HANDLE key = NULL;
    NTSTATUS status;
    PVOID data = NULL;
    ULONG bytes = 0;
    USHORT total;

    PAGED_CODE();

    if (RegistryPath->Length > MAXUSHORT - sizeof(suffix)) {
        return STATUS_INVALID_PARAMETER;
    }
    total = (USHORT)(RegistryPath->Length + sizeof(suffix) - sizeof(WCHAR));
    Globals.ParametersKey.Buffer = (PWCH)ExAllocatePool2(POOL_FLAG_PAGED, total, UNDENIA_TAG);
    if (Globals.ParametersKey.Buffer == NULL) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    Globals.ParametersKey.MaximumLength = total;
    RtlCopyUnicodeString(&Globals.ParametersKey, RegistryPath);
    status = RtlAppendUnicodeToString(&Globals.ParametersKey, suffix);
    if (!NT_SUCCESS(status)) {
        return status;
    }

    InitializeObjectAttributes(&oa, &Globals.ParametersKey, OBJ_KERNEL_HANDLE | OBJ_CASE_INSENSITIVE, NULL, NULL);
    status = ZwOpenKey(&key, KEY_READ, &oa);
    if (!NT_SUCCESS(status)) {
        return status;
    }

    status = UndeniaQueryValue(key, L"ProtectedPaths", REG_MULTI_SZ,
                               UNDENIA_MAX_PROTECTED_PATHS * (UNDENIA_MAX_NAME_CHARS + 1) * sizeof(WCHAR) + sizeof(WCHAR),
                               &data, &bytes);
    if (NT_SUCCESS(status)) {
        PUNDENIA_PATH_LIST list = NULL;
        status = UndeniaPathListFromMultiSz((const WCHAR *)data, bytes, &list);
        ExFreePoolWithTag(data, UNDENIA_TAG);
        data = NULL;
        if (NT_SUCCESS(status)) {
            UndeniaReplaceProtected(list);
        }
    }

    status = UndeniaQueryValue(key, L"ServiceImagePath", REG_SZ,
                               (UNDENIA_MAX_NAME_CHARS + 1) * sizeof(WCHAR), &data, &bytes);
    if (NT_SUCCESS(status)) {
        /* Drop the terminator(s); keep a counted string. */
        USHORT len = (USHORT)bytes;
        while (len >= sizeof(WCHAR) && ((PWCH)data)[len / sizeof(WCHAR) - 1] == L'\0') {
            len -= sizeof(WCHAR);
        }
        Globals.ServiceImage.Buffer = (PWCH)data;
        Globals.ServiceImage.Length = len;
        Globals.ServiceImage.MaximumLength = (USHORT)bytes;
    }
    ZwClose(key);
    return STATUS_SUCCESS;
}
